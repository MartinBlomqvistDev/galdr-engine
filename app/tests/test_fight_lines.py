"""What a player says in an encounter, played: what is done, asked and left for later.

How a line is read is tested in ``test_combat_grammar``.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.state import HeldCondition
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.runtime import text_runner
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.runtime.profiles import FightConfidence
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, PARTY, VERA, _path
from tests.test_encounters import _force
from tests.test_inspiration import KEY
from tests.test_intent_routing import ScriptedLLM
from tests.test_zones import ALONE, TWO, YARD, ZONED, _asked, _fight, _mode

ASKED = "Vem menar du, vakten eller Ek?"
UNDONE = "Ada, resten hann du inte med."
NOT_NOW = "Det går inte just nu."
# Both guards beside Ada and Bo.
CLOSE = TWO.replace("id: ek, name: Ek, zone: bro", "id: ek, name: Ek, zone: kaj")
# A blow does not end the turn, so there is a move left after it.
GOES_ON = "turn_ends_with_action: false"
# Ada with her rapier only, so that a blow is open in nothing but whom it is for.
RAPIER = ALONE.replace("items: [varja, bage]", "items: [varja]")
# A roll waits until its player lets it go.
WAITS = "\nannouncer: {}\n"
# Something to do in the fight that is no blow, and is rolled for.
SHOUT = """\
extra_actions:
  - id: ropa
    label: Ropa på hjälp
    examples: [jag ropar på hjälp]
    narration: Rollpersonen ropar.
    check: {use: ability_check, ability: charisma, dc: 10}
    outcomes: {pass: [], fail: []}
