"""The server's tables: one session each, played over REST and the WebSocket as ``galdr play`` plays."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import io
import json
import logging
import os
import re
import struct
import subprocess
import sys
import threading
import time
import wave
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from galdr import main
from galdr.api import tables as tables_module
from galdr.api import websocket as websocket_module
from galdr.api.access import unlogged
from galdr.api.tables import LAST_LINES_S, LINES_KEPT, SPEECH_KEPT, Table, Tables
from galdr.api.websocket import handle_websocket
from galdr.config import Settings
from galdr.core import saves
from galdr.core.turn import TurnResult
from galdr.pkg.game import Game, load_game
from galdr.pkg.lang import REGISTRY
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.text_runner import play
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService
from starlette.websockets import WebSocketDisconnect, WebSocketState

APP = Path(__file__).resolve().parents[1]
SHIP = APP.parent / "packages" / "games" / "fixture_ship"
STATION = APP.parent / "packages" / "games" / "fyrstationen"
CALLOUSED = APP / "scenarios" / "calloused_prologue.json"
HERE = {"host": "127.0.0.1"}
SESSIONS = "/api/v1/sessions"


@pytest.fixture(autouse=True)
def _saves_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")


def a_client(client: str = "127.0.0.1", host: str = "127.0.0.1", **headers: str) -> TestClient:
    """A client of the real application, on this computer unless it says otherwise."""
    return TestClient(main.app, base_url=f"http://{host}", client=(client, 50000), headers=headers)


def served(game: Game | Path, profile: RuntimeProfile | str = "mock", **options) -> tuple[TestClient, Tables]:
    """The application with a game on it, without the settings it starts from."""
    if isinstance(game, Path):
        game = load_game(game)
    if isinstance(profile, str):
        profile = load_profile(profile)
    main.app.state.tables = Tables(game, profile, **options)
    return a_client(), main.app.state.tables


def begun(client: TestClient, **request) -> str:
    """A session that has begun, by its id."""
    session = client.post(SESSIONS, json=request).json()["session_id"]
    assert client.post(f"{SESSIONS}/{session}/enter").status_code == 200
    return session


def said(client: TestClient, session: str, line: str = "Lina: Vad hände här egentligen?", **more) -> dict:
    """What came of a line."""
    answer = client.post(f"{SESSIONS}/{session}/input", json={"text": line, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


def last_line(client: TestClient, session: str) -> int:
    """The number of the last line that was said."""
    state = client.get(f"{SESSIONS}/{session}/state").json()
    return state["replies"][-1]["segments"][-1]["number"]


# ---------------------------------------------------------------------------
# The same evening, whichever way it is played
# ---------------------------------------------------------------------------

LINES = ["", "Kestrel: Vad hände här egentligen?", "Lina: Gå till luckan", "Lina: ja",
         "Kestrel: Jag bänder upp luckan med kofoten", "Ana: vänta", "Kestrel: Jag bänder upp luckan",
         "", "Kestrel: Jag slår klingan med hammaren", "", "Lina: Jag skjuter på dräkten", ""]


def _as_text(lines: list[str]) -> TurnResult:
    left = iter(lines)

    async def read() -> str | None:
        return next(left, None)

    result = asyncio.run(play(STATION, read, io.StringIO(), seed=5, group="text"))
    assert result is not None
    return result


def _same(result: TurnResult) -> dict:
    """All of a turn but its clock, and the speech: only the server knows that none was made."""
    return result.model_dump(exclude={"session_id": True, "timing": True, "step_latencies": True,
                                      "latency_ms": True, "usage": {"tts_characters"}})


@pytest.mark.parametrize("many", range(len(LINES) + 1))
def test_a_turn_is_the_same_over_rest_and_websocket_as_in_the_text_runner(many):
    client, tables = served(STATION)
    lines = LINES[:many]
    session = begun(client, group="rest", seed=5)
    for line in lines:
        assert client.post(f"{SESSIONS}/{session}/input", json={"text": line}).status_code == 200
    over_rest = tables.get(session).evening.result

    session = client.post(SESSIONS, json={"group": "ws", "seed": 5}).json()["session_id"]
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for message in [{"type": "enter_node"}, *({"type": "text", "text": one} for one in lines)]:
            ws.send_json(message)
            assert ws.receive_json()["type"] == "response"
    over_websocket = tables.get(session).evening.result

    assert _same(over_rest) == _same(over_websocket) == _same(_as_text(lines))


def test_the_lines_above_reach_a_fight_and_a_roll_that_waits():
    client, _ = served(STATION)
    session = begun(client, group="rest", seed=5)
    seen = [client.post(f"{SESSIONS}/{session}/input", json={"text": line}).json() for line in LINES]
    assert any(reply["window"] for reply in seen)
    assert any(reply["scene"] == "Maskinrummet" for reply in seen)


def test_a_button_runs_its_action_without_reading_it_back():
    client, _ = served(STATION)
    session = begun(client, group="a")
    reply = client.post(f"{SESSIONS}/{session}/input",
                        json={"action_id": "ga_till_luckan", "seat": "Lina"}).json()
    assert reply["scene"] == "Den frusna luckan" and not reply["ask"]
    session = begun(client, group="b")
    reply = client.post(f"{SESSIONS}/{session}/input", json={"text": "Lina: Gå till luckan"}).json()
    assert reply["scene"] == "Kajen vid Vega 9"  # a line may be read wrong, so it is asked about


def test_a_button_and_a_place_come_over_the_websocket_too():
    client, tables = served(STATION)
    session = begun(client, group="a")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "text", "text": "Gå till luckan", "action_id": "ga_till_luckan"})
        asked = ws.receive_json()
        assert asked["ask"] and asked["asked_action"] == "ga_till_luckan"
        taken: list = []
        hear = tables.get(session).hear

        async def listen(text: str, **more):
            taken.append(more)
            return await hear(text, **more)

        tables.get(session).hear = listen
        ws.send_json({"type": "text", "text": asked["asked"], "action_id": asked["asked_action"],
                      "seat": "Lina", "lat": 55.5, "lon": 14.5})
        assert ws.receive_json()["scene"] == "Den frusna luckan"
    assert taken == [{"seat": "Lina", "action_id": "ga_till_luckan", "lat": 55.5, "lon": 14.5}]


def test_the_group_is_told_first_how_a_misheard_roll_is_stopped():
    client, tables = served(STATION)
    session = client.post(SESSIONS, json={"group": "a"}).json()["session_id"]
    table = tables.get(session)
    call = table.engine.roll_call(table.state).text
    assert client.post(f"{SESSIONS}/{session}/enter").json()["segments"][0]["text"] == call


def test_a_line_that_is_too_long_is_refused():
    client, _ = served(STATION)
    session = begun(client, group="a")
    refused = client.post(f"{SESSIONS}/{session}/input", json={"text": "a" * 2001})
    assert refused.status_code == 422


def test_a_line_from_nobody_known_is_asked_about_and_not_played():
    client, tables = served(STATION)
    session = begun(client, group="a")
    reply = client.post(f"{SESSIONS}/{session}/input", json={"action_id": "ga_till_luckan"}).json()
    assert reply["ask"] == ["Kestrel", "Lina", "Ana"] and "Lina" in reply["text"]
    assert reply["node_id"] == "kajen" and tables.get(session).turns == []


def test_an_empty_line_plays_nothing_unless_a_roll_waits():
    client, tables = served(STATION)
    session = begun(client, group="a", seed=5)
    before = tables.get(session).state.model_dump()
    reply = client.post(f"{SESSIONS}/{session}/input", json={"text": "  "}).json()
    assert reply["segments"] == [] and tables.get(session).turns == []
    assert tables.get(session).state.model_dump() == before
    for line in ("Lina: Gå till luckan", "Lina: ja", "Kestrel: Jag bänder upp luckan med kofoten"):
        reply = client.post(f"{SESSIONS}/{session}/input", json={"text": line}).json()
    assert reply["window"] == {"by": "Kestrel", "phase": "confirm", "stoppable": True}
    reply = client.post(f"{SESSIONS}/{session}/input", json={"text": ""}).json()
    assert reply["window"] is None and reply["dice_result"]


def test_every_line_says_which_scene_it_belongs_to():
    client, _ = served(STATION)
    session = begun(client, group="a", seed=1)
    for line in ("Lina: Gå till luckan", "Lina: ja", "Kestrel: Jag bänder upp luckan med kofoten", ""):
        reply = client.post(f"{SESSIONS}/{session}/input", json={"text": line}).json()
    scenes = [one["scene"] for one in reply["segments"]]
    assert scenes[0] == "Den frusna luckan" and scenes[-1] == reply["scene"] == "Maskinrummet"


def test_a_check_is_in_words_unless_the_game_has_an_announcer():
    client, _ = served(CALLOUSED)
    session = begun(client, seed=1)
    replies = [client.post(f"{SESSIONS}/{session}/input", json={"text": str(n)}).json()
               for n in (1, 2, 1, 1, 2)]
    checks = [reply for reply in replies if reply["dice_result"]]
    assert checks and all(reply["check"] for reply in checks)
    client, _ = served(STATION)
    session = begun(client, group="a", seed=5)
    for line in ("Lina: Gå till luckan", "Lina: ja", "Kestrel: Jag bänder upp luckan med kofoten", ""):
        reply = client.post(f"{SESSIONS}/{session}/input", json={"text": line}).json()
    assert reply["dice_result"] and reply["check"] == ""


# ---------------------------------------------------------------------------
# A group's evening: to stop, and to go on
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("over", ["rest", "websocket"])
def test_a_quit_phrase_saves_and_closes_the_session(over):
    client, tables = served(STATION)
    session = begun(client, group="fredag")
    if over == "rest":
        reply = client.post(f"{SESSIONS}/{session}/input", json={"text": "avsluta"}).json()
    else:
        with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
            ws.send_json({"type": "text", "text": "Avsluta"})
            reply = ws.receive_json()
    assert reply["closed"] and reply["text"] == tables.lang.text("engine_lines.quit")
    assert (saves._SAVES_DIR / "groups" / "fredag.json").exists()
    assert tables.get(session).over


def test_a_quit_phrase_after_a_name_closes_the_session_too():
    client, tables = served(STATION)
    session = begun(client, group="fredag")
    assert said(client, session, "Lina: avsluta")["closed"]
    assert tables.get(session).over


def test_a_scenario_file_is_never_said_to_be_saved():
    client, _ = served(CALLOUSED)
    session = begun(client)
    reply = client.post(f"{SESSIONS}/{session}/input", json={"text": "quit"}).json()
    assert reply["closed"] and reply["text"] == ""


def _question(response) -> str:
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["text"]
    return detail["code"]


def test_a_group_that_comes_back_is_asked_and_goes_on():
    client, tables = served(STATION)
    session = begun(client, group="fredag", seed=5)
    client.post(f"{SESSIONS}/{session}/input", json={"text": "Lina: Gå till luckan"})
    client.post(f"{SESSIONS}/{session}/input", json={"text": "Lina: ja"})
    client.post(f"{SESSIONS}/{session}/input", json={"text": "avsluta"})

    def again(**answers: str):
        return client.post(SESSIONS, json={"group": "fredag", "answers": answers})

    assert _question(again()) == "resume_question"
    assert _question(again(resume_question="kanske")) == "resume_question"
    opened = again(resume_question="Ja").json()
    assert opened["current_node"] == "luckan"
    reply = client.post(f"{SESSIONS}/{opened['session_id']}/enter").json()
    assert reply["scene"] == "Den frusna luckan" and reply["text"]
    assert tables.get(opened["session_id"]).turns == []  # it is said where they stand; nothing is played


def test_a_group_that_begins_anew_has_its_old_save_put_aside():
    client, _ = served(STATION)
    session = begun(client, group="fredag")
    client.post(f"{SESSIONS}/{session}/input", json={"text": "avsluta"})
    opened = client.post(SESSIONS, json={"group": "fredag", "answers": {"resume_question": "Nej"}})
    assert opened.status_code == 200 and opened.json()["session_id"] != session
    assert len(list((saves._SAVES_DIR / "groups").iterdir())) == 2


def test_a_damaged_save_is_never_replaced_without_asking():
    client, _ = served(STATION)
    path = saves._SAVES_DIR / "groups" / "fredag.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    assert _question(client.post(SESSIONS, json={"group": "fredag"})) == "broken_save_question"
    kept = client.post(SESSIONS, json={"group": "fredag", "answers": {"broken_save_question": "nej"}})
    assert kept.status_code == 409 and kept.json()["detail"]["code"] == "save_kept"
    assert path.read_text(encoding="utf-8") == "{"


def test_a_name_that_cannot_be_a_file_is_refused():
    client, _ = served(STATION)
    refused = client.post(SESSIONS, json={"group": "../x"})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "group_name"


def test_the_name_of_a_group_that_is_playing_leads_to_its_table():
    client, tables = served(STATION, most=1)
    session = begun(client, group="kväll")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for name in ("kväll", "Kväll", "KVA\u0308LL"):
            opened = client.post(SESSIONS, json={"group": name})
            assert opened.status_code == 200 and opened.json()["session_id"] == session, name
        said(client, session)
        assert ws.receive_json()["type"] == "response"  # nobody was thrown out
    assert len(tables) == 1 and len(list((saves._SAVES_DIR / "groups").iterdir())) == 1


def test_a_group_that_has_quit_opens_a_new_table_and_the_old_one_is_let_go():
    client, tables = served(STATION, most=1)
    session = begun(client, group="fredag")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        assert said(client, session, "avsluta")["closed"]
        assert ws.receive_json()["closed"]
        old = tables.get(session)
        assert said(client, session)["closed"] and old.turns == []  # nothing more is played there
        opened = client.post(SESSIONS, json={"group": "fredag", "answers": {"resume_question": "ja"}})
        with pytest.raises(WebSocketDisconnect) as gone:
            ws.receive_json()
    assert opened.json()["session_id"] == session and gone.value.code == 1012
    assert tables.get(session) is not old and not tables.get(session).over


def test_a_scenario_file_has_no_groups():
    client, _ = served(CALLOUSED)
    one, two = (client.post(SESSIONS, json={"group": "a"}).json()["session_id"] for _ in range(2))
    assert one != two


# ---------------------------------------------------------------------------
# Several screens at a table
# ---------------------------------------------------------------------------

def test_every_screen_hears_a_turn_and_only_the_one_that_asked_hears_a_question():
    client, _ = served(STATION)
    session = begun(client, group="a")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as lina, \
            client.websocket_connect(f"/ws/{session}", headers=HERE) as ana:
        for ws in (lina, ana):
            ws.send_json({"type": "state"})
            assert ws.receive_json()["type"] == "state"
        lina.send_json({"type": "text", "text": "Gå till luckan"})
        asked = lina.receive_json()
        assert (asked["ask"], asked["asked"], asked["number"]) == (["Kestrel", "Lina", "Ana"], "Gå till luckan", 0)
        lina.send_json({"type": "text", "text": "Vad hände här egentligen?", "seat": "Lina"})
        first, second = lina.receive_json(), ana.receive_json()
    assert first == second
    assert (first["heard"], first["seat"]) == ("Vad hände här egentligen?", "Lina")


def test_a_screen_that_comes_later_is_told_what_was_said_last():
    client, _ = served(STATION)
    session = begun(client, group="a")
    state = client.get(f"{SESSIONS}/{session}/state").json()
    assert state["seats"] == ["Kestrel", "Lina", "Ana"] and state["begun"]
    (latest,) = state["replies"]
    assert latest["segments"] and latest["available_actions"]
    assert client.post(f"{SESSIONS}/{session}/enter").json() == latest  # and it begins nothing anew


def test_a_screen_that_was_away_gets_every_reply_it_missed():
    client, _ = served(STATION)
    session = client.post(SESSIONS, json={"group": "a"}).json()["session_id"]
    before = client.get(f"{SESSIONS}/{session}/state").json()
    assert (before["begun"], before["replies"]) == (False, [])
    first = client.post(f"{SESSIONS}/{session}/enter").json()
    missed = [said(client, session), said(client, session, "Ana: Är du rädd?")]
    where = f"{SESSIONS}/{session}/state?after="
    assert client.get(f"{where}{first['number']}").json()["replies"] == missed
    assert client.get(f"{where}{missed[-1]['number']}").json()["replies"] == []
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "state", "after": first["number"]})
        assert ws.receive_json()["replies"] == missed


def test_numbers_go_on_when_a_session_gets_a_new_table():
    client, _ = served(STATION)
    session = begun(client, group="a")
    last = said(client, session)["number"]
    time.sleep(0.1)  # they are counted from the clock's milliseconds
    client, _ = served(STATION)
    client.post(SESSIONS, json={"group": "a", "answers": {"resume_question": "ja"}})
    client.post(f"{SESSIONS}/{session}/enter")
    assert len(client.get(f"{SESSIONS}/{session}/state?after={last}").json()["replies"]) == 1


# ---------------------------------------------------------------------------
# Several clients at the same moment
# ---------------------------------------------------------------------------

def _at_once(work, profile: str = "mock", slow: bool = True):
    """Run ``work(tables, table)`` at a table that has begun, whose model answers after a while."""
    class Slow(MockAIService):
        async def generate_text_stream(self, messages, **kwargs):
            await asyncio.sleep(0.02)
            async for piece in super().generate_text_stream(messages, **kwargs):
                yield piece

    async def run():
        _, tables = served(STATION, profile)
        table = await tables.open(group="a", seed=5)
        if slow:
            table.engine.llm = Slow()
        await table.enter()
        return await work(tables, table)

    return asyncio.run(run())


def test_two_lines_at_once_are_played_one_after_the_other():
    async def work(tables, table):
        both = await asyncio.gather(table.hear("Är du rädd?", seat="Lina"),
                                    table.hear("Vad hände här egentligen?", seat="Ana"))
        return both, list(table.replies)

    both, replies = _at_once(work)
    assert [one.seat for one in both] == ["Lina", "Ana"] and all(one.segments for one in both)
    assert replies[-2:] == [one.model_copy(update={"told": False}) for one in both]


def test_a_line_that_two_ask_for_at_once_is_made_once(speaking):
    client, session, voice, _ = speaking
    table, synthesize = main.app.state.tables.get(session), voice.synthesize

    async def slow(text: str, params: VoiceParams) -> bytes:
        await asyncio.sleep(0.02)
        return await synthesize(text, params)

    voice.synthesize = slow

    async def both(line: int) -> list[bytes]:
        return await asyncio.gather(table.speech(line), table.speech(line))

    one, two = asyncio.run(both(last_line(client, session)))
    assert one == two and len(voice.made) == 1


def test_a_table_is_let_go_when_its_turn_is_done():
    async def work(tables, table):
        turn = asyncio.create_task(table.hear("Är du rädd?", seat="Lina"))
        await asyncio.sleep(0)
        assert table.busy
        table.used -= 24 * 3600
        await tables.sweep()
        assert len(tables) == 1  # nobody is thrown out in the middle of a turn
        await asyncio.gather(turn, table.release())
        late = await table.hear("Vad hände här egentligen?", seat="Ana")
        return turn.result(), late, table

    turn, late, table = _at_once(work)
    assert turn.segments and not turn.closed
    assert late.closed and not late.segments and table.replies[-1].number == turn.number


def test_a_table_that_is_played_at_is_in_use():
    async def work(tables, table):
        table.used -= 24 * 3600
        await table.hear("Är du rädd?", seat="Lina")
        await tables.sweep()
        return len(tables)

    assert _at_once(work, slow=False) == 1


def test_two_that_open_for_one_group_come_to_one_table():
    async def run() -> tuple[Table, Table]:
        _, tables = served(STATION)
        return await asyncio.gather(tables.open(group="a"), tables.open(group="A"))

    one, two = asyncio.run(run())
    assert one is two


def test_a_client_that_hangs_or_breaks_never_stops_the_table(monkeypatch):
    monkeypatch.setattr(tables_module, "LISTENER_WAIT_S", 0.05)
    heard = []

    async def hangs(reply) -> None:
        await asyncio.sleep(60)

    async def breaks(reply) -> None:
        raise ConnectionError("gone")

    async def listens(reply) -> None:
        heard.append(reply.number)

    async def work(tables, table):
        table.listeners |= {hangs, breaks, listens}
        reply = await asyncio.wait_for(table.hear("Är du rädd?", seat="Lina"), 2)
        return reply, table.listeners

    reply, left = _at_once(work, slow=False)
    assert heard == [reply.number] and left == {listens}


# ---------------------------------------------------------------------------
# What is asked, and what goes wrong, while a roll waits
# ---------------------------------------------------------------------------

def _a_roll_that_waits(client: TestClient) -> str:
    session = begun(client, group="a", seed=5)
    for line in ("Lina: Gå till luckan", "Lina: ja", "Kestrel: Jag bänder upp luckan med kofoten"):
        reply = said(client, session, line)
    assert reply["window"]
    return session


def test_a_line_from_nobody_said_while_a_roll_waits_is_asked_about_when_the_roll_is_told():
    client, tables = served(STATION)
    session = _a_roll_that_waits(client)
    said(client, session, "Lian: Jag bänder upp luckan med kofoten")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        reply = said(client, session, "")
        assert ws.receive_json() == {"type": "response", **reply}  # every screen hears how the roll went, and the question
    assert reply["dice_result"] and not reply["window"] and len(tables.get(session).turns) == 1
    assert reply["ask"] == ["Kestrel", "Lina", "Ana"]
    assert reply["asked"] == "Jag bänder upp luckan med kofoten"
    assert "Kestrel, Lina eller Ana" in reply["segments"][-1]["text"]
    answered = said(client, session, reply["asked"], seat="Kestrel")
    assert not answered["ask"] and answered["heard"] == reply["asked"]


def test_a_turn_that_breaks_does_not_take_the_one_before_it_with_it(monkeypatch):
    client, tables = served(STATION)
    session = _a_roll_that_waits(client)
    said(client, session, "Lina: Är du rädd?")
    table, take = tables.get(session), Table._take

    async def breaks(self, event):
        if "rädd" in event.text:
            raise RuntimeError("broken")
        await take(self, event)

    monkeypatch.setattr(Table, "_take", breaks)
    before = table.replies[-1].number
    with pytest.raises(RuntimeError, match="broken"):
        client.post(f"{SESSIONS}/{session}/input", json={"text": ""})
    assert table.replies[-1].number > before and table.replies[-1].dice_result


def test_a_message_that_cannot_be_read_leaves_the_connection_open():
    client, _ = served(STATION)
    session = begun(client, group="a")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for bad in ("x", "[]", '{"type": "dance"}', '{"type": "text", "text": 5}',
                    '{"type": "speech", "number": "1"}', '{"type": "audio"}', "[" * 100_000):
            ws.send_text(bad)
            assert ws.receive_json() == {"type": "error", "code": "invalid_message"}
        ws.send_bytes(b"\x00")
        assert ws.receive_json() == {"type": "error", "code": "invalid_message"}
        ws.send_json({"type": "state"})
        assert ws.receive_json()["type"] == "state"


# ---------------------------------------------------------------------------
# Speech, out and in
# ---------------------------------------------------------------------------

class Voice:
    sample_rate = 22050

    def __init__(self) -> None:
        self.made: list[str] = []
        self.fails = False

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        if self.fails:
            raise ConnectionError("down")
        self.made.append(text)
        return b"\x01\x00" * 100


class Ear:
    def __init__(self, heard: str = "Vad hände här egentligen?") -> None:
        self.heard = heard
        self.given: list[bytes] = []

    async def transcribe(self, audio_data: bytes, phrases: Sequence[str] = ()) -> str:
        self.given.append(audio_data)
        self.phrases = list(phrases)
        return self.heard


@pytest.fixture
def speaking(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str, Voice, Ear]]:
    """A session on a server that has a voice and an ear."""
    voice, ear = Voice(), Ear()
    build = tables_module.build_services
    monkeypatch.setattr(tables_module, "build_services", lambda *args, **kwargs: dataclasses.replace(
        build(*args, **kwargs), tts=voice, stt=ear, written=None))
    spoken = load_profile("mock_voice").model_copy(update={"speech": load_profile("azure").speech})
    client, _ = served(STATION, spoken, settings=Settings(_env_file=None, **KEYS))
    yield client, begun(client, group="a"), voice, ear


def _recording(rate: int = 16000, channels: int = 1, seconds: float = 0.1) -> tuple[str, bytes]:
    samples = struct.pack("<h", 7) * int(rate * seconds) * channels
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(samples)
    return base64.b64encode(out.getvalue()).decode(), samples


def test_nothing_is_spoken_until_a_client_asks(speaking):
    client, session, voice, _ = speaking
    reply = client.post(f"{SESSIONS}/{session}/input",
                        json={"text": "Lina: Vad hände här egentligen?"}).json()
    assert voice.made == []
    last = reply["segments"][-1]
    spoken = client.get(f"{SESSIONS}/{session}/speech/{last['number']}")
    assert voice.made == [last["text"]]
    assert spoken.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(spoken.content)) as file:
        assert (file.getframerate(), file.getnchannels(), file.getsampwidth()) == (22050, 1, 2)
        assert file.getnframes() == 100


def test_a_line_is_spoken_once_however_many_screens_ask(speaking):
    client, session, voice, _ = speaking
    line = last_line(client, session)
    over_rest = client.get(f"{SESSIONS}/{session}/speech/{line}").content
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "speech", "number": line})
        message = ws.receive_json()
    assert message["type"] == "audio" and message["format"] == "wav"
    assert base64.b64decode(message["data"]) == over_rest and len(voice.made) == 1


def test_only_lines_that_were_said_lately_are_spoken(speaking):
    client, session, voice, _ = speaking
    first, table = last_line(client, session), main.app.state.tables.get(session)
    assert client.get(f"{SESSIONS}/{session}/speech/{first + 1}").status_code == 404
    while first in table._said:
        said(client, session)
    assert len(table._said) == LINES_KEPT
    assert client.get(f"{SESSIONS}/{session}/speech/{first}").status_code == 404
    for number in list(table._said)[-SPEECH_KEPT - 1:]:
        assert client.get(f"{SESSIONS}/{session}/speech/{number}").status_code == 200
    assert len(voice.made) == SPEECH_KEPT + 1 and len(table._speech) == SPEECH_KEPT


def test_the_goodbye_is_spoken_when_the_players_have_quit(speaking):
    client, session, voice, _ = speaking
    goodbye = said(client, session, "avsluta")["segments"][-1]
    assert client.get(f"{SESSIONS}/{session}/speech/{goodbye['number']}").status_code == 200
    assert voice.made == [goodbye["text"]]


def test_speech_that_fails_is_answered_and_can_be_asked_for_again(speaking):
    client, session, voice, _ = speaking
    voice.fails, line = True, last_line(client, session)
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "speech", "number": line})
        assert ws.receive_json() == {"type": "error", "code": "speech_failed", "number": line}
        voice.fails = False
        ws.send_json({"type": "speech", "number": line})
        assert ws.receive_json()["type"] == "audio"


def test_a_player_does_not_wait_for_speech_nobody_listens_to(speaking, monkeypatch):
    client, session, voice, _ = speaking
    given_up = threading.Event()

    async def slow(text: str, params: VoiceParams) -> bytes:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            given_up.set()
            raise
        return b""

    monkeypatch.setattr(voice, "synthesize", slow)
    line = last_line(client, session)
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "speech", "number": line})
        ws.send_json({"type": "text", "text": "Vad hände här egentligen?", "seat": "Lina"})
        assert ws.receive_json()["type"] == "response"
        assert given_up.wait(5)


@pytest.mark.parametrize("reverb", [True, False])
def test_a_line_sounds_as_far_off_as_its_place_is(speaking, reverb):
    from galdr.core.nodes import Scenario

    click = struct.pack("<h", 20000) + bytes(2 * 2000)

    class Room(Voice):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            return click

    room = Room()
    room.reverb = reverb  # as the runtime profile's audio.reverb
    game = Game(scenario=Scenario.model_validate({
        "id": "far", "title": "Far", "description": "", "start_node": "place",
        "sources": {"geo": True},
        "nodes": {"place": {"id": "place", "title": "Place", "description": "", "geo_lat": 55.0,
                            "geo_lon": 14.0, "geo_radius_meters": 50}},
    }))
    client, tables = served(game, main.app.state.tables.profile, settings=main.app.state.tables.settings)
    session = begun(client)
    tables.get(session).services.tts = room
    echoes = []
    for lat in (55.0, 55.0 + 95 / 111_195):
        line = said(client, session, "Hmm.", lat=lat, lon=14.0)["segments"][-1]["number"]
        with wave.open(io.BytesIO(client.get(f"{SESSIONS}/{session}/speech/{line}").content)) as file:
            samples = struct.unpack("<2001h", file.readframes(2001))
        echoes.append(sum(map(abs, samples[1:])))
    near, far = echoes
    assert far > 3 * near > 0 if reverb else near == far == 0


def test_speech_is_counted_in_what_the_next_turn_costs(speaking):
    client, session, voice, _ = speaking
    client.get(f"{SESSIONS}/{session}/speech/{last_line(client, session)}")
    table = main.app.state.tables.get(session)
    said(client, session, "repetera")  # it is not counted, so it pays for nothing
    said(client, session)
    assert table.evening.result.usage.tts_characters == len(voice.made[0])
    said(client, session)
    assert table.evening.result.usage.tts_characters == 0


def test_the_next_turn_that_is_counted_pays_for_what_was_listened_to(speaking):
    client, session, _, ear = speaking
    table = main.app.state.tables.get(session)
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for heard, seconds in (("", 0.5), ("repetera", 1.0), ("Vad hände här egentligen?", 1.5)):
            ear.heard = heard
            ws.send_json({"type": "audio", "data": _recording(seconds=seconds)[0], "seat": "Lina"})
            ws.receive_json()
        assert table.evening.result.usage.stt_seconds == 3.0
        ws.send_json({"type": "text", "text": "Vad hände här egentligen?", "seat": "Lina"})
        ws.receive_json()
    assert table.evening.result.usage.stt_seconds == 0


def test_nobody_is_told_to_wait_in_a_reply_that_comes_whole(stand_ins):
    client, tables = served(STATION, "azure", settings=Settings(_env_file=None))
    assert tables.profile.narration.wait_line_after_seconds
    engine = tables.get(begun(client, group="a")).engine
    assert engine.wait_after_seconds is None
    engine.metering.on_switch("lean", load_profile("azure_lean"))
    assert engine.wait_after_seconds is None


def test_only_written_lines_are_kept_on_disk(speaking):
    client, session, voice, _ = speaking
    table, kept = main.app.state.tables.get(session), Voice()
    table.services.written = kept
    client.get(f"{SESSIONS}/{session}/speech/{last_line(client, session)}")
    generated = next(one for one in said(client, session)["segments"] if one["generated"])
    client.get(f"{SESSIONS}/{session}/speech/{generated['number']}")
    assert len(kept.made) == 1 and voice.made == [generated["text"]]
    number, segment = next((number, one) for number, one in table._said.items() if one.text == kept.made[0])
    table._said[number] = segment.model_copy(update={"player_text": True})  # with a player's own words
    table._speech.clear()
    client.get(f"{SESSIONS}/{session}/speech/{number}")
    assert len(kept.made) == 1 and voice.made[-1] == kept.made[0]


def test_no_group_waits_for_another_groups_voice():
    client, tables = served(STATION, "mock_voice")
    one, two = (tables.get(begun(client, group=group)).services for group in ("a", "b"))
    assert one.tts is not two.tts and one.narrate is not two.narrate


@pytest.mark.parametrize(("game", "speaks"), [(STATION, True), (SHIP, False)])
def test_a_game_whose_voices_have_no_name_there_is_not_read_aloud(game, speaks, caplog):
    client, tables = served(game, "azure", settings=Settings(_env_file=None, **KEYS))
    assert client.get("/api/v1/scenario").json()["speaks"] is tables.speaks is speaks
    assert ("Nothing is read aloud: " in caplog.text) is not speaks


def test_a_recording_goes_to_the_recognizer_and_never_to_the_model(speaking, monkeypatch):
    client, session, _, ear = speaking
    table = main.app.state.tables.get(session)

    async def refuse(audio_data: bytes, phrases: Sequence[str] = ()) -> str:
        raise AssertionError("the model was given a recording")

    monkeypatch.setattr(table.engine.llm, "transcribe", refuse, raising=False)
    recording, samples = _recording()
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "audio", "data": recording, "seat": "Lina"})
        reply = ws.receive_json()
    assert ear.given == [samples] and "Ana" in ear.phrases
    assert (reply["heard"], reply["seat"]) == (ear.heard, "Lina")


def test_a_recording_that_cannot_be_used_says_why_in_the_games_language(speaking):
    client, session, _, ear = speaking
    failed = {"type": "error", "code": "audio_failed", "message": "Ljudbearbetningen misslyckades."}
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for data in ("%%%", base64.b64encode(b"x").decode(), _recording(rate=48000)[0],
                     _recording(channels=2)[0], _recording(seconds=61)[0]):
            ws.send_json({"type": "audio", "data": data})
            assert ws.receive_json() == failed
        assert ear.given == []
        ear.heard = "  "
        ws.send_json({"type": "audio", "data": _recording()[0]})
        assert ws.receive_json() == {
            "type": "error", "code": "transcription_failed", "message": "Kunde inte transkribera ljudet."}


def test_a_server_without_a_recognizer_or_a_voice_says_so():
    client, _ = served(STATION)
    about = client.get("/api/v1/scenario").json()
    assert not about["speaks"] and not about["listens"]
    session = begun(client, group="a")
    spoken = client.get(f"{SESSIONS}/{session}/speech/{last_line(client, session)}")
    assert spoken.json()["detail"]["code"] == "no_speech"
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "audio", "data": _recording()[0]})
        assert ws.receive_json()["code"] == "audio_failed"


# ---------------------------------------------------------------------------
# How many sessions, and for how long
# ---------------------------------------------------------------------------

def test_a_session_over_the_limit_is_refused():
    client, _ = served(STATION, most=2)
    for group in ("a", "b"):
        begun(client, group=group)
    refused = client.post(SESSIONS, json={"group": "c"})
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "server_full"
    assert client.post(SESSIONS, json={"group": "a"}).status_code == 200


def test_a_session_nobody_plays_is_closed_and_makes_room():
    client, tables = served(STATION, most=1, idle_minutes=30)
    session = begun(client, group="a")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        tables.get(session).used -= 29 * 60
        assert client.post(SESSIONS, json={"group": "b"}).status_code == 503
        tables.get(session).used -= 2 * 60
        begun(client, group="b")
        with pytest.raises(WebSocketDisconnect) as gone:
            ws.receive_json()
    assert gone.value.code == 1012
    assert client.get(f"{SESSIONS}/{session}/state").status_code == 404 and len(tables) == 1


def test_an_evening_that_is_over_is_kept_for_its_last_lines_and_takes_no_room():
    client, tables = served(STATION, most=1)
    session = begun(client, group="a")
    said(client, session, "avsluta")
    begun(client, group="b")
    assert tables.get(session) is not None
    tables.get(session).used -= LAST_LINES_S + 1
    asyncio.run(tables.sweep())
    assert tables.get(session) is None and len(tables) == 1


def test_the_server_sweeps_by_itself(monkeypatch):
    client, tables = served(STATION)
    session = begun(client, group="a")
    tables.get(session).used -= 24 * 3600
    monkeypatch.setattr(tables_module, "SWEEP_S", 0.01)

    async def run() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(tables.keep_swept(), 0.2)

    asyncio.run(run())
    assert len(tables) == 0


def test_a_group_that_comes_back_the_same_night_goes_on_with_what_it_has_cost():
    client, tables = served(STATION)
    session = begun(client, group="a")
    said(client, session)
    cost = tables.get(session).engine.metering
    cost.spent_sek = 49.0
    cost.profile = load_profile("mock").model_copy(update={"description": "the fallback"})
    said(client, session, "avsluta")
    client.post(SESSIONS, json={"group": "A", "answers": {"resume_question": "ja"}})
    table = tables.get(session)
    assert table.engine.metering is cost and table.services.profile is cost.profile
    assert tables.get(begun(client, group="b")).engine.metering.spent_sek == 0
    cost.started -= tables_module.EVENING
    said(client, session, "avsluta")
    client.post(SESSIONS, json={"group": "a", "answers": {"resume_question": "ja"}})
    assert tables.get(session).engine.metering.spent_sek == 0


# ---------------------------------------------------------------------------
# Clients that are slow, or go
# ---------------------------------------------------------------------------

class _Wire:
    """Stands in for a connection. What is sent waits while it is ``stuck``."""

    def __init__(self, *messages: dict) -> None:
        self.application_state = WebSocketState.CONNECTED
        self.left = [json.dumps(one) for one in messages]
        self.sent: list[dict] = []
        self.stuck = False
        self.closed = asyncio.Event()
        self.code = 0

    async def receive(self) -> dict:
        if self.left:
            return {"type": "websocket.receive", "text": self.left.pop(0)}
        await self.closed.wait()
        return {"type": "websocket.disconnect", "code": self.code}

    async def send_json(self, message: dict) -> None:
        if self.stuck:
            await self.closed.wait()
        self.sent.append(message)

    async def close(self, code: int, reason: str) -> None:
        self.application_state = WebSocketState.DISCONNECTED
        self.code = code
        self.closed.set()


def test_a_client_that_is_too_slow_is_hung_up_on_and_the_table_goes_on(monkeypatch):
    monkeypatch.setattr(tables_module, "LISTENER_WAIT_S", 0.05)

    async def run() -> tuple[_Wire, _Wire, Table]:
        _, tables = served(STATION)
        table = await tables.open(group="a")
        await table.enter()
        slow, quick = _Wire(), _Wire()
        both = [asyncio.create_task(handle_websocket(wire, table)) for wire in (slow, quick)]
        await asyncio.sleep(0)
        slow.stuck = True
        await table.hear("Vad hände här egentligen?", seat="Lina")
        await asyncio.wait_for(both[0], 2)
        await table.hear("Är du rädd?", seat="Ana")
        await quick.close(1000, "")
        await both[1]
        return slow, quick, table

    slow, quick, table = asyncio.run(run())
    assert slow.code == 1012 and len(quick.sent) == 2 and not table.listeners


def test_a_client_that_is_hung_up_on_is_not_let_off_by_its_own_next_line(monkeypatch):
    monkeypatch.setattr(tables_module, "LISTENER_WAIT_S", 0.05)

    async def run() -> _Wire:
        _, tables = served(STATION)
        table = await tables.open(group="a")
        await table.enter()
        slow = _Wire()
        slow.stuck = True
        client = websocket_module._Client(slow, table)
        table.listeners.add(client.told)
        await table.hear("Vad hände här egentligen?", seat="Lina")
        client.hush()  # as its next line does
        await asyncio.wait_for(slow.closed.wait(), 2)
        return slow

    assert asyncio.run(run()).code == 1012


def test_a_client_that_goes_in_the_middle_of_a_turn_leaves_no_error():
    async def run() -> Table:
        _, tables = served(STATION)
        table = await tables.open(group="a")
        await table.enter()
        wire = _Wire({"type": "text", "text": "Vad hände här egentligen?", "seat": "Lina"})
        take = table._take

        async def cut_off(event) -> None:
            await take(event)
            wire.application_state = WebSocketState.DISCONNECTED

        table._take = cut_off
        await asyncio.wait_for(handle_websocket(wire, table), 2)
        return table

    table = asyncio.run(run())
    assert table.replies[-1].heard == "Vad hände här egentligen?" and not table.listeners


def test_two_groups_share_no_engine_and_no_budget():
    client, tables = served(STATION)
    one, two = (tables.get(begun(client, group=group)) for group in ("a", "b"))
    assert one.engine is not two.engine and one.engine.metering is not two.engine.metering
    assert one.engine.sessions.keys().isdisjoint(two.engine.sessions)


# ---------------------------------------------------------------------------
# Who may use the server
# ---------------------------------------------------------------------------

@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> str:
    """The application as a server with an access token starts it."""
    layer = next(one for one in main.app.user_middleware if one.cls is main.Access)
    monkeypatch.setitem(layer.kwargs, "token", "a-long-random-text")
    monkeypatch.setattr(main.app, "middleware_stack", None)
    yield "a-long-random-text"
    main.app.middleware_stack = None


def test_without_a_token_only_this_computer_is_answered():
    served(STATION)
    assert a_client().post(SESSIONS, json={"group": "a"}).status_code == 200
    others = [a_client("192.168.1.20"), a_client(host="evil.example"), a_client(Origin="http://evil.example"),
              *(a_client(**{name: "x"}) for name in (
                  "Forwarded", "Via", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                  "X-Real-IP", "CF-Connecting-IP"))]
    for other in others:
        refused = other.post(SESSIONS, json={"group": "b"})
        assert refused.status_code == 403 and refused.json() == {"detail": "only_this_computer"}
    assert a_client(Origin="http://127.0.0.1").post(SESSIONS, json={"group": "c"}).status_code == 200


def test_with_a_token_everybody_needs_it(token):
    served(STATION)
    for client in (a_client(), a_client("192.168.1.20", host="table.local")):
        assert client.post(SESSIONS, json={"group": "a"}).status_code == 401
        for wrong in ("Bearer x", token, f"Basic {token}"):
            assert client.post(SESSIONS, json={"group": "a"},
                               headers={"Authorization": wrong}).status_code == 401
        for page in ("/", "/static/client.js", "/api/v1/scenario"):
            assert client.get(page).status_code == 200, page
        assert client.get(f"{SESSIONS}/x/state").status_code == 401
        opened = client.post(SESSIONS, json={"group": client.base_url.host.replace(".", "_")},
                             headers={"Authorization": f"Bearer {token}"})
        assert opened.status_code == 200


def test_only_the_pages_own_files_are_open_and_all_have_its_policy(token):
    served(STATION)
    for path, kind in (("/", "text/html"), ("/static/client.css", "text/css"),
                       ("/static/client.js", "text/javascript"), ("/static/recorder.js", "text/javascript")):
        answer = a_client("192.168.1.20").get(path)
        assert answer.headers["content-type"].startswith(kind)
        assert "frame-ancestors 'none'" in answer.headers["content-security-policy"], path
    for path in ("/static/index.html", "/static/", "/static/%5C%5Cevil.example%5Cshare%5Cx",
                 "/static/..%2Fgaldr%2Fmain.py", "/docs", "/openapi.json"):
        assert a_client("192.168.1.20").get(path).status_code == 401, path
        assert a_client(Authorization=f"Bearer {token}").get("/static/%5C%5Cx%5Cy").status_code == 404


def test_a_websocket_sends_the_token_first(token):
    client, _ = served(STATION)
    session = client.post(SESSIONS, json={"group": "a"},
                          headers={"Authorization": f"Bearer {token}"}).json()["session_id"]
    for first in ({"type": "auth", "token": "x"}, {"type": "auth"}, {"type": "enter_node"}, [],
                  {"type": "auth", "token": "\ud800"}):
        with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
            ws.send_json(first)
            with pytest.raises(WebSocketDisconnect) as refused:
                ws.receive_json()
        assert refused.value.code == 1008
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "auth", "token": token})
        ws.send_json({"type": "enter_node"})
        assert ws.receive_json()["type"] == "response"


def test_a_websocket_that_sends_no_token_is_closed(token, monkeypatch):
    monkeypatch.setattr(websocket_module, "TOKEN_WAIT_S", 0.05)
    client, _ = served(STATION)
    with client.websocket_connect("/ws/x", headers=HERE) as ws, pytest.raises(WebSocketDisconnect) as gone:
        ws.receive_json()
    assert gone.value.code == 1008


def test_the_server_starts_from_its_settings(monkeypatch):
    for name, value in {"scenario_path": STATION, "runtime_profile": "mock", "max_concurrent_sessions": 3,
                        "session_idle_minutes": 7}.items():
        monkeypatch.setattr(main.settings, name, value)
    with TestClient(main.app):
        tables = main.app.state.tables
        assert (tables.game.scenario.title, tables.profile_name, tables.most, tables.idle_seconds) == (
            "Fyrstationen", "mock", 3, 420)
        assert tables.settings is main.settings


def test_the_token_and_the_origins_come_from_the_settings():
    shown = ("from galdr.main import Access, app; "
             "print(next(one.kwargs for one in app.user_middleware if one.cls is Access))")
    told = subprocess.run(
        [sys.executable, "-c", shown],
        cwd=APP, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        env={**os.environ, "PYTHONPATH": ".", "ACCESS_TOKEN": "from-the-settings",
             "CORS_ORIGINS": '["http://a.example"]'})
    assert told.stdout.strip() == "{'token': 'from-the-settings', 'origins': ['http://a.example']}"


def test_a_websocket_from_elsewhere_is_never_opened_without_a_token():
    client, _ = served(STATION)
    session = begun(client, group="a")
    for headers in ({"host": "evil.example"}, {**HERE, "origin": "http://evil.example"}):
        with pytest.raises(WebSocketDisconnect) as refused, \
                client.websocket_connect(f"/ws/{session}", headers=headers):
            pass
        assert refused.value.code == 1008


# ---------------------------------------------------------------------------
# A group's own keys (decision 42)
# ---------------------------------------------------------------------------

KEYS = {"azure_openai_api_key": "invented-key-0123456789", "azure_speech_key": "invented-speech-9876543210",
        "azure_openai_endpoint": "https://a-group.openai.azure.com"}


@pytest.fixture
def eu(monkeypatch: pytest.MonkeyPatch) -> list[Settings]:
    """The eu profile on the mock's services, and the settings they were built from."""
    built: list[Settings] = []
    build, mock = tables_module.build_services, load_profile("mock")

    class Leaky(MockAIService):
        """A model whose library writes the key it was given, and fails with it in the text."""

        async def generate_text_stream(self, messages, **kwargs):
            logging.getLogger("provider").info("sent with %s", KEYS["azure_openai_api_key"])
            raise ConnectionError(f"refused {KEYS['azure_openai_api_key']}")
            yield ""

    def with_keys(profile: RuntimeProfile, settings: Settings | None, **kwargs):
        if profile is not mock:
            build(profile, settings, **kwargs)  # refuses when a key is missing
        built.append(settings)
        return dataclasses.replace(build(mock, None, **kwargs), narrate=Leaky())

    monkeypatch.setattr(tables_module, "build_services", with_keys)
    return built


