"""The engine as the prover plays it: real rules, chosen dice, nothing told.

``ProofEngine`` is ``GaldrEngine`` with three additions. Its rules run in a
context that can choose what a die gives (``Chooser``). It tells a listener
each time a scene has been entered, also one the group only passes through.
And it keeps why the narrator could not be asked, which the engine only logs.
Everything else is the engine a game is played on, so what the
prover finds is what the table would meet.

A turn is played on a copy of a ``Position``: the session and whom each seat
talks to, which is all the rules can read. Nothing is narrated and no model
is called; ``Turn`` keeps what the turn decided and what was left to say.

An encounter is played for real only on the session's own dice. For a turn
whose dice a chooser decides it is put up and not played: the group stands in
it until a ``leave`` ends it by one of its exits, each of which is taken as
possible, so what follows an exit is played by the real engine and only that
the exit can be reached is assumed. The clock and the actions a game gives an
encounter are followed there (``galdr.prove.fights``).

``every`` plays one input once for each way its dice can fall: one draw per
tier of each check, and one per total of each other roll. A roll with more
than ``MOST_TOTALS`` totals, or one that would give the turn more than
``MOST_WAYS`` ways, is played at its lowest and its highest only, and is
named in ``Branch.spans``.

An ``Invariant`` is a condition of ``proofs.yaml`` that must hold, or never
hold, whenever a scene has been entered and after every turn. Both walkers
ask ``ProofEngine.breaks`` which ones a session breaks.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import prod
from pathlib import Path
from typing import Any, Protocol

from galdr.core.engine import GaldrEngine, Telling, _Beat, _Pending
from galdr.core.nodes import NarrativeNode, NodeAction
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, TurnResolution, TurnResult
from galdr.expr import ExprError
from galdr.expr.dice_grammar import Dice
from galdr.expr.typecheck import BOOL, TField, nodes_of
from galdr.pkg.compiler import CheckedPackage, CompiledPackage, compiled_json, load_package
from galdr.pkg.expressions import STATE
from galdr.pkg.game import PackageGame, scene_view
from galdr.pkg.proofs import seat_actors
from galdr.pkg.schemas import Action, Check, CheckArgs, nested
from galdr.prove import fights
from galdr.prove.standing import Standing, asks
from galdr.rules import announcer
from galdr.rules.announcer import Desk, Waits
from galdr.rules.checks import CheckResult, Roller, TierOdds, resolve_check, tier_odds
from galdr.rules.context import Frame, LiveContext, Rolled
from galdr.rules.effects import run
from galdr.rules.play import PackageRules, Resolution, TriggerPass
from galdr.rules.rng import ForcedRng
from galdr.rules.store import WEIGHT_PREFIX
from galdr.services.interfaces import LLMService
from galdr.services.mock_service import MockAIService
from galdr.story.seats import Seats

__all__ = [
    "MOST_TOTALS",
    "MOST_WAYS",
    "Branch",
    "Chooser",
    "Invariant",
    "Move",
    "Position",
    "ProofEngine",
    "Turn",
    "every",
    "invariants",
    "keeps_line",
    "open_table",
    "player_lines",
    "quiet",
]

# A roll is played at each of its totals up to this many, else at its ends.
MOST_TOTALS = 100
# One turn is played in this many ways before its next roll is played at its
# ends only; three rolls of a d20 would else make 8000.
MOST_WAYS = 1000
# What a player says who means nothing the scene can do.
NOTHING = "…"


@dataclass(frozen=True)
class Invariant:
    """A condition of ``proofs.yaml`` that is checked in every state.

    Attributes:
        kind: ``never``, or ``at`` for one that must hold in a scene.
        what: What the report calls it.
        source: The expression.
        node: The scene's node, for ``at``.
    """

    kind: str
    what: str
    source: str
    node: str = ""


def invariants(checked: CheckedPackage, node_ids: Mapping[str, str]) -> list[Invariant]:
    """The ``never`` and ``at`` conditions of a package, in the file's order.

    Args:
        checked: The package with its proofs.
        node_ids: The engine's node for each scene.
    """
    proofs = checked.checks.proofs
    if proofs is None:
        return []
    return [*(Invariant("never", source, source) for source in proofs.never),
            *(Invariant("at", f"{ref}: {source}", source, node_ids[ref])
              for ref, source in proofs.at.items())]


def keeps_line(action: Action) -> bool:
    """Whether an action keeps the player's words."""
    listed = [action.do, *action.outcomes.values()]
    return any(effect.keep_line is not None for effects in listed for effect in nested(effects))