exits:"""


def _alone(tmp_path: Path, faces: list[int], encounter: str = CLOSE, options: str = "",
           waits: bool = False) -> Table:
    """Ada by herself against two guards, on her turn."""
    path = _path(tmp_path, encounter=encounter, party=RAPIER, start=YARD, options=options)
    if waits:
        _wait(path)
    table = Table(path)
    _force(table.engine, [18, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _wait(path: Path, announcer: str = WAITS) -> None:
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8") + announcer, encoding="utf-8")


def _two_fights(tmp_path: Path, second: str) -> Table:
    """Ada against one guard, and as soon as he is down against two others."""
    path = _path(tmp_path, encounter=ZONED.replace("zone: bro}", "zone: kaj}"), party=RAPIER,
                 start=YARD, efter="title: Efteråt\nlocation: dit\ntriggers:\n"
                 '  - {id: fler, when: "true", do: [{start: {encounter: andra}}]}\n')
    (path / "encounters" / "andra.yaml").write_text(
        second.replace("id: strid", "id: andra"), encoding="utf-8")
    table = Table(path)
    _force(table.engine, [18, 19, 8, 18, 2, 2, 2, 2, 2, 2])  # first in both, and a hit for 10
    table.choose("anfall", seat="Ada")
    return table


def _done(result: TurnResult) -> str:
    assert result.resolution is not None and result.resolution.action is not None
    return result.resolution.action.id


def _player(table: Table) -> list[str]:
    """What the dialogue has the players saying."""
    return [turn.text for turn in table.state.dialog_history if turn.speaker == "player"]


# -- what a line does ------------------------------------------------------------


@pytest.mark.parametrize(("line", "action"), [
    ("jag hugger Ek", "attack/varja/ek"),
    ("Jag slår Ek med värjan, men inte för att döda", "subdue/varja/ek"),
    ("jag springer ut på landgången", "move/bro"),
    ("jag drar mig undan till landgången", "move/bro"),  # nobody is in melee with her yet
    ("nu duckar jag", "dodge"),
])
def test_a_line_is_played_without_a_model(tmp_path, line, action):
    table = _alone(tmp_path, [2, 2, 2, 2, 2])
    result = table.say(line, seat="Ada")
    assert _done(result) == action
    assert result.resolution.method == "grammar" and result.resolution.asked == ""


def test_one_in_melee_who_backs_away_does_it_with_the_guard_up(tmp_path):
    line = "jag drar mig undan till landgången"
    table = _alone(tmp_path, [2, 2, 2])
    table.say("jag slår Ek", seat="Ada")
    assert _done(table.say(line, seat="Ada")) == "withdraw/bro"
    # That takes the whole turn; after a blow in the same turn there is only the move left.
    table = _alone(tmp_path / "ny", [2, 2, 2], options=GOES_ON)
    table.say("jag slår Ek", seat="Ada")
    assert _done(table.say(line, seat="Ada")) == "move/bro"


def test_a_blow_not_meant_to_kill_leaves_its_target_alive(tmp_path):
    table = _alone(tmp_path, [19, 8, 2, 2])  # hits for 8 + 2, more than the guard has
    table.say("jag slår Ek, men inte för att döda", seat="Ada")
    ek = _mode(table).combatants["ek"]
    assert ek.hp == 0 and "dead" not in {held.id for held in ek.conditions}


def test_a_creature_answers_to_all_its_names(tmp_path):
    named = BLOCKS.replace("{name: vakten,", "{name: vakten, spoken_aliases: [väktaren],")
    encounter = CLOSE.replace("name: Ek,", "name: Ek, spoken_aliases: [den långe, sergeanten],")
    path = _path(tmp_path, encounter=encounter, party=RAPIER, start=YARD, blocks=named)
    for line, met in (("jag slår sergeanten", "ek"), ("jag slår den långe", "ek"),
                      ("jag slår vakten", "vakt"), ("jag slår väktaren", "")):
        table = Table(path)
        _force(table.engine, [18, 2, 2, 2])
        table.choose("anfall", seat="Ada")
        result = table.say(line, seat="Ada")
        # Both are of the kind that is called väktaren, so that has to be asked about.
        assert _done(result) == f"attack/varja/{met}" if met else _asked(result) == ASKED


def test_a_cast_member_answers_to_what_all_of_its_kind_are_called(tmp_path):
    named = BLOCKS.replace("{name: vakten,", "{name: vakten, spoken_aliases: [väktaren],")
    path = _path(tmp_path, encounter=ZONED.replace("{ref: vakt, zone: bro}", "{ref: vera, zone: kaj}"),
                 party=RAPIER, start=YARD, blocks=named, cast=VERA)
    for line in ("jag slår väktaren", "jag slår Vera"):
        table = Table(path)
        _force(table.engine, [18, 2, 2])
        table.choose("anfall", seat="Ada")
        assert _done(table.say(line, seat="Ada")) == "attack/varja/vera"


def test_whom_one_last_aimed_at_is_him(tmp_path):
    table = _alone(tmp_path, [2, 2, 2] * 3)
    table.say("jag slår Ek", seat="Ada")
    assert _done(table.say("jag slår honom igen", seat="Ada")) == "attack/varja/ek"
    # With nobody to point back to, the same line asks.
    other = _alone(tmp_path / "ny", [])
    assert _asked(other.say("jag slår honom", seat="Ada")) == ASKED


def test_what_was_aimed_at_is_forgotten_with_the_encounter(tmp_path):
    table = _alone(tmp_path, [19, 8], ZONED.replace("zone: bro", "zone: kaj"))
    table.say("jag slår vakten", seat="Ada")
    assert table.state.mode is None and table.engine._aimed == {}


def test_him_is_nobody_in_the_next_fight(tmp_path):
    table = _two_fights(tmp_path, CLOSE)
    table.say("jag slår vakten", seat="Ada")
    assert _mode(table).id == "andra" and table.engine._aimed == {}
    assert _asked(table.say("jag slår honom", seat="Ada")) == ASKED


def test_whom_one_chose_in_the_menu_is_him(tmp_path):
    table = _alone(tmp_path, [2] * 6)
    table.say("jag slår Ek", seat="Ada")
    table.choose("attack/varja/vakt", seat="Ada")
    assert _done(table.say("jag slår honom igen", seat="Ada")) == "attack/varja/vakt"


def test_a_line_that_names_what_cannot_be_chosen_does_nothing(tmp_path):
    table = _fight(tmp_path, [], CLOSE)
    before = table.state.player_turns
    result = table.say("jag slår Bo med värjan", seat="Ada")
    assert _asked(result) == NOT_NOW and spoken(result) == [("Berättaren", NOT_NOW)]
    assert table.state.player_turns == before and _mode(table).seat == "ada"


# -- a question, and its answer --------------------------------------------------


def test_a_blow_not_meant_to_kill_is_asked_about_as_any_other(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    assert _asked(table.say("jag anfaller, men inte för att döda", seat="Ada")) == ASKED
    assert _done(table.say("Ek", seat="Ada")) == "subdue/varja/ek"


def test_a_line_that_fits_two_is_asked_about_and_not_guessed_at(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    before = table.state.player_turns
    result = table.say("jag anfaller", seat="Ada")
    assert spoken(result) == [("Berättaren", ASKED)]
    assert table.state.player_turns == before and result.effects == []
    done = table.say("Ek", seat="Ada")
    assert _done(done) == "attack/varja/ek" and table.state.player_turns == before + 1
    assert _player(table)[-2:] == ["jag anfaller", "Ek"]


def test_a_line_that_fits_two_actions_is_asked_which(tmp_path):
    levers = "".join(f"""\
  - id: {ident}
    label: {label}
    examples: [jag drar i spaken]
    narration: {told}
    do: [{{apply: {{target: current, condition: prone}}}}]
