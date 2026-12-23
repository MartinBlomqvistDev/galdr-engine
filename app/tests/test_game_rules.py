"""How a game sets its own fights: the ruleset's options, and a ``rules.yaml`` of the game's own."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from galdr.pkg.compiler import load_compiled, load_package, write_compiled
from galdr.pkg.lang import load_lang, with_rule_words
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import GameRulesFile
from galdr.prove.playtest import check_ruleset, run_tests
from galdr.prove.table import open_table
from galdr.rules.modes import rule_issues
from galdr.rules.rulesets import RULESET_ROOT, Ruleset, game_ruleset, load_ruleset

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, FACES, ITEMS, STRID, _menu, _path, _told
from tests.test_encounter_clock import (
    AFTER,
    CLOCK,
    LEVER,
    ONCE,
    STATE,
    VERA,
    _ends,
    _proved,
    _status,
    _value,
    _with,
)
from tests.test_encounters import _force
from tests.test_zones import ALONE, ARMED, YARD, ZONED

HEAD = "schema: galdr/game_rules@1\n"
# The guard within reach of a sword.
NEAR = ZONED.replace("zone: bro}", "zone: kaj}")
# An action, a condition and a rule that the ruleset does not have.
RUSH = HEAD + """\
conditions:
  uppjagad:
    word: uppjagad
    modifiers:
      - {rolls: [attack_roll], gives: advantage}
menus:
  combat_actions: [attack, rusa, move, pass_turn]
actions:
  rusa:
    label: "Rusa mot {{ slot.target }}"
    examples: ["jag rusar mot {{ slot.target }}"]
    narration: "Rollpersonen rusar vrålande mot {{ slot.target }}."
    slots:
      target: {from: combatants, where: target.side != current.side and not target.out}
    cost: {action: 1}
    do:
      - call: {rule: jaga_upp, with: {who: current}}
rules:
  jaga_upp:
    params: {who: actor}
    do:
      - apply: {target: who, condition: uppjagad}
"""
# A blow that hits does 3, whatever it is dealt with, and one that misses does 1.
FLAT = HEAD + """\
rules:
  attack:
    params: {attacker: actor, target: actor, weapon: item, nonlethal: bool}
    do:
      - check: {name: hit, use: attack_roll, by: attacker, target: target, weapon: weapon}
      - call:
          rule: apply_damage
          with: {target: target, amount: "if hit.success then 3 else 1", type: weapon.damage_type, crit: false, nonlethal: nonlethal}
"""


def _game(tmp_path: Path, rules: str = "", **files: str) -> Path:
    """The combat tests' game with a ``rules.yaml`` of its own."""
    path = _path(tmp_path, **files)
    if rules:
        (path / "rules.yaml").write_text(rules, encoding="utf-8")
    return path


def _fight(path: Path, faces: list[int]) -> Table:
    table = Table(path)
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _seat(table: Table) -> str:
    assert table.state.mode is not None
    return table.state.mode.seat


def _refused(tmp_path: Path, rules: str, **files: str) -> list[str]:
    with pytest.raises(PackageError) as stopped:
        load_package(_game(tmp_path, rules, **files))
    return [f"{issue.file}: {issue.message}" for issue in stopped.value.issues]


# -- the ruleset's options -----------------------------------------------------------


def test_a_turn_ends_with_the_action_unless_the_game_says_otherwise(tmp_path):
    shot = "attack/bage/vakt"
    table = _fight(_game(tmp_path / "a", encounter=ZONED), [3])
    table.choose(shot, seat="Ada")
    assert _seat(table) == "bo"

    table = _fight(_game(tmp_path / "b", encounter=ZONED,
                         options="turn_ends_with_action: false"), [3])
    table.choose(shot, seat="Ada")
    # The action is taken, and what is left is to go somewhere or to stop.
    assert _seat(table) == "ada" and _menu(table) == ["move/bro", "pass_turn"]
    table.choose("move/bro", seat="Ada")
    assert _seat(table) == "bo"