def test_a_group_with_its_own_keys_plays_on_them_alone(eu, tmp_path, caplog):
    server_key = "the-servers-own-key-000"
    client, _ = served(STATION, "eu", settings=Settings(
        _env_file=None, azure_openai_api_key=server_key, azure_speech_key=server_key,
        azure_openai_endpoint="https://server.openai.azure.com"))
    caplog.set_level(logging.DEBUG)
    session = begun(client, group="a", keys=KEYS)
    assert server_key not in eu[-1].model_dump_json()
    assert eu[-1].azure_speech_key == KEYS["azure_speech_key"]
    said = [client.post(f"{SESSIONS}/{session}/input", json={"text": line}).text
            for line in ("Lina: Hur länge har du varit fyrvaktare?", "Lina: Är du rädd?", "avsluta")]
    assert "sent with [key]" in caplog.text and "refused [key]" in caplog.text
    told = "".join(said) + caplog.text + "".join(repr(one.__dict__) for one in caplog.records)
    kept = "".join(path.read_text(encoding="utf-8") for path in tmp_path.rglob("*") if path.is_file())
    assert kept
    for key in (KEYS["azure_openai_api_key"], KEYS["azure_speech_key"]):
        assert key not in kept and key not in told


def test_a_key_is_forgotten_with_the_session(eu, caplog):
    client, tables = served(STATION, "eu", settings=Settings(_env_file=None))
    once = "a-key-of-this-test-alone"
    session = begun(client, group="a", keys={**KEYS, "azure_speech_key": once})
    caplog.set_level(logging.INFO)
    logging.getLogger("x").info("during %s", once)
    assert client.post(SESSIONS, json={"group": "a", "keys": {**KEYS, "azure_speech_key": once}}
                       ).json()["session_id"] == session  # another screen, which hides nothing twice
    said(client, session, "avsluta")
    table = tables.get(session)
    table.used -= LAST_LINES_S + 1
    asyncio.run(tables.sweep())
    logging.getLogger("x").info("after %s", once)
    assert "during [key]" in caplog.text and f"after {once}" in caplog.text and table.keys is None


