"""The prompt composer: the narrator's messages from data.

``build_outcome_direction`` states what the engine decided in a turn, in the
scenario's language and without numbers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from galdr.core.turn import TurnResolution
    from galdr.pkg.lang import Lang


def build_outcome_direction(resolution: TurnResolution | None, actor: str, lang: Lang) -> str:
    """State what the engine decided this turn, in words and without numbers.

    Every word comes from the language package: the heading and lines under
    ``prompt.outcome``, the actor line ``prompt.outcome_actor``, the result
    tiers under ``prompt.tiers``, the ability names under ``prompt.abilities``
    and ``prompt.no_action``.

    Args:
        resolution: The turn's resolution, or None when there was none.
        actor: Who acted.
        lang: The scenario's language package.

    Returns:
        An outcome block: actor, the matched action's label and
        description, and the result tier, or that no action was resolved.
    """
    heading = lang.text("prompt.outcome.heading")
    if resolution is None or resolution.action is None:
        return f"{heading}\n{lang.text('prompt.no_action')}"
    action = resolution.action
    lines = [
        heading,
        lang.text("prompt.outcome_actor", actor=actor),
        lang.text("prompt.outcome.action", label=action.label),
    ]
    if action.description:
        lines.append(lang.text("prompt.outcome.meaning", description=action.description))
    if resolution.dice is None:
        lines.append(lang.text("prompt.outcome.no_roll"))
    else:
        tier = lang.text(f"prompt.tiers.{resolution.dice.narrative_quality}")
        ability = lang.text(f"prompt.abilities.{resolution.dice.ability.value}")
        lines.append(lang.text("prompt.outcome.rolled", ability=ability, tier=tier))
    if resolution.blocked:
        lines.append(lang.text("prompt.outcome.blocked"))
    return "\n".join(lines)
