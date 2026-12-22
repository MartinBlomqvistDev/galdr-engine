"""The conditions someone has, and what they do to a roll.

A ruleset's ``conditions.yaml`` says what each condition implies, what it does
to rolls and which conditions end it; its rules give and take conditions with
``apply`` and ``remove``. This module keeps them and adds them up. It holds no
condition's name.

A condition belongs to the encounter it was given in and ends with it. One the
ruleset marks ``lasting`` is kept with a player character, or beside the hit
points of a cast member with a stat block (``GameState.cast_conditions``).

``effective`` gives what someone has, with what that implies: whoever is
unconscious is also incapacitated and prone, for as long as it lasts. The same
condition may be held more than once, from different sources or for different
times, and is over when the last of them is.

``until`` counts turns of the actor in ``of``. A condition given until the end
of an actor's turn during that very turn lasts to the end of its next one.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from galdr.core.state import HeldCondition

if TYPE_CHECKING:
    from galdr.core.state import GameState
    from galdr.pkg.schemas import ConditionModifier
    from galdr.rules.actors import Creatures
    from galdr.rules.rulesets import Ruleset

__all__ = ["RollSum", "armour", "effective", "expire", "give", "has", "held_by", "roll_sum", "take"]


@dataclass
class RollSum:
    """What the conditions of everyone in a roll do to it.

    Attributes:
        advantage: Something gives advantage.
        disadvantage: Something gives disadvantage; with both, neither counts.
        fails: It fails, whatever the dice say.
        crits: An attack roll that hits is a critical hit.
        penalty: What is taken from the roll, for the levels of a condition.
        bonus: What is added to it; below zero when more is taken than added.
            A condition given from two sources adds once.
    """

    advantage: bool = False
    disadvantage: bool = False
    fails: bool = False
    crits: bool = False
    penalty: int = 0
    bonus: int = 0


def held_by(state: GameState, ident: str) -> list[HeldCondition]:
    """What someone has been given: in the encounter, then what lasts."""
    fight = state.mode
    combatant = fight.combatants.get(ident) if fight is not None else None
    lasting = state.party[ident].conditions if ident in state.party \
        else state.cast_conditions.get(ident, [])
    return [*(combatant.conditions if combatant is not None else ()),
            *(HeldCondition(id=name) for name in lasting)]


def _with_implied(ruleset: Ruleset, held: Iterable[HeldCondition]) -> list[HeldCondition]:
    """Conditions with those they imply, each implied one from the same source."""
    found: list[HeldCondition] = []
    left = [one for one in held if one.id in ruleset.conditions]
    while left:
        one = left.pop(0)
        if any(one.id == other.id and one.source == other.source for other in found):
            continue
        found.append(one)
        left += [HeldCondition(id=name, source=one.source)
                 for name in ruleset.conditions[one.id].implies]
    return found


def effective(ruleset: Ruleset, state: GameState, ident: str) -> list[HeldCondition]:
    """The conditions someone has, with those they imply."""
    return _with_implied(ruleset, held_by(state, ident))


def has(ruleset: Ruleset, state: GameState, ident: str, name: str) -> bool:
    """Whether someone has a condition, given or implied."""
    return any(one.id == name for one in effective(ruleset, state, ident))


def beyond_healing(ruleset: Ruleset, state: GameState, ident: str) -> bool:
    """Whether someone has a condition no healing helps against, as the dead do."""
    return any(ruleset.conditions[one.id].bars_healing for one in effective(ruleset, state, ident))


def armour(ruleset: Ruleset, state: GameState, ident: str) -> int:
    """What the conditions someone has add to its armour class, each once however often given."""
    levels: dict[str, int] = {}
    for one in effective(ruleset, state, ident):
        levels[one.id] = max(one.levels, levels.get(one.id, 0))
    return sum((ruleset.conditions[name].ac or 0) * many for name, many in levels.items())


def give(ruleset: Ruleset, creatures: Creatures, state: GameState, ident: str,
         new: HeldCondition) -> bool:
    """Give someone in the encounter a condition.

    A condition that something the actor has would end is not given, and one
    that ends others ends them.

    Args:
        ruleset: The ruleset.
        creatures: The package's creatures, which say where one that lasts is kept.
        state: The session, in an encounter.
        ident: Who gets it.
        new: The condition.

    Returns:
        Whether the actor has something it did not have: the condition, or
        more levels of it.
    """
    assert state.mode is not None
    spec = ruleset.conditions[new.id]
    before = {one.id for one in effective(ruleset, state, ident)}
    if before & set(spec.ends_with):
        return False
    combatant = state.mode.combatants[ident]
    changed = new.id not in before
    kept = _kept(creatures, state, ident) if spec.lasting else None
    if kept is not None:
        if new.id not in kept:
            kept.append(new.id)
    elif spec.levels is not None:
        most = spec.levels.max
        old = next((one for one in combatant.conditions if one.id == new.id), None)
        if old is None:
            old = new.model_copy(update={"levels": 0})
            combatant.conditions.append(old)
        levels = min(most, old.levels + new.levels)
        changed, old.levels = levels > old.levels, levels
    elif new not in combatant.conditions:
        combatant.conditions.append(new)
    come = {one.id for one in _with_implied(ruleset, [new])}
    combatant.conditions = [
        one for one in combatant.conditions
        if one.id not in ruleset.conditions or not come & set(ruleset.conditions[one.id].ends_with)
    ]
    return changed


def _kept(creatures: Creatures, state: GameState, ident: str) -> list[str] | None:
    """Where the conditions that last are kept; None for a creature of this encounter only."""
    if ident in state.party:
        return state.party[ident].conditions
    if ident in creatures.lasting:
        return state.cast_conditions.setdefault(ident, [])
    return None


def take(ruleset: Ruleset, state: GameState, ident: str, name: str) -> bool:
    """Take a condition from someone, however often it was given.

    Returns:
        Whether the actor had it and has it no more; one that another
        condition implies stays.
    """
    if not has(ruleset, state, ident, name):
        return False
    if state.mode is not None and ident in state.mode.combatants:
        combatant = state.mode.combatants[ident]
        combatant.conditions = [one for one in combatant.conditions if one.id != name]
    kept = state.party[ident].conditions if ident in state.party \
        else state.cast_conditions.get(ident, [])
    if name in kept:
        kept.remove(name)
    return not has(ruleset, state, ident, name)


def expire(ruleset: Ruleset, state: GameState, who: str, when: str) -> list[tuple[str, str]]:
    """End what lasts until the start or the end of an actor's turn.

    Args:
        ruleset: The ruleset.
        state: The session, in an encounter.
        who: The actor whose turn begins or ends.
        when: ``turn_start`` or ``turn_end``.

    Returns:
        Who no longer has which condition, in the order of the combatants.
    """
    assert state.mode is not None
    over = []
    for ident, combatant in state.mode.combatants.items():
        ended, staying = [], []
        for one in combatant.conditions:
            if one.until != when or one.of != who:
                staying.append(one)
            elif one.skip:
                staying.append(one.model_copy(update={"skip": False}))
            else:
                ended.append(one.id)
        combatant.conditions = staying
        over += [(ident, name) for name in dict.fromkeys(ended)
                 if not has(ruleset, state, ident, name)]
    return over


def roll_sum(ruleset: Ruleset, state: GameState, by: str, use: str, *, standing: set[str],
             ability: str | None = None, target: str | None = None,
             ranged: bool = False) -> RollSum:
    """Add up what the conditions of the roller and of the target do to a check.

    Args:
        ruleset: The ruleset.
        state: The session.
        by: Who rolls.
        use: The check kind.
        standing: Who has hit points left, for a condition that asks for it.
        ability: The ability the check adds, if any.
        target: Whom an attack roll is made against, if anyone.
        ranged: The attack is made from a distance: with a ranged weapon at
            someone who is not in melee with the attacker, or into another
            zone.

    Returns:
        The sum.
    """
    total = RollSum()
    # What each modifier that adds has added so far, by who has it and where it stands.
    added: dict[tuple[str, str, int], int] = {}

    def add(modifier: ConditionModifier, source: str, key: tuple[str, str, int], levels: int) -> None:
        if use not in modifier.rolls or (modifier.abilities and ability not in modifier.abilities):
            return
        if modifier.range is not None and (modifier.range == "ranged") != ranged:
            return
        if modifier.source == "other" and source == target:
            return
        if modifier.source == "standing" and source not in standing:
            return
        total.advantage |= modifier.gives == "advantage"
        total.disadvantage |= modifier.gives == "disadvantage"
        total.fails |= modifier.gives == "failure"
        total.crits |= modifier.gives == "crit"
        if modifier.amount is not None:
            added[key] = max((modifier.amount * levels, added.get(key, 0)), key=abs)

    for seen, ident in (("by_self", by), ("against_self", target)):
        if ident is None:
            continue
        for held in effective(ruleset, state, ident):
            spec = ruleset.conditions[held.id]
            for place, modifier in enumerate(spec.modifiers):
                if modifier.seen == seen:
                    add(modifier, held.source, (ident, held.id, place), held.levels)
            if seen == "by_self" and spec.levels is not None:
                total.penalty += spec.levels.d20_penalty * held.levels
    total.bonus = sum(added.values())
    return total