def player_lines(checked: CheckedPackage) -> list[str]:
    """What is said with an action that keeps the player's words.

    One line breaks no guard and one breaks the safety floor. They come from
    ``tests/lines.yaml``; without it a line that says nothing stands in.
    """
    lines = checked.checks.lines
    return [lines.plain, lines.unsafe] if lines is not None else [NOTHING]


@contextmanager
def quiet() -> Iterator[None]:
    """Silence the engine's log while the prover plays: it reports what it finds itself."""
    logger = logging.getLogger("galdr")
    level = logger.level
    logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        logger.setLevel(level)


class Chooser(Protocol):
    """Decides what the dice of a turn give."""

    def pick(self, what: str, options: Sequence[str]) -> int | None:
        """Which of the options a check or a roll gives.

        Args:
            what: The check or the roll, in a few words.
            options: What it can give, at least one: a check's tiers, a
                roll's totals.

        Returns:
            The option's index, or None to leave it to the session's dice.
        """
        ...


@dataclass
class Branch:
    """One way through a turn's dice: the options picked, in order.

    Attributes:
        prefix: The options to pick first; the first option after that.
        picked: What was picked: the check or roll, the option, its index
            and how many there were.
        spans: The rolls played at their lowest and highest only.
    """

    prefix: Sequence[int] = ()
    picked: list[tuple[str, str, int, int]] = field(default_factory=list)
    spans: list[str] = field(default_factory=list)

    def pick(self, what: str, options: Sequence[str]) -> int:
        """The prefix's next option, else the first."""
        place = len(self.picked)
        index = self.prefix[place] if place < len(self.prefix) else 0
        self.picked.append((what, options[index], index, len(options)))
        return index

    def next(self) -> Branch | None:
        """The way after this one, or None when every way has been played."""
        rest = list(self.picked)
        while rest and rest[-1][2] + 1 >= rest[-1][3]:
            rest.pop()
        if not rest:
            return None
        return Branch([*(index for _, _, index, _ in rest[:-1]), rest[-1][2] + 1])

    @property
    def ways(self) -> int:
        """In how many ways what was picked so far could have gone."""
        return prod(number for _, _, _, number in self.picked)

    @property
    def gave(self) -> tuple[str, ...]:
        """What the dice gave, in order, such as ``solid``."""
        return tuple(option for _, option, _, _ in self.picked)


def every[T](play: Callable[[Branch], T]) -> Iterator[tuple[Branch, T]]:
    """Play something once for each way its dice can fall.

    Args:
        play: Plays it with a chooser, from the same start each time.

    Yields:
        Each way with what it gave, in order.
    """
    branch: Branch | None = Branch()
    while branch is not None:
        yield branch, play(branch)
        branch = branch.next()


def _faces(dice: Dice, total: int) -> list[int]:
    """One draw of the dice that gives a total."""
    faces, left = [], total - dice.kept
    for _ in range(dice.kept):
        more = min(left, dice.sides - 1)
        faces.append(1 + more)
        left -= more
    # The dice that do not count lie on the side that keeps them out.
    out = dice.sides if dice.keep == "low" else 1
    return faces + [out] * (dice.count - dice.kept)


@dataclass(frozen=True)
class Made:
    """One check a turn made.

    Attributes:
        action: The action whose check or effects made it; empty for one in
            a scene's or the game's own effects.
        actor: The player character who rolled.
        result: What it gave.
        odds: The tiers it could give, for each score the character can have.
        better: The same when the player spends what gives it advantage; empty
            for a roll that nobody can spend anything on.
        spent: The player spent it.
    """

    action: str
    actor: str
    result: CheckResult
    odds: dict[int, list[TierOdds]]
    better: dict[int, list[TierOdds]] = field(default_factory=dict)
    spent: bool = False


