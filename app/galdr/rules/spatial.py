"""Where everyone in an encounter stands: zones, steps between them and melee.

An encounter may have zones (``encounters/<id>.yaml``), places next to one
another in which its combatants stand. ``distance`` counts the steps between
two of them: 0 in the same zone, 1 in the next. Two combatants in the same
zone are in melee with each other once one of them has engaged the other, and
until one of them moves.

An encounter without zones has everyone in one place. Its distances are all 0
and nobody is ever in melee, so what the rules say of leaving it, and of
shooting in it, never comes up.

What a step and melee mean is the ruleset's to say; this module only keeps
count (``EncounterState.engaged`` and ``CombatantState.zone``).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from galdr.core.state import EncounterState
    from galdr.pkg.schemas import Zone

__all__ = ["distance", "engage", "engaged_with", "place", "reached", "steps"]


def steps(zones: Mapping[str, Zone], start: str, goal: str) -> int | None:
    """The fewest steps from a zone to another, or None when no way leads there."""
    came, edge = {start}, [start]
    count = 0
    while edge:
        if goal in edge:
            return count
        edge = list(dict.fromkeys(
            other for zone in edge for other in zones[zone].adjacent if other not in came))
        came.update(edge)
        count += 1
    return None


def reached(zones: Mapping[str, Zone], start: str) -> Collection[str]:
    """The zones a way leads to from a zone, itself among them."""
    return [zone for zone in zones if steps(zones, start, zone) is not None]


def distance(zones: Mapping[str, Zone], fight: EncounterState, one: str, other: str) -> int:
    """How many steps lie between two combatants, or between one and a zone.

    Args:
        zones: The encounter's zones; none when everyone is in one place.
        fight: The encounter.
        one: A combatant's id or a zone's.
        other: The same.

    Returns:
        The fewest steps; 0 without zones.
    """
    if not zones:
        return 0
    here, there = (ident if ident in zones else fight.combatants[ident].zone
                   for ident in (one, other))
    assert here is not None and there is not None
    count = steps(zones, here, there)
    assert count is not None  # the compiler has seen that the zones hang together
    return count


def engaged_with(fight: EncounterState, one: str, other: str) -> bool:
    """Whether two combatants are in melee with each other."""
    return _pair(one, other) in fight.engaged


def engage(fight: EncounterState, one: str, other: str) -> None:
    """Put two combatants in melee with each other, when they stand in the same zone."""
    zone = fight.combatants[one].zone
    pair = _pair(one, other)
    if one != other and zone is not None and zone == fight.combatants[other].zone \
            and pair not in fight.engaged:
        fight.engaged.append(pair)


def place(fight: EncounterState, ident: str, zone: str) -> bool:
    """Put a combatant in a zone, out of melee with everyone it leaves behind.

    Returns:
        Whether it stood anywhere else.
    """
    combatant = fight.combatants[ident]
    if combatant.zone == zone:
        return False
    combatant.zone = zone
    fight.engaged = [pair for pair in fight.engaged if ident not in pair]
    return True


def _pair(one: str, other: str) -> tuple[str, str]:
    """Two combatants in an order that does not depend on who is named first."""
    return (one, other) if one <= other else (other, one)
