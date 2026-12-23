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
ATTACK = "rules/attack.yaml"
DAMAGE = "rules/damage.yaml"
CONDITIONS = "conditions.yaml"
ACTIONS = "actions.yaml"

INITIATIVE = "call: {rule: roll_initiative, with: {who: combatant}}"
PASS = "  pass_turn:\n"

Load = Callable[..., rulesets.Ruleset]


def test_srd521_has_a_combat_mode_that_leaves_by_three_exits():
    ruleset = load_ruleset("srd521@1.0.0")
    assert ruleset.modes["combat"].exits == ["victory", "defeat", "timeout"]
    assert ruleset.menus["combat_actions"] == [
        "attack", "subdue", "use_item", "move", "withdraw", "dodge", "pass_turn"]
    assert load_ruleset("galdr-classic@1.0.0").modes == {}


@pytest.mark.parametrize(("file", "old", "new", "message"), [
    (COMBAT, "      - {else: order}\n  order:", "      - {else: ordre}\n  order:",
     "the state 'ordre' does not exist."),
    (COMBAT, "menu: npc_actions", "menu: npc_action", "the menu 'npc_action' does not exist."),
    (COMBAT, "rule: roll_initiative", "rule: roll_initiatives",
     "the rule 'roll_initiatives' does not exist."),
    (ACTIONS, "npc_actions: [attack, multiattack,", "npc_actions: [attack, multi,",
     "the action 'multi' does not exist."),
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
    (COMBAT, "- {else: advance}", "- {else: start}",
     "no state leads back to 'start', where the order is made."),
    (COMBAT, "  start:\n", "  begin:\n", "a mode begins in the state 'start'."),
    # Nobody's turn it is until the order is made.
    (COMBAT, INITIATIVE, INITIATIVE.replace("combatant", "current"),
     "'current' is not bound here."),
    (COMBAT, "key: current.initiative", "key: current.is_pc", "a whole number"),
    (COMBAT, INITIATIVE, INITIATIVE.replace("{who: combatant}", "{}"),
     "the rule roll_initiative takes who, not nothing."),
    (COMBAT, INITIATIVE, INITIATIVE.replace("combatant", "3"), "3 is not an actor id."),
    (TURNS, "set: {who.initiative: ini.total}", "set: {who.hp_max: ini.total}",
     ("sets death_f, death_s, heroic_inspiration, hp, initiative, numbers.hit_dice of an actor, "
      "not 'who.hp_max'.")),
    (TURNS, "set: {who.initiative: ini.total}", "set: {flag.slut: ini.total}",
     ("sets death_f, death_s, heroic_inspiration, hp, initiative, numbers.hit_dice of an actor, "
      "not 'flag.slut'.")),
    (TURNS, "set: {who.initiative: ini.total}", "set: {who.initiative: who.is_pc}",
     "a whole number"),
    (TURNS, "if: encounter.surprised.party", "if: encounter.surprised.crew",
     "encounter.surprised is not declared."),
    (TURNS, "set: {who.initiative: who.init_fixed}",
     "call: {rule: roll_initiative, with: {who: who}}",
     "the rule calls itself: roll_initiative -> roll_initiative."),
    (TURNS, "set: {who.initiative: who.init_fixed}", "goto: somewhere",
     "the effect goto cannot stand in a rule or an item's action yet."),
    (ACTIONS, PASS, f"{PASS}    available_when: current.is_pc\n",
     "every action in combat_actions has an available_when"),
    (ACTIONS, PASS, f"{PASS}    cost: {{action: 1}}\n",
     "every action in combat_actions has an available_when, slots, a legal_when, a cost or expands"),
    (ACTIONS, "  dodge:\n    cost: {action: 1}", "  dodge:\n    cost: {acton: 1}",
     "the part of a turn or number 'acton' does not exist."),
    (ACTIONS, "keep: [reaction]", "keep: [movement]",
     "the part of a turn 'movement' does not exist."),
    (TURNS, "restore: {target: who, resource: reaction}", "restore: {target: who, resource: action, amount: 1, keep: [move]}",
     "keep"),
    (TURNS, "restore: {target: who, resource: reaction}", "restore: {target: who, amount: 1}",
     "an amount is of one resource, so name it"),
    (ACTIONS, "spend: {target: current, keep: [reaction]}", "spend: {target: current, amount: 2}",
     "an amount is of one resource, so name it"),
    (ACTIONS, "keep: [reaction]", "resource: move, keep: [reaction]",
     "keep goes with spending all that is left, so name no resource"),
    (ACTIONS, "weapon: {from: current.items, where: weapon.kind == 'weapon'}",
     "weapon: {from: current.hp, where: weapon.kind == 'weapon'}", "a list"),
    (ACTIONS, "weapon: {from: current.items, where: weapon.kind == 'weapon'}",
     "weapon: {from: current.items, where: weapon.kind == 'sword'}", "'sword'"),
    (ACTIONS, "condition: dodging", "condition: doging", "the condition 'doging' does not exist."),
    (ACTIONS, "condition: dodging,", "condition: grappled,",
     "grappled needs its source: the actor it comes from."),
    (ACTIONS, "condition: dodging,", "condition: dodging, levels: 2,", "dodging has no levels."),
    (ACTIONS, "condition: dodging,", "condition: exhaustion,",
     "exhaustion has levels, and does not end with a turn."),
    (ACTIONS, "condition: dodging,", "condition: dead,", "dead lasts, and does not end with a turn."),
    (DAMAGE, "if target.is_pc then 'stable' else", "if target.is_pc then 'stabel' else",
     "'stabel'"),
    (ATTACK, "use: attack_roll", "use: attack", "the check kind 'attack' does not exist."),
    (ATTACK, "          weapon: weapon\n          dis", "          dis", "attack_roll needs its weapon."),
    (ATTACK, "name: hit\n", "name: hit\n          dc: 12\n", "attack_roll takes no dc."),
    (ATTACK, "if: hit.success", "if: hit.sucess", "sucess"),
    (ATTACK, "type: weapon.damage_type", "type: weapon.ability", "damage_type"),
    (TURNS, "check: {name: save, use: death_save, by: who}",
     "check: {name: save, use: saving_throw, by: who, dc: 10}", "saving_throw needs its ability."),
    (DAMAGE, "ruleset.npc_death_at_zero == 'dies'", "ruleset.npc_death_at_zero == 'die'", "'die'"),
    (CONDITIONS, "implies: [incapacitated]", "implies: [incapacitate]",
     "the condition 'incapacitate' does not exist."),
    (CONDITIONS, "  incapacitated:\n", "  incapacitated:\n    implies: [stunned]\n",
     "the condition implies itself: "),
    (CONDITIONS, "at_max: dead", "at_max: ded", "the condition 'ded' does not exist."),
    (CONDITIONS, "at_max: dead", "at_max: frightened",
     "frightened needs its source, which the last level of another condition does not have."),
    (CONDITIONS, "ends_with: [incapacitated, dead]", "ends_with: [incapacitated, dodging]",
     "dodging brings dodging, which would end it as it comes."),
    (CONDITIONS, "    lasting: true\n", "    lasting: true\n    implies: [prone]\n",
     "a condition that lasts has no levels, no modifiers and no ac, and implies nothing"),
    (ACTIONS, "  dodge:\n    cost: {action: 1}\n", "  dodge:\n    cost: {action: 2}\n",
     "the action costs 2 of action, and there is never more than 1."),
    ("ruleset.yaml", "  unarmoured: {base: 10, ability: dexterity}\n", "",
     "a check is made against an armour class, so unarmoured must give"),
    (CONDITIONS, "gives: disadvantage, abilities: [dexterity]}",
     "gives: disadvantage, abilities: [dexterty]}",
     "the ability 'dexterty' does not exist."),
    (CONDITIONS, "      - {rolls: [attack_roll], gives: disadvantage, source: other}",
     "      - {rolls: [ability_check], gives: disadvantage, source: other}",
     "only an attack roll has someone it is made against"),
    (ACTIONS, PASS, f"{PASS}    match: any\n",
     "match: any cannot stand on an action in a mode (decision 36)"),
    ("ruleset.yaml", 'expr: "self.hp == 0', 'expr: "self.out', "read each other: actor.out"),
    # What can be ordered in advance.
    (ACTIONS, "    menu: order_actions\n", "    menu: orders\n", "the menu 'orders' does not exist."),
    (ACTIONS, "order_actions: [attack, subdue]", "order_actions: [attack, use_item]",
     "the action use_item on the menu order_actions stands for other actions"),
    (ACTIONS, "    whom: target\n", "    whom: weapon\n",
     ("the action attack, on the menu order_actions, has no slot 'weapon' for whoever sets the "
      "order off; its slots over actors are: target.")),
    (ACTIONS, "    cost: {reaction: 1}\n", "    cost: {reactions: 1}\n",
     "the part of a turn 'reactions' does not exist."),
    (ACTIONS, "    where: not weapon.ranged\n", "    where: not weapon.heavy\n", "heavy"),
    ("rules/move.yaml", "moment: {id: leaves,", "moment: {id: leave,",
     "the order 'leave' does not exist."),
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
    ruleset = house(ACTIONS, (PASS, f"  flee: {{}}\n{PASS}"))
    pack = Lang(validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE"))
    [missing] = ruleset_word_issues(pack, ruleset)
    assert missing.startswith("the language package sv-SE has no words for actions.flee")


@pytest.mark.parametrize(("action", "narration", "message"), [
    ("pass_turn", "{{ actor.name }} väntar", "these words read slot.<name>"),
    ("pass_turn", "{{ slot.target }} väntar", "has no slot 'target'; its slots are: none"),
    ("attack", "Mot {{ slot.foe }}", "has no slot 'foe'; its slots are: target, weapon"),
    ("attack", "Mot {{ slot.target.name }}", "text has no fields"),
])
def test_the_words_of_an_action_name_its_slots_and_nothing_else(action, narration, message):
    pack = validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE")
    words = pack.actions[action].model_copy(update={"narration": narration})
    lang = Lang(pack.model_copy(update={"actions": {**pack.actions, action: words}}))
    [issue] = ruleset_word_issues(lang, load_ruleset("srd521@1.0.0"))
    assert issue.startswith(f"sv-SE: actions.{action}: '{narration}'") and message in issue


def test_a_language_needs_words_for_what_can_be_ordered_in_advance():
    pack, ruleset = validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE"), load_ruleset(
        "srd521@1.0.0")

    def issues(actions=None, orders=None) -> list[str]:
        changed = {"actions": {**pack.actions, **(actions or {})}}
        if orders is not None:
            changed["orders"] = orders
        return [one.partition(", which")[0] for one in ruleset_word_issues(
            Lang(pack.model_copy(update=changed)), ruleset)]

    assert issues(orders={}) == ["the language package sv-SE has no words for orders.leaves"]
    assert issues({"attack": pack.actions["attack"].model_copy(update={"ordered": None})}) == [
        "the language package sv-SE has no word for actions.attack.ordered"]
    # Whoever sets it off is named by the order, not by the action.
    [found] = issues({"attack": pack.actions["attack"].model_copy(
        update={"ordered": "slår du {{ slot.target }}"})})
    assert found.startswith("sv-SE: actions.attack.ordered: ") and "'target'" in found
    leaves = pack.orders["leaves"].model_copy(update={"given": "Om {{ slot.name }} går."})
    [found] = issues(orders={"leaves": leaves})
    assert found.startswith("sv-SE: orders.leaves.given: ") and "'name'" in found


def test_a_language_needs_a_word_for_every_condition_of_the_ruleset():
    pack = validate_lang_pack(RULESET_ROOT.parent / "lang" / "sv-SE")
    words = {**pack.conditions, "prone": "på {{ slot.name }}"}
    del words["stunned"]
    issues = ruleset_word_issues(Lang(pack.model_copy(update={"conditions": words})),
                                 load_ruleset("srd521@1.0.0"))
    assert [issue.partition(", which")[0] for issue in issues] == [
        "the language package sv-SE has no word for conditions.stunned",
        "sv-SE: conditions.prone cannot hold {{ }}: 'på {{ slot.name }}'"]