@dataclass
class ChosenContext(LiveContext):
    """A session's rules context where a chooser decides the dice, when there is one.

    Attributes:
        chooser: Decides each check's tier and each roll's total. None, and
            what it leaves, goes to the rule book's port, as in play.
        made: Receives each check made, in order.
        action: The action whose check or effects run; empty outside one.
        odds_read: Some condition reads a check's odds, so the same tier at
            two scores is two ways to go on.
        apart: Some rule tells the player characters apart, so each of them
            is played; otherwise one acts for all.
        standing: What the scenes read of how a fight leaves the player
            characters; None when they read nothing of it.
        spends: What a player can spend to roll with advantage
            (``Reads.spends``).
        fields: The player characters' yes or no fields the walk follows
            (``Reads.fields``).
    """

    chooser: Chooser | None = None
    made: list[Made] = field(default_factory=list)
    action: str = ""
    odds_read: bool = False
    apart: bool = True
    standing: Standing | None = None
    spends: str = ""
    fields: Sequence[str] = ()

    def check(self, args: CheckArgs | Check, frame: Frame) -> CheckResult:
        """Resolve a check with the tier the chooser picks.

        In the exhaustive walk a character whose scores came from
        ``crystallize`` is taken to have any score of the ruleset's creation
        array: which one depends on every choice so far, and the walker does
        not tell those apart.

        A roll whose player could spend something on it goes both ways, but
        only where what is spent can be told apart afterwards.

        A check in a ruleset's rule is rolled by the port: the exhaustive
        walk plays no encounter, and elsewhere its faces are the session's
        or given.
        """
        if isinstance(args, CheckArgs) and args.name is not None:
            return super().check(args, frame)
        assert args.ability is not None
        ruleset, actor = self.book.ruleset, self.acting()
        roller, terms = self.terms(args, frame)
        scores = [roller.score]
        creation = ruleset.abilities_file.creation
        if isinstance(self.chooser, Branch) and creation is not None \
                and self.state.party[actor].stats_crystallized:
            scores = sorted(set(creation.array))

        def tiers_of(**terms: Any) -> dict[int, list[TierOdds]]:
            return {score: tier_odds(ruleset, args.use, args.ability,
                                     roller.model_copy(update={"score": score}), **terms)
                    for score in scores}

        odds, better = tiers_of(**terms), {}
        # A roll waits only in the turn a player's action plays out.
        if self.spends and self.desk is not None and not terms["advantage"] and not roller.fails:
            better = tiers_of(**{**terms, "advantage": True})
        ways: dict[str, tuple[Roller, TierOdds, bool]] = {}

        def way(tier: TierOdds, roller: Roller, said: str = "", spent: bool = False) -> None:
            at = f" at {roller.score}" if self.odds_read and len(odds) > 1 else ""
            spending = f"{fights.WITH}{self.spends}" if spent else ""
            ways.setdefault(f"{said}{tier.tier}{at}{spending}", (roller, tier, spent))

        for score, tiers in odds.items():
            for tier in tiers:
                way(tier, roller.model_copy(update={"score": score}))
        for score in scores if isinstance(self.chooser, Branch) else ():
            for other in fights.burdened(self, args.use, args.ability,
                                         roller.model_copy(update={"score": score})):
                for tier in tier_odds(ruleset, args.use, args.ability, other, **terms):
                    if all(one.tier != tier.tier for one in odds[score]):
                        way(tier, other, f"{fights.SUPPOSED}the conditions make it ")
        has = self.spends in self.fields and self.mark(actor, self.spends)
        if better and (has or fights.given_there(self, self.spends)):
            said = "" if has else f"{fights.SUPPOSED}{actor} has been given it and makes it "
            for score, tiers in better.items():
                for tier in tiers:
                    way(tier, roller.model_copy(update={"score": score}), said, spent=True)
        names = list(ways)
        picked = self.chooser.pick(f"{args.ability} {args.dc}", names) \
            if self.chooser is not None else None
        spent = False
        if picked is None:
            result = super().check(args, frame)
        else:
            rolling, tier, spent = ways[names[picked]]
            if self.read_back(args, rolling, terms):  # its player has spent something on it
                spent = terms["advantage"] = True
                tier = next(one for one in tier_odds(ruleset, args.use, args.ability, rolling, **terms)
                            if one.tier == tier.tier)
            elif spent:
                announcer.spend(self, actor)
                terms["advantage"] = True
            result = resolve_check(ruleset, args.use, args.ability, [rolling],
                                   ForcedRng(tier.example), **terms)
            self.output.checks.append(result)
            self.verdict(result)
        self.made.append(Made(self.action, actor, result, odds, better, spent))
        return result

    def ways(self) -> int:
        """In how many ways the turn's dice could have gone so far."""
        return self.chooser.ways if isinstance(self.chooser, Branch) else 1

    def roll(self, dice: Dice, key: str) -> tuple[int, list[int]]:
        """A draw that gives the total the chooser picked."""
        if self.chooser is None:
            return super().roll(dice, key)
        totals = list(range(dice.lowest, dice.highest + 1))
        if len(totals) > MOST_TOTALS or self.ways() * len(totals) > MOST_WAYS:
            totals = [totals[0], totals[-1]]
            if isinstance(self.chooser, Branch):
                self.chooser.spans.append(f"{key} {dice}")
        picked = self.chooser.pick(f"{key} {dice}", [str(total) for total in totals])
        if picked is None:
            return super().roll(dice, key)
        faces = _faces(dice, totals[picked])
        self.output.rolls.append(Rolled(key, dice.sides, tuple(faces)))
        return dice.total(faces), faces


