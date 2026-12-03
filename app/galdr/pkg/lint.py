"""Warnings on a compiled package that stop nothing.

A lint names something the dramatist probably wants to fix but that the
engine can play as it stands. ``galdr validate`` and ``galdr migrate`` print
every warning and still compile. One lint exists so far: an action without
``examples``, which is what ``galdr migrate`` writes, since a format 1 action
has nothing to take them from.
"""

from __future__ import annotations

from galdr.pkg.compiler import CompiledPackage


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
            if not action.examples:
                warnings.append(
                    f"scene {ref}, action {action.id}: no examples; "
                    "add a few lines a player might say for it"
                )
    return warnings
