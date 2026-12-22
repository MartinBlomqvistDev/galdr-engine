"""A fighter's own numbers, which a game names in its ``rules.yaml``, and what is added to a roll.

Mana that is paid, armour that wears down and morale that runs out are each a
number with a name, limits and words. The narrator hears the words only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.core.state import GameState, HeldCondition
from galdr.expr.typecheck import Decl
from galdr.pkg.compiler import load_compiled, load_package, write_compiled
from galdr.pkg.expressions import PARAM_TYPES, RULE, Param
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import CheckArgs, OwnNumber
from galdr.rules.context import Frame, LiveContext
from galdr.rules.effects import set_number
from galdr.story import runner

from tests.small_game import Table
from tests.test_combat import BLOCKS, EFTER, FACES, ITEMS, PARTY, START, STRID, _menu, _told
from tests.test_encounters import _force
from tests.test_game_rules import HEAD, _game
from tests.test_playtest import _run
from tests.test_prove_encounters import _proved

# Mana lasts, and nobody has more than what was there at the start.
MANA = HEAD + """\
numbers:
  mana:
    name: mana
    start: "2 + mod(self, 'dexterity')"
    max: start
    lasting: true
    words:
      - {at_least: 2, word: vid god kraft}
      - {at_least: 0, word: tömd på kraft}
menus:
  combat_actions: [attack, blixt, pass_turn]
actions:
  blixt:
    label: "Kasta en blixt mot {{ slot.target }}"
    examples: ["jag kastar en blixt mot {{ slot.target }}"]
    narration: "Rollpersonen kastar en blixt mot {{ slot.target }}."
    slots:
      target: {from: combatants, where: target.side != current.side and not target.out}
    cost: {action: 1, mana: 3}
    do:
      - call: {rule: take_damage, with: {target: target, amount: 2, crit: false, nonlethal: false}}
"""
# What the armour takes is gone from it, and the rest of the blow goes through.
ARMOUR = HEAD + """\
numbers:
  skydd: {name: skydd, max: 10}
rules:
  apply_damage:
    params: {target: actor, amount: int, type: damage_type, crit: bool, nonlethal: bool}
    do:
      - call: {rule: take_damage, with: {target: target, amount: "max(0, amount - target.numbers.skydd)", crit: crit, nonlethal: nonlethal}}
      - set: {target.numbers.skydd: target.numbers.skydd - amount}
"""
# Whoever has lost heart is out of the fight.
MORALE = HEAD + """\
numbers:
  mod:
    name: mod
    start: 3
    words: [{at_least: 2, word: beslutsam}, {at_least: 1, word: skakad}, {at_least: 0, word: knäckt}]
actor:
  derived:
    out: {type: bool, expr: "self.hp == 0 or has(self, 'dead') or self.numbers.mod == 0"}
menus:
  combat_actions: [attack, hota, pass_turn]
actions:
  hota:
    label: "Hota {{ slot.target }}"
    examples: ["jag hotar {{ slot.target }}"]
    narration: "Rollpersonen hotar {{ slot.target }}."
    slots:
      target: {from: combatants, where: target.side != current.side and not target.out}
    cost: {action: 1}
    do:
      - set: {target.numbers.mod: target.numbers.mod - 2}