class ProofRules(PackageRules):
    """A package's rules that keep every context a turn used.

    Attributes:
        chooser: Handed to each context.
        contexts: The contexts since ``contexts`` was last emptied, in order.
        action: The action being resolved, handed to each context.
        odds_read: Some condition reads a check's odds, handed to each context.
        apart: Some rule tells the player characters apart, handed to each context.
        standing: What the scenes read of how a fight leaves the player
            characters, handed to each context.
        spends: What a player can spend to roll with advantage, handed to
            each context.
        fields: The player characters' yes or no fields the walk follows,
            handed to each context.
        begun: The encounters begun since it was last emptied, each with its scene.
        fired: The keys of the triggers that ran since it was last emptied.
        refused: The triggers a scene's ``enter_when`` stopped since then,
            each with the node it led to.
        assumes: Encounters are not played, and each exit is taken as possible
            (``galdr.prove.fights``).
        context_type: What a context is made as.
    """

    context_type: type[ChosenContext] = ChosenContext

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.assumes = False
        self.chooser: Chooser | None = None
        self.contexts: list[ChosenContext] = []
        self.action = ""
        self.odds_read = False
        self.apart = True
        self.standing: Standing | None = None
        self.spends = ""
        self.fields: Sequence[str] = ()
        self.begun: list[tuple[str, str]] = []
        self.fired: list[str] = []
        self.refused: list[tuple[str, str]] = []

    def triggers(self, state: GameState, node_id: str, fired: list[str], budget: int,
                 seat: str = "") -> TriggerPass:
        """Fire a scene's triggers, and note which ran and which were refused."""
        before = len(fired)
        done = super().triggers(state, node_id, fired, budget, seat)
        self.fired += done.ran
        self.refused += [(key, step.blocked) for key, step in
                         zip(fired[before:], done.steps, strict=True) if step.blocked]
        return done

    def _begin(self, ctx: LiveContext, encounter_id: str) -> None:
        """Begin an encounter, or only put it up when its exits are assumed."""
        self.begun.append((encounter_id, ctx.scene_ref))
        if self.assumes:
            assert isinstance(ctx, ChosenContext)
            fights.begin(ctx, encounter_id)
        else:
            super()._begin(ctx, encounter_id)

    def available(self, state: GameState, node: NarrativeNode, seat: str = "",
                  addressee: str | None = None) -> list[NodeAction]:
        """The actions on offer, or the ways on in an encounter that is not played."""
        if self.assumes and state.mode is not None:
            ctx = self.context(state, node.id, speaker=self.speaker(seat), addressee=addressee)
            return [NodeAction(id=name, label=name) for name in fights.ways(ctx)]
        return super().available(state, node, seat, addressee)

    def resolve(self, state: GameState, node_id: str, action_id: str, *, line: str, seat: str,
                addressee: str | None = None, desk: Desk | None = None) -> Resolution:
        """Resolve an action, with its id on the contexts it uses."""
        self.action = action_id
        # A turn that waits is played again, so nothing of the first attempt may count.
        before = len(self.contexts)
        chooser = dict(vars(self.chooser)) if self.chooser is not None else {}
        try:
            if self.assumes and state.mode is not None:
                ctx = self.context(state, node_id, speaker=self.speaker(seat), line=line,
                                   addressee=addressee)
                ctx.desk = desk
                dice = fights.take(ctx, action_id)
                return self._arrive(state, node_id, seat, ctx, dice)
            return super().resolve(state, node_id, action_id, line=line, seat=seat,
                                   addressee=addressee, desk=desk)
        except Waits:
            del self.contexts[before:]
            if self.chooser is not None:
                vars(self.chooser).update(chooser)
            raise
        finally:
            self.action = ""

    def context(self, state: GameState, node_id: str, *, speaker: str | None = None,
                line: str = "", addressee: str | None = None) -> ChosenContext:
        """A context whose dice the chooser decides, kept in ``contexts``."""
        ctx = self.context_type(
            self.book, state, self.scene_refs[node_id], run, speaker=speaker, line=line,
            addressee=addressee, chooser=self.chooser, action=self.action,
            odds_read=self.odds_read, apart=self.apart, standing=self.standing,
            spends=self.spends, fields=self.fields)
        self.contexts.append(ctx)
        return ctx