def test_a_key_is_hidden_wherever_it_stands_in_the_log_as_long_as_somebody_uses_it():
    key, made = "a-key-that-two-groups-share", []
    log = logging.getLogger("one.library")
    handler = logging.Handler()
    handler.emit = lambda record: made.append(logging.Formatter().format(record))
    log.addHandler(handler)
    try:
        unlogged.hide([key])
        unlogged.hide([key])
        unlogged.forget([key])  # the other group still plays on it
        try:
            raise ConnectionError(f"401 for {key}")
        except ConnectionError:
            log.exception("The call with %s failed", key)
        unlogged.forget([key])
        log.error("%s", key)
    finally:
        log.removeHandler(handler)
    hidden, shown = made
    assert key not in hidden and "ConnectionError: 401 for [key]" in hidden and shown == key


# ---------------------------------------------------------------------------
# The budget guard's switch
# ---------------------------------------------------------------------------

@pytest.fixture
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> list[tuple[RuntimeProfile, Settings]]:
    """Any profile on the mock's services, and what each was built from."""
    built, build, mock = [], tables_module.build_services, load_profile("mock")

    def on_the_mock(profile, settings, **kwargs):
        built.append((profile, settings))
        return dataclasses.replace(build(mock, None, **kwargs), profile=profile)

    monkeypatch.setattr(tables_module, "build_services", on_the_mock)
    return built


