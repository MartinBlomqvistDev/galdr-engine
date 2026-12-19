"""An action read back for a yes, and an action said to certain cast members (step 7.4)."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.services.mock_service import MockAIService

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

STATE = """\
schema: galdr/state@2
counters:
  guld: {start: 5, min: 0, max: 9}
"""

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
torga: {name: Torga, voice: narrator}
ileja: {name: Ileja, voice: narrator}
"""

START = """\
schema: galdr/scene@2
id: start
title: Kajen
present: [narrator, torga, ileja]
direction: En kaj.
actions:
  - {id: betala, label: Betala allt guld, confirm: true, do: [{add: {counter.guld: -5}}]}
  - {id: fraga, label: Fråga om vägen, addressees: [torga, ileja], do: []}
"""


@pytest.fixture
def engine(tmp_path):
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    (target / "cast.yaml").write_text(CAST, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(START, encoding="utf-8")
    game = load_game(target)
    ai = MockAIService()
    return GaldrEngine(game.scenario, ai, ai, package=game.package)


def _start(engine):
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    return state


def _turn(engine, state, event):
    return asyncio.run(engine.process_turn(state.session_id, event))


def _choose(action: str, text: str = "", seat: str = "") -> InputEvent:
    return InputEvent(kind=InputKind.CHOOSE, action_id=action, text=text, seat=seat)


def _say(text: str, seat: str = "") -> InputEvent:
    return InputEvent(kind=InputKind.SAY, text=text, seat=seat)


def test_confirm_reads_the_action_back_and_waits_for_a_yes(engine):
    state = _start(engine)
    asked = _turn(engine, state, _choose("betala", "jag betalar allt"))
    assert [s.text for s in asked.segments] == ["Betala allt guld, stämmer det?"]
    assert state.variables["counter.guld"] == 5 and state.player_turns == 0
    done = _turn(engine, state, _say("ja"))
    assert done.resolution is not None and done.resolution.action.id == "betala"
    assert state.variables["counter.guld"] == 0 and state.player_turns == 1
    said = [e.text for e in state.dialog_history if e.speaker == "player"]
    assert said == ["jag betalar allt", "ja"]  # both lines stay said


@pytest.mark.parametrize("answer", ["nej", "vänta"])
def test_a_no_or_a_retraction_leaves_the_action_undone(engine, answer):
    state = _start(engine)
    _turn(engine, state, _choose("betala", "jag betalar allt"))
    result = _turn(engine, state, _say(answer))
    assert [s.text for s in result.segments] == ["Då låter vi bli."]
    assert state.variables["counter.guld"] == 5


def test_only_the_seat_that_took_the_action_confirms_it(engine):
    state = _start(engine)
    _turn(engine, state, _choose("betala", "jag betalar allt", seat="ada"))
    _turn(engine, state, _say("ja", seat="bo"))
    assert state.variables["counter.guld"] == 5
    _turn(engine, state, _say("ja", seat="ada"))
    assert state.variables["counter.guld"] == 0


def test_a_line_for_no_one_asks_whom_when_two_could_be_meant(engine):
    state = _start(engine)
    result = _turn(engine, state, _choose("fraga", "vart går vägen"))
    assert [s.text for s in result.segments] == ["Till vem, Torga eller Ileja?"]
    assert result.resolution is not None and result.resolution.asked
    assert state.player_turns == 0


def test_a_line_naming_one_of_them_runs_and_the_outcome_knows_whom(engine):
    state = _start(engine)
    result = _turn(engine, state, _choose("fraga", "Ileja, vart går vägen"))
    assert result.resolution is not None and not result.resolution.asked
    assert state.player_turns == 1


def test_a_line_without_a_name_right_after_a_load_asks_whom(engine, tmp_path, monkeypatch):
    from galdr.core import saves

    state = _start(engine)
    _turn(engine, state, _choose("fraga", "Ileja, vart går vägen"))
    again = _turn(engine, state, _choose("fraga", "och sedan då"))
    assert not again.resolution.asked  # the seat still talks to Ileja
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    saves.save_group(state, "gruppen", "skeleton")
    loaded = saves.load_group("gruppen", "skeleton")
    engine.sessions[loaded.session_id] = loaded
    engine._seats.pop(loaded.session_id, None)  # a new process starts with no seats
    result = _turn(engine, loaded, _choose("fraga", "och sedan då"))
    assert [s.text for s in result.segments] == ["Till vem, Torga eller Ileja?"]