def test_a_player_can_stop_when_there_is_only_a_move_left(tmp_path):
    table = _fight(_game(tmp_path, encounter=ZONED, options="turn_ends_with_action: false"), [3])
    table.choose("attack/bage/vakt", seat="Ada")
    table.choose("pass_turn", seat="Ada")
    assert _seat(table) == "bo"
    # And at once, with both left.
    table.choose("pass_turn", seat="Bo")
    assert _seat(table) == "ada" and "attack/bage/vakt" in _menu(table)


def test_a_fight_without_zones_goes_by_actions_whatever_the_game_says(tmp_path):
    table = _fight(_game(tmp_path, options="turn_ends_with_action: false"), [3])
    table.choose("attack/varja/vakt", seat="Ada")
    assert _seat(table) == "bo"


@pytest.mark.parametrize(("there", "faces"), [(True, [3, 18, 5]), (False, [3])])
def test_a_game_can_leave_out_opportunity_attacks(tmp_path, there, faces):
    close = ZONED.replace("{ref: vakt, zone: bro}", "{ref: vakt, zone: kaj}")
    game = _game(tmp_path, encounter=close, blocks=ARMED,
                 options=f"turn_ends_with_action: false, opportunity_attacks: {str(there).lower()}")
    table = _fight(game, faces)
    table.choose("attack/varja/vakt", seat="Ada")
    before = table.state.pc("ada").hp
    assert "withdraw/bro" not in _menu(table)  # it costs the action, which is spent
    table.choose("move/bro", seat="Ada")
    assert (table.state.pc("ada").hp < before) is there
    # Bo has not struck, so nobody holds him; the guard is in melee with Ada alone.
    assert not [one for one in _menu(table) if one.startswith("withdraw")]


def test_nobody_has_to_withdraw_where_there_are_no_opportunity_attacks(tmp_path):
    close = ZONED.replace("{ref: vakt, zone: bro}", "{ref: vakt, zone: kaj}")
    menus = []
    for name, options in (("a", ""), ("b", "opportunity_attacks: false")):
        table = _fight(_game(tmp_path / name, encounter=close, blocks=ARMED, options=options),
                       [3])
        table.choose("attack/varja/vakt", seat="Ada")
        _force(table.engine, [1, 3])  # the guard strikes at one of the two, and misses
        table.choose("pass_turn", seat="Bo")
        menus.append([one for one in _menu(table) if one.startswith("withdraw")])
    assert menus == [["withdraw/bro"], []]


# -- what a game adds ----------------------------------------------------------------


def test_a_game_adds_an_action_a_condition_and_a_rule(tmp_path):
    table = _fight(_game(tmp_path, RUSH), [])
    assert _menu(table) == ["attack/varja/vakt", "attack/bage/vakt", "rusa/vakt", "pass_turn"]
    result = table.say("jag rusar mot vakten", seat="Ada")
    assert result.resolution.action.id == "rusa/vakt"
    assert "Rollpersonen rusar vrålande mot vakten." in _told(table)
    assert "Ada är nu uppjagad." in _told(table)
    ada = table.state.mode.combatants["ada"]
    assert [held.id for held in ada.conditions] == ["uppjagad"]
    # Her next blow is rolled twice.
    table.choose("pass_turn", seat="Bo")
    _force(table.engine, [2, 17, 5])
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert result.left == [("strid", "victory")]


def test_what_a_game_leaves_alone_stays_as_the_ruleset_has_it(tmp_path):
    ruleset = game_ruleset(load_package(_game(tmp_path, RUSH)).package)
    base = load_ruleset("srd521@1.0.0")
    assert {name for name in ruleset.rules if ruleset.rules[name] is not base.rules.get(name)} \
        == {"jaga_upp"}
    assert ruleset.menus["npc_actions"] == base.menus["npc_actions"]
    assert "jaga_upp" not in base.rules and "uppjagad" not in base.conditions
    # Its own cases are still those of the ruleset itself.
    assert not check_ruleset(ruleset).problems


# -- what a game puts in place of the ruleset's ----------------------------------------


@pytest.mark.parametrize(("face", "left"), [(18, 4), (3, 6)])
def test_a_game_puts_a_rule_in_place_of_the_rulesets(tmp_path, face, left):
    table = _fight(_game(tmp_path, FLAT), [face])
    table.choose("attack/varja/vakt", seat="Ada")
    assert table.state.mode.combatants["vakt"].hp == left