def test_an_evening_that_grows_expensive_goes_on_with_the_fallback(stand_ins):
    server = Settings(_env_file=None)
    client, tables = served(STATION, "azure", profile_name="azure", settings=server)
    table = tables.get(begun(client, group="a"))
    metering, engine = table.engine.metering, table.engine
    assert metering.ceiling_sek == 50  # the game's own, under the profile's 62.5
    before = engine.llm, engine.intent_llm, engine.tts
    metering.spent_sek = 49.0
    said(client, table.state.session_id)
    assert metering.switch is not None and not metering.switch.error
    assert metering.profile_name == "azure_lean"
    assert stand_ins[-1] == (metering.fallback, server)
    after = engine.llm, engine.intent_llm, engine.tts
    assert after == (table.services.narrate, table.services.intent, table.services.tts)
    assert all(one is not other or one is None for one, other in zip(after, before, strict=True))


@pytest.mark.parametrize("residency", ["eu", "any"])
def test_a_groups_keys_never_leave_the_eu_with_the_switch(stand_ins, residency):
    client, tables = served(STATION, "eu", profile_name="eu", settings=Settings(_env_file=None, **KEYS))
    own = {**KEYS, "azure_speech_key": "the-groups-own-key-000"}
    table = tables.get(begun(client, group="a", keys=own))
    fallback = load_profile("azure_lean").model_copy(update={"residency": residency})
    built, playing = len(stand_ins), table.engine.llm
    if residency == "any":
        with pytest.raises(tables_module.Refused, match="keys_need_eu"):
            table.engine.metering.on_switch("lean", fallback)
        assert len(stand_ins) == built and table.engine.llm is playing
    else:
        table.engine.metering.on_switch("lean", fallback)
        assert stand_ins[-1][1].azure_speech_key == own["azure_speech_key"]
        assert table.engine.llm is table.services.narrate is not playing


