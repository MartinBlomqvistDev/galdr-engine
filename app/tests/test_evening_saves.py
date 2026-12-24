"""A group's save against what goes wrong: what has been decided stands, and the evening goes on."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core import saves
from galdr.core.turn import InputEvent, InputKind, Segment, TurnResult
from galdr.runtime.evening import Evening, GroupSave
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package
from tests.test_buttons import _play
from tests.test_physical_dice import (
    FALLS,
    GUARD,
    OWN,
    ROCK,
    STRID,
    SWORD,
    _aloud,
    _fight,
    _tabled,
)
from tests.test_voice_packages import (
    SHIP,
    SWEDISH,
    TO_VISBY,
    Microphone,
    Speaker,
    _evening,
    _group_file,
    _ship,
)

HATCH = ["Jag bänder upp luckan", ""]
TO_ARMS = ["Vi går till däcket", "Vi ställer oss vid relingen mot tullarna"]


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _part(folder: Path, name: str = "fixture_ship") -> dict[str, Any]:
    return _group_file(folder)["packages"][name]


def test_an_outcome_is_saved_before_it_is_told(saves_dir):
    kept: list[tuple[str, int]] = []

    class Watching(Speaker):
        async def synthesize(self, text: str, params: Any) -> bytes:
            if (saves_dir / "groups" / "table.json").exists():
                kept.append((text, _part(saves_dir)["draw_index"]))
            return await super().synthesize(text, params)

    asyncio.run(voice_play.voice_loop(
        SHIP, MockAIService(), Microphone(HATCH), Watching(), rng_seed=7, group="table"))
    heard = [index for text, index in kept if text.startswith("Det lyckas")]
    assert heard and all(index == 1 for index in heard)


def _say(evening: Evening, text: str, seat: str, action: str = "") -> TurnResult:
    kind = InputKind.CHOOSE if action else InputKind.SAY
    return asyncio.run(evening.take(
        InputEvent(kind=kind, text=text, action_id=action, seat=seat)))


async def _silent(segment: Segment, stream: Any) -> None:
    if stream is not None:
        async for _ in stream:
            pass


@pytest.mark.parametrize("leaves", [True, False])
def test_a_forced_roll_waits_the_next_evening_too(tmp_path, saves_dir, leaves):
    path = _tabled(tmp_path, SWORD, encounter=STRID + FALLS,
                   blocks=GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    table, _ = _fight(_aloud(path, OWN), [1, 2, 19, 3], ada=9, bo=8)
    save = GroupSave(table.engine, "g")
    evening = Evening(table.engine, table.state, _silent, save)
    _say(evening, "", "Ada", "pass_turn")
    _say(evening, "", "Bo", "pass_turn")
    told = _say(evening, "ett", "Ada")
    assert "Ada står inte emot." in [segment.text for segment in told.segments]
    assert told.window is not None and told.window.by == "bo"
    if leaves:
        assert evening.leave() is not None
    asked = [segment.text for segment in told.segments][-1]
    back = save.load()
    again = Evening(table.engine, back, _silent, save)
    assert again.result.window is not None and again.result.window.by == "bo"
    assert table.engine.where(back)[-1].text == asked
    done = _say(again, "tolv", "Bo")
    said = " ".join(segment.text for segment in done.segments)
    assert "Ada står" not in said and "Bo" in said
    assert back.party["ada"].hp < 9
    assert "waits" not in _group_file(saves_dir, "g")["packages"][save.package]


def test_a_roll_that_can_be_stopped_is_not_kept(tmp_path, saves_dir):
    _evening(SHIP, [HATCH[0], "Avsluta"], group="table")
    assert "waits" not in _part(saves_dir)
    assert _part(saves_dir)["draw_index"] == 0


def test_a_group_that_quits_at_the_roll_call_has_saved_nothing(tmp_path, saves_dir):
    path = _ship(tmp_path, "Bo")
    speaker, _ = _play(path, [("1", "Avsluta")], group="table")
    assert not list(saves_dir.glob("groups/*"))
    assert SWEDISH.text("engine_lines.quit") not in speaker.texts
    _play(path, [("1", "Hanna"), ("2", ""), ("1", "Avsluta")], group="table")
    assert _part(saves_dir)["started"]


def test_a_no_and_a_quit_at_the_roll_call_leave_the_old_save_as_it_was(tmp_path, saves_dir):
    path = _ship(tmp_path, "Bo")
    crew = [("1", "Hanna"), ("2", "")]
    _play(path, [*crew, ("1", "Vi går till däcket")], group="table")
    before = _part(saves_dir)
    _play(path, [("1", "Nej"), ("1", "Avsluta")], group="table")
    assert _part(saves_dir) == before


@pytest.mark.parametrize("locked", [True, False])
def test_a_save_that_cannot_be_read_does_not_end_the_evening(
        tmp_path, saves_dir, monkeypatch, locked):
    read, times = saves._read_group, []

    def sometimes(group: str) -> dict[str, Any]:
        times.append(group)
        if len(times) in (4, 5, 6) or (not locked and len(times) > 6):
            raise saves.CheckpointError("the file is open elsewhere")
        return read(group)

    monkeypatch.setattr(saves, "_read_group", sometimes)
    speaker, _ = _evening(SHIP, ["Vi går till däcket", "Vi går till kajen"], group="table")
    assert (SWEDISH.text("engine_lines.quit") in speaker.texts) == locked
    monkeypatch.setattr(saves, "_read_group", read)
    if locked:
        assert _part(saves_dir)["current_node_id"] == "kajen"


def test_a_finished_game_that_is_opened_again_leaves_the_wounds_of_another(tmp_path, saves_dir):
    other = tmp_path / "andra"
    shutil.copytree(SHIP, other, ignore=shutil.ignore_patterns("build"))
    game = other / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "id: fixture_ship", "id: andra", 1), encoding="utf-8")
    _evening(SHIP, TO_VISBY, group="table")
    _evening(other, TO_ARMS, group="table")
    path = saves_dir / "groups" / "table.json"
    data = _group_file(saves_dir)
    data["party"]["hanna"]["hp"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    _evening(SHIP, [], group="table")  # it has ended, so it begins again at once
    assert _group_file(saves_dir)["party"]["hanna"]["hp"] != 2
    assert saves.load_group("table", "andra").party["hanna"].hp == 2
    _evening(other, ["Ja"], group="table")
    assert _group_file(saves_dir)["party"]["hanna"]["hp"] == 2
    assert "party" not in _part(saves_dir, "andra")


START = """\
title: Hallen
opening:
  - narrator: "Hallen är tyst{{ flag.ljud }}."