def test_a_game_sets_what_a_turn_holds(tmp_path):
    table = _fight(_game(tmp_path, HEAD + "actor: {budget: {action: 2}}\n"), [3, 3])
    table.choose("attack/varja/vakt", seat="Ada")
    assert _seat(table) == "ada"
    table.choose("attack/varja/vakt", seat="Ada")
    assert _seat(table) == "bo"


# A second, smaller thing to do each turn, beside the action.
BONUS = HEAD + """\
actor:
  budget: {bonus: 1}
  derived:
    can_go_on: {type: bool, expr: "self.can_act and (self.budget.action > 0 or self.budget.bonus > 0)"}
menus:
  combat_actions: [attack, ducka, pass_turn]
actions:
  ducka:
    label: Ducka
    examples: [jag duckar]
    narration: Rollpersonen duckar.
    cost: {bonus: 1}
    do: [{apply: {target: current, condition: dodging, until: turn_start}}]
"""


def test_a_game_adds_a_part_of_the_turn(tmp_path):
    table = _fight(_game(tmp_path, BONUS), [3, 3, 3])
    table.choose("attack/varja/vakt", seat="Ada")
    assert _seat(table) == "ada" and _menu(table) == ["ducka", "pass_turn"]
    table.choose("ducka", seat="Ada")
    assert _seat(table) == "bo"
    # Whoever stands over does so with all of the turn, and has it back the next.
    table.choose("pass_turn", seat="Bo")
    assert _seat(table) == "ada" and table.state.mode.round == 2
    table.choose("attack/varja/vakt", seat="Ada")
    assert "ducka" in _menu(table)


def test_a_rule_reads_how_things_were_before_it_set_anything(tmp_path):
    # Written with the longer first, and read back by the alphabet.
    rules = FLAT + """\
  byt:
    params: {who: actor}
    do: [{set: {who.initiative: who.hp, who.hp: 3, who.death_s: who.hp}}]
actions:
  dodge: {cost: {action: 1}, do: [{call: {rule: byt, with: {who: current}}}]}
"""
    table = _fight(_game(tmp_path, rules), [])
    table.choose("dodge", seat="Ada")
    ada = table.state.mode.combatants["ada"]
    assert (ada.initiative, table.state.party["ada"].hp, ada.death_s) == (10, 3, 10)


def test_an_action_in_place_of_the_rulesets_has_slots_and_words_of_its_own(tmp_path):
    rules = HEAD + """\
actions:
  attack:
    label: "Hugg {{ slot.vem }}"
    examples: ["jag hugger {{ slot.vem }}"]
    narration: "Rollpersonen hugger {{ slot.vem }}."
    slots: {vem: {from: combatants, where: vem.side != current.side and not vem.out}}
    cost: {action: 1}
    do: [{call: {rule: stabilise, with: {who: vem}}}]
menus: {npc_actions: [dodge, pass_turn, multiattack, attack], order_actions: [subdue]}
"""
    path = _game(tmp_path, rules)
    (path / "content" / "tactics.yaml").write_text(
        "schema: galdr/tactics@2\ndefault:\n  rows:\n    - do: [{action: dodge}]\n",
        encoding="utf-8")
    assert _menu(_fight(path, []))[0] == "attack/vakt"


def test_a_slot_is_told_from_a_name_a_quantifier_gives(tmp_path):
    rules = RUSH.replace("""\
      target: {from: combatants, where: target.side != current.side and not target.out}
""", """\
      vem: {from: combatants, where: "any(ann in combatants: ann.hp > vem.hp)"}
      ann: {from: combatants, where: ann != vem}
""").replace("slot.target", "slot.vem")
    menu = _menu(_fight(_game(tmp_path, rules), []))
    assert [one for one in menu if one.startswith("rusa")] == ["rusa/vakt/ada", "rusa/vakt/bo"]


def test_a_game_sets_when_someone_is_out_of_the_fight(tmp_path):
    out = "self.hp <= 4 or has(self, 'dead') or has(self, 'surrendered')"
    rules = FLAT + f'actor: {{derived: {{out: {{type: bool, expr: "{out}"}}}}}}\n'
    table = _fight(_game(tmp_path, rules), [18])
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert result.left == [("strid", "victory")]