def test_what_a_group_pays_itself_is_not_the_servers_cost(eu):
    client, tables = served(STATION, "eu", settings=Settings(_env_file=None, **KEYS))
    session = begun(client, group="a", keys=KEYS)
    tables.get(session).engine.metering.spent_sek = 9.0
    said(client, session, "avsluta")
    client.post(SESSIONS, json={"group": "a", "answers": {"resume_question": "ja"}})
    assert tables.get(session).engine.metering.spent_sek == 0


def test_a_group_that_plays_on_its_own_keys_is_joined_with_them_alone(eu):
    client, tables = served(STATION, "eu", settings=Settings(_env_file=None, **KEYS))
    session = begun(client, group="a", keys=KEYS)
    for keys in (None, {**KEYS, "azure_speech_key": "another-groups-key-000"}):
        refused = client.post(SESSIONS, json={"group": "a", "keys": keys})
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "group_playing"
    assert client.post(SESSIONS, json={"group": "a", "keys": KEYS}).json()["session_id"] == session
    assert not tables.get(session).over


def test_own_keys_need_a_profile_that_stays_in_the_eu():
    client, _ = served(STATION, "mock" if load_profile("mock").residency == "any" else "azure",
                       settings=Settings(_env_file=None, **KEYS))
    refused = client.post(SESSIONS, json={"group": "a", "keys": KEYS})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "keys_need_eu"


