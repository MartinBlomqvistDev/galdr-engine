"""The turn journal: one JSON line per turn, and a replay that checks it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.pkg.lang import load_lang
from galdr.runtime.journal import (
    ReplayMismatch,
    TurnJournal,
    mask_journal,
    read_journal,
    replay_journal,
)
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package

CALLOUSED = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
LINES = ["survey_the_crater", "read_the_ground", "Hmm.", "go_still", "take_it_in", "walk_the_row"]


def _play(journal_path: Path, seed: int = 8):
    ai = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai, journal=TurnJournal(journal_path))
    state = engine.create_session(rng_seed=seed)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent.start())
        await engine.process_turn(state.session_id, InputEvent.start())  # a read, not journaled
        for line in LINES:
            await engine.process_turn(state.session_id, InputEvent.say(line))

    asyncio.run(run())
    return state


def _fresh_engine() -> GaldrEngine:
    ai = MockAIService()
    return GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai)


def _mechanics(state) -> dict:
    data = state.model_dump(
        exclude={"session_id", "created_at", "updated_at", "dialog_history"}
    )
    for character in data["party"].values():
        del character["id"]
        for item in character["inventory"]:
            del item["id"]
    return data


def test_one_line_per_turn_with_seed_input_dice_and_nodes(tmp_path):
    path = tmp_path / "journals" / "evening.jsonl"
    state = _play(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 + len(LINES)
    records = read_journal(path)
    assert {r.seed for r in records} == {8}
    assert [r.text for r in records[1:]] == LINES
    roll = next(r for r in records if r.matched == "read_the_ground")
    assert roll.method == "exact"
    assert roll.draws and roll.draws[0].sides == 20 and 1 <= roll.draws[0].face <= 20
    assert roll.tier is not None
    assert roll.from_node == "crater_investigation" and roll.path[0] == "the_fall"
    unmatched = next(r for r in records if r.text == "Hmm.")
    assert unmatched.matched == "" and unmatched.method == "none"
    assert records[-1].to_node == state.current_node_id
    assert json.loads(lines[0])["kind"] == "signal"


def test_a_journal_replays_to_the_same_state(tmp_path):
    path = tmp_path / "evening.jsonl"
    played = _play(path)
    replayed = asyncio.run(replay_journal(_fresh_engine(), read_journal(path)))
    assert _mechanics(replayed) == _mechanics(played)
    assert [e.text for e in replayed.dialog_history] == [e.text for e in played.dialog_history]


def test_a_replay_that_rolls_differently_stops_with_the_turn(tmp_path):
    path = tmp_path / "evening.jsonl"
    _play(path)
    records = read_journal(path)
    roll = next(r for r in records if r.draws)
    roll.draws[0].face = 21
    with pytest.raises(ReplayMismatch, match="draws"):
        asyncio.run(replay_journal(_fresh_engine(), records))


class _FullDiskJournal(TurnJournal):
    """A journal whose every write fails, like a full disk or a locked file."""

    async def append(self, record) -> None:
        raise OSError("No space left on device")


def test_a_journal_is_read_by_its_line_breaks_only(tmp_path):
    """The words of a record may hold a line separator of their own."""
    _play(tmp_path / "kvall.jsonl")
    first = read_journal(tmp_path / "kvall.jsonl")[0]
    said = first.model_copy(update={"text": "ett\u2028två\u0085tre"})
    (tmp_path / "en.jsonl").write_text(said.model_dump_json() + "\n", encoding="utf-8")
    assert read_journal(tmp_path / "en.jsonl") == [said]


def test_a_failed_journal_write_still_returns_the_turn(tmp_path, caplog):
    ai = MockAIService()
    engine = GaldrEngine(
        Scenario.load_from_file(CALLOUSED), ai, ai, journal=_FullDiskJournal(tmp_path / "x.jsonl")
    )
    state = engine.create_session(rng_seed=8)
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("survey_the_crater")))
    assert not result.error
    assert result.resolution is not None and result.resolution.action is not None
    assert state.player_turns == 1
    assert "Journal write failed" in caplog.text


def test_a_journal_from_an_intent_model_replays(tmp_path):
    """A line the intent model called none stays unmatched in the replay, even
    though the offline word matcher, which the replay engine would fall back
    on, matches it."""
    path = tmp_path / "voice.jsonl"
    narrator = MockAIService()
    intent = MockAIService(responses=["none", "read_the_ground"])
    engine = GaldrEngine(
        Scenario.load_from_file(CALLOUSED), narrator, narrator,
        intent_llm=intent, journal=TurnJournal(path),
    )
    state = engine.create_session(rng_seed=3)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent.start())
        await engine.process_turn(state.session_id, InputEvent(text="I survey the crater", seat="Ines"))
        await engine.process_turn(state.session_id, InputEvent(text="I read the ground", seat="Ines"))

    asyncio.run(run())
    records = read_journal(path)
    assert [r.matched for r in records[1:]] == ["", "read_the_ground"]
    assert GaldrEngine._match_action_offline(
        "I survey the crater",
        Scenario.load_from_file(CALLOUSED).nodes["crater_investigation"].actions,
        load_lang("en-GB").pack.matcher,
    ) is not None
    replayed = asyncio.run(replay_journal(_fresh_engine(), records))
    assert _mechanics(replayed) == _mechanics(state)


def test_a_replay_keeps_the_seat_of_each_line(tmp_path):
    path = tmp_path / "table.jsonl"
    ai = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai, journal=TurnJournal(path))
    state = engine.create_session(rng_seed=3)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent(text="Hmm.", seat="Pia"))
        await engine.process_turn(state.session_id, InputEvent(text="survey_the_crater", seat="Ines"))

    asyncio.run(run())
    again_path = tmp_path / "again.jsonl"
    again = _fresh_engine()
    again.journal = TurnJournal(again_path)
    asyncio.run(replay_journal(again, read_journal(path)))
    assert [r.seat for r in read_journal(again_path)] == ["Pia", "Ines"]


QUAY = """\
title: Kajen
present: [narrator, torga, ileja]
location: kaj
exits: {hall: hall, vind: vind}
actions:
  - {id: betala, label: Betala vakten, confirm: true, do: [{add: {counter.guld: -1}}]}
  - id: fraga
    label: Fråga om vägen
    addressees: [torga, ileja]
    examples: [vart går vägen]
    do: [{add: {counter.steg: 1}}]