"""


def _fight(path: Path, faces: list[int]) -> Table:
    table = Table(path)
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _live(state: GameState, table: Table) -> LiveContext:
    ctx = table.engine.rules.context(state, state.current_node_id, speaker="ada")
    ctx.run = lambda effects, *rest: pytest.fail("no effect runs here")
    return ctx


def _number(table: Table, ident: str, name: str) -> int:
    return _live(table.state, table).number(ident, name)


def _refused(path: Path) -> list[str]:
    with pytest.raises(PackageError) as stopped:
        load_package(path)
    return [issue.message for issue in stopped.value.issues]


# -- numbers ------------------------------------------------------------------------


def test_a_number_begins_as_the_file_says_or_as_its_start_works_out(tmp_path):
    table = _fight(_game(tmp_path, MANA, party=PARTY.replace(
        "{name: Bo,", "{name: Bo, numbers: {mana: 7},"), blocks=BLOCKS.replace(
        "ac: 13,", "ac: 13, numbers: {mana: 1},")), [])
    # Ada's Dexterity is 14, and 2 + 2 is 4.
    assert [_number(table, one, "mana") for one in ("ada", "bo", "vakt")] == [4, 7, 1]
    assert table.state.party["ada"].numbers == {} and table.state.mode.combatants["ada"].numbers == {}


def test_an_action_costs_a_number_and_is_offered_only_to_who_can_pay(tmp_path):
    table = _fight(_game(tmp_path, MANA), [])
    assert "blixt/vakt" in _menu(table)
    result = table.choose("blixt/vakt", text="jag kastar en blixt", seat="Ada")
    assert result.effects == ["Ada: mana 1", "vakten förlorade 2 HP (nu: 5)"]
    # Bo has 2, which is less than the 3 it takes.
    assert table.state.mode.seat == "bo" and "blixt/vakt" not in _menu(table)
    table.choose("pass_turn", seat="Bo")
    assert table.state.mode.seat == "ada" and "blixt/vakt" not in _menu(table)


def test_the_narrator_hears_the_word_when_it_changes_and_never_the_number(tmp_path):
    table = _fight(_game(tmp_path, MORALE), [])
    table.choose("hota/vakt", text="jag hotar honom", seat="Ada")
    told = _told(table)
    assert "Vakten är nu skakad." in told and not any(char.isdigit() for char in told)
    ctx = _live(table.state, table)
    set_number(ctx, "vakt", "mod", 5)
    set_number(ctx, "vakt", "mod", 4)
    # From 5 to 4 the guard is as resolute as before.
    assert ctx.output.facts == ["Vakten är nu beslutsam."]
    assert [event.slots["now"] for event in ctx.output.events] == [5, 4]


def test_a_number_stays_within_its_limits(tmp_path):
    ctx = _live((table := _fight(_game(tmp_path, MANA), [])).state, table)
    for value, now in ((99, 4), (-5, 0)):
        set_number(ctx, "ada", "mana", value)
        assert ctx.number("ada", "mana") == now
    ctx = _live((table := _fight(_game(tmp_path / "b", ARMOUR), [])).state, table)
    set_number(ctx, "ada", "skydd", 99)
    assert ctx.number("ada", "skydd") == 10


def test_armour_takes_what_it_can_and_wears_down(tmp_path):
    table = _fight(_game(tmp_path, ARMOUR, blocks=BLOCKS.replace(
        "ac: 13,", "ac: 13, numbers: {skydd: 4},")), [19, 1, 19, 4])
    # 1 + 2 is 3, and the armour holds. Then 4 + 2 is 6, and 1 is left to take of it.
    first = table.choose("attack/varja/vakt", seat="Ada")
    assert first.effects[1:] == ["vakten tog ingen skada", "vakten: skydd 1"]
    table.choose("pass_turn", seat="Bo")
    table.choose("attack/varja/vakt", seat="Ada")
    assert _number(table, "vakt", "skydd") == 0
    assert table.engine.rules.book.creatures.hp(table.state, "vakt") == 7 - 5


def test_whoever_loses_heart_is_out_and_the_fight_is_won(tmp_path):
    table = _fight(_game(tmp_path, MORALE), [])
    table.choose("hota/vakt", seat="Ada")
    table.choose("hota/vakt", seat="Bo")
    assert table.state.mode is None and table.state.narrative_flags.flags["slut"] is True


def test_a_tactics_table_and_the_clock_read_a_number_and_change_it(tmp_path):
    path = _game(tmp_path, MORALE,
                 encounter=STRID.replace("max_rounds: 4", """\
max_rounds: 4
clock:
  on_round_start:
    - for_each:
        in: enemies
        as: en
        do:
          - spend: {target: en, resource: mod}
    - if: "any(en in enemies: en.numbers.mod == 1)"
      then: [{exit: timeout}]"""),
                 blocks=BLOCKS.replace("initiative: {fixed: 5}",
                                       "initiative: {fixed: 5}, tactics: radd, items: [varja]"))
    (path / "content" / "tactics.yaml").write_text("""\
