"""Matching a player's line to an action: exact matches and the intent model's answer.

A line that names an action exactly needs no model: a digit (the 1-based
place in the menu), an action id, or one of the action's written
``examples``, compared whole after case and surrounding punctuation are
removed. Everything else goes to the intent model, when there is one.

The intent model answers a fixed schema, ``{"action_id": ..., "confidence":
...}``, where ``action_id`` is one of the available actions' ids or
``none``. The adapters send it as structured output (``response_schema``).
A model or server that ignores the schema may still answer in text, so the
parser also takes the JSON inside a code block or other words, a JSON
answer the token limit cut, and a bare id such as ``go_still.`` or
```go_still```. Whatever the form, the id is checked against the scene's
list; an answer that names no available action, or JSON that breaks the
schema, is a miss and is reported as one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from enum import Enum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# The answer that says no action fits.
NO_ACTION = "none"

# Characters stripped from both ends of the intent model's answer: whitespace,
# Markdown code marks, quotes and sentence punctuation.
_ANSWER_TRIM = " \t\r\n`'\".,;:!?*"

# Characters stripped from both ends of a player's line before an exact match.
_INPUT_TRIM = " \t\r\n.,;:!?'\"`*()"

# The action id in a JSON answer, also when the JSON was cut before its end.
_ACTION_ID = re.compile(r'"action_id"\s*:\s*"([^"]*)"')


class MatchableAction(Protocol):
    """What exact matching reads of an action."""

    id: str
    label: str
    description: str
    examples: list[str]


class IntentOutcome(str, Enum):
    """What the intent model made of the player's line."""
    MATCH = "match"  # it named one of the available actions
    NONE = "none"    # it said explicitly that no action matches
    ERROR = "error"  # the call failed
    MISS = "miss"    # the answer named no available action or broke the schema


class IntentResult(BaseModel):
    """The intent model's verdict on one line of player input.

    Attributes:
        outcome: Match, none, error or miss.
        action: The matched action, for a match.
        confidence: The model's confidence from 0 to 1, when it gave one.
        raw: The model's answer as it came, for a miss.
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    outcome: IntentOutcome
    action: Any = None
    confidence: float | None = None
    raw: str = ""


class IntentAnswer(BaseModel):
    """The intent model's answer in the fixed schema.

    Attributes:
        action_id: An available action's id, or ``none``.
        confidence: How sure the model is, from 0 to 1. A bare id answer
            has none.
    """
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1)
    confidence: float | None = Field(default=None, ge=0, le=1)


def intent_schema(action_ids: list[str]) -> dict[str, Any]:
    """The JSON schema the intent model's answer must follow.

    Every property is required and no other is allowed, which strict
    structured output on OpenAI and Azure asks for. The range of
    ``confidence`` is checked by ``IntentAnswer`` after the answer, since
    not every provider takes number bounds in a schema.

    Args:
        action_ids: The ids of the actions available now.

    Returns:
        The schema, with ``action_id`` limited to the ids and ``none``.
    """
    return {
        "type": "object",
        "properties": {
            "action_id": {"type": "string", "enum": [*action_ids, NO_ACTION]},
            "confidence": {"type": "number"},
        },
        "required": ["action_id", "confidence"],
        "additionalProperties": False,
    }


def normalize_intent_answer(answer: str) -> str:
    """Reduce the intent model's raw answer to a bare, lower-case id.

    Args:
        answer: The model's text, e.g. ``"`go_still`."`` or ``"None."``.

    Returns:
        The answer without surrounding whitespace, backticks, quotes or
        punctuation, lower-cased, e.g. ``"go_still"`` or ``"none"``.
    """
    return answer.strip(_ANSWER_TRIM).lower()


def _normalize_line(text: str) -> str:
    """A line for an exact comparison: lower case, trimmed, single spaces."""
    return " ".join(text.lower().strip(_INPUT_TRIM).split())


def match_exact(player_input: str, available: Sequence[MatchableAction],
                barred: Sequence[MatchableAction] = ()) -> MatchableAction | None:
    """The action a line names exactly, without a model.

    In order: a number is the 1-based place in the available actions; an
    action id matches ignoring case and surrounding punctuation; a written
    example matches when the whole line equals it the same way. An example
    that two available actions share names neither.

    Args:
        player_input: The player's line.
        available: The actions the player can take now.
        barred: Those that could be taken if they were possible now. One of
            them is named only when no available action is, and by its id or
            an example, never by a number. Where several share the example
            the first will do, since none of them is done.

    Returns:
        The action, or None.
    """
    text = player_input.lower().strip(_INPUT_TRIM)
    if text.isdecimal():
        index = int(text) - 1
        if 0 <= index < len(available):
            return available[index]
    for action in available:
        if action.id.lower() == text:
            return action
    line = _normalize_line(player_input)
    if not line:
        return None

    def named(actions: Sequence[MatchableAction]) -> list[MatchableAction]:
        return [action for action in actions
                if any(_normalize_line(example) == line for example in action.examples)]

    meant = named(available)
    if not meant:
        meant = [action for action in barred if action.id.lower() == text] or named(barred)[:1]
    return meant[0] if len(meant) == 1 else None


def _json_dict(raw: str) -> dict[str, Any] | None:
    """The JSON object from the first ``{`` to the last ``}`` of an answer, or None."""
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end < start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_intent_answer(raw: str, available: list[MatchableAction]) -> IntentResult:
    """Read the intent model's answer and check it against the available actions.

    The answer is read as JSON in the fixed schema when it holds an object;
    as the ``action_id`` of a JSON answer that was cut before its end; and
    otherwise as a bare id. ``none`` is an explicit no action.

    Args:
        raw: The model's answer as it came.
        available: The actions the player can take now.

    Returns:
        A match with the action and the confidence, an explicit none, or a
        miss with the raw answer when the id names no available action or a
        JSON object breaks the schema.
    """
    confidence: float | None = None
    data = _json_dict(raw)
    if data is not None:
        try:
            answer = IntentAnswer.model_validate(data)
        except ValidationError:
            return IntentResult(outcome=IntentOutcome.MISS, raw=raw)
        action_id = normalize_intent_answer(answer.action_id)
        confidence = answer.confidence
    else:
        found = _ACTION_ID.search(raw)
        action_id = normalize_intent_answer(found.group(1) if found else raw)

    if action_id == NO_ACTION:
        return IntentResult(outcome=IntentOutcome.NONE, confidence=confidence)
    for action in available:
        if action.id.lower() == action_id:
            return IntentResult(outcome=IntentOutcome.MATCH, action=action, confidence=confidence)
    return IntentResult(outcome=IntentOutcome.MISS, raw=raw)
