"""A scene's triggers after a turn, and the key that keeps `once` for the whole group save.

A trigger runs its effects when its condition holds after a turn. The engine
reads the triggers of the scene the turn ended in, in order; a trigger whose
effects move the session on ends that scene's pass, and the next scene's
triggers are read in turn. At most ``limits.trigger_chain`` triggers fire in
one turn; a turn that wants more is reported with the chain.

A trigger with ``once`` fires at most once for the group in the whole save,
across visits, evenings and resumptions: its key, the package's id, the
scene's full id and the trigger's id, goes into the session's
``fired_triggers``, which the group save keeps (decision 39). A trigger whose
``goto`` leads to a scene that cannot be entered does not run, so it has not
fired and is tried again after the next turn.
"""

from __future__ import annotations

from collections.abc import Callable

from galdr.pkg.schemas import Trigger

__all__ = ["due", "trigger_key"]


def trigger_key(package: str, scene_ref: str, trigger_id: str) -> str:
    """The key of a trigger in ``fired_triggers``.

    Args:
        package: The package's id; two packages with the same scene and
            trigger ids fire one each.
        scene_ref: The scene as ``evening/scene``; a trigger id is unique only
            in its scene.
        trigger_id: The trigger's id.
    """
    return f"{package}/{scene_ref}#{trigger_id}"


def due(triggers: list[Trigger], fired: list[str], package: str, scene_ref: str,
        holds: Callable[[Trigger], bool]) -> Trigger | None:
    """The first trigger of a scene that fires now, or None.

    Args:
        triggers: The scene's triggers, in order.
        fired: The keys of the ``once`` triggers already fired, and of the
            triggers fired earlier in this pass.
        package: The package's id.
        scene_ref: The scene, as ``evening/scene``.
        holds: Whether a trigger's condition holds.
    """
    for trigger in triggers:
        if trigger_key(package, scene_ref, trigger.id) in fired:
            continue
        if holds(trigger):
            return trigger
    return None