schema: galdr/tactics@2
radd:
  rows:
    - when: current.numbers.mod == 2
      do: [{action: pass_turn}]
    - target: {pick: any}
      do: [{action: attack, item: varja}]
""", encoding="utf-8")
    table = _fight(path, [])
    assert _number(table, "vakt", "mod") == 2
    table.choose("pass_turn", seat="Ada")
    # The guard would have struck, and rolled for it, with more left in him.
    result = table.choose("pass_turn", seat="Bo")
    assert table.state.mode is None and result.rolls == []


def test_an_opponent_does_by_its_table_what_it_can_still_pay_for(tmp_path):
    path = _game(tmp_path, MANA.replace("menus:\n", """\
menus:
  npc_actions: [attack, multiattack, subdue, move, withdraw, dodge, blixt, pass_turn]
"""), blocks=BLOCKS.replace("initiative: {fixed: 5}", (
        "initiative: {fixed: 5}, tactics: tro, items: [varja], numbers: {mana: 3}")))
    (path / "content" / "tactics.yaml").write_text("""\
schema: galdr/tactics@2
tro:
  rows:
    - target: {pick: any}
      do: [{action: blixt}, {action: attack, item: varja}]
""", encoding="utf-8")
    # The one it turns to is drawn each time, and the second time it rolls to hit.
    table = _fight(path, [1, 2, 1])
    table.choose("pass_turn", seat="Ada")
    assert table.choose("pass_turn", seat="Bo").effects == ["vakten: mana 0", "Ada förlorade 2 HP (nu: 8)"]
    table.choose("pass_turn", seat="Ada")
    assert table.choose("pass_turn", seat="Bo").effects == ["vakten missade Bo med värjan"]


# -- numbers that last ----------------------------------------------------------------


REST = EFTER + """\
  - id: vila
    label: Vila
    do: [{restore: {target: speaker, resource: mana, amount: 2}}]
  - id: sov
    label: Sova
    do: [{restore: {target: ada, resource: mana}}]
