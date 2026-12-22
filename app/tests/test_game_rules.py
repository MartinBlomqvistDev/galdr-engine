"""How a game sets its own fights: the ruleset's options, and a ``rules.yaml`` of the game's own."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.pkg.compiler import load_compiled, load_package, write_compiled
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import check_ruleset, run_tests
from galdr.prove.table import open_table
from galdr.rules.rulesets import game_ruleset, load_ruleset

from tests.small_game import Table, spoken
from tests.test_combat import FACES, STRID, _menu, _path, _told
from tests.test_encounter_clock import _proved
from tests.test_encounters import _force
from tests.test_zones import ARMED, ZONED

HEAD = "schema: galdr/game_rules@1\n"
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
    (HEAD + "actions: {attack: {do: [{call: {rule: stabilise, with: {who: current}}}]}}\n",
     "rules.yaml: sv-SE: actions.attack: 'Slå {{ slot.target }} med {{ slot.weapon }}' has no slot"),
    # What no longer fits what is left as it was.
    (FLAT.replace("weapon: item, nonlethal: bool}", "weapon: item}").replace(
        "nonlethal: nonlethal", "nonlethal: false"),
     "rulesets/srd521/actions.yaml: with what rules.yaml changes, "),
    (HEAD + "menus: {npc_actions: [dodge, pass_turn]}\n",
     "rulesets/srd521/tactics.yaml: with what rules.yaml changes, "),
    (HEAD + "menus: {combat_actions: [attack, dodge]}\n",
     ("rulesets/srd521/modes/combat.yaml: with what rules.yaml changes, every action in "
     "combat_actions has an available_when")),
    (HEAD + "weapon_range: {melee: engaged, ranged: fjarran}\n",
     "rules.yaml: the range band 'fjarran' does not exist."),
], ids=lambda value: "")
def test_a_change_that_could_not_be_played_stops_the_load(tmp_path, rules, message):
    found = _refused(tmp_path, rules)
    assert [one for one in found if one.startswith(message)], found


def test_an_action_without_words_that_the_ruleset_lacks_stops_the_load(tmp_path):
    bare = "\n".join(line for line in RUSH.splitlines()
                     if not line.lstrip().startswith(("label:", "examples:", "narration:")))
    assert "rules.yaml: the ruleset has no action rusa, so it needs a label, examples and a " \
           "narration of its own." in _refused(tmp_path, bare)
    half = RUSH.replace('    narration: "Rollpersonen rusar vrålande mot {{ slot.target }}."\n', "")
    assert "give all three or none" in " ".join(_refused(tmp_path / "b", half))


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
