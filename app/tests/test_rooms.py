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
from galdr.runtime.journal import TurnJournal, read_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken
from tests.test_intent_routing import ScriptedLLM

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
    _say(engine, state, "gå upp på däcket")
    result = _say(engine, state, "gå till lastrummet")
    assert state.current_node_id == "dacket"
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
    deck.write_text(deck.read_text(encoding="utf-8").replace(
        "triggers:\n",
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
    for stays in ("- {set: {flag.luckan_fast: true}}", "- {add: {counter.larar: 1}}",
                  "- {start: {encounter: snokaren}}", "- call: {rule: short_rest}"):
        assert stays in text
        text = text.replace(stays, "- {goto: dacket}")
    quay.write_text(text, encoding="utf-8")
    warnings = lint(compile_package(target))
    assert any(w.startswith("scene kvall1/kajen: every action leads on") for w in warnings)
    assert not any("every action leads on" in w for w in lint(compile_package(FIXTURE_SHIP)))


CHECK = "check: {use: skill_check, ability: strength, dc: 10}\n    outcomes: "


@pytest.mark.parametrize(("action", "warned"), [
    (CHECK + "{success: [{goto: hall}]}", False),
    (CHECK + "{success: [{goto: hall}], failure: [{goto: hall}]}", True),
    ("do: [{if: 'true', then: [{goto: hall}], else: [{goto: hall}]}]", True),
    ("do: [{if: 'true', then: [{goto: hall}]}]", False),
])
def test_the_lint_counts_every_way_an_action_can_end(tmp_path, action, warned):
    start = f"title: Porten\nactions:\n  - id: ga\n    label: Gå\n    examples: [gå]\n    {action}\n"
    warnings = lint(compile_package(package(tmp_path, {"start": start, "hall": "title: Hallen\n"})))
    assert any("every action leads on" in w for w in warnings) == warned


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


ROOMS = """\
rooms:
  hall: {name: hallen}
  gard: {name: gården, spoken_aliases: [gårdsplanen]}
  kallare: {name: källaren}
"""

HALL = """\
title: Hallen
present: [narrator, torga, ileja]
location: hall
exits: {gard: gard}
actions:
  - {id: vanta, label: Stå kvar och lyssna, examples: [vi går ut på gården och lyssnar], do: []}
  - id: bryt
    label: Bryt upp dörren till källaren
    examples: [vi går ner i källaren]
    available_when: not flag.spikad
    check: {use: skill_check, ability: strength, dc: 12}
    outcomes:
      success: [{goto: kallare}]
      failure: [{set: {flag.spikad: true}}]
"""


async def _seen(asked: list[str], text: str):
    asked.append(text)
    return None, "none", None, ""


def _hall(tmp_path, seed: int = 1, hall: str = HALL, answers: list[str] | None = None,
          version: int = 1) -> Table:
    """The hall, with an intent model where ``answers`` gives what it says."""
    path = package(tmp_path, {
        "start": hall,
        "gard": "title: Gården\nlocation: gard\nexits: {hall: start}\n",
        "kallare": "title: Källaren\nlocation: kallare\n",
    }, state="flags:\n  spikad: {type: bool, default: false}\n", game=ROOMS)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "direction:\n", f"direction:\n  version: {version}\n"), encoding="utf-8")
    return Table(path, ScriptedLLM(answers) if answers is not None else None, seed=seed)


@pytest.mark.parametrize("line", [
    "jag vill inte gå ut på gården",
    "vem brukar gå ut på gården på natten",
    "vad händer om vi går ut på gården",
    "Torga, har du sett någon gå ut på gården",
    "Torga, gå ut på gården",
    "gå ut på gården, Torga",
    "jag såg Ileja gå ut på gården",
    "hon går ut på gården varje kväll",
])
def test_a_line_about_going_that_is_not_the_group_going_moves_no_one(tmp_path, line):
    table = _hall(tmp_path)
    result = table.say(line)
    assert table.state.current_node_id == "start" and result.resolution.method != "move"