"""


def test_a_lasting_number_is_left_in_the_next_fight_and_a_rest_gives_it_back(tmp_path):
    path = _game(tmp_path, MANA, efter=REST, blocks=BLOCKS.replace("hp: {fixed: 7}", "hp: {fixed: 2}"))
    table = _fight(path, [])
    table.choose("blixt/vakt", seat="Ada")
    assert table.state.mode is None and table.state.party["ada"].numbers == {"mana": 1}
    # The session as it is saved and loaded has it too.
    again = GameState.model_validate_json(table.state.model_dump_json())
    assert again.party["ada"].numbers == {"mana": 1}
    assert table.choose("vila", seat="Ada").effects == ["Ada: mana 3"]
    assert table.choose("sov", seat="Bo").effects == ["Ada: mana 4"]
    assert table.choose("sov", seat="Bo").effects == []
    _force(table.engine, list(FACES))
    set_number(_live(table.state, table), "ada", "mana", 0)
    table.choose("igen", seat="Ada")
    assert _number(table, "ada", "mana") == 0
    # The guard is another one, and begins again.
    assert _number(table, "vakt", "mana") == 2


def test_a_number_that_does_not_last_begins_again(tmp_path):
    path = _game(tmp_path, MANA.replace("    lasting: true\n", ""),
                 blocks=BLOCKS.replace("hp: {fixed: 7}", "hp: {fixed: 2}"))
    table = _fight(path, [])
    table.choose("blixt/vakt", seat="Ada")
    assert table.state.party["ada"].numbers == {}
    _force(table.engine, list(FACES))
    table.choose("igen", seat="Ada")
    assert _number(table, "ada", "mana") == 4


def test_a_rule_spends_and_gives_back_a_number_as_it_does_a_part_of_the_turn(tmp_path):
    rules = MANA.replace("""\
      - call: {rule: take_damage""", """\
      - spend: {target: target, resource: mana}
      - restore: {target: current, resource: mana}
      - call: {rule: take_damage""")
    table = _fight(_game(tmp_path, rules), [])
    table.choose("blixt/vakt", seat="Ada")
    assert (_number(table, "vakt", "mana"), _number(table, "ada", "mana")) == (1, 4)


# -- what validation stops -------------------------------------------------------------


@pytest.mark.parametrize("old,new,said", [
    ("  mana:\n    name", "  action:\n    name", "an action can cost action already"),
    ("2 + mod(self, 'dexterity')", "self.hp", "hp"),
    ("2 + mod(self, 'dexterity')", "if has(self, 'prone') then 1 else 2",
     "has can change in an encounter"),
    ("2 + mod(self, 'dexterity')", "mode.round", "mode"),
    ("mana: 3}", "manna: 3}", "the part of a turn or number 'manna' does not exist"),
    ("    max: start\n", "    max: 2\n", "the action costs 3 of mana, and there is never more than 2"),
    ("at_least: 0", "at_least: 1", "the words fall"),
])
def test_a_number_that_cannot_be_is_stopped_with_the_reason(tmp_path, old, new, said):
    assert old in MANA
    assert any(said in message for message in _refused(_game(tmp_path, MANA.replace(old, new))))


def test_what_someone_begins_with_names_a_number_within_its_limits(tmp_path):
    said = _refused(_game(tmp_path, ARMOUR, party=PARTY.replace(
        "{name: Bo,", "{name: Bo, numbers: {skyd: 1},"), blocks=BLOCKS.replace(
        "ac: 13,", "ac: 13, numbers: {skydd: 11},")))
    assert "the number 'skyd' does not exist." in said
    assert "skydd 11 is outside 0 to 10." in said


def test_a_number_nothing_uses_is_stopped(tmp_path):
    said = _refused(_game(tmp_path, HEAD + "numbers: {mana: {name: mana}}\n"))
    assert any("no number 'mana' to replace, and nothing in the game uses one" in one for one in said)


def test_a_number_that_is_only_set_is_used(tmp_path):
    # The words tell the narrator of it, though no rule reads it.
    load_package(_game(tmp_path, MORALE.partition("actor:")[0] + "menus:" + MORALE.partition(
        "menus:")[2].replace("target.numbers.mod - 2", "1")))


@pytest.mark.parametrize("start,said", [
    ("self.hp_max // 2", ""),
    ("max(1, self.hp_max % -3)", ""),
    ("self.hp_max // mod(self, 'dexterity')", "'//' only with a number other than 0"),
    ("self.hp_max // 0", "'//' only with a number other than 0"),
    ("self.hp_max % (1 - 1)", "'%' only with a number other than 0"),
    ("clamp(self.hp_max, 1, 4)", "max and min and not clamp"),
    ("2 + mod('bo', 'dexterity')", "mod only of self"),
])
def test_what_a_number_begins_with_always_has_a_value(tmp_path, start, said):
    path = _game(tmp_path, MANA.replace("2 + mod(self, 'dexterity')", start))
    if not said:
        load_package(path)
    else:
        assert any(said in message for message in _refused(path)), _refused(path)


@pytest.mark.parametrize("effect,said", [
    ("{restore: {target: ada, resource: action}}", "one of the lasting numbers"),
    ("{restore: {target: ada}}", "one of the lasting numbers"),
    ("{restore: {target: vakt, resource: mana}}", "neither speaker nor a player character"),
    ("{restore: {target: ada, resource: mana, amount: 0}}", "an amount is at least 1"),
])
def test_a_scene_gives_back_only_a_lasting_number_of_a_player_character(tmp_path, effect, said):
    path = _game(tmp_path, MANA, efter=EFTER + f"  - {{id: vila, label: Vila, do: [{effect}]}}\n")
    with pytest.raises(PackageError) as stopped:
        Table(path)
    assert any(said in issue.message for issue in stopped.value.issues)


def test_a_scene_does_not_read_a_number(tmp_path):
    said = _refused(_game(tmp_path, MANA, efter=EFTER + (
        "  - {id: vila, label: Vila, available_when: speaker.numbers.mana > 0}\n")))
    assert any("numbers" in message for message in said)


def test_the_words_and_the_limits_of_a_number_hold_together():
    assert OwnNumber(name="mod", max="start").holds(99)
    assert OwnNumber(name="mod", min=-3, max=3).limits == "outside -3 to 3"
    with pytest.raises(ValueError, match="max is above min"):
        OwnNumber(name="mod", max=0)


# -- what is added to a roll -----------------------------------------------------------


BLESSED = HEAD + """\
conditions:
  valsignad:
    word: välsignad
    levels: {max: 3}
    ac: 1
    modifiers:
      - {rolls: [attack_roll], gives: bonus, amount: 2}
  blottad:
    word: blottad
    ac: -4
    modifiers:
      - {rolls: [attack_roll], gives: bonus, amount: 3, seen: against_self}
menus:
  combat_actions: [attack, be, blotta, pass_turn]
actions:
  be:
    label: Be
    examples: [jag ber]
    narration: Rollpersonen ber.
    do: [{apply: {target: current, condition: valsignad}}]
  blotta:
    label: "Blotta {{ slot.target }}"
    examples: ["jag blottar {{ slot.target }}"]
    narration: "Rollpersonen blottar {{ slot.target }}."
    slots: {target: {from: enemies}}
    do: [{apply: {target: target, condition: blottad}}]
"""


def _hit(table: Table, **more: object) -> object:
    """The modifier and the armour class of a blow from Ada, and what the odds were."""
    ctx = _live(table.state, table)
    _force(table.engine, [10])
    ctx.output.checks.clear()
    result = ctx.check(CheckArgs.model_validate({
        "name": "hit", "use": "attack_roll", "by": "'ada'", "target": "'vakt'",
        "weapon": "'varja'", **more}), Frame(RULE))
    return result.modifier, result.dc, result.odds_permille


def test_a_condition_adds_to_a_roll_and_to_the_armour_class_for_each_level(tmp_path):
    table = _fight(_game(tmp_path, BLESSED, options="turn_ends_with_action: false"), [])
    assert _hit(table) == (4, 13, 600)
    table.choose("be", seat="Ada")
    table.choose("be", seat="Ada")
    assert _hit(table) == (4 + 2 * 2, 13, 800)
    assert _live(table.state, table).field("actor", "ada", "ac") == 12 + 2
    # Whoever is laid open is easier to hit in both ways.
    table.choose("blotta/vakt", seat="Ada")
    assert _hit(table) == (8 + 3, 13 - 4, 950)


def test_a_condition_given_by_two_counts_once_at_the_highest_level(tmp_path):
    table = _fight(_game(tmp_path, BLESSED, options="turn_ends_with_action: false"), [])
    ctx = _live(table.state, table)
    table.state.mode.combatants["ada"].conditions += [
        HeldCondition(id="valsignad", levels=2, source="ada"),
        HeldCondition(id="valsignad", levels=1, source="bo")]
    assert _hit(table)[0] == 4 + 2 * 2
    assert ctx.field("actor", "ada", "ac") == 12 + 2


def test_a_weapon_adds_to_the_attack_and_to_the_damage(tmp_path):
    sharp = ITEMS.replace("damage: 1d8,", "damage: 1d8, attack_bonus: 1, damage_bonus: 2,")
    table = _fight(_game(tmp_path, items=sharp), [8, 1])
    result = table.choose("attack/varja/vakt", seat="Ada")
    # 8 + 4 + 1 is 13, the guard's armour class, and 1 + 2 + 2 is 5.
    assert result.effects == ["Ada träffade vakten med värjan", "vakten förlorade 5 HP (nu: 2)"]
    said = _refused(_game(tmp_path / "b", items=ITEMS.replace(
        "kind: device\n", "kind: device\n  attack_bonus: 1\n")))
    assert any("only a weapon has" in message for message in said)


def test_a_rule_adds_a_number_to_its_check(tmp_path):
    table = _fight(_game(tmp_path, ARMOUR.replace("name: skydd,", "name: skydd, start: 3,")), [])
    assert _hit(table, plus=2)[0] == 6
    # What an armour takes from the blow can as well be a number of the target's.
    ctx = _live(table.state, table)
    frame = Frame(RULE).bind(Param("den", Decl(type=PARAM_TYPES["actor"])), "vakt")
    _force(table.engine, [10])
    result = ctx.check(CheckArgs.model_validate({
        "name": "hit", "use": "attack_roll", "by": "'ada'", "target": "den",
        "weapon": "'varja'", "plus": "0 - den.numbers.skydd"}), frame)
    assert result.modifier == 4 - 3


def test_a_plus_belongs_to_a_rule_and_a_bonus_has_an_amount(tmp_path):
    said = _refused(_game(tmp_path, start=START.replace("skill: athletics, dc: 12}",
                                                        "skill: athletics, dc: 12, plus: 1}")))
    assert any("plus" in message for message in said)
    said = _refused(_game(tmp_path / "b", BLESSED.replace("bonus, amount: 2", "bonus")))
    assert any("a bonus has an amount other than 0" in message for message in said)


# -- what the narrator is told of an own rule and an own action ---------------------------


SHOVE = HEAD + """\
menus:
  combat_actions: [attack, knuffa, pass_turn]
  npc_actions: [attack, multiattack, subdue, move, withdraw, dodge, knuffa, pass_turn]
actions:
  knuffa:
    label: "Knuffa {{ slot.target }}"
    examples: ["jag knuffar {{ slot.target }}"]
    narration: "Rollpersonen knuffar {{ slot.target }}."
    slots:
      target: {from: combatants, where: target.side != current.side and not target.out}
    cost: {action: 1}
    do:
      - check: {name: knuff, use: ability_check, by: current, ability: strength, dc: 15}
      - if: knuff.success
        then:
          - check: {name: emot, use: saving_throw, by: target, ability: strength, dc: 15}
          - if: not emot.success
            then: [{apply: {target: target, condition: prone}}]
"""


@pytest.mark.parametrize("faces,said", [
    ([2], ["Ada misslyckas."]),
    ([19, 19], ["Ada lyckas.", "Vakten står emot."]),
    ([19, 2], ["Ada lyckas.", "Vakten står inte emot.", "Vakten är nu på marken."]),
])
def test_the_narrator_is_told_how_a_roll_in_a_rule_went(tmp_path, faces, said):
    table = _fight(_game(tmp_path, SHOVE), faces)
    table.choose("knuffa/vakt", text="jag knuffar honom", seat="Ada")
    told = _told(table)
    places = [told.index(one) for one in said]
    assert places == sorted(places) and "inget slag behövdes" not in told
    assert ("lyckas" in told) == any("lyckas" in one for one in said)


@pytest.mark.parametrize("words,said", [
    ("", "Vakten gör så här: Knuffa Ada."),
    ('    told: "{{ slot.name }} sätter axeln i {{ slot.target }}."\n',
     "Vakten sätter axeln i Ada."),
])
def test_the_narrator_is_told_what_an_opponent_does_in_the_games_words(tmp_path, words, said):
    path = _game(tmp_path, SHOVE.replace('    slots:\n', words + '    slots:\n'), blocks=BLOCKS.replace(
        "initiative: {fixed: 5}", "initiative: {fixed: 5}, tactics: buffel"))
    (path / "content" / "tactics.yaml").write_text("""\
schema: galdr/tactics@2
buffel:
  rows:
    - target: {pick: lowest_hp}
      do: [{action: knuffa}]
""", encoding="utf-8")
    table = _fight(path, [1, 2])
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    told = _told(table)
    assert said.replace("Ada", "Bo") in told or said in told
    assert told.index("Vakten ") < told.index("Vakten misslyckas.")


def test_words_for_what_others_do_go_with_an_own_label_and_name_its_slots(tmp_path):
    said = _refused(_game(tmp_path, SHOVE.replace(
        "    slots:\n", '    told: "{{ slot.name }} knuffar {{ slot.den }}."\n    slots:\n')))
    assert any("den" in message for message in said)
    said = _refused(_game(tmp_path / "b", HEAD + (
        "actions:\n  dodge:\n    told: Någon duckar.\n    do: [{apply: {target: current, "
        "condition: dodging}}]\n")))
    assert any("told goes with a label" in message for message in said)


# -- the prover and the compiled package -------------------------------------------------


@pytest.mark.parametrize("amount,dc,tier", [(5, 22, "pass"), (-5, 1, "fail")])
def test_a_tier_only_a_bonus_gives_is_no_proof_that_it_never_comes(tmp_path, amount, dc, tier):
    rules = HEAD + f"""\
conditions:
  valsignad:
    word: välsignad
    modifiers:
      - {{rolls: [ability_check], gives: bonus, amount: {amount}}}
menus:
  combat_actions: [attack, be, pass_turn]
actions:
  be:
    label: Be
    examples: [jag ber]
    narration: Rollpersonen ber.
    do: [{{apply: {{target: current, condition: valsignad}}}}]
"""
    other = {"pass": "fail", "fail": "pass"}[tier]
    path = _game(tmp_path, rules, encounter=STRID.replace(
        "victory: {goto: kvall1/efter, do: [{set: {flag.slut: true}}]}",
        "victory: {goto: kvall1/efter}") + f"""\
  flykt: {{goto: kvall1/efter, do: [{{set: {{flag.slut: true}}}}]}}
extra_actions:
  - id: rok
    label: Försvinna i rök
    examples: [jag försvinner i rök]
    narration: Rollpersonen försvinner i rök.
    cost: {{action: 1}}
    check: {{use: ability_check, ability: strength, dc: {dc}}}
    outcomes: {{{tier}: [{{exit: flykt}}], {other}: []}}
""")
    # Without the bonus Ada's Strength, 10, gives the other tier whatever the die shows.
    _, found, _ = _proved(path, runs=0, proofs="never: [flag.slut]\n")
    assert [proof.status for proof in found.proofs] == ["open"]


def test_a_playthrough_checks_what_someone_has_of_a_number(tmp_path):
    path = _game(tmp_path, MANA)
    (path / "tests" / "playthroughs").mkdir(parents=True)
    kvall = path / "tests" / "playthroughs" / "kvallen.yaml"

    def problems(held: str, first: str = "{ada: {mana: 4}}") -> list[str]:
        kvall.write_text(f"""\
schema: galdr/playthrough@2
seed: 3
players: 2
steps:
  - {{say: anfall, force: {{faces: [18, 10]}}, expect: {{numbers: {first}}}}}
  - {{say: jag kastar en blixt mot vakten, expect: {{action: blixt/vakt, numbers: {held}}}}}
""", encoding="utf-8")
        return _run(path).plays[0].problems

    assert problems("{ada: {mana: 1}, vakt: {mana: 2}}") == []
    assert problems("{ada: {mana: 2}}") == [
        "step 2 (jag kastar en blixt mot vakten): ada has 1 of mana, not 2"]
    for held, said in (("{ada: {manna: 1}}", "the number 'manna'"),
                       ("{eda: {mana: 1}}", "the actor 'eda'")):
        with pytest.raises(PackageError, match=said):
            problems(held)


@pytest.mark.parametrize("needs", ["cost: {action: 1, mana: 4}",
                                   "available_when: current.numbers.mana <= 1"])
def test_the_walk_takes_an_own_action_that_waits_for_a_number(tmp_path, needs):
    path = _game(tmp_path, MANA, encounter=STRID + f"""\
  flykt: {{goto: kvall1/efter}}
extra_actions:
  - id: rok
    label: Försvinna i rök
    examples: [jag försvinner i rök]
    narration: Rollpersonen försvinner i rök.
    {needs}
    do: [{{exit: flykt}}]
""")
    seen, found, played = _proved(path, runs=6)
    assert ("encounters/strid", "rok") in seen.taken
    assert not [one for one in found.findings if one.level == "error"] and played is not None


def test_a_compiled_package_keeps_the_numbers(tmp_path):
    path = _game(tmp_path, MANA)
    built = load_package(path).package
    assert load_compiled(write_compiled(built, path / "build")) == built
    # A party that names none is compiled as it was before there were any.
    assert "numbers" not in built.model_dump(mode="json", exclude_none=True)["party"]["pcs"]["bo"]


def test_a_saved_fight_goes_on_when_the_game_has_got_a_number_since(tmp_path):
    table = _fight(_game(tmp_path, MORALE), [])
    fight = table.state.mode
    fight.combatants["vakt"].numbers = {"borttaget": 3}
    assert runner.lost(table.engine.rules.book, table.state) == ""
    assert _number(table, "vakt", "mod") == 3
