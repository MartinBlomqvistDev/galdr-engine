"""Content filtering — two layers: prompt-level (pre-generation) and regex (post-generation).

Prompt instructions are probabilistic; the LLM can ignore them. Regex is
deterministic. Hard safety requirements need the deterministic layer.

The words come from data, never from this module: the safety floor's words
from the language package (``guards.safety_floor_stems``) and the topics a
node forbids from the scenario. Each is matched as a whole word or phrase,
ignoring case, with any whitespace between the words of a phrase. A blocked
sentence carries no replacement text: the engine decides what is said
instead.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection

logger = logging.getLogger(__name__)


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    """A whole-word, case-insensitive pattern for a word or phrase."""
    words = r"\s+".join(re.escape(word) for word in phrase.split())
    return re.compile(rf"\b{words}\b", re.IGNORECASE)


class ContentFilter:
    """Filters AI-generated text before it reaches the player.

    Args:
        floor_words: The safety floor, blocked in every game.
        forbidden_topics: The node's forbidden topics.
    """

    def __init__(self, floor_words: Collection[str], forbidden_topics: list[str] | None = None):
        self.forbidden_topics = forbidden_topics or []
        self._floor_patterns = [_phrase_pattern(word) for word in floor_words if word.strip()]
        self._topic_patterns: list[re.Pattern[str]] = []
        for topic in self.forbidden_topics:
            try:
                self._topic_patterns.append(re.compile(rf"\b{re.escape(topic)}\b", re.IGNORECASE))
            except re.error:
                logger.warning(f"Invalid pattern for topic: {topic}")

    def check(self, text: str) -> "FilterResult":
        """Run all filter layers in order. Returns a FilterResult with the final text."""
        # Global hard blocks
        for pattern in self._floor_patterns:
            if pattern.search(text):
                logger.warning(f"Globally blocked content matched: {pattern.pattern}")
                return FilterResult(passed=False, reason="global_block")

        # Per-node soft blocks
        for pattern in self._topic_patterns:
            if pattern.search(text):
                logger.info(f"Node-blocked topic matched: {pattern.pattern}")
                return FilterResult(passed=False, reason="node_block")

        # Length cap — truncate rather than block
        word_count = len(text.split())
        if word_count > 500:
            logger.info(f"Response too long ({word_count} words), truncating")
            truncated = " ".join(text.split()[:300]) + "..."
            return FilterResult(passed=True, text=truncated, truncated=True)

        return FilterResult(passed=True, text=text)


class FilterResult:
    def __init__(
        self,
        passed: bool,
        text: str = "",
        reason: str = "",
        truncated: bool = False,
    ):
        self.passed = passed
        self.text = text if passed else ""
        self.reason = reason
        self.truncated = truncated
