"""Warnings on a compiled package that stop nothing.

A lint names something the dramatist probably wants to fix but that the
engine can play as it stands. ``galdr validate`` and ``galdr migrate`` print
every warning and still compile. Two lints exist so far: an action without
``examples``, which is what ``galdr migrate`` writes for a format 1 action
that has none, and a scene where every action leads on, so the group cannot
do anything there and stay (decision 38).
"""

from __future__ import annotations

from galdr.pkg.compiler import CompiledPackage
from galdr.pkg.schemas import Action


def lint(package: CompiledPackage) -> list[str]:
    """Return one warning line per lint hit, in scene and action order.

    Args:
        package: The compiled package.

    Returns:
        The warnings, each naming the scene and the action; empty when
        nothing is hit.
    """
    warnings: list[str] = []
    for ref, scene in package.scenes.items():
        for action in scene.actions:
            # An action with match: any takes any line and is never matched.
            if not action.examples and action.match != "any":
                warnings.append(
                    f"scene {ref}, action {action.id}: no examples; "
                    "add a few lines a player might say for it"
                )
        if scene.actions and all(_leads_on(action) for action in scene.actions):
            warnings.append(
                f"scene {ref}: every action leads on; give the group something to do here "
                "that keeps it in the scene"
            )
    return warnings


def _leads_on(action: Action) -> bool:
    """Whether every way an action can end moves the group to another scene."""
    lists = [action.do] if action.check is None else list(action.outcomes.values())
    return all(any(effect.goto is not None for effect in effects) for effects in lists)