@pytest.mark.parametrize("line", [
    "gå ut på gården",
    "vi går ut på gårdsplanen",
    "Torga, vi går ut på gården",
    "jag går ut på gården med Torga",
    "vi går ut på gården från hallen",
])
def test_a_line_where_the_group_goes_moves_it_whoever_it_is_said_to(tmp_path, line):
    table = _hall(tmp_path)
    assert table.say(line).resolution.method == "move"
    assert table.state.current_node_id == "gard"


def test_a_line_that_only_names_the_room_the_group_stands_in_reaches_the_matcher(tmp_path):
    table = _hall(tmp_path)
    asked = []
    table.engine._match_action = lambda text, *rest: _seen(asked, text)
    table.say("jag går till dörren i hallen")
    assert asked == ["jag går till dörren i hallen"]


def test_an_example_said_word_for_word_is_taken_before_a_walk(tmp_path):
    table = _hall(tmp_path)
    result = table.say("Vi går ut på gården och lyssnar.")
    assert result.resolution.action is not None and result.resolution.action.id == "vanta"
    assert table.state.current_node_id == "start"


@pytest.mark.parametrize(("seed", "room"), [(1, "kallare"), (2, "start")])
def test_an_action_that_leads_to_a_room_outside_the_exits_takes_the_line_and_its_check_decides(
        tmp_path, seed, room):
    table = _hall(tmp_path, seed, HALL.replace("vi går ner i källaren", "vi bryter upp dörren"))
    result = table.say("vi går ner i källaren")
    assert result.resolution.action is not None and result.resolution.action.id == "bryt"
    assert result.resolution.dice is not None
    assert result.resolution.dice.success == (room == "kallare")
    assert table.state.current_node_id == room


def test_a_room_outside_the_exits_is_unmatched_when_the_action_there_is_not_on_offer(tmp_path):
    table = _hall(tmp_path, hall=HALL.replace("not flag.spikad", "flag.spikad"))
    asked = []
    table.engine._match_action = lambda text, *rest: _seen(asked, text)
    result = table.say("vi går ner i källaren")
    assert (result.resolution.method, result.resolution.action, asked) == ("none", None, [])
    assert result.resolution.dice is None and table.state.current_node_id == "start"


def test_an_action_that_leads_through_a_passage_to_the_room_takes_the_line(tmp_path):
    path = package(tmp_path, {
        "start": HALL.replace("{goto: kallare}", "{goto: trappa}"),
        "gard": "title: Gården\nlocation: gard\nexits: {hall: start}\n",
        "trappa": "title: Trappan\nroute: {goto: kallare}\n",
        "kallare": "title: Källaren\nlocation: kallare\n",
    }, state="flags:\n  spikad: {type: bool, default: false}\n", game=ROOMS)
    table = Table(path)
    result = table.say("vi går ner i källaren nu")
    assert result.resolution.action is not None and result.resolution.action.id == "bryt"


def test_a_walk_back_is_told_as_an_arrival(tmp_path):
    table = Table(package(tmp_path, {
        "start": (
            "title: Hallen\nlocation: hall\nexits: {gard: gard}\nopening: [{narrator: En hall.}]\n"
            "actions: [{id: lucka, label: Bänd upp luckan, examples: [vi bänder upp luckan], do: []}]\n"),
        "gard": "title: Gården\nlocation: gard\nexits: {hall: start}\nopening: [{narrator: En gård.}]\n",
    }, game=ROOMS.replace("  kallare: {name: källaren}\n", "")))
    table.say("vi går ut på gården")
    table.ai.replies.append("Ni öppnar dörren och kliver in i hallen igen.")
    back = table.say("gå tillbaka")
    assert "[Ankomst]" in table.prompt and "Ingen handling har avgjorts" not in table.prompt
    assert [text for _, text in spoken(back)] == ["Ni öppnar dörren och kliver in i hallen igen."]
    assert back.guard_events == []


# -- the rooms are among the choices ---------------------------------------------

WAYS = "Härifrån kommer ni till gården."
# Nothing here leads to the cellar.
NO_CELLAR = HALL.replace("not flag.spikad", "flag.spikad")