actions:
  - id: vanta
    label: Räkna stegen
    narration: Någon räknar stegen.
    do: [{add: {counter.steg: 1}}]
"""
BEFORE = """\
flags:
  annat: {type: text, default: ''}
"""
AFTER = """\
flags:
  annat: {type: text, default: ''}
  ljud: {type: text, default: ' igen'}
counters:
  steg: {start: 3, min: 0, max: 9}
"""


def test_a_save_from_before_a_new_variable_gets_its_start_value(tmp_path, saves_dir):
    old = package(tmp_path / "old", {"start": START.replace("{{ flag.ljud }}", "").replace(
        "[{add: {counter.steg: 1}}]", "[]")}, state=BEFORE, players=("Ada",))
    table = Table(old)
    table.engine.rules.book.store.write(table.state, "flag.annat", "kvar")
    saves.save_group(table.state, "g", "skeleton")
    new = Table(package(tmp_path / "new", {"start": START}, state=AFTER, players=("Ada",)))
    state = new.engine.resume(saves.load_group("g", "skeleton"))
    store = new.engine.rules.book.store
    assert [segment.text for segment in new.engine.where(state)] == ["Hallen är tyst igen."]
    asyncio.run(new.engine.process_turn(state.session_id, InputEvent(
        kind=InputKind.CHOOSE, action_id="vanta")))
    assert store.read(state, "counter.steg") == 4
    assert store.read(state, "flag.annat") == "kvar"


@pytest.mark.parametrize("known", [True, False])
def test_an_unreadable_character_is_asked_about_and_set_aside(tmp_path, saves_dir, known):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    path = saves_dir / "groups" / "table.json"
    data = _group_file(saves_dir)
    data["party"]["hanna"]["hp"] = "många"
    if not known:
        data["packages"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    question = SWEDISH.text("engine_lines.broken_save_question")
    speaker, _ = _evening(SHIP, ["Nej"], group="table")
    assert speaker.texts == [question] and json.loads(path.read_text(encoding="utf-8")) == data
    speaker, _ = _evening(SHIP, ["Ja"], group="table")
    assert speaker.texts.count(question) == 1
    assert _part(saves_dir)["current_node_id"] == "kajen"
    assert [json.loads(one.read_text(encoding="utf-8"))
            for one in saves_dir.glob("groups/table.unread-*.json")] == [data]
