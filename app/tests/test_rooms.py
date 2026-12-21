"""Rooms, exits and the way back (decision 38, step 7.6)."""

import asyncio
import io
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent
from galdr.pkg.compiler import compile_package
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.pkg.lint import lint
from galdr.runtime import text_runner
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken

FIXTURE_SHIP = Path(__file__).resolve().parents[2] / "packages" / "games" / "fixture_ship"
KAJEN_OPENING = "Dimman ligger så tät att lanternorna bara syns som gula fläckar."
DACKET_OPENING = "Däcket gungar under fötterna."


@pytest.fixture
def engine(monkeypatch):
    game = load_game(FIXTURE_SHIP)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)

    async def no_model(*args, **kwargs):
        raise AssertionError("a walk asks no model")

    monkeypatch.setattr(engine, "_match_action", no_model)
    return engine


def _start(engine):
    state = engine.create_session(rng_seed=3)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    return state


def _say(engine, state, text: str):
    return asyncio.run(engine.process_turn(state.session_id, InputEvent.say(text)))


def test_a_room_name_among_the_exits_leads_there_and_back_goes_back_without_a_model(engine):
    state = _start(engine)
    there = _say(engine, state, "vi går upp på däcket")
    assert state.current_node_id == "dacket" and there.resolution.method == "move"
    assert DACKET_OPENING in " ".join(s.text for s in there.segments)
    back = _say(engine, state, "gå tillbaka")
    assert state.current_node_id == "kajen" and back.resolution.method == "move"
    assert (state.room, state.previous_room) == ("kajen", "dacket")


def test_a_revisit_says_a_short_arrival_and_not_the_opening_again(engine):
    state = _start(engine)
    _say(engine, state, "gå upp på däcket")
    back = _say(engine, state, "gå tillbaka")
    assert KAJEN_OPENING not in " ".join(s.text for s in back.segments)
    again = _say(engine, state, "gå upp på däcket")
    assert DACKET_OPENING not in " ".join(s.text for s in again.segments)


def test_a_room_outside_the_exits_gets_the_rule_for_unmatched_input(engine):
    state = _start(engine)
    result = _say(engine, state, "gå till lastrummet")
    assert state.current_node_id == "kajen"
    assert result.resolution.method == "none" and result.resolution.action is None


def test_a_room_name_in_a_line_that_is_not_about_going_moves_no_one():
    game = load_game(FIXTURE_SHIP)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = _start(engine)
    result = _say(engine, state, "hur ser däcket ut i dimman")
    assert state.current_node_id == "kajen" and result.resolution.method != "move"


def test_the_way_back_leaves_state_journal_and_history_as_they_were(engine):
    state = _start(engine)
    _say(engine, state, "gå upp på däcket")
    variables = dict(state.variables)
    history = [entry.text for entry in state.dialog_history]
    _say(engine, state, "gå tillbaka")
    assert state.variables == variables
    assert [entry.text for entry in state.dialog_history][:len(history)] == history


def test_a_once_trigger_does_not_fire_again_on_the_revisit(tmp_path):
    target = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, target, ignore=shutil.ignore_patterns("build"))
    deck = target / "scenes" / "kvall1" / "dacket.yaml"
    deck.write_text(deck.read_text(encoding="utf-8") + (
        "triggers:\n"
        "  - {id: masar, when: 'true', once: true, "
        "do: [{line: {cast: narrator, text: Måsarna skriker.}}]}\n"
    ), encoding="utf-8")
    game = load_game(target)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = _start(engine)
    said = []
    for line in ("gå upp på däcket", "vänta lite", "gå tillbaka", "gå upp på däcket", "nu då"):
        said += [s.text for s in _say(engine, state, line).segments]
    assert said.count("Måsarna skriker.") == 1


def test_the_lint_warns_for_a_scene_where_every_action_leads_on(tmp_path):
    target = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, target, ignore=shutil.ignore_patterns("build"))
    quay = target / "scenes" / "kvall1" / "kajen.yaml"
    text = quay.read_text(encoding="utf-8")
    quay.write_text(text.replace("- {set: {flag.luckan_fast: true}}", "- {goto: dacket}"),
                    encoding="utf-8")
    warnings = lint(compile_package(target))
    assert any(w.startswith("scene kvall1/kajen: every action leads on") for w in warnings)
    assert not any("every action leads on" in w for w in lint(compile_package(FIXTURE_SHIP)))


@pytest.mark.parametrize("locale", ["sv-SE", "en-GB"])
def test_both_languages_load_with_the_phrases_for_going(locale):
    lang = load_lang(locale)
    assert lang.phrases("meta.back") and lang.phrases("meta.go")


def test_fixture_ship_is_played_in_mock_with_a_way_back_from_start_to_end():
    lines = ["gå upp på däcket", "gå tillbaka", *["oppna_luckan"] * 20]
    pending = list(lines)

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    out = io.StringIO()
    result = asyncio.run(text_runner.play(FIXTURE_SHIP, read, out, seed=3))
    text = out.getvalue()
    assert result.ended and not result.error
    assert text.count(KAJEN_OPENING) == 1 and text.count(DACKET_OPENING) == 1


def test_a_scene_that_counts_its_own_visits_reads_its_opening_on_the_first(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\nactions: [{id: in, label: Gå in, do: [{goto: hall}]}]\n",
        "hall": (
            "title: Hallen\nopening: [{narrator: Hallen är stor.}]\n"
            "on_enter: [{add: {counter.besok_hall: 1}}]\n"
            "actions: [{id: ut, label: Gå ut, do: [{goto: start}]}]\n"
        ),
    }, state="counters:\n  besok_hall: {start: 0, min: 0, max: 99, label: Hallen}\n"))
    assert spoken(table.choose("in")) == [("Berättaren", "Hallen är stor.")]
    table.choose("ut")
    assert "Hallen är stor." not in [text for _, text in spoken(table.choose("in"))]