def test_a_group_without_keys_cannot_begin_on_a_server_that_has_none():
    client, tables = served(STATION, "eu", settings=Settings(_env_file=None))
    assert client.get("/api/v1/scenario").json()["needs_keys"] == [
        "azure_openai_api_key", "azure_openai_endpoint", "azure_speech_key"]
    for keys in (None, {}, {**KEYS, "azure_speech_key": ""}):
        refused = client.post(SESSIONS, json={"group": "a", "keys": keys})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "missing_key", keys
    assert len(tables) == 0


def test_a_server_without_keys_only_starts_on_a_profile_a_group_can_bring_keys_to():
    from galdr.runtime.providers import MissingKeyError

    with pytest.raises(MissingKeyError):
        served(STATION, "azure", settings=Settings(_env_file=None))
    claude = load_profile("claude")
    in_eu = {name: getattr(claude.roles, name).model_copy(update={"region": "eu"})
             for name in ("narrate", "intent")}
    claude = claude.model_copy(update={"residency": "eu", "roles": claude.roles.model_copy(update=in_eu)})
    with pytest.raises(MissingKeyError):  # it needs a project's name too, which no group can give
        served(STATION, claude, settings=Settings(_env_file=None))


@pytest.mark.parametrize("wrong", [
    {"azure_openai_endpoint": "https://evil.example"}, {"azure_openai_endpoint": "http://a.openai.azure.com"},
    {"azure_openai_endpoint": "https://evil.example/.openai.azure.com"}, {"azure_speech_key": "short"},
    {"made_up": "invented-secret-value-1"}, {"azure_speech_key": "invented-speech-with-a-line-end\n"},
])
def test_a_request_with_keys_that_cannot_be_used_does_not_repeat_them(wrong):
    client, _ = served(STATION, "eu", settings=Settings(_env_file=None))
    refused = client.post(SESSIONS, json={"group": "a", "keys": {**KEYS, **wrong}})
    assert refused.status_code == 422
    assert not any(value.strip() in refused.text for value in [*KEYS.values(), *wrong.values()])