@dataclass(frozen=True)
class Move:
    """One input at the table.

    Attributes:
        kind: ``act`` for an action, ``walk`` for a walk to a room, ``line``
            for a line that means nothing the scene can do, ``round`` for the
            next round of an encounter that is not played, ``leave`` for its
            assumed end, ``start`` for the start of the evening, or of the
            next one from where an evening has ended.
        seat: The player character who says it, or empty.
        action: The action's id, or that of the encounter which is left or
            goes on. One of an encounter that is not played is
            ``encounters/<id>/<action>``.
        to: The node a walk leads to, the exit an encounter is left by, the
            number of the round that begins, or the evening after the first
            that does.
        text: The words said, for an action that keeps them.
        addressee: The cast member talked to, when one was named.
    """

    kind: str
    seat: str = ""
    action: str = ""
    to: str = ""
    text: str = ""
    addressee: str = ""

    def __str__(self) -> str:
        who = f"{self.seat}: " if self.seat else ""
        to = f" to {self.addressee}" if self.addressee else ""
        words = f' "{self.text}"' if self.text else ""
        what = {"start": f"the evening {self.to} begins" if self.to else "start",
                "act": f"{self.action}{words}", "walk": f"walk to {self.to}",
                "leave": f"the encounter {self.action} ends by {self.to}",
                "round": f"round {self.to} of {self.action} begins",
                "line": "a line that means nothing here"}[self.kind]
        return f"{who}{what}{to}"

    def event(self) -> InputEvent:
        """The input, as the engine takes it; an action that asks for a yes has got it."""
        if self.kind == "start":
            return InputEvent.start()
        if self.kind == "act":
            return InputEvent(kind=InputKind.CHOOSE, action_id=self.action, text=self.text,
                              seat=self.seat, addressee=self.addressee, confirmed=True)
        if self.kind in ("leave", "round"):
            way = self.to if self.kind == "leave" else f"{fights.FOUGHT}{self.action}"
            return InputEvent(kind=InputKind.CHOOSE, action_id=way, seat=self.seat,
                              addressee=self.addressee)
        return InputEvent(kind=InputKind.SAY, text=NOTHING, seat=self.seat, match_input=False,
                          walk_to=self.to, addressee=self.addressee)


@dataclass
class Position:
    """Where a session stands: all the rules can read of it.

    Attributes:
        state: The session, without its dialog history.
        seats: Whom each seat last talked to, and who last talked to the table.
    """

    state: GameState
    seats: Seats = field(default_factory=Seats)