"""


def _evening(tmp_path):
    """An evening at two seats with a walk, a refused walk, both questions and every answer."""
    path = package(tmp_path, {
        "start": QUAY,
        "hall": "title: Hallen\nlocation: hall\nexits: {kaj: start}\n",
        "vind": "title: Vinden\nlocation: vind\nenter_when: 'false'\n",
    }, players=("Ada", "Bo"), state=(
        "counters:\n  guld: {start: 5, min: 0, max: 9}\n  steg: {start: 0, min: 0, max: 9}\n"
    ), game="rooms:\n  kaj: {name: kajen}\n  hall: {name: hallen}\n  vind: {name: vinden}\n")
    journal = tmp_path / "kvall.jsonl"
    table = Table(path, journal=TurnJournal(journal))
    table.say("vi går till hallen", seat="Ada")
    table.say("gå tillbaka", seat="Bo")
    table.say("vi går till vinden", seat="Bo")
    table.choose("betala", "jag betalar honom", seat="Ada")
    table.say("nej, det är för dyrt", seat="Ada")
    table.choose("betala", "jag betalar honom ändå", seat="Ada")
    table.say("ja", seat="Ada")
    table.say("vart går vägen", seat="Bo")
    table.say("till Ileja", seat="Bo")
    table.say("Torga, vad tänker du på", seat="Bo")
    table.say("vart går vägen", seat="Bo")
    return path, table, read_journal(journal)


def test_the_journal_holds_each_question_and_what_the_player_answered(tmp_path):
    _, table, records = _evening(tmp_path)
    assert [(r.method, r.walk_to, r.to_node) for r in records[1:4]] == [
        ("move", "hall", "hall"), ("move", "start", "start"), ("move", "vind", "start")]
    asked, no, _, yes, whom, name = records[4:10]
    assert asked.asked == "Betala vakten, stämmer det?" and asked.effects == []
    assert (no.text, no.method, no.stopped) == ("nej, det är för dyrt", "no", "betala")
    assert [s.text for s in no.segments] == ["Då låter vi bli."]
    assert (yes.text, yes.answer, yes.confirmed) == ("jag betalar honom ändå", "ja", True)
    assert whom.asked == "Till vem, Torga eller Ileja?"
    assert (name.answer, name.addressee, name.matched) == ("till Ileja", "ileja", "fraga")
    assert [r.addressee for r in records[10:]] == ["torga", "torga"]
    assert table.state.player_turns == records[-1].player_turns == 7


@pytest.mark.parametrize("masked", [False, True])
def test_walks_questions_and_answers_replay_with_and_without_the_words(tmp_path, masked):
    path, table, records = _evening(tmp_path)
    if masked:
        records = mask_journal(records, load_lang("sv-SE").pack.yes_words)
        assert {r.text for r in records} == {""}
        assert {r.answer for r in records} == {"", "ja"}
    replayed = asyncio.run(replay_journal(Table(path).engine, records))
    assert replayed.variables == table.state.variables
    assert replayed.current_node_id == table.state.current_node_id
    assert replayed.player_turns == table.state.player_turns


def test_a_no_that_stopped_another_action_is_a_mismatch(tmp_path):
    path, _, records = _evening(tmp_path)
    no = next(r for r in records if r.stopped)
    no.stopped = "fraga"
    with pytest.raises(ReplayMismatch, match="stopped"):
        asyncio.run(replay_journal(Table(path).engine, records))
