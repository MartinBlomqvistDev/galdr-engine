"""The window before a roll: what is said between the read-back and the die (decision 13).

In a game with an announcer, a roll that somebody at the table chose to make
is read back first, and no die is drawn before the window that follows has
closed. Until then nothing has happened in the game: the turn is taken back
to where it began and played again when the roll is let go
(``galdr.rules.announcer.Waits``).

What a line in the window means is read here, before the engine's own
commands and the matcher:

- From the player whose roll it is, "wait" anywhere in the line, or a no at
  the start of it, stops the roll. The action is not taken, but the line that
  asked for it stays said. Only the first roll of what the player said can be
  stopped, and only while no die has been drawn in the turn.
- "With inspiration" spends what the ruleset lets a player spend for
  advantage (``actor.spent_for_advantage``), and lets the roll go. A player who
  has none, or whose roll has advantage already, is told so, and the roll goes
  on waiting. A line that only names it is answered with a question, and a yes
  then spends it.
- "One more time" has the action read back again. A question the engine
  answers itself is answered, and the roll goes on waiting.
- Nothing said, or a yes, lets the roll go. So does any other line, also a yes
  that goes on to say something, which is then played as the next one.
- From anybody else nothing stops or closes the window. What they say is
  played after the roll, and if it was "with inspiration" they are then told
  that only the one who rolls can use it. Only a bare "wait" is not played.

A roll that was forced also waits when its player has something to spend on
it. That player cannot stop it, since what led to it has happened.

With ``announcer.confirm.mode`` set to ``explicit`` the roll goes only on a
yes, and anything else has the action read back again.

In a game whose players roll dice of their own (``announcer.physical_dice``)
the one who rolls is then asked for the die, and the turn goes on when they
have said what it shows (``hear_die``). By then the roll has been let go: it
can no longer be stopped, nothing more can be spent on it, and silence never
rolls it. A player without a die has the engine roll with ``meta.roll_for_me``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from galdr.core.nodes import NodeAction
from galdr.core.turn import InputEvent, InputKind, Meant, RollWindow, WrittenLine
from galdr.pkg.lang import Lang, normalize_phrase
from galdr.rules.announcer import Desk

__all__ = ["Read", "Waiting", "hear", "hear_die"]


@dataclass(frozen=True)
class Read:
    """What a line was read as, before anything of it happens.

    Attributes:
        action: The action, or None for a line that takes none.
        method: How it was found (``TurnResolution.method``).
        confidence: The intent model's confidence, when it decided and gave one.
        declined: The action the intent model named below the confidence floor.
        walk_to: The node the line walks the group to.
        addressee: The cast member it talks to.
        stopped: The action whose roll the player stopped.
        asked: What the engine says in place of playing it: which of several
            it means, or that it is not possible now.
        said: The part of the line that says this, when a line in an
            encounter declares more than one thing.
        rest: The part that says the others, to be read once this has been
            played.
        rest_told: Whether the player hears of it when the turn is over
            before the rest has been played.
    """

    action: NodeAction | None = None
    method: str = "none"
    confidence: float | None = None
    declined: str = ""
    walk_to: str = ""
    addressee: str | None = None
    stopped: str = ""
    asked: str = ""
    said: str = ""
    rest: str = ""
    rest_told: bool = True


@dataclass
class Waiting:
    """A player's turn, from the line to the end of its rolls.

    Attributes:
        event: The line or the choice.
        read: What it was read as.
        player_line: The line as the dialog history has it.
        player_index: Where it stands there.
        desk: What the announcer has said of the turn, and what its rolls were let go with.
        roll: The roll that waits, while one does.
        lines: The read-back of that roll.
        asked: Its player has been asked whether to spend what gives it advantage.
        later: What others said while it waited, and the line that let it go
            without answering it.
        away: Whose players were away when the line was said. The turn is
            played again from its start for every roll that waits, and what
            the table has heard of it holds only if the same characters act
            on their own.
    """

    event: InputEvent
    read: Read
    player_line: str
    player_index: int
    desk: Desk
    roll: RollWindow | None = None
    lines: list[WrittenLine] = field(default_factory=list)
    asked: bool = False
    later: list[InputEvent] = field(default_factory=list)
    away: list[str] = field(default_factory=list)


def hear(lang: Lang, roll: RollWindow, event: InputEvent, *, own: bool, command: bool,
         asked: bool = False) -> Meant:
    """What an input means while a roll waits.

    Args:
        lang: The game's language package.
        roll: The roll.
        event: The input.
        own: It comes from the player whose roll it is.
        command: It is one of the engine's own commands, which it answers itself.
        asked: The player has just been asked whether to spend what gives the
            roll advantage; anything but a yes then means no.

    Returns:
        What to do with it.
    """
    said = event.text if event.kind == InputKind.SAY else ""
    if event.kind == InputKind.SIGNAL or (event.kind == InputKind.SAY and not said.strip()):
        return Meant.NOTHING if roll.mode == "explicit" and roll.stoppable else Meant.GO
    words = f" {normalize_phrase(said)} "
    waits = any(f" {normalize_phrase(phrase)} " in words for phrase in lang.phrases("meta.retract"))
    yes = lang.is_yes(said)
    refuses = any(words.startswith(f" {normalize_phrase(word)} ") for word in lang.pack.no_words)
    spends = bool(roll.inspiration) and lang.is_phrase(said, "meta.spend_inspiration")
    if not own:
        bare = waits and _besides(lang, said, "meta.retract") < 2
        return Meant.WRONG_SEAT if spends else Meant.NOTHING if bare else Meant.LATER
    if spends or (asked and yes):
        return Meant.SPEND
    if waits:
        return Meant.STOP if roll.stoppable else Meant.GO
    if roll.inspiration and any(f" {normalize_phrase(word)} " in words
                                for word in lang.phrases("meta.inspiration_words")):
        return Meant.ASK if roll.inspiration == "held" else Meant.SPEND
    if refuses and not asked:
        return Meant.STOP if roll.stoppable else Meant.GO
    if lang.is_phrase(said, "meta.again") or lang.is_phrase(said, "meta.repeat"):
        return Meant.AGAIN
    if command:
        return Meant.COMMAND
    if yes:
        return Meant.NEXT if _goes_on(lang, said) else Meant.GO
    if roll.mode == "explicit" and roll.stoppable:
        return Meant.AGAIN
    return Meant.GO if refuses else Meant.NEXT


def hear_die(lang: Lang, roll: RollWindow, event: InputEvent, *, own: bool,
             command: bool, spendable: bool) -> tuple[Meant, int]:
    """What an input means while the announcer waits for a die that a player rolls.

    Args:
        lang: The game's language package.
        roll: The roll.
        event: The input.
        own: It comes from the player whose roll it is.
        command: It is one of the engine's own commands, which it answers itself.
        spendable: The game has something a player can spend for advantage.

    Returns:
        What to do with it, and the number it gives; 0 when it gives none.
    """
    said = event.text if event.kind == InputKind.SAY else ""
    if not said.strip():
        return Meant.NOTHING, 0
    spends = spendable and lang.is_phrase(said, "meta.spend_inspiration")
    words = f" {normalize_phrase(said)} "
    waits = any(f" {normalize_phrase(phrase)} " in words for phrase in lang.phrases("meta.retract"))
    face = lang.face(said)
    if not own:
        bare = face is not None or (waits and _besides(lang, said, "meta.retract") < 2)
        return (Meant.WRONG_SEAT if spends else Meant.NOTHING if bare else Meant.LATER), 0
    if spends:
        return Meant.TOO_LATE, 0
    if waits:
        return Meant.NOTHING, 0
    if lang.is_phrase(said, "meta.roll_for_me"):
        return Meant.ENGINE_ROLLS, 0
    if lang.is_phrase(said, "meta.again") or lang.is_phrase(said, "meta.repeat"):
        return Meant.AGAIN, 0
    if command:
        return Meant.COMMAND, 0
    if face is None:
        return Meant.UNHEARD, 0
    return (Meant.FACE if 1 <= face <= roll.sides else Meant.NO_FACE), face


def _besides(lang: Lang, said: str, key: str) -> int:
    """How many words a line has besides those of a phrase list and the no words."""
    known = {word for phrase in (*lang.phrases(key), *lang.pack.no_words)
             for word in normalize_phrase(phrase).split()}
    return sum(word not in known for word in normalize_phrase(said).split())


def _goes_on(lang: Lang, said: str) -> bool:
    """Whether a line that begins with a yes goes on to say something else.

    "Yes, please do it" is a yes. "Yes, and then I shout" says what comes next.
    """
    words = normalize_phrase(said).split()[1:]
    return len(words) > 3 or (len(words) == 3 and any(
        word in lang.pack.matcher.group_words for word in words))
