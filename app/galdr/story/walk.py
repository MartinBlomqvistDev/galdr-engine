"""Whether a line says that the group goes somewhere (decision 38).

A room's name in a line that is not about the group going moves no one. A
line is about it when it holds one of the language package's ``meta.go``
phrases, no negation and no word of ``matcher.no_walk``, and when the one who
goes is the group: the nearest person named before the phrase is one of
``matcher.group_words``, or no one is named at all. Someone else is a word of
``matcher.other_words`` or a cast member who is present; a cast member named
after the phrase, in a line without a word for the group, is taken for the
one who is told to go.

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


def group_goes(line: str, lang: Lang, cast: Sequence[str]) -> bool:
    """Whether a line says that the group, or the player, goes somewhere.

    Args:
        line: The player's line.
        lang: The language it is said in.
        cast: The spoken names of the cast members who are present.
    """
    words = normalize_phrase(line).split()
    matcher = lang.pack.matcher
    if _last(words, (*matcher.negations, *matcher.no_walk)) >= 0:
        return False
    for place in (i for phrase in lang.phrases("meta.go") for i in _places(words, phrase)):
        before = words[:place]
        group = _last(before, matcher.group_words)
        if group < 0 and _last(words, cast) >= 0:
            continue
        if group >= _last(before, (*matcher.other_words, *cast)):
            return True
    return False
