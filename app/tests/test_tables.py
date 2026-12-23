"""The server's tables: one session each, played over REST and the WebSocket as ``galdr play`` plays."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import io
import logging
import re
import struct
import wave
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from galdr import main
from galdr.api import tables as tables_module
from galdr.api.tables import LINES_KEPT, Tables
from galdr.config import Settings
from galdr.core import saves
from galdr.core.turn import TurnResult
from galdr.pkg.game import Game, load_game
from galdr.pkg.lang import REGISTRY
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.text_runner import play
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService
from starlette.websockets import WebSocketDisconnect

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
    assert client.get(f"{SESSIONS}/{session}/state").status_code == 404 and len(tables) == 0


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


def test_a_group_that_opens_its_session_anew_moves_from_the_old_table():
    client, tables = served(STATION)
    session = begun(client, group="fredag")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "state"})
        ws.receive_json()
        opened = client.post(SESSIONS, json={"group": "fredag", "answers": {"resume_question": "ja"}})
        with pytest.raises(WebSocketDisconnect) as moved:
            ws.receive_json()
    assert moved.value.code == 1012
    assert opened.json()["session_id"] == session and len(tables) == 1
    assert client.get(f"{SESSIONS}/{session}/state").status_code == 200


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
        assert lina.receive_json()["ask"]
        lina.send_json({"type": "text", "text": "Vad hände här egentligen?", "seat": "Lina"})
        first, second = lina.receive_json(), ana.receive_json()
    assert first == second
    assert (first["heard"], first["seat"]) == ("Vad hände här egentligen?", "Lina")


def test_a_screen_that_comes_later_is_told_what_was_said_last():
    client, _ = served(STATION)
    session = begun(client, group="a")
    state = client.get(f"{SESSIONS}/{session}/state").json()
    assert state["seats"] == ["Kestrel", "Lina", "Ana"]
    assert state["latest"]["segments"] and state["latest"]["available_actions"]


def test_a_message_that_cannot_be_read_leaves_the_connection_open():
    client, _ = served(STATION)
    session = begun(client, group="a")
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        for bad in ("x", "[]", '{"type": "dance"}', '{"type": "text", "text": 5}',
                    '{"type": "speech", "number": "1"}', '{"type": "audio"}'):
            ws.send_text(bad)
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

    async def transcribe(self, audio_data: bytes) -> str:
        self.given.append(audio_data)
        return self.heard


@pytest.fixture
def speaking(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str, Voice, Ear]]:
    """A session on a server that has a voice and an ear."""
    voice, ear = Voice(), Ear()
    build = tables_module.build_services
    monkeypatch.setattr(tables_module, "build_services", lambda *args, **kwargs: dataclasses.replace(
        build(*args, **kwargs), tts=voice, stt=ear))
    client, _ = served(STATION)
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
    over_rest = client.get(f"{SESSIONS}/{session}/speech/0").content
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "speech", "number": 0})
        message = ws.receive_json()
    assert message["type"] == "audio" and message["format"] == "wav"
    assert base64.b64decode(message["data"]) == over_rest and len(voice.made) == 1


def test_only_lines_that_were_said_lately_are_spoken(speaking):
    client, session, voice, _ = speaking
    assert client.get(f"{SESSIONS}/{session}/speech/99").status_code == 404
    while (reply := client.post(f"{SESSIONS}/{session}/input", json={
            "text": "Lina: Vad hände här egentligen?"}).json())["segments"][-1]["number"] < LINES_KEPT + 3:
        pass
    assert client.get(f"{SESSIONS}/{session}/speech/0").status_code == 404
    assert client.get(f"{SESSIONS}/{session}/speech/{reply['segments'][-1]['number']}").status_code == 200
    assert len(voice.made) == 1


def test_speech_that_fails_is_answered_and_can_be_asked_for_again(speaking):
    client, session, voice, _ = speaking
    voice.fails = True
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "speech", "number": 0})
        assert ws.receive_json() == {"type": "error", "code": "speech_failed"}
        voice.fails = False
        ws.send_json({"type": "speech", "number": 0})
        assert ws.receive_json()["type"] == "audio"


def test_a_line_sounds_as_far_off_as_its_place_is(monkeypatch):
    from galdr.core.nodes import Scenario

    voices: list[VoiceParams] = []

    class Far(Voice):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            voices.append(params)
            return b"\x01\x00"

    build = tables_module.build_services
    monkeypatch.setattr(tables_module, "build_services", lambda *args, **kwargs: dataclasses.replace(
        build(*args, **kwargs), tts=Far()))
    client, _ = served(Game(scenario=Scenario.model_validate({
        "id": "far", "title": "Far", "description": "", "start_node": "place",
        "sources": {"geo": True},
        "nodes": {"place": {"id": "place", "title": "Place", "description": "", "geo_lat": 55.0,
                            "geo_lon": 14.0, "geo_radius_meters": 50}},
    })))
    session = begun(client)
    for lat in (55.0, 55.0 + 95 / 111_195):
        reply = client.post(f"{SESSIONS}/{session}/input",
                            json={"text": "Hmm.", "lat": lat, "lon": 14.0}).json()
        client.get(f"{SESSIONS}/{session}/speech/{reply['segments'][-1]['number']}")
    near, far = voices
    assert near.reverb == 0.05 and far.reverb > 0.6


def test_speech_is_counted_in_what_the_next_turn_costs(speaking):
    client, session, voice, _ = speaking
    client.get(f"{SESSIONS}/{session}/speech/0")
    table = main.app.state.tables.get(session)
    client.post(f"{SESSIONS}/{session}/input", json={"text": "Lina: Vad hände här egentligen?"})
    assert table.evening.result.usage.tts_characters == len(voice.made[0])
    client.post(f"{SESSIONS}/{session}/input", json={"text": "Lina: Vad hände här egentligen?"})
    assert table.evening.result.usage.tts_characters == 0


def test_a_recording_goes_to_the_recognizer_and_never_to_the_model(speaking, monkeypatch):
    client, session, _, ear = speaking
    table = main.app.state.tables.get(session)

    async def refuse(audio_data: bytes) -> str:
        raise AssertionError("the model was given a recording")

    monkeypatch.setattr(table.engine.llm, "transcribe", refuse, raising=False)
    recording, samples = _recording()
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "audio", "data": recording, "seat": "Lina"})
        reply = ws.receive_json()
    assert ear.given == [samples]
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
    assert client.get(f"{SESSIONS}/{session}/speech/0").json()["detail"]["code"] == "no_speech"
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
    assert client.post(SESSIONS, json={"group": "a", "answers": {"resume_question": "ja"}}).status_code == 200


def test_a_session_nobody_plays_is_closed_and_makes_room():
    client, tables = served(STATION, most=1, idle_minutes=30)
    session = begun(client, group="a")
    tables.get(session).used -= 29 * 60
    assert tables.get(session) is not None
    tables.get(session).used -= 2 * 60
    begun(client, group="b")
    assert client.get(f"{SESSIONS}/{session}/state").status_code == 404 and len(tables) == 1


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
    others = [a_client("192.168.1.20"), a_client(host="evil.example"),
              a_client(**{"X-Forwarded-For": "192.168.1.20"}), a_client(Origin="http://evil.example")]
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
        opened = client.post(SESSIONS, json={"group": client.base_url.host.replace(".", "_")},
                             headers={"Authorization": f"Bearer {token}"})
        assert opened.status_code == 200


def test_a_websocket_sends_the_token_first(token):
    client, _ = served(STATION)
    session = client.post(SESSIONS, json={"group": "a"},
                          headers={"Authorization": f"Bearer {token}"}).json()["session_id"]
    for first in ({"type": "auth", "token": "x"}, {"type": "auth"}, {"type": "enter_node"}):
        with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
            ws.send_json(first)
            with pytest.raises(WebSocketDisconnect) as refused:
                ws.receive_json()
        assert refused.value.code == 1008
    with client.websocket_connect(f"/ws/{session}", headers=HERE) as ws:
        ws.send_json({"type": "auth", "token": token})
        ws.send_json({"type": "enter_node"})
        assert ws.receive_json()["type"] == "response"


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
    client.post(f"{SESSIONS}/{session}/input", json={"text": "avsluta"})
    tables.sweep()
    logging.getLogger("x").info("after %s", once)
    assert "during [key]" in caplog.text and f"after {once}" in caplog.text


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


@pytest.mark.parametrize("wrong", [
    {"azure_openai_endpoint": "https://evil.example"}, {"azure_openai_endpoint": "http://a.openai.azure.com"},
    {"azure_openai_endpoint": "https://evil.example/.openai.azure.com"}, {"azure_speech_key": "short"},
    {"made_up": "invented-secret-value-1"},
])
def test_a_request_with_keys_that_cannot_be_used_does_not_repeat_them(wrong):
    client, _ = served(STATION, "eu", settings=Settings(_env_file=None))
    refused = client.post(SESSIONS, json={"group": "a", "keys": {**KEYS, **wrong}})
    assert refused.status_code == 422
    assert not any(value in refused.text for value in [*KEYS.values(), *wrong.values()])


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
