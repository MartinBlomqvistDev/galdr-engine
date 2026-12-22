"""A ruleset's modes, actions and rules, and what stops one that could not be played."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from galdr.pkg.lang import Lang, ruleset_word_issues, validate_lang_pack
from galdr.pkg.loader import PackageError
from galdr.rules import rulesets
from galdr.rules.rulesets import RULESET_ROOT, load_ruleset

COMBAT = "modes/combat.yaml"
TURNS = "rules/turns.yaml"
ACTIONS = "actions.yaml"

Load = Callable[..., rulesets.Ruleset]


def test_srd521_has_a_combat_mode_that_leaves_by_three_exits():
    ruleset = load_ruleset("srd521@1.0.0")
    assert ruleset.modes["combat"].exits == ["victory", "defeat", "timeout"]
    assert ruleset.menus["combat_actions"] == ["pass_turn"]
    assert load_ruleset("galdr-classic@1.0.0").modes == {}


@pytest.mark.parametrize(("file", "old", "new", "message"), [
    (COMBAT, "    next: turn_start\n  turn_start:", "    next: turn_strat\n  turn_start:",
     "the state 'turn_strat' does not exist."),
    (COMBAT, "menu: npc_actions", "menu: npc_action", "the menu 'npc_action' does not exist."),
    (COMBAT, "rule: roll_initiative", "rule: roll_initiatives",
     "the rule 'roll_initiatives' does not exist."),
    (ACTIONS, "npc_actions: [pass_turn]", "npc_actions: [pass]",
     "the action 'pass' does not exist."),
    (COMBAT, "mode: combat\n", "mode: battle\n",
     "the mode 'battle' must be the file name 'combat'."),
    # A way round that neither waits for a player nor passes the turn on.
    (COMBAT, "- {else: npc_turn}",
     "- {else: end_check}\n  spin: {next: spin_back}\n  spin_back: {next: spin}",
     "spin -> spin_back -> spin goes round without await or advance, and would never end."),
    # A way round that waits for a player each time, and never passes the turn on.
    (COMBAT, "    await: {seat: current, menu: combat_actions}\n    next: end_check",
     "    await: {seat: current, menu: combat_actions}\n    next: await_pc",
     "the state 'await_pc' goes round without reaching advance"),
    # An exit on the way is no help: its condition may never hold.
    (COMBAT, "- {else: advance}", "- {else: await_pc}",
     "the state 'end_check' goes round without reaching advance"),
    (COMBAT, "exit: defeat}\n      - {else: advance}", "exit: defeat}\n      - {else: start}",
     "no state leads back to 'start', where the order is made."),
    (COMBAT, "  start:\n", "  begin:\n", "a mode begins in the state 'start'."),
    # Nobody's turn it is until the order is made.
    (COMBAT, "with: {who: combatant}", "with: {who: current}", "'current' is not bound here."),
    (COMBAT, "key: current.initiative", "key: current.is_pc", "a whole number"),
    (COMBAT, "with: {who: combatant}", "with: {}",
     "the rule roll_initiative takes who, not nothing."),
    (COMBAT, "with: {who: combatant}", "with: {who: 3}", "3 is not an actor id."),
    (TURNS, "set: {who.initiative: ini.total}", "set: {who.hp: ini.total}",
     "a rule sets initiative of an actor, not 'who.hp'."),
    (TURNS, "set: {who.initiative: ini.total}", "set: {flag.slut: ini.total}",
     "a rule sets initiative of an actor, not 'flag.slut'."),
    (TURNS, "set: {who.initiative: ini.total}", "set: {who.initiative: who.is_pc}",
     "a whole number"),
    (TURNS, "set: {who.initiative: who.init_fixed}",
     "call: {rule: roll_initiative, with: {who: who}}",
     "the rule calls itself: roll_initiative -> roll_initiative."),
    (TURNS, "set: {who.initiative: who.init_fixed}", "goto: somewhere",
     "the effect goto cannot stand in a ruleset yet."),
    (ACTIONS, "  pass_turn: {}", "  pass_turn: {available_when: current.is_pc}",
     "every action in combat_actions has an available_when"),
    (ACTIONS, "npc_actions: [pass_turn]\nactions:\n",
     "npc_actions: [pass_turn, flee]\nactions:\n  flee: {}\n",
     "npc_actions holds several actions, and nothing chooses between them yet."),
    (ACTIONS, "  pass_turn: {}", "  pass_turn: {match: any}",
     "match: any cannot stand on an action in a mode (decision 36)"),
    ("ruleset.yaml", "expr: self.hp == 0", "expr: self.out", "read each other: actor.out"),
    ("ruleset.yaml", "    out: {", "    is_pc: {type: bool, expr: 'true'}\n    out: {",
     "every actor already has is_pc"),
], ids=lambda value: value if isinstance(value, str) and len(value) < 14 else "")
def test_a_mode_that_could_not_be_played_stops_the_ruleset(house, file, old, new, message):
    with pytest.raises(PackageError) as stopped:
        house(file, (old, new))
    found = [issue for issue in stopped.value.issues if message in issue.message]
    assert found, [issue.message for issue in stopped.value.issues]
    assert found[0].file.startswith("rulesets/srd521/")
    assert found[0].line is not None


def test_a_language_needs_words_for_every_action_of_the_ruleset(house):
    ruleset = house(ACTIONS, ("  pass_turn: {}", "  pass_turn: {}\n  flee: {}"))
    pack = Lang(validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE"))
    [missing] = ruleset_word_issues(pack, ruleset)
    assert missing.startswith("the language package sv-SE has no words for actions.flee")


def test_the_words_of_an_action_are_no_templates():
    pack = validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE")
    words = pack.actions["pass_turn"].model_copy(update={"narration": "{{ actor.name }} väntar"})
    lang = Lang(pack.model_copy(update={"actions": {**pack.actions, "pass_turn": words}}))
    [issue] = ruleset_word_issues(lang, load_ruleset("srd521@1.0.0"))
    assert issue == "sv-SE: actions.pass_turn cannot hold {{ }}: '{{ actor.name }} väntar'"
