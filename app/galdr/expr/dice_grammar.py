"""Dice strings: ``NdS``, and ``NdSkhK`` or ``NdSklK`` to keep the highest or lowest dice.

A dice string names how many dice are rolled, how many sides each has and,
optionally, how many of them count:

- ``2d8``: two eight-sided dice, both counted;
- ``2d20kh1``: two twenty-sided dice, the highest kept (advantage);
- ``2d20kl1``: the same, the lowest kept (disadvantage).

The grammar is closed and strict: lower-case ``d``, ``kh`` and ``kl``, no
spaces, no signs and no leading zeros. A modifier is not part of a dice
string; a ``roll`` effect adds it with ``plus``. Every failure is an
``ExprError`` with the code ``expr.dice`` and the offset of the first
character that does not fit, so the author sees where the string breaks.

``parse_dice`` reads a string into a ``Dice``; ``Dice.total`` counts a roll's
faces as the string says. Drawing the faces is the random number port's job
(plan, step 6).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from galdr.expr.lexer import ExprError

__all__ = ["MAX_COUNT", "MAX_SIDES", "Dice", "parse_dice"]

MAX_COUNT = 100
MAX_SIDES = 1000


@dataclass(frozen=True, slots=True)
class Dice:
    """A parsed dice string.

    Attributes:
        count: How many dice are rolled, 1 to ``MAX_COUNT``.
        sides: How many sides each die has, 2 to ``MAX_SIDES``.
        keep: ``all``, or ``high`` or ``low`` to keep that many of the
            highest or lowest dice.
        kept: How many dice count; ``count`` when all are kept.
    """

    count: int
    sides: int
    keep: Literal["all", "high", "low"] = "all"
    kept: int = 0

    def __post_init__(self) -> None:
        if self.keep == "all":
            object.__setattr__(self, "kept", self.count)

    def __str__(self) -> str:
        base = f"{self.count}d{self.sides}"
        if self.keep == "all":
            return base
        return f"{base}k{'h' if self.keep == 'high' else 'l'}{self.kept}"

    @property
    def lowest(self) -> int:
        """The lowest total the dice can give."""
        return self.kept

    @property
    def highest(self) -> int:
        """The highest total the dice can give."""
        return self.kept * self.sides

    def total(self, faces: Sequence[int]) -> int:
        """Count a roll: the sum of the dice the string keeps.

        Args:
            faces: One face per die, in the order drawn.

        Returns:
            The total.

        Raises:
            ExprError: The number of faces is not the number of dice, or a
                face is not on a die of this many sides.
        """
        if len(faces) != self.count:
            raise ExprError("expr.dice", f"{self} rolls {self.count} dice, not {len(faces)}.")
        for face in faces:
            if isinstance(face, bool) or not isinstance(face, int) or not 1 <= face <= self.sides:
                raise ExprError("expr.dice", f"{face!r} is not a face of a d{self.sides}.")
        if self.keep == "all":
            return sum(faces)
        ordered = sorted(faces, reverse=self.keep == "high")
        return sum(ordered[: self.kept])


def _number(text: str, start: int, what: str) -> tuple[int, int]:
    """Read a whole number at ``start``; return it and the offset after it."""
    end = start
    while end < len(text) and text[end].isascii() and text[end].isdigit():
        end += 1
    if end == start:
        found = f"'{text[start]}'" if start < len(text) else "the end"
        raise ExprError("expr.dice", f"{what} is a whole number, not {found}.", start)
    if text[start] == "0":
        raise ExprError("expr.dice", f"{what} has no leading zero.", start)
    return int(text[start:end]), end


def parse_dice(text: str) -> Dice:
    """Read a dice string such as ``2d20kh1``.

    Args:
        text: The dice string.

    Returns:
        The dice.

    Raises:
        ExprError: The string is not a dice string; the offset is the first
            character that does not fit.
    """
    if not text:
        raise ExprError("expr.dice", "a dice string such as 2d8 is empty here.", 0)
    count, at = _number(text, 0, "the number of dice")
    if at >= len(text) or text[at] != "d":
        found = f"'{text[at]}'" if at < len(text) else "the end"
        hint = " (write d in lower case)" if at < len(text) and text[at] == "D" else ""
        raise ExprError("expr.dice", f"'d' comes after the number of dice, not {found}{hint}.", at)
    sides, at = _number(text, at + 1, "the number of sides")
    sides_at = text.index("d") + 1
    keep: Literal["all", "high", "low"] = "all"
    kept = count
    if at < len(text):
        if text[at:at + 2] not in ("kh", "kl"):
            raise ExprError(
                "expr.dice", f"after the sides comes kh or kl, or nothing, not '{text[at:]}'.", at
            )
        keep = "high" if text[at + 1] == "h" else "low"
        kept_at = at + 2
        kept, at = _number(text, kept_at, "the number of dice kept")
        if at < len(text):
            raise ExprError("expr.dice", f"the dice string ends here, not '{text[at:]}'.", at)
        if kept >= count:
            raise ExprError(
                "expr.dice", f"keep fewer dice than the {count} rolled, not {kept}.", kept_at
            )
    if count > MAX_COUNT:
        raise ExprError("expr.dice", f"at most {MAX_COUNT} dice, not {count}.", 0)
    if not 2 <= sides <= MAX_SIDES:
        raise ExprError(
            "expr.dice", f"a die has 2 to {MAX_SIDES} sides, not {sides}.", sides_at
        )
    return Dice(count=count, sides=sides, keep=keep, kept=kept)