""" for ident, label, told in (("stang", "Stäng porten", "Porten slår igen."),
                               ("oppna", "Öppna luckan", "Luckan faller upp.")))
    table = _alone(tmp_path, [2, 2, 2],
                   CLOSE.replace("exits:", f"extra_actions:\n{levers}exits:"))
    asked = _asked(table.say("jag drar i spaken", seat="Ada"))
    assert asked == "Vad vill du göra: Stäng porten eller Öppna luckan?"
    assert _done(table.say("öppna luckan", seat="Ada")) == "oppna"


@pytest.mark.parametrize(("line", "done"), [
    ("nej, Ek", "attack/varja/ek"),
    ("inte vakten, Ek", "attack/varja/ek"),
    ("nej, jag duckar", "dodge"),
    ("jag orkar inte mer, jag går ut på landgången", "move/bro"),
])
def test_a_line_with_a_no_in_it_can_still_say_what_is_done(tmp_path, line, done):
    table = _alone(tmp_path, [2, 2, 2])
    table.say("jag anfaller", seat="Ada")
    assert _done(table.say(line, seat="Ada")) == done


@pytest.mark.parametrize("line", ["Ek, utan att döda honom", "Ek så han däckar"])
def test_an_answer_that_spares_him_does(tmp_path, line):
    table = _alone(tmp_path, [19, 8, 2, 2])
    table.say("jag anfaller", seat="Ada")
    assert _done(table.say(line, seat="Ada")) == "subdue/varja/ek"
    assert "dead" not in {held.id for held in _mode(table).combatants["ek"].conditions}


def test_an_answer_can_go_on_with_the_next_thing(tmp_path):
    table = _alone(tmp_path, [2, 2, 2], options=GOES_ON)
    table.say("jag anfaller", seat="Ada")
    result = table.say("Ek, och sen går jag ut på landgången", seat="Ada")
    assert _done(result) == "attack/varja/ek"
    assert _done(table.play(result.next[0])) == "move/bro"


def test_again_after_a_question_is_the_question(tmp_path):
    table = _alone(tmp_path, [14, 3, 2, 2], CLOSE.replace("zone: kaj}", "zone: bro}").replace(
        "{party: kaj}", "{party: bro}"), GOES_ON, waits=True)
    table.state.party["ada"].marks[KEY] = True
    table.say("jag slår vakten", seat="Ada")
    table.play(InputEvent.let_go())
    asked = _asked(table.say("jag går", seat="Ada"))
    assert asked.startswith("Vilket ställe menar du")
    assert [said for _, said in spoken(table.say("en gång till", seat="Ada"))] == [asked]


def test_the_choice_can_still_be_made_in_the_menu(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    table.say("jag anfaller", seat="Ada")
    assert _done(table.choose("attack/varja/vakt", seat="Ada")) == "attack/varja/vakt"
    assert table.engine._pending == {}


@pytest.mark.parametrize("line", ["nej", "glöm det", "nej, vänta"])
def test_a_no_drops_the_question(tmp_path, line):
    table = _alone(tmp_path, [])
    table.say("jag anfaller", seat="Ada")
    result = table.say(line, seat="Ada")
    assert result.effects == [] and _mode(table).seat == "ada"
    assert table.engine._pending == {}


def test_another_line_than_an_answer_is_a_line_of_its_own(tmp_path):
    table = _alone(tmp_path, [2, 2])
    table.say("jag anfaller", seat="Ada")
    assert _done(table.say("jag duckar", seat="Ada")) == "dodge"
    assert table.engine._pending == {}


def test_a_question_can_be_followed_by_another(tmp_path):
    table = _fight(tmp_path, [2], CLOSE)
    assert _asked(table.say("jag anfaller", seat="Ada")) == ASKED
    assert _asked(table.say("Ek", seat="Ada")) == "Vad tar du, värjan eller bågen?"
    assert _done(table.say("bågen", seat="Ada")) == "attack/bage/ek"
    # The weapon that was used last is not asked about again.
    table = _fight(tmp_path / "ny", [2, 2, 2] * 3, CLOSE)
    table.say("jag skjuter Ek", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _done(table.say("jag anfaller vakten", seat="Ada")) == "attack/bage/vakt"


# -- a line that does two things -------------------------------------------------


def test_the_second_half_of_a_line_is_tried_once_the_first_is_done(tmp_path):
    table = _alone(tmp_path, [19, 8, 2, 2], TWO)
    result = table.say("Jag springer fram till Ek och slår honom, men inte för att döda", seat="Ada")
    assert _done(result) == "move/bro" and _mode(table).combatants["ada"].zone == "bro"
    assert _player(table)[-1] == "Jag springer fram till Ek"
    rest = result.next[0]
    assert (rest.kind, rest.text) == (InputKind.SAY, "slår honom, men inte för att döda")
    assert _done(table.play(rest)) == "subdue/varja/ek"


def test_the_second_half_can_turn_out_not_to_be_possible(tmp_path):
    table = _alone(tmp_path, [2], options=GOES_ON)
    result = table.say("jag slår vakten och sen hugger jag Ek", seat="Ada")
    assert _done(result) == "attack/varja/vakt"
    assert _asked(table.play(result.next[0])) == NOT_NOW and _mode(table).seat == "ada"


def test_the_second_half_is_not_done_in_a_later_turn(tmp_path):
    # The guards act at once, so it is Ada's turn again when the first half is told.
    table = _alone(tmp_path, [2, 2, 2])
    result = table.say("jag slår vakten och sen hugger jag Ek", seat="Ada")
    assert _done(result) == "attack/varja/vakt" and result.next == []
    assert ("Berättaren", UNDONE) in spoken(result)
    # It is no part of the story, so the narrator never reads it.
    assert UNDONE not in "".join(turn.text for turn in table.state.dialog_history)


@pytest.mark.parametrize(("line", "told"), [
    ("jag slår vakten och går ut på landgången", True),
    ("jag slår vakten, jag slår honom så hårt jag kan", False),
    ("jag slår vakten, sen är jag klar", False),
    ("jag är klar och går ut på landgången sen", False),
])
def test_only_a_second_half_that_does_something_more_is_missed(tmp_path, line, told):
    table = _alone(tmp_path, [2] * 12)
    assert (UNDONE in [text for _, text in spoken(table.say(line, seat="Ada"))]) == told


def test_the_missed_half_is_heard_before_the_next_one_is_called(tmp_path):
    path = _path(tmp_path, encounter=CLOSE)
    _wait(path, "\nannouncer: {confirm: {mode: none}}\n")
    table = Table(path)
    _force(table.engine, [18, 17, 2, 2, 2, 2])
    table.choose("anfall", seat="Ada")
    said = [text for _, text in spoken(table.say(
        "jag slår vakten med värjan och går ut på landgången", seat="Ada"))]
    assert said[-2:] == [UNDONE, "Bo, din tur. Efter dig kommer vakten."]


def test_the_second_half_is_forgotten_when_the_encounter_is_over(tmp_path):
    table = _alone(tmp_path, [19, 8], ZONED.replace("zone: bro", "zone: kaj"))
    result = table.say("jag slår vakten och går ut på landgången", seat="Ada")
    assert table.state.mode is None and result.next == []
    assert UNDONE not in [text for _, text in spoken(result)]


def test_the_second_half_is_not_done_in_the_next_fight(tmp_path):
    table = _two_fights(tmp_path, CLOSE)
    result = table.say("jag slår vakten och går ut på landgången", seat="Ada")
    assert _mode(table).id == "andra" and result.next == []
    assert UNDONE not in [said for _, said in spoken(result)]


def test_a_line_whose_first_half_is_not_possible_is_answered_whole(tmp_path):
    line = "jag slår Ek med värjan och sen duckar jag"  # he stands on the other side
    table = _alone(tmp_path, [], TWO)
    result = table.say(line, seat="Ada")
    assert _asked(result).startswith("Det går inte just nu") and result.next == []
    assert _player(table)[-1] == line


def test_every_half_comes_before_what_was_said_while_a_roll_waited(tmp_path):
    path = _path(tmp_path, encounter=TWO.replace("exits:", SHOUT), party=RAPIER, start=YARD)
    _wait(path)
    lines = iter(["1", "jag ropar på hjälp, går ut på landgången och slår Ek", "jag duckar"])
    out = io.StringIO()

    async def read_line() -> str | None:
        return next(lines, None)

    asyncio.run(text_runner.play(path, read_line, out, seed=1))
    told = out.getvalue()
    assert told.index("Det lyckas") < told.index("Ada går till landgången") \
        < told.index("Slå Ek med värjan.")
    assert "Ada är på sin vakt" not in told


def test_the_second_half_survives_a_question_about_the_first(tmp_path):
    table = _alone(tmp_path, [2, 2, 2], options=GOES_ON)
    assert _asked(table.say("jag anfaller och går sen ut på landgången", seat="Ada")) == ASKED
    result = table.say("Ek", seat="Ada")
    assert _done(result) == "attack/varja/ek"
    assert _done(table.play(result.next[0])) == "move/bro"


# -- out of turn, and questions about the fight ----------------------------------


@pytest.mark.parametrize("line", ["jag slår vakten med värjan", "Akta dig, jag går ut på landgången!",
                                  "jag anfaller"])
def test_who_speaks_out_of_turn_hears_whose_it_is(tmp_path, line):
    table = _fight(tmp_path, [], CLOSE)
    before, told = table.state.player_turns, len(table.ai.requests)
    result = table.say(line, seat="Bo")
    assert spoken(result) == [("Berättaren", "Vänta, nu är det Ada som står på tur.")]
    assert table.state.player_turns == before and _mode(table).seat == "ada"
    assert len(table.ai.requests) == told and result.effects == []
    # A choice in the menu is answered in the same way.
    assert _asked(table.choose("dodge", seat="Bo")).startswith("Vänta")


@pytest.mark.parametrize("line", ["Akta dig!", "Haha, den där träffade du fint!", "Heja Ada!",
                                  "Ada, ser du honom?"])
def test_what_the_others_say_among_themselves_is_heard_and_not_answered(tmp_path, line):
    table = _fight(tmp_path, [], CLOSE)
    before, told = table.state.player_turns, len(table.ai.requests)
    result = table.say(line, seat="Bo")
    assert spoken(result) == [] and result.resolution.method == "talk"
    assert table.state.player_turns == before and _mode(table).seat == "ada"
    assert len(table.ai.requests) == told and table.state.dialog_history[-1].text == line


def test_a_question_out_of_turn_that_is_for_no_other_player_is_answered(tmp_path):
    table = _fight(tmp_path, [], CLOSE)
    result = table.say("Är det långt ner till vattnet?", seat="Bo")
    assert len(spoken(result)) == 1 and result.resolution.method == "none"
    assert _mode(table).seat == "ada"


def test_a_question_about_another_does_not_take_the_turn(tmp_path):
    table = _fight(tmp_path, [], CLOSE)
    table.say("jag anfaller", seat="Ada")
    table.say("jag slår vakten", seat="Bo")
    assert _asked(table.say("Ek", seat="Ada")) == "Vad tar du, värjan eller bågen?"


@pytest.mark.parametrize(("line", "seat", "answer"), [
    ("Vems tur är det?", "Ada", "Det är din tur."),
    ("vems tur är det", "Bo", "Det är Ada som står på tur."),
    ("Hur mår jag?", "Ada", "Du är skadad."),
    ("hur mår jag", "Bo", "Du är medvetslös och på marken."),
    ("Hur mår vi?", "Ada", "Ada är skadad. Bo är medvetslös och på marken."),
])
def test_a_question_about_the_fight_is_answered_and_is_no_turn(tmp_path, line, seat, answer):
    table = _fight(tmp_path, [], CLOSE)
    table.state.party["ada"].hp = 7
    table.state.party["bo"].hp = 0
    _mode(table).combatants["bo"].conditions = [
        HeldCondition(id="unconscious"), HeldCondition(id="prone")]
    before = table.state.model_dump_json()
    assert spoken(table.say(line, seat=seat)) == [("Berättaren", answer)]
    assert table.state.model_dump_json() == before


def test_whoever_asks_how_they_are_says_who_they_are(tmp_path):
    table = _fight(tmp_path, [], CLOSE)
    asks = table.engine.who_speaks
    assert asks(table.state, InputEvent.say("hur mår jag")) == ["Ada", "Bo"]
    assert asks(table.state, InputEvent.say("vems tur är det")) == []


def test_the_one_whose_roll_waits_asks_when_nobody_is_named(tmp_path):
    path = _path(tmp_path, encounter=CLOSE, party=RAPIER + "  bo: {name: Bo, hp_max: 10}\n",
                 start=YARD)
    _wait(path)
    table = Table(path)
    _force(table.engine, [18, 10, 14, 3])
    table.choose("anfall", seat="Ada")
    table.say("jag slår vakten", seat="Ada")
    assert [said for _, said in spoken(table.say("hur mår jag"))] == ["Du är oskadd."]
    assert [said for _, said in spoken(table.say("vems tur är det"))] == ["Det är din tur."]


def test_outside_a_fight_the_same_words_are_a_line_like_any_other(tmp_path):
    table = Table(_path(tmp_path, encounter=CLOSE))
    told = len(table.ai.requests)
    table.say("hur mår jag", seat="Ada")
    assert len(table.ai.requests) == told + 1


# -- the intent model, for what the words do not tell ----------------------------

ODD = "nu ska han där borta få smaka på stål"


def _model(table: Table, action: str, confidence: float = 0.9, **slots: str) -> ScriptedLLM:
    """Let an intent model answer the next line; a slot left out is one the line says nothing of."""
    told = {"weapon": "none", "target": "none", "to": "none", **slots}
    table.engine.intent_llm = ScriptedLLM([json.dumps(
        {"action": action, "slots": told, "confidence": confidence})])
    return table.engine.intent_llm


def test_a_line_the_grammar_reads_costs_no_model_call(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    model = _model(table, "dodge")
    assert _done(table.say("jag slår Ek", seat="Ada")) == "attack/varja/ek" and model.calls == []


def test_the_model_is_asked_for_one_part_at_a_time(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    model = _model(table, "attack", target="ek", weapon="varja")
    result = table.say(ODD, seat="Ada")
    assert _done(result) == "attack/varja/ek"
    assert (result.resolution.method, result.resolution.confidence) == ("intent", 0.9)
    parts = model.options[0]["response_schema"]["properties"]
    assert parts["action"]["enum"] == [
        "attack", "subdue", "move", "dodge", "pass_turn", "none"]
    assert {name: part["enum"] for name, part in parts["slots"]["properties"].items()} == {
        "weapon": ["varja", "none"], "target": ["vakt", "ek", "none"],
        "to": ["bro", "dack", "none"]}  # not the quay, where Ada stands
    prompt = model.calls[0][0]["content"]
    assert "- attack: Slå <target> med <weapon> | Exempel: \"" in prompt
    assert "- target: vakt (vakten); ek (Ek)" in prompt
    assert "Var alla står: kajen (Ada, vakten, Ek)." in prompt
    # The line is there once, as data.
    assert prompt.count(ODD) == 1 and f'"{ODD}"' in prompt


@pytest.mark.parametrize(("own", "more"), [(40, True), (900, False)])
def test_the_model_has_room_for_the_whole_answer(tmp_path, own, more):
    # A profile's limit is set for the one id a scene's answer holds.
    table = _alone(tmp_path, [2, 2, 2])
    model = _model(table, "subdue", target="vakt", weapon="varja", to="dack")
    model.max_tokens = own
    answer = model.answers[0]
    table.say(ODD, seat="Ada")
    given = model.options[0]["max_tokens"]
    assert given >= len(answer) and (given > own) == more


def test_the_model_is_asked_when_the_words_only_seem_impossible(tmp_path):
    line = "Jag siktar förbi Bo. Jag slår till den där borta"
    table = _fight(tmp_path, [2] * 6, CLOSE)
    assert _asked(table.say(line, seat="Ada")) == NOT_NOW  # it names Bo, who cannot be hit
    _model(table, "attack", target="ek", weapon="varja")
    result = table.say(line, seat="Ada")
    assert (_done(result), result.resolution.method) == ("attack/varja/ek", "intent")


@pytest.mark.parametrize("confidence", [0.9, 0.7])
def test_what_the_model_finds_nothing_in_either_is_still_impossible(tmp_path, confidence):
    table = _fight(tmp_path, [2] * 6, CLOSE)
    table.engine.intent_fight_confidence = HALF
    _model(table, "none", confidence)
    result = table.say("jag slår Bo med värjan", seat="Ada")
    assert _asked(result) == NOT_NOW and result.resolution.method == "grammar"


def test_an_encounters_own_actions_come_first_among_the_choices(tmp_path):
    table = _alone(tmp_path, [2, 2, 2], CLOSE.replace("exits:", SHOUT))
    menu = spoken(table.say("vad kan jag göra", seat="Ada"))[0][1]
    assert menu.startswith("Ni kan: Ropa på hjälp, ")


def test_what_the_model_leaves_open_is_asked_and_not_guessed(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    _model(table, "attack")
    assert _asked(table.say(ODD, seat="Ada")) == ASKED
    assert _done(table.say("Ek", seat="Ada")) == "attack/varja/ek"


def test_the_model_cannot_make_a_blow_deadly_that_is_not_to_be(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    _model(table, "attack", target="ek")
    result = table.say("nu ska Ek få, men jag vill inte döda honom", seat="Ada")
    assert _done(result) == "subdue/varja/ek"


def test_the_model_tells_the_first_half_and_the_words_the_second(tmp_path):
    line = "Jag snubblar bort från Ek och hugger vakten"
    table = _alone(tmp_path, [2, 2, 2], options=GOES_ON)
    _model(table, "move", to="bro")
    result = table.say(line, seat="Ada")
    assert _done(result) == "move/bro" and _player(table)[-1] == "Jag snubblar bort från Ek"
    assert [one.text for one in result.next] == ["hugger vakten"]


@pytest.mark.parametrize(("told", "done", "method"), [
    ("subdue", "subdue/varja/ek", "intent"),
    ("attack", "attack/varja/ek", "grammar"),
    ("dodge", "attack/varja/ek", "grammar"),  # it is asked which of the two, not what else
    ("none", "attack/varja/ek", "grammar"),
])
def test_the_model_says_which_blow_is_meant_when_the_words_cannot(tmp_path, told, done, method):
    table = _alone(tmp_path, [2, 2, 2])
    model = _model(table, told)
    result = table.say("Jag slår Ek, men snällt", seat="Ada")
    assert len(model.calls) == 1
    assert (_done(result), result.resolution.method) == (done, method)


def test_without_a_model_it_is_the_blow_that_was_said(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    assert _done(table.say("Jag slår Ek, men snällt", seat="Ada")) == "attack/varja/ek"


def test_the_first_half_can_leave_out_who_does_it(tmp_path):
    table = _alone(tmp_path, [2, 2, 2])
    assert table.say("En spark på Ek och sen duckar jag", seat="Ada").resolution.action is None


def test_the_blow_the_model_read_goes_on_in_the_words_that_follow(tmp_path):
    path = _path(tmp_path, encounter=CLOSE, party=ALONE, start=YARD, options=GOES_ON)
    table = Table(path)
    _force(table.engine, [18, 2, 2, 2])
    table.choose("anfall", seat="Ada")
    _model(table, "attack", weapon="varja", target="ek")
    # The words after "och" do not say with what, and she has two weapons.
    result = table.say("Akta dig! Jag gör mig redo med värjan, och hugger Ek", seat="Ada")
    assert _done(result) == "attack/varja/ek" and result.next == []
    assert UNDONE not in str(spoken(result))


def test_her_is_the_one_who_is_called_that(tmp_path):
    named = BLOCKS.replace("{name: vakten,", "{name: vakten, pronouns: [han, honom],")
    encounter = CLOSE.replace("name: Ek,", "name: Ek, pronouns: [hon, henne],")
    path = _path(tmp_path, encounter=encounter, party=RAPIER, start=YARD, blocks=named)
    table = Table(path)
    _force(table.engine, [18, *[2] * 9])
    table.choose("anfall", seat="Ada")
    # Nobody has been aimed at, and then it is somebody else than the one who was.
    for line, met in (("jag slår henne", "ek"), ("jag slår honom", "vakt"),
                      ("jag slår henne", "ek")):
        assert _done(table.say(line, seat="Ada")) == f"attack/varja/{met}"


def test_a_player_character_and_a_cast_member_have_their_own_words(tmp_path):
    party = PARTY.replace("name: Bo,", "name: Bo, pronouns: [han, honom],")
    cast = VERA.replace("name: Vera,", "name: Vera, pronouns: [Hon, henne],")
    encounter = CLOSE.replace("{ref: vakt, zone: kaj}", "{ref: vera, zone: kaj}")
    path = _path(tmp_path, encounter=encounter, party=party, cast=cast)
    table = Table(path)
    table.choose("anfall", seat="Ada")
    fight = table.engine.rules.spoken(table.state, table.state.current_node_id, "Ada")
    assert {one.id: one.pronouns for one in fight.things if one.pronouns} == {
        "bo": {"han", "honom"}, "vera": {"hon", "henne"}}


def test_what_the_model_takes_for_the_first_half_is_not_done_twice(tmp_path):
    line = "Jag snubblar bort från Ek och hugger vakten"
    table = _alone(tmp_path, [2, 2, 2], options=GOES_ON)
    _model(table, "attack", target="vakt")
    result = table.say(line, seat="Ada")
    assert _done(result) == "attack/varja/vakt" and result.next == []


@pytest.mark.parametrize(("action", "confidence", "slots", "misses"), [
    ("none", 0.9, {}, 0),
    ("attack", 0.2, {"target": "ek"}, 0),  # below the floor
    ("attack", 0.9, {"target": "bo"}, 1),  # nobody who can be struck
    ("sing", 0.9, {}, 1),
])
def test_an_answer_that_says_nothing_sure_does_nothing(tmp_path, action, confidence, slots, misses):
    table = _alone(tmp_path, [])
    _model(table, action, confidence, **slots)
    table.engine.intent_min_confidence = 0.5
    result = table.say(ODD, seat="Ada")
    assert result.effects == [] and result.resolution.action is None
    assert len(result.guard_events) == misses and _mode(table).seat == "ada"
    assert result.resolution.declined == ("attack/ek" if confidence < 0.5 else "")


HALF = FightConfidence(take=0.85, ask=0.6)
RIGHT = "Slå Ek med värjan, stämmer det?"


def _half_sure(tmp_path: Path, confidence: float = 0.7, **options) -> Table:
    """Ada on her turn, with a model that is half sure she hits Ek."""
    table = _alone(tmp_path, [2, 2, 2], **options)
    _model(table, "attack", confidence, target="ek")
    table.engine.intent_fight_confidence = HALF
    return table


@pytest.mark.parametrize(("confidence", "said", "done"), [
    (0.85, None, "attack/varja/ek"), (0.84, RIGHT, None), (0.6, RIGHT, None), (0.59, None, None)])
def test_a_line_the_model_is_half_sure_of_is_asked_about(tmp_path, confidence, said, done):
    table = _half_sure(tmp_path, confidence)
    table.engine.intent_min_confidence = 0.1  # only the fight's own limits count here
    result = table.say(ODD, seat="Ada")
    assert result.resolution.asked == (said or "")
    assert result.resolution.action is None if done is None else _done(result) == done
    assert result.resolution.declined == ("" if done else "attack/ek")
    assert _mode(table).round == (1 if done is None else 2)


def test_a_yes_runs_what_was_asked_about(tmp_path):
    table = _half_sure(tmp_path)
    table.say(ODD, seat="Ada")
    table.engine.intent_llm = None
    result = table.say("ja, gör det", seat="Ada")
    assert _done(result) == "attack/varja/ek" and _mode(table).round == 2


def test_a_no_leaves_it(tmp_path):
    table = _half_sure(tmp_path)
    table.say(ODD, seat="Ada")
    result = table.say("nej", seat="Ada")
    assert result.resolution.method == "no" and _mode(table).round == 1


@pytest.mark.parametrize(("line", "runs"), [(ODD, True), (ODD + "?", False)])
def test_the_same_again_is_a_yes_and_a_question_is_not(tmp_path, line, runs):
    table = _half_sure(tmp_path)
    table.say(ODD, seat="Ada")
    _model(table, "attack", 0.7, target="ek")
    result = table.say(line, seat="Ada")
    assert (result.resolution.action is not None) is runs
    assert result.resolution.asked == ("" if runs else RIGHT)


def test_another_line_is_read_as_its_own(tmp_path):
    table = _half_sure(tmp_path)
    table.say(ODD, seat="Ada")
    assert _done(table.say("jag springer ut på landgången", seat="Ada")) == "move/bro"
    table.engine.intent_llm = None
    assert table.say("ja", seat="Ada").resolution.action is None  # nothing waits for a yes


def test_the_rest_of_a_line_that_was_asked_about_is_played_after_the_yes(tmp_path):
    table = _alone(tmp_path, [2, 2, 2], options=GOES_ON)
    _model(table, "move", 0.7, to="bro")
    table.engine.intent_fight_confidence = HALF
    asked = table.say("Jag snubblar bort från Ek och hugger vakten", seat="Ada")
    assert asked.resolution.asked and asked.next == []
    result = table.say("ja", seat="Ada")
    assert _done(result) == "move/bro" and [one.text for one in result.next] == ["hugger vakten"]


# -- a player who gets nowhere ---------------------------------------------------

PATIENT = CLOSE + "patience: {menu_after: 2, pass_after: 4}\n"
NOWHERE = "Vad är det som låter så?"
LET_GO = "Vi går vidare så länge, Ada. Du får en ny chans nästa runda."


def test_a_player_who_gets_nowhere_hears_the_menu_and_then_the_turn_goes_on(tmp_path):
    table = _fight(tmp_path, [2] * 6, PATIENT)
    assert len(spoken(table.say(NOWHERE, seat="Ada"))) == 1
    menu = [text for _, text in spoken(table.say("jag slår Bo", seat="Ada"))]  # not possible
    assert menu[0] == NOT_NOW and menu[1].startswith("Ni kan: ") and len(menu) == 2
    assert len(spoken(table.say(NOWHERE, seat="Ada"))) == 1
    last = table.say("jag slår Bo", seat="Ada")
    assert spoken(last)[0] == ("Berättaren", LET_GO)
    assert (last.resolution.action.id, last.resolution.method) == ("pass_turn", "patience")
    assert _mode(table).seat == "bo"
    assert LET_GO not in "".join(turn.text for turn in table.state.dialog_history)


def test_what_the_player_does_begins_the_count_again(tmp_path):
    table = _fight(tmp_path, [2] * 6, PATIENT)
    table.say(NOWHERE, seat="Ada")
    table.say("jag går ut på landgången", seat="Ada")
    # Neither does what the others say count, nor a question which of them was meant.
    for _ in range(3):
        table.say("Akta dig!", seat="Bo")
    assert len(spoken(table.say(NOWHERE, seat="Ada"))) == 1


def test_a_question_which_one_neither_counts_nor_begins_again(tmp_path):
    table = _alone(tmp_path, [2] * 6, PATIENT)
    table.say(NOWHERE, seat="Ada")
    assert _asked(table.say("jag anfaller", seat="Ada")) == ASKED
    assert len(spoken(table.say(NOWHERE, seat="Ada"))) == 2  # the second line for nothing


def test_a_turn_that_went_on_by_itself_plays_the_same_from_the_journal(tmp_path):
    path = _path(tmp_path, encounter=PATIENT)
    journal = tmp_path / "kvall.jsonl"

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(journal))
    state = first.create_session(rng_seed=1)

    async def play() -> None:
        await first.process_turn(state.session_id, InputEvent.start())
        await first.process_turn(state.session_id, InputEvent(
            kind=InputKind.CHOOSE, action_id="anfall", seat="Ada"))
        seat = state.party[state.mode.seat].name
        for _ in range(4):
            await first.process_turn(state.session_id, InputEvent(
                kind=InputKind.SAY, text=NOWHERE, seat=seat))

    asyncio.run(play())
    records = read_journal(journal)
    assert records[-1].method == "patience" and records[-1].matched == "pass_turn"
    again = asyncio.run(replay_journal(engine(), records))
    assert again.mode == state.mode and [
        one.text for one in again.dialog_history] == [one.text for one in state.dialog_history]


@pytest.mark.parametrize(("patience", "why"), [
    ("{}", "needs menu_after, pass_after or both"),
    ("{menu_after: 3, pass_after: 3}", "menu_after has to be lower"),
    ("{menu_after: 0}", "greater than or equal to 1"),
])
def test_patience_that_makes_no_sense_stops_the_load(tmp_path, patience, why):
    path = _path(tmp_path, encounter=CLOSE + f"patience: {patience}\n")
    with pytest.raises(PackageError) as stopped:
        load_package(path)
    assert any(why in issue.message for issue in stopped.value.issues)


# -- the journal -----------------------------------------------------------------


@pytest.mark.parametrize(("party", "lines", "asked"), [
    (RAPIER, ["jag anfaller", "nej", "jag slår Bo", "jag anfaller", "Ek",
              "jag springer ut på landgången och slår honom igen"], {NOT_NOW, ASKED}),
    # One question after another, about the same line.
    (ALONE, ["jag anfaller", "nej", "jag anfaller", "Ek", "bågen",
             "jag anfaller, men inte för att döda", "vakten"],
     {ASKED, "Vad tar du, värjan eller bågen?"}),
])
def test_questions_and_halves_play_the_same_from_the_journal(tmp_path, party, lines, asked):
    path = _path(tmp_path, encounter=CLOSE, party=party + "  bo: {name: Bo, hp_max: 10}\n")
    journal = tmp_path / "kvall.jsonl"

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(journal))
    state = first.create_session(rng_seed=1)

    async def play() -> None:
        waiting = [InputEvent.start(), InputEvent(
            kind=InputKind.CHOOSE, action_id="anfall", seat="Ada")] + [
            InputEvent(kind=InputKind.SAY, text=text, seat="Ada") for text in lines] + [
            InputEvent(kind=InputKind.SAY, text="Akta dig!", seat="Bo")]
        while waiting:
            result = await first.process_turn(state.session_id, waiting.pop(0))
            waiting = [*result.next, *waiting]

    asyncio.run(play())
    records = read_journal(journal)
    assert {record.method for record in records} >= {"grammar", "choose", "no"}
    assert asked <= {record.asked for record in records}
    again = asyncio.run(replay_journal(engine(), records))
    assert again.mode == state.mode and [
        one.text for one in again.dialog_history] == [one.text for one in state.dialog_history]
