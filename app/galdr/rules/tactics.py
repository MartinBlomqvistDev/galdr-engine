"""What someone no player plays does on its turn: the tactics tables.

A stat block names a table in the game's ``content/tactics.yaml``, or plays by
the ruleset's own. The rows are tried from the top, and the first that can be
done is the turn (``plan``):

- its ``when`` holds;
- it is aimed at nobody, or at one of the enemies, or of those ``from`` lists,
  that fit ``among`` and that at least one of its steps could be done to now,
  the one ``pick`` says;
- at least one of its steps can be done now.

A condition that has no value, or that divides by zero, does not hold, and a
list that cannot be worked out holds nobody.

Then its steps are taken in order, each looked up anew (``fitting``), so that a
step towards someone and a blow at them serve both far away and close by. One
that cannot be done when its turn comes is skipped.

A step is only ever one of the choices the menu gives for the one acting
(``galdr.story.runner``), the same that a player would be offered. So nobody
does what the rules do not let it, and no model chooses anything. Where
several are equal a draw decides, which the journal keeps, and the same seed
gives the same moves.

``enemies`` in a table are those on the other side from the one acting, so a
table serves both sides. A persona of ``proofs.yaml`` is such a table for the
player characters (``galdr.prove.trials``). This module names no action,
condition or zone.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from galdr.expr.dice_grammar import Dice
from galdr.expr.lexer import ExprError
from galdr.pkg.expressions import AIMED, PARAM_TYPES, TARGET, TURN
from galdr.rules.context import Frame, LiveContext
from galdr.rules.spatial import distance, steps

if TYPE_CHECKING:
    from galdr.pkg.schemas import TacticRow, TacticStep, TacticTable, TacticTarget
    from galdr.story.runner import Choice

__all__ = ["CHOICE", "Plan", "drawn", "fitting", "plan"]

# What the draw between equals is for, in its key and in the journal.
CHOICE = "choice"


@dataclass(frozen=True)
class Plan:
    """The row someone acts by this turn, and whom it is aimed at.

    Attributes:
        row: The row.
        target: The combatant it is aimed at; None for a row aimed at nobody.
    """

    row: TacticRow
    target: str | None

    @property
    def frame(self) -> Frame:
        """The names the row's steps read."""
        return _aimed(self.target)


def plan(ctx: LiveContext, actor: str, table: TacticTable, among: str | None,
         choices: Sequence[Choice]) -> Plan | None:
    """The first row of a table that can be done now, with its target.

    Args:
        ctx: The rules context of the turn.
        actor: The one acting.
        table: Its table.
        among: Which of the enemies any table may aim at at all, an expression
            that reads ``target``.
        choices: What it can do now.

    Returns:
        The row and its target; None when no row can be done.
    """
    for row in table.rows:
        if not _holds(ctx, row.when, Frame(TURN)):
            continue
        if row.target is None:
            if any(fitting(ctx, actor, step, Frame(TURN), choices) for step in row.do):
                return Plan(row, None)
            continue
        try:
            listed = ctx.evaluate(row.target.from_ or "enemies", Frame(TURN))
        except ExprError:
            continue
        assert isinstance(listed, tuple)
        fit = []
        for one in dict.fromkeys(map(str, listed)):
            frame = _aimed(one)
            if (row.target.from_ is not None or _holds(ctx, among, frame)) \
                    and _holds(ctx, row.target.among, frame) \
                    and any(fitting(ctx, actor, step, frame, choices) for step in row.do):
                fit.append(one)
        if fit:
            return Plan(row, drawn(ctx, _best(ctx, actor, row.target, fit)))
    return None


def _holds(ctx: LiveContext, source: str | None, frame: Frame) -> bool:
    """Whether a table's condition holds; one that cannot be worked out does not."""
    try:
        return ctx.holds(source, frame)
    except ExprError:
        return False


def fitting(ctx: LiveContext, actor: str, step: TacticStep, frame: Frame,
            choices: Sequence[Choice]) -> list[Choice]:
    """The choices that are what a step says, all as good.

    Args:
        ctx: The rules context of the turn.
        actor: The one acting.
        step: The step.
        frame: The names it reads, ``target`` among them when its row has one.
        choices: What the actor can do now.

    Returns:
        The choices; none when the step cannot be done now. Of those that go
        to a zone, only the ones that come nearest to where the step is
        headed, and nearer than the one acting stands.
    """
    if not _holds(ctx, step.when, frame):
        return []
    fit = []
    for choice in choices:
        held: dict[str | None, list[str]] = {}
        for slot, value in choice.slots.items():
            held.setdefault(choice.frame.kind(slot), []).append(value)
        used = choice.item == step.item if choice.item else \
            step.item is None or step.item in held.get("item", ())
        if choice.name == step.action and used \
                and ("actor" not in held or frame.names.get(TARGET) in held["actor"]):
            fit.append((held.get("zone", [""])[0], choice))
    if step.toward is None or not fit:
        return [choice for _, choice in fit]
    fight = ctx.state.mode
    assert fight is not None
    zones = ctx.book.zones(fight.id)
    try:
        goal = ctx.evaluate(step.toward, frame, PARAM_TYPES["zone"])
    except ExprError:
        return []
    here = fight.combatants[actor].zone
    if here is None or not isinstance(goal, str):
        return []
    left = {zone: steps(zones, zone, goal) for zone in (here, *(zone for zone, _ in fit)) if zone}
    nearest = min((far for far in left.values() if far is not None), default=None)
    return [choice for zone, choice in fit
            if nearest is not None and left.get(zone) == nearest != left[here]]


def drawn[T](ctx: LiveContext, equal: Sequence[T]) -> T:
    """One of several as good; a draw decides when there is more than one."""
    return equal[ctx.roll(Dice(1, len(equal)), CHOICE)[0] - 1] if len(equal) > 1 else equal[0]


def _aimed(target: str | None) -> Frame:
    """The names a row reads once it is aimed at someone."""
    if target is None:
        return Frame(TURN)
    return Frame(TURN).bind(AIMED, target)


def _best(ctx: LiveContext, actor: str, target: TacticTarget, fit: list[str]) -> list[str]:
    """Those of the ones that fit that a row's ``pick`` puts first."""
    fight = ctx.state.mode
    assert fight is not None
    zones = ctx.book.zones(fight.id)
    measures: dict[str, Callable[[str], Any]] = {
        "nearest": lambda one: distance(zones, fight, actor, one),
        "lowest_hp": lambda one: ctx.field("actor", one, "hp"),
        "highest_hp": lambda one: -ctx.field("actor", one, "hp"),
        "any": lambda one: 0,
    }
    measured = {one: measures[target.pick](one) for one in fit}
    return [one for one in fit if measured[one] == min(measured.values())]