@dataclass
class Turn:
    """One turn played and not told.

    Attributes:
        position: Where the session stands after it.
        result: What the engine decided.
        telling: What it left to say.
        contexts: The rules contexts the turn used, in order.
        begun: The encounters that began, each with its scene.
        fired: The keys of the triggers that ran, in order.
        refused: The triggers a scene's ``enter_when`` stopped, each with the
            node it led to.
        from_node: The node it started in.
    """

    position: Position
    result: TurnResult
    telling: Telling
    contexts: list[ChosenContext]
    begun: list[tuple[str, str]]
    fired: list[str]
    refused: list[tuple[str, str]]
    from_node: str

    @property
    def checks(self) -> list[tuple[str, Made]]:
        """Every check the turn made, with the scene it was made in."""
        return [(ctx.scene_ref, made) for ctx in self.contexts for made in ctx.made]


@dataclass(frozen=True)
class Told:
    """How much a turn, or a way through the game, says aloud.

    Attributes:
        written: Characters of authored speech.
        replies: Replies the narrator generates.
        words: The most words those replies hold together.
    """

    written: int = 0
    replies: int = 0
    words: int = 0

    def __add__(self, other: Told) -> Told:
        return Told(self.written + other.written, self.replies + other.replies,
                    self.words + other.words)


