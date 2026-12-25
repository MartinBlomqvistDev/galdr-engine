"""Whether a line says that the group goes somewhere (decision 38).

A room's name in a line that is not about the group going moves no one. A
line is about it when it holds one of the language package's ``meta.go``
phrases, in a sentence without a word of ``matcher.no_walk`` and with no
negation before the phrase, and when the one who goes is the group: the
nearest person named before the phrase is one of ``matcher.group_words``, or
no one is named at all. Someone else is a word of ``matcher.other_words`` or a
cast member who is present; a cast member named after the phrase, in a line
without a word for the group, is taken for the one who is told to go.

A line that only might be about the group is left to the matcher. A walk that
was not meant cannot be taken back, while a player who is not understood can
say it again.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from galdr.pkg.lang import normalize_phrase

if TYPE_CHECKING:
    from galdr.pkg.lang import Lang

__all__ = ["group_goes"]


def _places(words: Sequence[str], phrase: str) -> list[int]:
    """Where a phrase begins in a line, both as normalized words."""
    wanted = normalize_phrase(phrase).split()
    return [i for i in range(len(words) - len(wanted) + 1)
            if wanted and list(words[i:i + len(wanted)]) == wanted]


def _last(words: Sequence[str], phrases: Iterable[str]) -> int:
    """Where the last of some phrases begins in a line, or -1."""
    return max((place for phrase in phrases for place in _places(words, phrase)), default=-1)


def _sentences(line: str) -> list[list[str]]:
    """A line's sentences, each as normalized words."""
    for stop in ".!?":
        line = line.replace(stop, "\n")
    return [normalize_phrase(sentence).split() for sentence in line.splitlines()]


def group_goes(line: str, lang: Lang, cast: Sequence[str]) -> str:
    """Where a line says that the group, or the player, goes.

    Args:
        line: The player's line.
        lang: The language it is said in.
        cast: The spoken names of the cast members who are present.

    Returns:
        What the sentence says after the words for going, normalized; empty
        when the line does not say that the group goes anywhere.
    """
    matcher = lang.pack.matcher
    phrases = [normalize_phrase(phrase).split() for phrase in lang.phrases("meta.go")]
    called = _last(normalize_phrase(line).split(), cast) >= 0
    said: list[str] = []
    for words in _sentences(line):
        asks = _last(words, matcher.no_walk) >= 0
        for place, length in sorted((i, len(phrase)) for phrase in phrases if not asks
                                    for i in _places(words, " ".join(phrase))):
            if _last(words[:place], matcher.negations) >= 0:
                continue
            before = [*said, *words[:place]]
            group = _last(before, matcher.group_words)
            if group < 0 and called:
                continue
            if group >= _last(before, (*matcher.other_words, *cast)):
                return " ".join(words[place + length:])
        said += words
    return ""