TURNS = HEAD + """\
modes:
  duell:
    # The party first, all of it, and then the others; the older one first.
    turn_order:
      key: "if current.side == 'party' then 1 else 0"
      tiebreak: [current.hp]
    states:
      start:
        next: turn
      turn:
        do:
          - call: {rule: refresh_turn, with: {who: current}}
        route:
          - {when: "all(e in enemies: e.out)", exit: victory}
          - {when: "all(p in party: p.out)", exit: defeat}
          - {when: not current.can_act, goto: advance}
          - {when: current.is_pc, goto: wait}
          - {else: other}
      wait:
        await: {seat: current, menu: combat_actions}
        next: check
      other:
        choose: {menu: npc_actions, tactics: default, while: current.can_act}
        next: check
      check:
        route:
          - {when: "all(e in enemies: e.out)", exit: victory}
          - {when: "all(p in party: p.out)", exit: defeat}
          - {else: advance}
      advance:
        advance: turn
        route:
          - {when: mode.round > encounter.max_rounds, exit: timeout}
          - {else: turn}
"""


def test_a_game_plays_its_encounters_in_a_mode_of_its_own(tmp_path):
    path = _game(tmp_path, TURNS, encounter=STRID.replace("mode: combat", "mode: duell"))
    table = Table(path)
    table.choose("anfall", seat="Ada")  # no Initiative is rolled
    order = table.state.mode.order
    assert order[-1] == "vakt" and set(order[:2]) == {"ada", "bo"}
    first, second = order[:2]
    table.choose("pass_turn", seat=first.capitalize())
    assert _seat(table) == second
    # The mode goes on by one choice a turn: it never comes back to who has acted.
    table.choose("dodge", seat=second.capitalize())
    assert _seat(table) == first and table.state.mode.round == 2


def test_a_games_own_table_can_steer_the_others_in_its_own_mode(tmp_path):
    path = _game(tmp_path, TURNS.replace("tactics: default", "tactics: feg"),
                 encounter=STRID.replace("mode: combat", "mode: duell"))
    (path / "content" / "tactics.yaml").write_text(
        "schema: galdr/tactics@2\nfeg:\n  rows:\n    - do: [{action: dodge}]\n", encoding="utf-8")
    table = Table(path)
    table.choose("anfall", seat="Ada")
    for seat in [ident.capitalize() for ident in table.state.mode.order[:2]]:
        table.choose("pass_turn", seat=seat)
    assert [held.id for held in table.state.mode.combatants["vakt"].conditions] == ["dodging"]


# -- how it is loaded -------------------------------------------------------------------


def test_the_game_plays_alike_from_its_folder_and_compiled(tmp_path):
    slots = RUSH.replace("""\
      target: {from: combatants, where: target.side != current.side and not target.out}
""", """\
      vem: {from: combatants, where: vem.side != current.side and not vem.out}
      ann: {from: combatants, where: ann != vem and ann != current}
    legal_when: {too_far: "current.hp > 99", held: "current.hp > 99"}
""").replace("slot.target", "slot.vem")
    package = load_package(_game(tmp_path, slots)).package
    again = load_compiled(write_compiled(package, tmp_path))
    assert again.content_hash == package.content_hash
    for one in (package, again):
        action = game_ruleset(one).actions["rusa"]
        assert list(action.slots) == ["vem", "ann"]
        assert list(action.legal_when) == ["held", "too_far"]
        assert game_ruleset(one).menus["combat_actions"] == ["attack", "rusa", "move", "pass_turn"]


def test_what_a_game_changes_is_part_of_its_hash_and_nothing_is_added_without(tmp_path):
    plain = load_package(_game(tmp_path / "a")).package
    changed = load_package(_game(tmp_path / "b", FLAT)).package
    assert plain.rules is None and "rules" not in plain.model_dump(exclude_none=True)
    assert plain.content_hash != changed.content_hash


def test_the_prover_walks_a_game_with_rules_of_its_own(tmp_path):
    seen, found = _proved(_game(tmp_path, RUSH), "reachable: [kvall1/efter]\n", runs=5)
    assert found.ok and not seen.failed, found


