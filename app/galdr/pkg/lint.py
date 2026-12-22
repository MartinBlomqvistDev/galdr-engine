"""Warnings on a compiled package that stop nothing.

A lint names something the dramatist probably wants to fix but that the
engine can play as it stands. ``galdr validate`` and ``galdr migrate`` print
every warning and still compile. There are six:

- An action without ``examples``, which is what ``galdr migrate`` writes for
  a format 1 action that has none.
- A scene where every action leads on, so the group cannot do anything there
  and stay (decision 38). An action leads on when every way it can end does:
  each tier of its check, the ones without effects among them, and both sides
  of an ``if``. An action that begins an encounter keeps the group in the
  scene until the encounter ends, so it does not lead on.
- An encounter with nobody on the other side.
- Two in an encounter with one name.
- Two zones of an encounter that can be called the same.
- A device's action whose label leaves out what it is aimed at, so the menu
  holds the same words more than once.
"""

from __future__ import annotations

from galdr.pkg.compiler import CompiledPackage
from galdr.pkg.lang import normalize_phrase, template_slots
from galdr.pkg.schemas import Action, Effect
from galdr.rules.effects import outcome_effects
from galdr.rules.rulesets import Ruleset, load_ruleset


def lint(package: CompiledPackage) -> list[str]:
    """Return one warning line per lint hit, in scene and action order.

    Args:
        package: The compiled package.

    Returns:
        The warnings, each naming the scene and the action; empty when
        nothing is hit.
    """
    warnings: list[str] = []
    ruleset = load_ruleset(package.game.ruleset.use)
    for ref, scene in package.scenes.items():
        for action in scene.actions:
            # An action with match: any takes any line and is never matched.
            if not action.examples and action.match != "any":
                warnings.append(
                    f"scene {ref}, action {action.id}: no examples; "
                    "add a few lines a player might say for it"
                )
        if scene.actions and all(_leads_on(action, ruleset) for action in scene.actions):
            warnings.append(
                f"scene {ref}: every action leads on; give the group something to do here "
                "that keeps it in the scene"
            )
    for ident, item in (package.items or {}).items():
        for action in item.actions:
            for slot in sorted(set(action.slots) - template_slots(action.label)):
                warnings.append(
                    f"item {ident}, action {action.id}: its label does not say {{{{ slot.{slot} }}}}, "
                    "so a player cannot tell its choices apart"
                )
    blocks, cast = package.statblocks or {}, package.cast.members
    pcs = package.party.pcs if package.party is not None else {}
    for ident, encounter in (package.encounters or {}).items():
        called: dict[str, str] = {actor: pc.name for actor, pc in pcs.items()}
        for one in encounter.combatants:
            name = cast[one.ref].name if one.ref in cast else one.name or blocks[one.ref].name
            same = next((other for other, taken in called.items() if taken == name), None)
            if same is not None:
                warnings.append(
                    f"encounter {ident}: {same} and {one.id or one.ref} are both called "
                    f"'{name}', so a player cannot tell them apart; give one a name here"
                )
            called[one.id or one.ref] = name
        places: dict[str, str] = {}
        for zone_id, zone in (encounter.zones or {}).items():
            for spoken in (zone.name, *zone.spoken_aliases):
                other = places.setdefault(normalize_phrase(spoken), zone_id)
                if other != zone_id:
                    warnings.append(
                        f"encounter {ident}: the zones {other} and {zone_id} are both called "
                        f"'{spoken}', so a player cannot tell them apart"
                    )
        sides = {
            one.side or blocks[cast[one.ref].statblock if one.ref in cast else one.ref].side
            for one in encounter.combatants
        }
        if "hostile" not in sides:
            warnings.append(
                f"encounter {ident}: nobody is on the hostile side, so in a fight the party "
                "has won at once"
            )
    return warnings


def _leads_on(action: Action, ruleset: Ruleset) -> bool:
    """Whether every way an action can end moves the group to another scene."""
    if action.check is None:
        return _goes(action.do, ruleset)
    return _every_tier_goes(action.check.use, action.outcomes, ruleset)


def _every_tier_goes(kind: str, outcomes: dict[str, list[Effect]], ruleset: Ruleset) -> bool:
    """Whether a check leads on whatever its tier, also where no effects are written."""
    return all(_goes(outcome_effects(outcomes, tier.id, tier.group == "success"), ruleset)
               for tier in ruleset.tiers(kind))


def _goes(effects: list[Effect], ruleset: Ruleset) -> bool:
    """Whether a list of effects always goes to a scene."""
    for effect in effects:
        if effect.goto is not None:
            return True
        if effect.if_ is not None and all(
                _goes(branch or [], ruleset) for branch in (effect.then, effect.else_)):
            return True
        if effect.check is not None and _every_tier_goes(
                effect.check.use, effect.check.outcomes, ruleset):
            return True
    return False