class ProofEngine(GaldrEngine):
    """The engine a package is proved on; see the module.

    Args:
        package: The package, as the engine plays it.
        intent_llm: The intent model, for ``galdr test``; None matches by words.
        options: What else ``GaldrEngine`` takes.

    Attributes:
        entered: Called with the session and the node each time a scene has
            been entered, before anything else happens there; None calls
            nothing.
        said: How much the last turn told aloud, for a turn that is told
            (``process_turn``).
        unasked: Why the narrator could not be asked in the last turn; empty
            when it could. In play the engine logs it and says the fallback line.
        away: The player characters whose players are away in every session it starts.
        rules_type: What its rules are made as.
    """

    rules_type: type[ProofRules] = ProofRules

    def __init__(self, package: PackageGame, intent_llm: LLMService | None = None,
                 **options: Any) -> None:
        self.ai = MockAIService()
        scenario = scene_view(package.compiled).scenario
        super().__init__(scenario, self.ai, self.ai, intent_llm=intent_llm, package=package,
                         **options)
        self.waits = False  # the walks let every roll go
        self.rules: ProofRules = self.rules_type(package.compiled, self.lang, package.scene_refs)
        self.entered: Callable[[GameState, str], None] | None = None
        self.said = Told()
        self.unasked = ""
        self.away: list[str] = []

    @property
    def seats(self) -> list[str]:
        """The player character of each seat that is taken, in ``party.yaml``'s order."""
        return [actor for actor in seat_actors(self.rules.book.compiled.party)
                if actor not in self.away]

    def create_session(self, *args: Any, **kwargs: Any) -> GameState:
        state = super().create_session(*args, **kwargs)
        state.away = list(self.away)
        return state

    def _apply_entry(self, state, leg, result):
        leg = super()._apply_entry(state, leg, result)
        if self.entered is not None:
            self.entered(state, leg.node.id)
        return leg

    async def _tell(self, state, telling, result, sink):
        self.said = self.told(state, telling)
        await super()._tell(state, telling, result, sink)

    def _compose(self, *args, **kwargs):
        try:
            return super()._compose(*args, **kwargs)
        except Exception as exc:
            self.unasked = f"{type(exc).__name__}: {exc}"
            raise

    def position(self, state: GameState) -> Position:
        """Where one of the engine's own sessions stands."""
        return Position(state, self._seats.get(state.session_id) or Seats())

    def waiting(self, session_id: str) -> _Pending | None:
        """The action that waits for an answer in a session, if one does."""
        return self._pending.get(session_id)

    def aims(self, state: GameState, seat: str, target: str) -> None:
        """Let a seat have aimed at someone last in the encounter that is being played."""
        self._aim(state, seat).target = target

    def fresh(self, chooser: Chooser | None, *, assumes: bool = False) -> None:
        """Forget what the last turn's rules did, and set who decides the next one's dice.

        With ``assumes`` an encounter is put up and not played.
        """
        self.rules.chooser = chooser
        self.rules.assumes = assumes
        self.rules.contexts, self.rules.begun = [], []
        self.rules.fired, self.rules.refused = [], []
        self.unasked = ""

    def forget(self, session_id: str) -> None:
        """Drop a session that has been played to its end, and what the mock was asked."""
        for kept in (self.sessions, self._last_spoken, self._menu_shown, self._pending,
                     self._windows, self._seats, self._aimed, self._locks):
            kept.pop(session_id, None)
        self.ai.requests.clear()
        self.ai.replies.clear()

    def begin(self, chooser: Chooser | None, seed: int = 0) -> Turn:
        """Start a session and enter the first scene."""
        self.fresh(chooser, assumes=chooser is not None)
        state = self.create_session(rng_seed=seed)
        del self.sessions[state.session_id]
        return self._play(Position(state), Move("start"))

    def play(self, position: Position, move: Move, chooser: Chooser | None) -> Turn:
        """Play one input on a copy of a position.

        Args:
            position: Where the session stands; it is left as it is.
            move: The input.
            chooser: Decides the dice, and an encounter is then put up and not
                played; None leaves them to the session.

        Returns:
            The turn.
        """
        self.fresh(chooser, assumes=chooser is not None)
        copy = Position(position.state.model_copy(deep=True), deepcopy(position.seats))
        return self._play(copy, move)

    def _play(self, position: Position, move: Move) -> Turn:
        state = position.state
        if move.kind == "start" and self.begin_next_evening(state):
            position = Position(state)  # nobody has talked to anybody yet
        session = state.session_id
        from_node = state.current_node_id
        self._seats[session] = position.seats
        self._pending.pop(session, None)
        event = move.event()
        result = TurnResult(session_id=session, event=event)
        telling = _finished(self.resolve_input(state, event, result))
        # A turn ends with the menu of the seat that spoke (``_finish``).
        self.available_actions(state, self.scenario.nodes[state.current_node_id], event.seat)
        state.dialog_history = []  # no rule reads it, and it would grow with the way there
        return Turn(position, result, telling, self.rules.contexts, self.rules.begun,
                    self.rules.fired, self.rules.refused, from_node)

    def told(self, state: GameState, telling: Telling) -> Told:
        """How much a turn has left to say, with the session as the turn left it."""
        written = sum(len(segment.text) for segment in telling.said)
        replies = words = 0
        for beat in telling.beats or []:
            written += sum(len(line.text) for line in beat.lines)
            if beat.kind == "opening":
                written += sum(len(text) for _, text in beat.opening)
            elif beat.kind == "listen":
                written += len(self.listen_line)
            elif beat.kind != "lines":
                replies += 1
                words += self._combat_words(state, beat) or beat.node.max_response_length
        return Told(written, replies, words)

    def prompt(self, state: GameState, seat: str, node_id: str) -> str:
        """What the narrator would be asked in a scene for a line that means nothing there.

        Args:
            state: The session; the scene may be one the turn only passed
                through, since a turn is told once all of it has happened.
            seat: The player character who says the line.
            node_id: The scene's node.
        """
        node = self.scenario.nodes[node_id]
        event = Move("line", seat).event()
        result = TurnResult(session_id=state.session_id, event=event, resolution=TurnResolution(
            from_node=node.id, node_id=node.id))
        beat = _Beat(node=node, kind="reply")
        return json.dumps(self._compose(state, beat, event.text, None, "", result))

    def menu(self, position: Position, seat: str, addressee: str = "") -> list[str]:
        """The ids of the actions on offer to a seat that talks to a cast member.

        The session is left as it is, also whom its seats talk to.

        Args:
            position: Where the session stands.
            seat: The player character.
            addressee: The cast member the seat's line names; empty for a
                line that names nobody.
        """
        state = position.state
        seats = deepcopy(position.seats)
        if addressee:
            seats.talked_to(self._seat_key(state, seat), addressee)
        before = self._seats.get(state.session_id)
        self._seats[state.session_id] = seats
        try:
            node = self.scenario.nodes[state.current_node_id]
            return [action.id for action in self.available_actions(state, node, seat)]
        finally:
            if before is None:
                del self._seats[state.session_id]
            else:
                self._seats[state.session_id] = before

    def moves(self, state: GameState, menu: Iterable[str], seat: str, addressee: str,
              texts: Sequence[str]) -> list[Move]:
        """Every input that can change something, from a seat that talks to a cast member.

        Args:
            state: The session.
            menu: The actions on offer to the seat (``menu``).
            seat: The player character.
            addressee: Whom its line names; empty for nobody.
            texts: What is said with an action that keeps the words.

        Returns:
            The actions, a line that means nothing here and the walks. An
            action limited to certain cast members is said to each of those
            present. Where a ``match: any`` action is alone on the menu, a
            meta phrase is still a line that no action takes. In an encounter
            they are the mode's actions, or the ways on when it is not played
            (``galdr.prove.fights``), and nobody walks.
        """
        node = state.current_node_id
        if state.mode is not None:
            fight = state.mode

            def move(name: str) -> Move:
                if not self.rules.assumes or fights.own_action(name) is not None:
                    return Move("act", seat, name, addressee=addressee)
                if name.startswith(fights.FOUGHT):
                    return Move("round", seat, fight.id, str(fight.round + 1),
                                addressee=addressee)
                return Move("leave", seat, fight.id, name, addressee=addressee)

            return [*map(move, menu), Move("line", seat, addressee=addressee)]
        present = self.rules.addressees(node)
        actions = {action.id: action for action in self.rules.scene(node).actions}
        listed: list[Move] = []
        for name in menu:
            action = actions[name]
            members = [m for m in action.addressees if m in present] \
                if action.addressees else [addressee]
            listed += [Move("act", seat, action=name, text=text, addressee=member)
                       for text in (texts if keeps_line(action) else [""]) for member in members]
        listed.append(Move("line", seat, addressee=addressee))
        listed += [Move("walk", seat, to=to) for to in sorted(self.rules.ways_out(node))]
        return listed

    def breaks(self, state: GameState, due: Iterable[Invariant]) -> list[tuple[Invariant, str]]:
        """Which of some invariants a session breaks where it stands, each with a note.

        An ability weight is each player character's own, so a condition
        that reads one is judged for every one of them: a ``never`` breaks
        when it holds for anyone, an ``at`` when it does not hold for all. A
        condition that cannot be worked out is broken too. One that reads
        hit points, a condition someone has or a yes or no field the walk
        follows is judged when no fight is on.
        """
        node, found = state.current_node_id, []
        before = len(self.rules.contexts)
        contexts: dict[str, ChosenContext] = {}
        for one in due:
            if one.kind == "at" and one.node != node:
                continue
            if state.mode is not None:
                tree = self.rules.book.expression(one.source, Frame(STATE), BOOL).tree
                if any(asks(tree)) or self.rules.assumes and any(
                        isinstance(node, TField) and node.name in self.rules.fields
                        for node in nodes_of(tree)):
                    continue
            whose = list(state.party) if f"counter.{WEIGHT_PREFIX}" in one.source \
                else list(state.party)[:1]
            for actor in whose:
                ctx = contexts.get(actor) or contexts.setdefault(
                    actor, self.rules.context(state, node, speaker=actor))
                try:
                    broken = ctx.holds(one.source, Frame(STATE)) == (one.kind == "never")
                    note = f"for {actor}" if len(whose) > 1 else ""
                except ExprError as exc:
                    broken, note = True, f"it cannot be worked out: {exc}"
                if broken:
                    found.append((one, note))
                    break
        del self.rules.contexts[before:]  # they are none of the turn's
        return found


def _finished[T](turn: Coroutine[Any, Any, T]) -> T:
    """The value of a coroutine that never waits, since no model and no network is asked."""
    try:
        turn.send(None)
    except StopIteration as done:
        return done.value
    turn.close()
    raise RuntimeError("a turn of the prover waited for something")


def open_table(package_dir: Path) -> tuple[CheckedPackage, PackageGame]:
    """Compile a package folder for the prover.

    Args:
        package_dir: The package folder.

    Returns:
        The package with its expressions, proofs and tests, and the package
        as the engine plays it.

    Raises:
        PackageError: The package has issues or holds what this version
            cannot play.
    """
    checked = load_package(package_dir)
    # Read back as the table plays it (``galdr.pkg.game.load_game``), so that a seed gives the
    # same evening here: a compiled package holds every map by the alphabet.
    checked = replace(checked, package=CompiledPackage.model_validate_json(
        compiled_json(checked.package)))
    game = scene_view(checked.package)
    assert game.package is not None
    return checked, game.package
