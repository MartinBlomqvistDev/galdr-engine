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
from galdr.runtime.journal import ReplayMismatch, TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService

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