def test_a_way_in_the_mode_that_reads_whose_turn_it_is_can_be_anyones(tmp_path):
    rules = TURNS.replace("- {when: not current.can_act, goto: advance}", (
        "- {when: \"current.name == 'vakten' and mode.round >= 2\", exit: gripna}\n"
        "          - {when: not current.can_act, goto: advance}"))
    caught = ONCE.replace("mode: combat", "mode: duell") \
        + "  gripna: {goto: kvall1/efter, do: [{set: {flag.strom: false}}]}\n"
    # What the exit sets is read there, so it leads to another place than the defeat does.
    after = AFTER.replace("label: Vila", "label: Vila, available_when: flag.strom")
    path = _game(tmp_path, rules, encounter=_with(CLOCK, encounter=caught), state=STATE,
                 cast=VERA, efter=after)
    seen, found = _proved(path, "never: [not flag.strom]\n")
    assert not seen.failed and _status(found) == ["open"]
    # Only from the second round, which is what the walk knows of it.
    assert _ends(seen)["gripna"] == {2, 3, 4}


def test_the_walk_counts_what_the_mode_gives_back_within_a_turn(tmp_path):
    rules = TURNS.replace("        next: check\n      other:", (
        "        next: again\n      again:\n"
        "        do: [{restore: {target: current, resource: action}}]\n"
        "        next: second\n      second:\n"
        "        await: {seat: current, menu: combat_actions}\n        next: check\n      other:"))
    short = ONCE.replace("mode: combat", "mode: duell").replace("max_rounds: 4", "max_rounds: 1")
    path = _game(tmp_path, rules, party=ALONE, state=STATE, start=YARD, efter=AFTER, encounter=_with(
        LEVER, "    do: [{add: {counter.varme: 1}}]\n", encounter=short))
    table = Table(path)
    for action in ("anfall", "dra", "dra"):
        table.choose(action)
    assert _value(table, "counter.varme") == 2
    assert _status(_proved(path, "never: [counter.varme >= 2]\n")[1]) == ["open"]


def test_the_rulesets_cases_are_tried_on_the_ruleset_and_not_on_what_a_game_makes_of_it(tmp_path):
    path = _game(tmp_path, FLAT)
    assert check_ruleset(game_ruleset(load_package(path).package)).problems
    assert not run_tests(*open_table(path)).ruleset.problems


# -- what stops the load ---------------------------------------------------------------


