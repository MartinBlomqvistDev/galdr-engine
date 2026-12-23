"""What the announcer says of the rules in a turn (decision 13).

The announcer is a voice of a game's own (``announcer`` in ``game.yaml``)
that says what the rules decide, before the narrator tells it: whose turn it
is, what is rolled for and how good the odds are, how the roll went, and
what it did to somebody. Its lines are written texts in the language
package's section ``announcer``, by key, which a game can put in words of
its own. No model takes part, and a game without the setting is played as if
this module was not there.

- Every fact an encounter gives the narrator (``tell``)
  is also said by the announcer, under the same key.
- A roll someone at the table makes is read back before its die is drawn:
  the action the player chose as the menu says it, or what the character has
  to try, and how good the odds are, in the ruleset's band for them.
- The first roll of what the player chose to do then waits, and no die is
  drawn until that player has let it go (``Waits``, ``galdr.core.window``).
  So does every roll of a player character who has what the ruleset lets a
  player spend for advantage (``actor.spent_for_advantage``).
- A roll of a kind the game's players make with dice of their own then waits
  until its player has said what the die shows (``ask_die``).
- A ruleset's rules and modes, and a game's own effects, say more lines with
  the effect ``announce``, such as the order of a fight and whose turn it is.

What the dice showed is said in numbers only as ``announcer.numbers_aloud``
lets it be, and never enters the dialog history, so no number reaches the
narrator this way.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from galdr.core.turn import RollWindow
from galdr.expr.evaluator import Value, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.templates import Word
from galdr.expr.typecheck import GelType
from galdr.pkg.expressions import Param
from galdr.pkg.lang import ROLL_LINE, as_sentence
from galdr.pkg.schemas import AnnounceArgs, CombatNarration, FirstOf
from galdr.rules.checks import CheckResult, Roller, check_odds

if TYPE_CHECKING:
    from galdr.rules.context import Frame, LiveContext, SpokenLine
    from galdr.rules.rng import Rng

__all__ = ["Counted", "Desk", "Waits", "action_over", "announce", "ask_die", "read_back", "say",
           "say_so", "show_dice", "sound", "spend"]


class Waits(Exception):
    """A roll has been read back and waits for its player, so nothing of the turn happens yet.

    It ends the turn before the die is drawn. The session is taken back to
    where the turn began, and the turn is played again from there when the
    roll is let go (``galdr.core.window``).

    Attributes:
        roll: The roll.
        lines: Everything the turn has said so far.
        since: The number of the first line of its read-back.
        shown: The last roll somebody at the table made in the turn so far, and who made it.
    """

    def __init__(self, roll: RollWindow, lines: list[SpokenLine], since: int,
                 shown: tuple[str, CheckResult] | None) -> None:
        super().__init__(f"{roll.by} is asked before the roll")
        self.roll = roll
        self.lines = lines
        self.since = since
        self.shown = shown


@dataclass
class Desk:
    """What the announcer knows of the action a player takes.

    A turn that waits is played again from its start, on the same dice. What
    is counted in one attempt is therefore kept apart from what the table
    has heard and answered.

    Attributes:
        declared: The action as the menu says it, which its first roll is
            read back with.
        confirm: How its rolls wait (``announcer.confirm.mode``); ``none``
            for a turn that never waits.
        let_go: How many of its rolls have been let go.
        spends: Which of those were given advantage, the first being 1.
        heard: The numbers of the turn's lines that the table has heard.
        read: The action has been read back in this attempt, or is over.
        drawn: The dice drawn in this attempt.
        waited: The rolls that have waited in this attempt.
        spendable: A player could have spent something on one of its rolls,
            had they had it.
        physical: The kinds of check whose die the players roll themselves.
        faces: What their dice have shown, in the order they were asked
            for; None for one the player had the engine roll.
        asked: The dice asked for in this attempt.
        narration: How the encounter is told, as it was when the turn began.
    """

    declared: str = ""
    confirm: str = "none"
    let_go: int = 0
    spends: set[int] = field(default_factory=set)
    heard: set[int] = field(default_factory=set)
    read: bool = False
    drawn: int = 0
    waited: int = 0
    spendable: bool = False
    physical: frozenset[str] = frozenset()
    faces: list[int | None] = field(default_factory=list)
    asked: int = 0
    narration: CombatNarration | None = None

    def again(self) -> None:
        """Start an attempt."""
        self.read, self.drawn, self.waited, self.asked = False, 0, 0, 0


class Counted:
    """A turn's dice, counted as they are drawn."""

    def __init__(self, port: Rng, desk: Desk) -> None:
        self.port = port
        self.desk = desk

    def draw(self, sides: int) -> int:
        """Draw from the port."""
        self.desk.drawn += 1
        return self.port.draw(sides)

    def take_back(self, count: int) -> None:
        """Have the port give its last faces again."""
        self.port.take_back(count)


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

    ``as_sentence`` gives it its capital and its end.
    """
    if ctx.book.announcer is not None and text:
        ctx.output.announce(key, as_sentence(text), last=last)


def tell(ctx: LiveContext, key: str, *, of: str, which: str = "", **slots: Any) -> None:
    """Give the narrator a fact from an encounter, in the words of ``prompt.encounter.<key>``.

    In a game with an announcer, the announcer says it first, in the words of
    ``announcer.<key>``. What a creature's stat block has written for it comes
    after that, where the encounter is told with written lines.

    Args:
        ctx: The rules context.
        key: What happened.
        of: The id of the one it happened to or who did it, whom the slot ``name`` names.
        which: The condition, for one gained or lost.
        **slots: What the holes say.
    """
    fact(ctx, key, **slots)
    say(ctx, key, **slots)
    _written_line(ctx, (f"{key}.{which}", key), of, slots)


def _written_line(ctx: LiveContext, keys: Sequence[str], of: str, slots: Mapping[str, Any]) -> None:
    """Say what a creature's stat block has written for the first of some outcomes it has lines for.

    Several lines for one outcome are taken in turn as long as the encounter
    lasts, by all who share the stat block, so no die is drawn for them.
    """
    told, fight = ctx.narration, ctx.state.mode
    if told is None or fight is None or of in ctx.state.party:
        return
    if told.combat != "written" and (
            told.others != "written" or ctx.output.own is None or ctx.ordered):
        return
    block = ctx.book.creatures.block(ctx.state, of)
    lines = (block.lines or {}) if block is not None else {}
    key = next((key for key in keys if key in lines), None)
    if key is None:
        return
    texts, counted = lines[key], f"{ctx.book.creatures.kind(ctx.state, of)}.{key}"
    said = fight.lines_said.get(counted, 0)
    fight.lines_said[counted] = said + 1
    template = texts[said % len(texts)]
    text = as_sentence(ctx.book.lang.fill(template, slots))
    ctx.output.come_of(key, ctx.scene.present[0], text, template)


def tell_so(ctx: LiveContext, text: str) -> None:
    """Give the narrator a fact from an encounter as a game words it, which the announcer says."""
    _keep(ctx, text)
    say_so(ctx, "told", text)


def fact(ctx: LiveContext, key: str, **slots: Any) -> None:
    """Give the narrator a fact in the words of ``prompt.encounter.<key>``, which nobody says."""
    _keep(ctx, ctx.book.lang.text(f"prompt.encounter.{key}", **slots))


def _keep(ctx: LiveContext, text: str) -> None:
    """Keep a fact for the narrator."""
    ctx.output.facts.append(as_sentence(text))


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
        if said in (None, (), ""):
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
              target: str | None = None, weapon: str | None = None, name: str = "",
              **terms: Any) -> bool:
    """Say what is about to be rolled and, for someone at the table, how good the odds are.

    The first roll of the action a player took is read back as the menu says
    the action. Any other roll is said as what the character has to do, and
    without odds when nothing is added to its die, as in a death save, unless
    its player can make them better. What someone no player plays does is
    said without odds, and of its rolls only an attack is said before it is
    made.

    Args:
        ctx: The rules context, before the die is drawn.
        use: The check kind.
        ability: The ability it adds; None for a kind without one.
        by: Who rolls.
        roller: Who rolls, as the check takes it.
        target: Whom an attack roll is made against.
        weapon: The weapon it is made with.
        name: The roll's name in the ruleset's rules.
        **terms: The rest of what ``check_odds`` takes.

    Returns:
        The player spends what gives the roll advantage. It is spent when
        this returns, and the table has heard so.

    Raises:
        Waits: The player who rolls has not let the roll go yet.
    """
    book = ctx.book
    if book.announcer is None:
        return False
    seated, desk, since = by in ctx.state.seated, ctx.desk, len(ctx.output.said)
    own = seated and desk is not None and bool(desk.declared) and by == ctx.speaker \
        and not desk.read and not desk.drawn and not desk.asked
    spent = book.ruleset.info.actor.spent_for_advantage
    holds = seated and spent is not None and ctx.mark(by, spent)
    taken = seated and desk is not None and desk.confirm != "none" and not roller.fails
    waits = taken and (own or holds)
    band = ""

    def odds(**terms: Any) -> str:
        return book.ruleset.band(check_odds(book.ruleset, use, ability, [roller], **terms))

    if own:
        assert desk is not None
        desk.read = True
        say(ctx, "readback", action=desk.declared)
    elif target is not None and weapon is not None:
        say(ctx, "attack", name=_name(ctx, by), target=_name(ctx, target),
            weapon=book.items[weapon].name)
    elif seated:
        say(ctx, f"{ROLL_LINE}{use}", name=_name(ctx, by))
    # A roll that nothing adds to always has the same odds, so they tell the table nothing.
    if (seated and not roller.fails and (ability is not None or waits)
            and book.announcer.odds == "before_roll"):
        band = odds(**terms)
        _say_band(ctx, band)
    if desk is None or not taken:
        return False
    desk.spendable |= spent is not None
    if not waits:
        return False
    desk.waited += 1
    if desk.waited > desk.let_go:
        raise Waits(RollWindow(
            by=by, use=use, ability=ability or "", name=name, target=target or "", band=band,
            stoppable=own, mode=desk.confirm, window_ms=book.announcer.confirm.window_ms,
            inspiration="" if spent is None else "none" if not holds
            else "no_change" if terms.get("advantage") else "held",
        ), ctx.output.said, since, ctx.output.shown)
    if desk.waited not in desk.spends:
        return False
    spend(ctx, by)
    if band and (now := odds(**{**terms, "advantage": True})) != band:
        _say_band(ctx, now)
    return True


def ask_die(ctx: LiveContext, use: str, ability: str | None, by: str, roller: Roller, *,
            target: str | None = None, name: str = "", advantage: bool = False,
            disadvantage: bool = False) -> int | None:
    """Ask a player to roll the die and say what it shows, in a game played with real dice.

    With advantage or disadvantage the player rolls two and says the one
    that counts.

    Args:
        ctx: The rules context, after the read-back and before the die.
        use: The check kind.
        ability: The ability it adds; None for a kind without one.
        by: Who rolls.
        roller: Who rolls, as the check takes it.
        target: Whom an attack roll is made against.
        name: The roll's name in the ruleset's rules.
        advantage: With advantage, whatever was spent for it included.
        disadvantage: With disadvantage.

    Returns:
        The face; None for a die the engine draws.

    Raises:
        Waits: The player has not said it yet.
    """
    desk, book = ctx.desk, ctx.book
    if desk is None or use not in desk.physical or by not in ctx.state.seated or roller.fails:
        return None
    desk.asked += 1
    keep: Literal["", "highest", "lowest"] = \
        "" if advantage == disadvantage else "highest" if advantage else "lowest"
    die, since = book.ruleset.checks.die, len(ctx.output.said)
    assert book.lang.pack.dice is not None
    # Said when the face is known too, since what the table has heard is told by its number.
    say(ctx, {"": "die_ask", "highest": "die_ask_high", "lowest": "die_ask_low"}[keep],
        name=_name(ctx, by), die=book.lang.pack.dice.names[die])
    if desk.asked <= len(desk.faces):
        face = desk.faces[desk.asked - 1]
        if face is not None:
            say(ctx, "die_face", face_word=book.lang.number(face))
        return face
    raise Waits(RollWindow(by=by, use=use, ability=ability or "", name=name, target=target or "",
                           stoppable=False, mode=desk.confirm, phase="dice", sides=die, keep=keep),
                ctx.output.said, since, ctx.output.shown)


def spend(ctx: LiveContext, by: str) -> None:
    """Take from a player character what gives their roll advantage, and say so."""
    spent = ctx.book.ruleset.info.actor.spent_for_advantage
    assert spent is not None
    ctx.set_mark(by, spent, False)
    say(ctx, "inspiration_spent")


def _say_band(ctx: LiveContext, band: str) -> None:
    """Say how good the odds are, in the ruleset's band for them."""
    word = ctx.book.lang.ruleset_word(f"odds_bands.{band}")
    say(ctx, "odds", odds=word[:1].lower() + word[1:])


