"""Matching a player's line to an action without a model.

A line that names an action exactly needs no model: a digit (the 1-based
place in the menu), an action id, or one of the action's written
``examples``, compared whole after case and surrounding punctuation are
removed. Everything else goes to the intent model, when there is one.
"""

from __future__ import annotations

from typing import Protocol

# Characters stripped from both ends of a player's line before an exact match.
_INPUT_TRIM = " \t\r\n.,;:!?'\"`*()"


class MatchableAction(Protocol):
    """What exact matching reads of an action."""

    id: str
    label: str
    description: str


def _normalize_line(text: str) -> str:
    """A line for an exact comparison: lower case, trimmed, single spaces."""
    return " ".join(text.lower().strip(_INPUT_TRIM).split())


def match_exact(player_input: str, available: list[MatchableAction]) -> MatchableAction | None:
    """The action a line names exactly, without a model.

    In order: a number is the 1-based place in the available actions; an
    action id matches ignoring case and surrounding punctuation; a written
    example matches when the whole line equals it the same way. An example
    that two available actions share names neither.

    Args:
        player_input: The player's line.
        available: The actions the player can take now.

    Returns:
        The action, or None.
    """
    text = player_input.lower().strip(_INPUT_TRIM)
    if text.isdigit():
        index = int(text) - 1
        if 0 <= index < len(available):
            return available[index]
    for action in available:
        if action.id.lower() == text:
            return action
    line = _normalize_line(player_input)
    if not line:
        return None
    named = [
        action for action in available
        if any(_normalize_line(example) == line for example in getattr(action, "examples", []))
    ]
    return named[0] if len(named) == 1 else None