@pytest.mark.parametrize(("rules", "message"), [
    # A name that was to be replaced, misspelt.
    (FLAT.replace("  attack:\n", "  atack:\n"),
     "rules.yaml: the ruleset has no rule 'atack' to replace, and nothing in the game uses one."),
    (HEAD + "actor: {budget: {moves: 2}}\n",
     ("rules.yaml: the ruleset has no part of a turn 'moves' to replace, and nothing in the game "
     "uses one.")),
    (RUSH.replace("[attack, rusa, move, pass_turn]", "[attack, move, pass_turn]"),
     "rules.yaml: the ruleset has no action 'rusa' to replace, and nothing in the game uses one."),
    (TURNS, ("rules.yaml: the ruleset has no mode 'duell' to replace, and nothing in the game uses "
            "one.")),
    # A name that is nowhere.
    (RUSH.replace("rusa, move", "rusta, move"), "rules.yaml: the action 'rusta' does not exist."),
    (RUSH.replace("rule: jaga_upp", "rule: jaga_ut"), "rules.yaml: the rule 'jaga_ut' does not exist."),
    (RUSH.replace("condition: uppjagad", "condition: jagad"),
     "rules.yaml: the condition 'jagad' does not exist."),
    # Words.
    (RUSH.replace("    word: uppjagad\n", ""),
     "rules.yaml: the ruleset has no condition uppjagad, so it needs a word of its own."),
    (RUSH.replace("mot {{ slot.target }}\"\n    examples", "mot {{ slot.vem }}\"\n    examples"),
     "rules.yaml: 'Rusa mot {{ slot.vem }}' has no slot 'vem'; its slots are: target."),
    (RUSH.replace("    cost: {action: 1}\n", "    legal_when: {trott: current.hp > 3}\n"),
     ("rules.yaml: the language package sv-SE has no word for reason_words.trott, which the game's "
     "own rules need.")),
    (HEAD + "menus: {order_actions: []}\n"
     "actions: {attack: {do: [{call: {rule: stabilise, with: {who: current}}}]}}\n",
     "rules.yaml: sv-SE: actions.attack: 'Slå {{ slot.target }} med {{ slot.weapon }}' has no slot"),
    # A key and a word in a text are no use of a name, and neither are the lists of kinds.
    (HEAD + "actor: {budget: {actions: 2}}\n",
     "rules.yaml: the ruleset has no part of a turn 'actions' to replace"),
    (FLAT + "  damage:\n    params: {who: actor}\n    do: [{restore: {target: who}}]\n",
     "rules.yaml: the ruleset has no rule 'damage' to replace"),
    (HEAD + "damage_types: [blugeoning]\n",
     "rules.yaml: the ruleset has no kind of damage 'blugeoning' to replace"),
    (HEAD + "weapon_categories: [simpel]\n",
     "rules.yaml: the ruleset has no kind of weapon 'simpel' to replace"),
    # An action that passes nothing would leave a player's turn where it is.
    (HEAD + "actions: {pass_turn: {label: Vänta, examples: [jag väntar], narration: Väntan.}}\n",
     ("rulesets/srd521/modes/combat.yaml: with what rules.yaml changes, every action in "
      "combat_actions has an available_when")),
    # What no longer fits what is left as it was.
    (FLAT.replace("weapon: item, nonlethal: bool}", "weapon: item}").replace(
        "nonlethal: nonlethal", "nonlethal: false"),
     "rulesets/srd521/actions.yaml: with what rules.yaml changes, "),
    (HEAD + "menus: {npc_actions: [dodge, pass_turn]}\n",
     "rulesets/srd521/tactics.yaml: with what rules.yaml changes, "),
    (HEAD + "actions: {attack: {do: [{call: {rule: stabilise, with: {who: current}}}]}}\n",
     ("rulesets/srd521/actions.yaml: with what rules.yaml changes, the action attack, on the "
      "menu order_actions, has no slot 'target' for whoever sets the order off")),
    (HEAD + "menus: {combat_actions: []}\n",
     ("rulesets/srd521/modes/combat.yaml: with what rules.yaml changes, every action in "
      "combat_actions has an available_when")),
    (HEAD + "menus: {combat_actions: [attack, dodge]}\n",
     ("rulesets/srd521/modes/combat.yaml: with what rules.yaml changes, every action in "
     "combat_actions has an available_when")),
    (HEAD + "weapon_range: {melee: engaged, ranged: fjarran}\n",
     "rules.yaml: the range band 'fjarran' does not exist."),
], ids=lambda value: "")
def test_a_change_that_could_not_be_played_stops_the_load(tmp_path, rules, message):
    found = _refused(tmp_path, rules)
    assert [one for one in found if one.startswith(message)], found


@pytest.mark.parametrize(("old", "new", "message"), [
    ("next: check\n      other", "next: chek\n      other", "the state 'chek' does not exist."),
    ("{else: advance}", "{else: turn}", "goes round without"),
])
def test_a_fault_in_a_games_own_mode_is_said_where_it_is(tmp_path, old, new, message):
    assert TURNS.count(old) == 1
    found = _refused(tmp_path, TURNS.replace(old, new),
                     encounter=STRID.replace("mode: combat", "mode: duell"))
    assert any(one.startswith("rules.yaml: ") and message in one for one in found), found


def test_a_rule_names_only_who_is_in_every_encounter(tmp_path):
    rules = TURNS.replace("when: not current.can_act", "when: \"has('kapten', 'dead')\"")
    blocks = BLOCKS + "kapten: {name: kaptenen, hp: {fixed: 9}, ac: 12, initiative: {fixed: 5}}\n"
    duel = STRID.replace("mode: combat", "mode: duell")
    path = _game(tmp_path, rules, blocks=blocks,
                 encounter=duel.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: kapten}\n"))
    load_package(path)
    (path / "encounters" / "annan.yaml").write_text(duel.replace("id: strid", "id: annan"),
                                                     encoding="utf-8")
    with pytest.raises(PackageError, match="'kapten' is not declared"):
        load_package(path)