def test_the_rooms_near_are_among_the_choices_and_come_last(tmp_path):
    table = _hall(tmp_path)
    result = table.say("vad kan vi göra")
    menu = "Ni kan: Stå kvar och lyssna, Bryt upp dörren till källaren, Gå till gården."
    assert spoken(result) == [("Berättaren", menu)]
    assert [one["id"] for one in result.available_actions] == ["vanta", "bryt", "walk.gard"]
    assert result.available_actions[-1]["label"] == "Gå till gården"


def test_a_room_can_be_chosen_as_an_action_is(tmp_path):
    table = _hall(tmp_path)
    result = table.choose("walk.gard")
    assert result.resolution.method == "move" and table.state.current_node_id == "gard"
    # From here there is no way to the cellar, whatever a client sends.
    assert table.choose("walk.kallare").resolution.method == "none"
    assert table.state.current_node_id == "gard"


def test_a_room_that_cannot_be_entered_is_no_choice(tmp_path):
    path = package(tmp_path, {
        "start": HALL,
        "gard": "title: Gården\nlocation: gard\nenter_when: flag.spikad\n",
        "kallare": "title: Källaren\nlocation: kallare\n",
    }, state="flags:\n  spikad: {type: bool, default: false}\n", game=ROOMS)
    assert "Gå till gården" not in str(Table(path).say("vad kan vi göra").available_actions)


def test_the_intent_model_can_say_that_a_line_is_a_walk(tmp_path):
    table = _hall(tmp_path, answers=['{"action_id": "walk.gard", "confidence": 0.9}'])
    result = table.say("ut i friska luften med oss")
    prompt = table.engine.intent_llm.calls[0][0]["content"]
    assert "walk.gard" in prompt and "gårdsplanen" in prompt
    assert (result.resolution.method, result.resolution.action) == ("move", None)
    assert table.state.current_node_id == "gard"


def test_a_walk_to_a_room_that_is_not_near_is_answered_with_those_that_are(tmp_path):
    table = _hall(tmp_path, hall=NO_CELLAR)
    before = table.state.player_turns
    result = table.say("vi går ner i källaren")
    assert spoken(result) == [("Berättaren", WAYS)] and result.resolution.asked == WAYS
    assert table.state.player_turns == before and table.state.current_node_id == "start"


def test_the_intent_model_goes_before_the_answer_that_there_is_no_way(tmp_path):
    answers = ['{"action_id": "vanta", "confidence": 0.9}', '{"action_id": "none", "confidence": 1}']
    table = _hall(tmp_path, hall=NO_CELLAR, answers=answers)
    assert table.say("vi går ner i källaren").resolution.action.id == "vanta"
    assert table.say("vi går ner i källaren").resolution.asked == WAYS


def test_a_question_about_the_choices_is_not_for_the_model(tmp_path):
    table = _hall(tmp_path, answers=[])
    assert spoken(table.say("Vad kan vi göra nu?"))[0][1].startswith("Ni kan: ")
    assert table.engine.intent_llm.calls == []


def test_the_first_room_after_the_words_for_going_is_where_they_go(tmp_path):
    table = _hall(tmp_path)
    table.say("Källaren får vänta. Vi går ut på gården, inte till hallen")
    assert table.state.current_node_id == "gard"


@pytest.mark.parametrize(("hall", "said"), [
    (HALL, "Härifrån kan de gå till gården, men de har inte gått än."),
    (HALL.replace("exits: {gard: gard}\n", ""), "Vill någon härifrån kommer de fram till vägen ut"),
])
def test_the_narrator_knows_where_they_can_walk(tmp_path, hall, said):
    table = _hall(tmp_path, hall=hall, version=2)
    table.say("det luktar rök")
    assert said in table.prompt


def test_a_walk_the_model_read_plays_the_same_from_the_journal(tmp_path):
    path = tmp_path / "kvall.jsonl"
    table = _hall(tmp_path, answers=['{"action_id": "walk.gard", "confidence": 0.9}'])
    table.engine.journal = TurnJournal(path)
    table.say("ut i friska luften med oss")
    record = read_journal(path)[-1]
    assert (record.method, record.walk_to, record.to_node) == ("move", "gard", "gard")