def action_over(ctx: LiveContext, *, silent: bool = False) -> None:
    """What the player chose to do is done: what is rolled from here on, something else forces.

    Args:
        ctx: The rules context.
        silent: No line has come of it. In an encounter told in written lines,
            where no narrator answers, it is then said as the menu says it.
    """
    if ctx.desk is None:
        return
    ctx.desk.read = True
    if silent and ctx.desk.declared and ctx.narration is not None \
            and ctx.narration.combat == "written":
        say(ctx, "readback", action=ctx.desk.declared)


def show_dice(ctx: LiveContext, by: str, result: CheckResult) -> None:
    """Keep what a die at the table showed, and say it in a game that always does.

    The sound of the dice comes first, for whoever rolls; a die on the table makes its own.
    """
    if result.faces and not result.declared and (heard := ctx.book.ruleset.checks.cue) is not None:
        sound(ctx, heard)
    if ctx.book.announcer is None or by not in ctx.state.seated or not result.faces:
        return
    ctx.output.shown = by, result
    if ctx.book.announcer.numbers_aloud == "always":
        say(ctx, "numbers", face=result.face, total=result.total)


def sound(ctx: LiveContext, cue: str, *, last: bool = False) -> None:
    """Have a sound played there, in a game that has it."""
    if cue in ctx.book.cues:
        ctx.output.sound(cue, last=last)


def _name(ctx: LiveContext, ident: str) -> str:
    return str(ctx.field("actor", ident, "name"))