def test_range_bands_and_the_range_of_a_weapon_come_together(tmp_path):
    ruleset = load_ruleset("srd521@1.0.0")
    bare = Ruleset(ruleset.info.model_copy(update={"range_bands": {}, "weapon_range": None}),
                   ruleset.abilities_file, ruleset.checks, ruleset.folder, ruleset.files)
    own = GameRulesFile.model_validate({"schema": "galdr/game_rules@1", "range_bands": {"nara": 1}})
    assert any("range_bands and weapon_range come together." in one.message
               for one in rule_issues(bare.changed_by(own)))


def test_an_action_without_words_that_the_ruleset_lacks_stops_the_load(tmp_path):
    bare = "\n".join(line for line in RUSH.splitlines()
                     if not line.lstrip().startswith(("label:", "examples:", "narration:")))
    assert "rules.yaml: the ruleset has no action rusa, so it needs a label, examples and a " \
           "narration of its own." in _refused(tmp_path, bare)
    half = RUSH.replace('    narration: "Rollpersonen rusar vrålande mot {{ slot.target }}."\n', "")
    assert "give all three or none" in " ".join(_refused(tmp_path / "b", half))


def test_an_action_of_a_games_own_has_its_own_words_in_a_fight(tmp_path):
    # Without the word a line that says no more than "I bull him" tells the engine nothing.
    line = "jag tjurar på vakten"
    table = _fight(_game(tmp_path / "a", RUSH), [])
    assert table.say(line, seat="Ada").resolution.action is None
    words = RUSH.replace("    slots:\n", "    verbs: [tjurar, tjura]\n    slots:\n")
    table = _fight(_game(tmp_path / "b", words), [])
    assert table.say(line, seat="Ada").resolution.action.id == "rusa/vakt"


def test_an_action_of_a_games_own_can_take_the_place_of_another_when_a_line_says_so(tmp_path):
    words = RUSH.replace("    slots:\n", "    verbs: [tjurar]\n    instead_of: attack\n"
                                         "    when_said: [allt jag har]\n    slots:\n")
    table = _fight(_game(tmp_path / "a", words), [])
    said = table.say("jag slår vakten med allt jag har", seat="Ada")
    assert said.resolution.action.id == "rusa/vakt"


def test_words_for_a_fight_that_cannot_be_used_stop_the_load(tmp_path):
    for number, (found, given, message) in enumerate((
            ("    slots:\n", "    when_said: [allt jag har]\n    slots:\n",
             "instead_of and when_said go together"),
            ("    slots:\n", "    instead_of: attack\n    when_said: [allt jag har]\n    slots:\n",
             "an action with instead_of needs verbs"),
            ("    slots:\n", ("    verbs: [tjurar]\n    instead_of: atack\n    when_said: [allt]\n"
                              "    slots:\n"), "the action 'atack' does not exist."),
            ("    slots:\n", ("    verbs: [tjurar]\n    instead_of: rusa\n    when_said: [allt]\n"
                              "    slots:\n"), "'rusa' cannot take its own place"),
            ("    slots:\n", "    verbs: [\"tjurar {{ slot.target }}\"]\n    slots:\n",
             "'tjurar {{ slot.target }}' is no word a player can say"),
            ("    slots:\n", "    verbs: [\"!\"]\n    slots:\n",
             "'!' is no word a player can say"))):
        refused = _refused(tmp_path / str(number), RUSH.replace(found, given))
        assert message in " ".join(refused), refused


def test_a_misspelt_action_to_take_the_place_of_is_said_where_it_stands(tmp_path):
    path = _game(tmp_path, RUSH.replace("    slots:\n", (
        "    verbs: [tjurar]\n    instead_of: atack\n    when_said: [allt]\n    slots:\n")))
    with pytest.raises(PackageError) as stopped:
        load_package(path)
    found = next(one for one in stopped.value.issues if "'atack'" in one.message)
    line = (path / "rules.yaml").read_text(encoding="utf-8").splitlines()[found.line - 1]
    assert line.strip() == "instead_of: atack" and found.suggestion == "attack"