def test_a_key_that_is_sent_as_a_name_is_not_repeated_either():
    client, _ = served(STATION, "eu", settings=Settings(_env_file=None))
    refused = client.post(SESSIONS, json={"group": "a", "keys": {KEYS["azure_speech_key"]: "x"}})
    assert refused.status_code == 422 and KEYS["azure_speech_key"] not in refused.text


# ---------------------------------------------------------------------------
# The browser client
# ---------------------------------------------------------------------------

def test_the_client_is_told_the_games_title_language_and_words():
    client, _ = served(STATION)
    about = client.get("/api/v1/scenario").json()
    assert (about["title"], about["language"], about["saves_groups"]) == ("Fyrstationen", "sv-SE", True)
    assert about["texts"]["send"] == "Skicka"
    client, _ = served(CALLOUSED)
    about = client.get("/api/v1/scenario").json()
    assert (about["language"], about["saves_groups"]) == ("en-GB", False)
    assert about["texts"]["send"] == "Send"


def test_nothing_of_the_story_is_told_before_the_evening_begins():
    client, tables = served(CALLOUSED)
    scenario = tables.game.scenario
    told = client.get("/api/v1/scenario").text
    assert scenario.description and scenario.description[:20] not in told
    assert not any(node.title in told for node in scenario.nodes.values())


def test_the_page_uses_every_word_it_is_given_and_no_other():
    page = (APP / "static" / "index.html").read_text(encoding="utf-8")
    script = (APP / "static" / "client.js").read_text(encoding="utf-8")
    used = set(re.findall(r'data-text="(\w+)"', page)) | set(re.findall(r"game\.texts\.(\w+)", script))
    assert used == {key.removeprefix("client.") for key in REGISTRY if key.startswith("client.")}


def test_the_page_names_no_game_and_never_reads_the_games_words_as_html():
    script = (APP / "static" / "client.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script
    page = (APP / "static" / "index.html").read_text(encoding="utf-8")
    assert 'aria-live="polite"' in page
    assert re.findall(r">([^<>\s][^<>]*)<", page) == ["GALDR", "GALDR"]
    served(STATION)
    policy = a_client().get("/").headers["content-security-policy"]
    assert "default-src 'self'" in policy and "unsafe" not in policy and "*" not in policy


@pytest.mark.parametrize("game", [STATION, CALLOUSED, SHIP])
def test_the_yes_and_no_buttons_are_understood(game):
    _, tables = served(game)
    words = tables.lang.under("client")
    assert tables.lang.is_yes(words["yes"]) and tables.lang.is_no(words["no"])
