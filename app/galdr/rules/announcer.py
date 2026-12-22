"""What the announcer says of the rules in a turn (decision 13).

The announcer is a voice of a game's own (``announcer`` in ``game.yaml``)
that says what the rules decide, before the narrator tells it: whose turn it
is, what is rolled for and how good the odds are, how the roll went, and
what it did to somebody. Its lines are written texts in the language
package's section ``announcer``, by key, which a game can put in words of
its own. No model takes part, and a game without the setting is played as if
this module was not there.

- Every fact an encounter gives the narrator (``galdr.rules.effects.tell``)
  is also said by the announcer, under the same key.
- A roll someone at the table makes is read back before its die is drawn:
  the action the player chose as the menu says it, or what the character has
  to try, and how good the odds are, in the ruleset's band for them.
- A ruleset's rules and modes, and a game's own effects, say more lines with
  the effect ``announce``, such as the order of a fight and whose turn it is.

What the dice showed is said in numbers only as ``announcer.numbers_aloud``
lets it be, and never enters the dialog history, so no number reaches the
narrator this way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from galdr.expr.evaluator import Value, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.templates import Word
from galdr.expr.typecheck import GelType
from galdr.pkg.expressions import Param
from galdr.pkg.lang import ROLL_LINE
from galdr.pkg.schemas import AnnounceArgs, FirstOf
from galdr.rules.checks import CheckResult, Roller, check_odds

if TYPE_CHECKING:
    from galdr.rules.context import Frame, LiveContext

__all__ = ["Desk", "announce", "read_back", "say", "say_so", "show_dice"]


@dataclass
class Desk:
    """What the announcer knows of the action a player takes.

    Attributes:
        declared: The action as the menu says it, which its first roll is
            read back with.
        read: The action has been read back.
    """

    declared: str = ""
    read: bool = False


def say(ctx: LiveContext, key: str, *, last: bool = False, **slots: Any) -> None:
    """Say a line of the language package's section ``announcer``, if the game has an announcer.

    Args:
        ctx: The rules context.
        key: The line's key under ``announcer``.
        last: Say it when the turn has been told; otherwise it comes in its
            place among the turn's written lines.
        **slots: What the line's holes say.
    """
    if ctx.book.announcer is not None:
        say_so(ctx, key, ctx.book.lang.announcer(key, slots), last=last)


def say_so(ctx: LiveContext, key: str, text: str, *, last: bool = False) -> None:
    """Say a line as it is worded, if the game has an announcer.

    A name may be written as it stands inside a sentence, such as "the guard", so the
    line's first letter is made a capital here.
    """
    if ctx.book.announcer is not None and text:
        ctx.output.announce(key, text[:1].upper() + text[1:], last=last)


def announce(ctx: LiveContext, args: AnnounceArgs, frame: Frame) -> None:
    """The effect ``announce``: nothing is said when a slot has nobody and nothing to name."""
    if ctx.book.announcer is None:
        return
    slots: dict[str, Any] = {}
    for name, source in args.slots.items():
        try:
            said = _first(ctx, name, source, frame) if isinstance(source, FirstOf) \
                else _said(ctx, source, frame)
        except ExprError as exc:
            if exc.code != "expr.unset":
                raise
            return
        if said in (None, ()):
            return
        slots[name] = said
    say(ctx, args.key, last=args.last, **slots)


def _said(ctx: LiveContext, source: str, frame: Frame) -> Any:
    """What a slot of an ``announce`` says: a name, the names in a list, a text or a word."""
    checked = ctx.book.expression(source, frame, None)
    value = evaluate(checked.tree, ctx, frame.names)
    if not isinstance(value, tuple):
        return _word(ctx, checked.type, value)
    assert checked.type.of is not None
    # Three guards with one name between them are said once.
    return tuple(dict.fromkeys(_word(ctx, checked.type.of, one) for one in value))


def _first(ctx: LiveContext, name: str, source: FirstOf, frame: Frame) -> Any:
    """The first of a list that fits, by its name; None when none does."""
    decl, over = ctx.each(source.from_, frame)
    local = Param(name, decl)
    for value in over:
        if ctx.holds(source.where, frame.bind(local, value)):
            return _word(ctx, decl.type, value)
    return None


def _word(ctx: LiveContext, kind: GelType, value: Value) -> Any:
    """A value as the announcer says it: what has a name by its name."""
    if value is None or kind.kind == "text":
        return value
    if kind.kind == "enum":
        return Word(kind.name, str(value))
    if kind.name == "zone":
        assert ctx.state.mode is not None
        return ctx.book.zones(ctx.state.mode.id)[str(value)].name
    return ctx.field(kind.name, str(value), "name")


def read_back(ctx: LiveContext, use: str, ability: str | None, by: str, roller: Roller, *,
              target: str | None = None, weapon: str | None = None, **terms: Any) -> None:
    """Say what is about to be rolled and, for someone at the table, how good the odds are.

    The first roll of the action a player took is read back as the menu says
    the action. Any other roll is said as what the character has to do, and
    without odds when nothing is added to its die, as in a death save. What
    someone no player plays does is said without odds, and of its rolls only
    an attack is said before it is made.

    Args:
        ctx: The rules context, before the die is drawn.
        use: The check kind.
        ability: The ability it adds; None for a kind without one.
        by: Who rolls.
        roller: Who rolls, as the check takes it.
        target: Whom an attack roll is made against.
        weapon: The weapon it is made with.
        **terms: The rest of what ``check_odds`` takes.
    """
    book = ctx.book
    if book.announcer is None:
        return
    seated, desk = by in ctx.state.party, ctx.desk
    if seated and desk is not None and by == ctx.speaker and desk.declared and not desk.read:
        desk.read = True
        say(ctx, "readback", action=desk.declared.rstrip(" ."))
    elif target is not None and weapon is not None:
        say(ctx, "attack", name=_name(ctx, by), target=_name(ctx, target),
            weapon=book.items[weapon].name)
    elif seated:
        say(ctx, f"{ROLL_LINE}{use}", name=_name(ctx, by))
    # A roll that nothing adds to always has the same odds, so they tell the table nothing.
    if (seated and not roller.fails and ability is not None
            and book.announcer.odds == "before_roll"):
        odds = check_odds(book.ruleset, use, ability, [roller], **terms)
        word = book.lang.ruleset_word(f"odds_bands.{book.ruleset.band(odds)}")
        say(ctx, "odds", odds=word[:1].lower() + word[1:])


def show_dice(ctx: LiveContext, by: str, result: CheckResult) -> None:
    """Keep what a die at the table showed, and say it in a game that always does."""
    if ctx.book.announcer is None or by not in ctx.state.party or not result.faces:
        return
    ctx.output.shown = result
    if ctx.book.announcer.numbers_aloud == "always":
        say(ctx, "numbers", face=result.face, total=result.total)


def _name(ctx: LiveContext, ident: str) -> str:
    return str(ctx.field("actor", ident, "name"))