def test_a_rewritten_action_keeps_the_words_it_does_not_give(tmp_path):
    blows = yaml.safe_load((RULESET_ROOT / "srd521" / "actions.yaml").read_text(encoding="utf-8"))
    subdue, attack = blows["actions"]["subdue"], blows["actions"]["attack"]
    subdue |= {"label": "Klubba ner {{ slot.target }} med {{ slot.weapon }}",
               "examples": ["jag klubbar ner {{ slot.target }}"],
               "narration": "Rollpersonen klubbar ner {{ slot.target }}."}
    path = _game(tmp_path, yaml.safe_dump({
        "schema": "galdr/game_rules@1",
        "actions": {"subdue": subdue, "attack": attack | {"verbs": ["mular"]}}}),
        encounter=NEAR, party=ALONE, start=YARD)
    language = load_lang("sv-SE")
    lang = with_rule_words(language, load_package(path).package.rules)
    here, there = lang.action("subdue"), language.action("subdue")
    assert here.label.startswith("Klubba ner")
    assert (here.verbs, here.instead_of, here.when_said) == (
        there.verbs, there.instead_of, there.when_said)
    # A game's own verbs come beside the language's, and the slots of its own actions in the
    # order of their names.
    assert lang.action("attack").verbs == [*language.action("attack").verbs, "mular"]
    for line, met in (("jag slår vakten med värjan, men inte för att döda", "subdue/vakt/varja"),
                      ("jag mular vakten med värjan", "attack/vakt/varja")):
        table = Table(path)
        _force(table.engine, [18, 2, 2])
        table.choose("anfall", seat="Ada")
        assert table.say(line, seat="Ada").resolution.action.id == met


@pytest.mark.parametrize(("menu", "line", "met"), [
    # A blow that cannot be softened is not struck, and one that always is needs no more words.
    ("attack, move, pass_turn", "jag slår vakten med värjan, men inte för att döda", None),
    ("attack, move, pass_turn", "jag slår vakten med värjan", "attack/varja/vakt"),
    ("subdue, move, pass_turn", "jag slår vakten med värjan", "subdue/varja/vakt"),
])
def test_a_menu_with_one_of_two_blows(tmp_path, menu, line, met):
    table = Table(_game(tmp_path, HEAD + f"menus: {{combat_actions: [{menu}]}}\n", encounter=NEAR,
                        party=ALONE, start=YARD))
    _force(table.engine, [18, 2, 2])
    table.choose("anfall", seat="Ada")
    done = table.say(line, seat="Ada").resolution
    assert (done.action and done.action.id) == met
    assert met is not None or done.asked.startswith("Det går inte just nu")


def test_a_device_has_its_own_words_in_a_fight(tmp_path):
    line = "jag skvätter på vakten"
    table = _fight(_game(tmp_path / "a", FLAT), [])
    assert table.say(line, seat="Ada").resolution.action is None
    items = ITEMS.replace("    - id: kasta\n", "    - id: kasta\n      verbs: [skvätter]\n")
    table = _fight(_game(tmp_path / "b", FLAT, items=items), [])
    assert table.say(line, seat="Ada").resolution.action.id == "flaska/kasta/vakt"


def test_a_games_own_table_takes_the_place_of_the_rulesets_when_its_menu_changes(tmp_path):
    path = _game(tmp_path, HEAD + "menus: {npc_actions: [dodge, pass_turn]}\n")
    (path / "content" / "tactics.yaml").write_text(
        "schema: galdr/tactics@2\ndefault:\n  rows:\n    - do: [{action: dodge}]\n",
        encoding="utf-8")
    table = _fight(path, [])
    table.choose("pass_turn", seat="Ada")
    result = table.choose("pass_turn", seat="Bo")
    assert spoken(result) and table.state.mode.combatants["vakt"].conditions[0].id == "dodging"


def test_the_book_reads_the_games_ruleset(tmp_path):
    engine = Table(_game(tmp_path, FLAT)).engine
    assert engine.ruleset is engine.rules.book.ruleset
    assert engine.ruleset.files.own.file == "rules.yaml"
