"""Seats at the table, and who a player talks to (decision 32).

Each seat remembers the cast member it last talked to, and the table
remembers the cast member who last talked to it. Both live in memory only:
a loaded session starts with them empty.

The addressee of a line is found in a fixed order. First a name or a spoken
alias of a present cast member in the line; else the cast member the seat
last talked to, if still present; else the cast member who last talked to
the table, if still present; else none. In a game whose narrator is briefed
by version 2, a line that calls on another player character, and on nobody
present, is for that one's player, and a new scene forgets who was talked to.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from galdr.pkg.lang import normalize_phrase

__all__ = ["Seats", "called_on", "named_members"]


def named_members(line: str, present: Mapping[str, Sequence[str]]) -> list[str]:
    """The cast members a line names, in the order they are present.

    Args:
        line: The words.
        present: The cast members who can be talked to, each with its spoken
            names.
    """
    words = f" {normalize_phrase(line)} "
    return [
        member for member, names in present.items()
        if any(f" {normalize_phrase(name)} " in words for name in names if name.strip())
    ]


def called_on(line: str, names: Sequence[str]) -> bool:
    """Whether a line calls on one of those named: "Viggo, can you see it?".

    The name is the first or the last word between two punctuation marks.
    One in the middle is somebody the line is about.
    """
    parts = [f" {normalize_phrase(part)} " for part in re.split(r"[.,;:!?\u2026]", line)]
    called = [f" {normalize_phrase(name)} " for name in names if name.strip()]
    return any(part.startswith(name) or part.endswith(name) for part in parts for name in called)


@dataclass
class Seats:
    """The seats' memory for one session."""

    last_addressee: dict[str, str] = field(default_factory=dict)
    table_speaker: str | None = None

    def forget(self) -> None:
        """Forget who was talked to: the group has come to another place."""
        self.last_addressee.clear()
        self.table_speaker = None

    def addressee(self, seat: str, line: str, present: Mapping[str, Sequence[str]]) -> str | None:
        """Who a line from a seat talks to.

        Args:
            seat: The seat that spoke.
            line: The words.
            present: The cast members who can be talked to here, each with
                its spoken names, name first.

        Returns:
            A cast member's id, or None.
        """
        named = named_members(line, present)
        if named:
            return named[0]
        last = self.last_addressee.get(seat)
        if last in present:
            return last
        return self.table_speaker if self.table_speaker in present else None

    def talked_to(self, seat: str, member: str) -> None:
        """Remember that a seat talked to a cast member."""
        self.last_addressee[seat] = member

    def spoke_to_the_table(self, member: str) -> None:
        """Remember that a cast member talked to the table."""
        self.table_speaker = member

