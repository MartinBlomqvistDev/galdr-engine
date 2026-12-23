"""The content filter: the safety floor and a scene's forbidden topics, matched by stem.

Prompt instructions are probabilistic; the model can ignore them. This layer
is deterministic. Hard safety requirements need the deterministic layer.

The words come from data, never from this module: the safety floor's stems
from the language package (``guards.safety_floor_stems``, plus the stems a
game adds in its ``lang/<locale>.yaml``) and the topics a scene forbids from
the game. Matching ignores case and punctuation:

- A floor stem matches a word that starts with it, so ``självmord`` catches
  "självmordet" and ``suicid`` catches "suicide". A stem of several words
  matches those words in a row, each as the start of a word, so ``ta livet
  av sig`` catches "tar livet av sig".
- A forbidden topic matches a sentence that holds every content word of the
  topic, in any order, each as the start of a word. Content words are the
  topic's words of at least the language's ``matcher.min_prefix`` letters
  that are not stopwords, with the longest of the matcher's ``suffixes``
  removed when what is left still has ``min_prefix`` letters. So the topic
  "att sovarna lever" catches "Sovarna lever fortfarande." A topic without
  content words, such as "sex", is matched as its own words in a row, each a
  whole word, so it does not catch "sextant".

Both catch word choice, not meaning, and can give false alarms; a rewording
with other words passes.

A blocked sentence carries no replacement text: the engine decides what is
said instead. A long sentence is never cut here; the word cap in
``galdr.regi.guards`` ends an answer at a sentence boundary.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from functools import lru_cache

from galdr.pkg.schemas import Matcher

logger = logging.getLogger(__name__)

# The reasons a sentence is blocked, as journalled in a guard event.
SAFETY_FLOOR = "safety_floor"
FORBIDDEN_TOPIC = "forbidden_topic"


def words_of(text: str) -> list[str]:
    """Lower-case words of a text; every character that is not a letter or digit separates.

    Args:
        text: Any text.

    Returns:
        The words in order, e.g. ``["self", "harm"]`` for ``"Self-harm."``.
    """
    return list(_words(text))


@lru_cache(maxsize=4096)
def _words(text: str) -> tuple[str, ...]:
    return tuple("".join(ch if ch.isalnum() else " " for ch in text.lower()).split())


@lru_cache(maxsize=4096)
def stem_pattern(stem: str) -> re.Pattern[str] | None:
    """A pattern that finds a stem's words in a row, each as the start of a word.

    Args:
        stem: One word or several, such as ``"sexuellt övergrepp"``.

    Returns:
        The case-insensitive pattern, or None when the stem has no words.
    """
    parts = words_of(stem)
    if not parts:
        return None
    body = r"[\W_]+".join(rf"{re.escape(part)}\w*" for part in parts)
    return re.compile(rf"(?<!\w){body}", re.IGNORECASE)


@lru_cache(maxsize=4096)
def whole_words_pattern(phrase: str) -> re.Pattern[str] | None:
    """A pattern that finds a phrase's words in a row, each as a whole word.

    Args:
        phrase: One word or several, such as ``"sex"``.

    Returns:
        The case-insensitive pattern, or None when the phrase has no words.
    """
    parts = words_of(phrase)
    if not parts:
        return None
    body = r"[\W_]+".join(re.escape(part) for part in parts)
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


def topic_stems(topic: str, matcher: Matcher) -> list[str]:
    """The stems a forbidden topic is matched by: its content words, shortened.

    Args:
        topic: The topic as the author wrote it, e.g. ``"att sovarna lever"``.
        matcher: The language's matcher words: ``stopwords``, ``min_prefix``
            and ``suffixes``.

    Returns:
        One stem per content word, in order; empty when the topic has none.
    """
    return list(_stems(topic, tuple(matcher.stopwords), tuple(matcher.suffixes),
                       matcher.min_prefix))


@lru_cache(maxsize=4096)
def _stems(topic: str, stopwords: tuple[str, ...], suffixes: tuple[str, ...],
           min_prefix: int) -> tuple[str, ...]:
    passed = {word.lower() for word in stopwords}
    longest = sorted(suffixes, key=len, reverse=True)
    stems: list[str] = []
    for word in _words(topic):
        if len(word) < min_prefix or word in passed:
            continue
        for suffix in longest:
            if word.endswith(suffix) and len(word) - len(suffix) >= min_prefix:
                word = word[: -len(suffix)]
                break
        stems.append(word)
    return tuple(stems)


class ContentFilter:
    """Checks one generated sentence against the safety floor and the forbidden topics.

    Args:
        floor_stems: The safety floor, blocked in every game.
        forbidden_topics: The scene's forbidden topics.
        matcher: The language's matcher words, for the topics' content
            words. None matches each topic as its words in a row, each a
            whole word.
    """

    def __init__(
        self,
        floor_stems: Collection[str],
        forbidden_topics: Sequence[str] | None = None,
        matcher: Matcher | None = None,
    ):
        self.forbidden_topics = list(forbidden_topics or [])
        self._floor_patterns = [p for p in map(stem_pattern, floor_stems) if p is not None]
        self._topics: list[tuple[str, list[re.Pattern[str]]]] = []
        for topic in self.forbidden_topics:
            stems = topic_stems(topic, matcher) if matcher is not None else []
            patterns = [p for p in map(stem_pattern, stems) if p is not None]
            if not patterns:
                whole = whole_words_pattern(topic)
                patterns = [whole] if whole is not None else []
            if patterns:
                self._topics.append((topic, patterns))

    def check(self, text: str) -> FilterResult:
        """Check a sentence: the safety floor first, then the forbidden topics.

        Args:
            text: One generated sentence.

        Returns:
            Passed with the text unchanged, or blocked with the reason
            ``safety_floor`` or ``forbidden_topic`` and no text.
        """
        for pattern in self._floor_patterns:
            if pattern.search(text):
                logger.warning("The safety floor matched: %s", pattern.pattern)
                return FilterResult(passed=False, reason=SAFETY_FLOOR)
        for topic, patterns in self._topics:
            if all(pattern.search(text) for pattern in patterns):
                logger.info("A forbidden topic matched: %s", topic)
                return FilterResult(passed=False, reason=FORBIDDEN_TOPIC)
        return FilterResult(passed=True, text=text)


class FilterResult:
    """What the filter made of a sentence.

    Attributes:
        passed: Whether the sentence may be spoken.
        text: The sentence when it passed, else empty.
        reason: Why it was blocked: ``safety_floor`` or ``forbidden_topic``.
    """

    def __init__(self, passed: bool, text: str = "", reason: str = ""):
        self.passed = passed
        self.text = text if passed else ""
        self.reason = reason
