"""An action read back for a yes, and an action said to certain cast members (step 7.4)."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken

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
    engine.resume(loaded)
    result = _turn(engine, loaded, _choose("fraga", "och sedan då"))
    assert [s.text for s in result.segments] == ["Till vem, Torga eller Ileja?"]


GULD = "counters:\n  guld: {start: 5, min: 0, max: 9}\n"

TWO_ROOMS = {
    "start": (
        "title: Porten\ndirection: En port.\nactions:\n"
        "  - {id: betala, label: Betala vakten, confirm: true, do: [{add: {counter.guld: -1}}]}\n"
        "  - {id: ga, label: Gå in, do: [{goto: hall}]}\n"
    ),
    "hall": (
        "title: Hallen\ndirection: En hall.\nactions:\n"
        "  - {id: betala, label: Betala allt guld till tjuven, confirm: true,"
        " do: [{add: {counter.guld: -5}}]}\n"
        "  - {id: ga, label: Gå ut, do: [{goto: start}]}\n"
    ),
}


def test_a_yes_never_runs_an_action_with_the_same_id_in_the_next_scene(tmp_path):
    table = Table(package(tmp_path, TWO_ROOMS, state=GULD, players=("Ada", "Bo")))
    table.choose("betala", "jag betalar vakten", seat="Ada")
    table.choose("ga", "vi går in", seat="Bo")
    table.say("ja", seat="Ada")
    assert table.state.variables["counter.guld"] == 5
    table.choose("ga", "vi går ut igen", seat="Bo")
    table.say("ja", seat="Ada")
    assert table.state.variables["counter.guld"] == 5


SECRET = (
    "title: Kajen\npresent: [narrator, torga, ileja, olle]\nactions:\n"
    "  - {id: hemlig, label: Fråga om hemligheten, addressees: [torga],"
    " examples: [berätta hemligheten], do: [{add: {counter.guld: 1}}]}\n"
    "  - {id: fraga, label: Fråga om vägen, addressees: [ileja, olle],"
    " do: [{add: {counter.guld: 1}}]}\n"
)


def test_a_line_that_names_another_does_not_run_an_action_said_to_one(tmp_path):
    table = Table(package(tmp_path, {"start": SECRET}, state=GULD))
    result = table.choose("hemlig", "Ileja, berätta hemligheten")
    assert result.resolution is not None and result.resolution.action is None
    assert table.state.variables["counter.guld"] == 5
    assert "Ingen handling har avgjorts" in table.prompt
    assert table.choose("hemlig", "Torga, berätta hemligheten").resolution.addressee == "Torga"
    assert table.state.variables["counter.guld"] == 6


def test_a_line_that_names_no_one_is_taken_for_the_only_one_it_can_be_said_to(tmp_path):
    table = Table(package(tmp_path, {"start": SECRET}, state=GULD))
    result = table.choose("hemlig", "berätta hemligheten")
    assert result.resolution.addressee == "Torga"
    assert table.state.variables["counter.guld"] == 6


def test_a_line_that_names_two_goes_to_the_one_the_action_can_be_said_to(tmp_path):
    table = Table(package(tmp_path, {"start": SECRET}, state=GULD))
    result = table.choose("fraga", "Torga och Olle, vart går vägen")
    assert result.resolution.addressee == "Olle" and not result.resolution.asked


def test_an_action_said_to_someone_who_is_not_here_does_not_run(tmp_path):
    alone = SECRET.replace("[narrator, torga, ileja, olle]", "[narrator, ileja, olle]")
    table = Table(package(tmp_path, {"start": alone}, state=GULD))
    result = table.choose("hemlig", "berätta hemligheten")
    assert result.resolution is not None and result.resolution.action is None
    assert table.state.variables["counter.guld"] == 5


PAY = (
    "title: Porten\npresent: [narrator, torga]\nactions:\n"
    "  - {id: betala, label: Betala vakten, confirm: true, do: [{add: {counter.guld: -1}}]}\n"
    "  - {id: vanta, label: Vänta, do: []}\n"
)


def _gate(tmp_path, *players: str) -> Table:
    return Table(package(tmp_path, {"start": PAY}, state=GULD, players=players))


def test_a_question_said_again_can_still_be_answered(tmp_path):
    table = _gate(tmp_path)
    asked = table.choose("betala", "jag betalar")
    assert spoken(table.say("vad sa du")) == spoken(asked)
    table.say("ja")
    assert table.state.variables["counter.guld"] == 4


def test_any_other_line_ends_the_wait_for_an_answer(tmp_path):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    table.choose("vanta", "jag väntar lite")
    table.say("ja")
    assert table.state.variables["counter.guld"] == 5


@pytest.mark.parametrize("answer", ["ok, vänta lite", "ja, vänta", "nej vänta", "kör, nej"])
def test_an_answer_that_holds_a_word_for_waiting_is_a_no(tmp_path, answer):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    assert spoken(table.say(answer)) == [("Berättaren", "Då låter vi bli.")]
    assert table.state.variables["counter.guld"] == 5


@pytest.mark.parametrize("answer", ["absolut inte", "gör det inte", "ja, gör det inte", "hm, nej"])
def test_a_negation_in_what_the_answer_first_says_is_a_no(tmp_path, answer):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    assert spoken(table.say(answer)) == [("Berättaren", "Då låter vi bli.")]


@pytest.mark.parametrize("answer", [
    "Vänta, hur kan hon se oss, det är ju mörkt?",
    "Nja, alltså en lina i mig, så jag inte trillar i."])
def test_a_question_or_a_wish_with_such_a_word_later_in_it_is_no_no(tmp_path, answer):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    result = table.say(answer)
    assert ("Berättaren", "Då låter vi bli.") not in spoken(result)
    assert result.resolution.method != "no" and table.state.variables["counter.guld"] == 5
    table.say("ja")  # the question is gone, as after any other line
    assert table.state.variables["counter.guld"] == 5


def test_what_follows_a_no_is_a_line_of_its_own(tmp_path):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    result = table.say("Nej, jag väntar lite.")
    assert result.resolution.action.id == "vanta" and table.state.variables["counter.guld"] == 5
    # The dialogue has the whole answer, and so does the journal's record.
    assert table.state.dialog_history[-2].text == "Nej, jag väntar lite."
    assert result.event.answer == "Nej, jag väntar lite."
    table.choose("betala", "jag betalar")
    result = table.say("Nej, det var en dum idé.")
    assert spoken(result) == [("Berättaren", "Då låter vi bli.")]
    assert result.resolution.stopped == "betala" and result.event.text == "Nej, det var en dum idé."


@pytest.mark.parametrize(("answer", "guld"), [
    ("kör vi till hallen nu?", 5), ("ok, vad kostar det?", 5), ("ja?", 4), ("ja, gör det", 4),
    # What is asked after the sentence with the yes takes it back no more than a statement does.
    ("ja, det gör vi. Men vad kostar det?", 4), ("ja, men vad kostar det? Säg det.", 5),
    # A yes a word in, and a yes that goes on to say something that is not to happen.
    ("öh, ja... ja, vi gör det.", 4), ("ja, vi betalar nu, så vi inte blir stående", 4),
])
def test_a_question_that_begins_with_a_yes_word_is_no_yes(tmp_path, answer, guld):
    table = _gate(tmp_path)
    table.choose("betala", "jag betalar")
    table.say(answer)
    assert table.state.variables["counter.guld"] == guld


@pytest.mark.parametrize(("asked", "answered", "players"), [
    ("Ada", "ada", ("Ada", "Bo")), ("Ada", " ADA.", ("Ada", "Bo")), ("Ada", "", ("Ada",)),
    ("", "Ada", ("Ada",)),
])
def test_a_seat_is_its_player_character_however_the_name_is_written(
        tmp_path, asked, answered, players):
    table = _gate(tmp_path, *players)
    table.choose("betala", "jag betalar", seat=asked)
    table.say("ja", seat=answered)
    assert table.state.variables["counter.guld"] == 4


def test_anyone_says_yes_to_what_the_whole_party_does(tmp_path):
    together = PAY.replace("confirm: true", "by: party, confirm: true")
    for answer in ("ja, kom nu Ada", "Betala vakten"):
        table = Table(package(tmp_path / answer[:2], {"start": together}, state=GULD,
                              players=("Ada", "Bo")))
        table.choose("betala", "vi betalar", seat="Ada")
        table.say(answer, seat="Bo")
        assert table.state.variables["counter.guld"] == 4
        table.say("ja", seat="Ada")  # nothing waits any longer
        assert table.state.variables["counter.guld"] == 4


@pytest.mark.parametrize("answer", [
    "nej, inte än", "Öh, nej, inte i dag", "Nej nej, inte i dag!", "vi betalar inte vakten"])
def test_anyone_says_no_to_what_the_whole_party_does(tmp_path, answer):
    together = PAY.replace("confirm: true", "by: party, confirm: true")
    table = Table(package(tmp_path, {"start": together}, state=GULD, players=("Ada", "Bo")))
    table.choose("betala", "vi betalar", seat="Ada")
    assert spoken(table.say(answer, seat="Bo")) == [("Berättaren", "Då låter vi bli.")]
    table.say("ja", seat="Ada")  # nothing waits any longer
    assert table.state.variables["counter.guld"] == 5


def test_a_no_from_another_seat_leaves_the_question_with_the_one_who_acts(tmp_path):
    table = _gate(tmp_path, "Ada", "Bo")
    table.choose("betala", "jag betalar", seat="Ada")
    table.say("nej, inte än", seat="Bo")
    assert table.state.variables["counter.guld"] == 5
    table.say("ja", seat="Ada")
    assert table.state.variables["counter.guld"] == 4


@pytest.mark.parametrize("seat", ["Ada", "Bo"])
def test_what_follows_a_no_is_no_yes_to_the_question(tmp_path, seat):
    together = PAY.replace("confirm: true", "by: party, confirm: true")
    table = Table(package(tmp_path, {"start": together}, state=GULD, players=("Ada", "Bo")))
    table.choose("betala", "vi betalar", seat="Ada")
    # The rest of the line is read by itself. The question that has just had its no is not put again.
    result = table.say("Nej nej, inte i dag! Vi ska väl betala vakten i morgon.", seat=seat)
    assert spoken(result) == [("Berättaren", "Då låter vi bli.")]
    table.say("ja", seat=seat)  # nothing waits any longer
    assert table.state.variables["counter.guld"] == 5


@pytest.mark.parametrize(("answer", "guld"), [
    ("Ja, betala vakten!", 4), ("Betala vakten, ja?", 5), ("ja", 5)])
def test_another_player_who_takes_the_action_with_a_yes_has_answered_the_question(
        tmp_path, answer, guld):
    table = _gate(tmp_path, "Ada", "Bo")
    table.say("Betala vakten", seat="Ada")
    result = table.say(answer, seat="Bo")
    assert table.state.variables["counter.guld"] == guld
    if guld == 4:
        assert result.event.seat == "Bo"
        table.say("ja", seat="Ada")  # nothing waits any longer
        assert table.state.variables["counter.guld"] == 4


def test_the_action_again_with_a_negation_in_it_is_no_yes(tmp_path):
    table = _gate(tmp_path)
    table.say("Betala vakten")
    asked = table.say("Jag kan betala vakten, men inte mer än så")
    assert spoken(asked) == [("Berättaren", "Betala vakten, stämmer det?")]
    assert table.state.variables["counter.guld"] == 5


@pytest.mark.parametrize(("again", "guld"), [("Betala vakten", 4), ("Betala vakten?", 5)])
def test_saying_the_action_again_is_a_yes_and_asking_it_is_not(tmp_path, again, guld):
    table = _gate(tmp_path)
    table.say("Betala vakten")
    table.say(again)
    assert table.state.variables["counter.guld"] == guld


def test_another_seat_saying_the_same_of_its_own_is_asked_for_itself(tmp_path):
    table = _gate(tmp_path, "Ada", "Bo")
    table.say("Betala vakten", seat="Ada")
    asked = table.say("Betala vakten", seat="Bo")
    assert spoken(asked) == [("Berättaren", "Betala vakten, stämmer det?")]
    assert table.state.variables["counter.guld"] == 5


def test_a_yes_without_a_name_confirms_nothing_when_two_could_have_said_it(tmp_path):
    table = _gate(tmp_path, "Ada", "Bo")
    table.choose("betala", "jag betalar", seat="Ada")
    table.say("ja")
    assert table.state.variables["counter.guld"] == 5


@pytest.mark.parametrize(("locale", "phrase"), [("sv-SE", "nej vänta"), ("en-GB", "no wait")])
def test_no_wait_is_a_phrase_that_takes_a_line_back(locale, phrase):
    from galdr.pkg.lang import load_lang

    assert load_lang(locale).is_phrase(phrase, "meta.retract")
