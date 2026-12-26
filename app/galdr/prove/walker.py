"""The exhaustive walker: every way a game can go, up to what its rules can tell apart.

The shortest way first, from the start of the evening. In each state every seat takes
every action on its menu, walks to every room among the exits and says a line
that means nothing there, with every tier a check can give. Two sessions are
one state when they stand in the same scene, the same ``once`` triggers have
fired and everything the rules read is the same (``galdr.prove.reads``), so
the way to a state is a shortest one, counted in turns. What nothing ahead of
the scene can read any more tells no states apart (``galdr.prove.ahead``).

An encounter is one state of its own, and the walk goes on from it by each of
its exits, whether or not its rules can reach that exit. It is not played, so
the turns taken in it count as one. One with a clock or with actions of its
own is gone through round by round (``galdr.prove.fights``). An exit, a round
or an action of its own that no random run has met is assumed, and one that
was met can still be out of reach on this way: what happens in an encounter
depends on how it was begun. A way that assumes less goes before one with less
of a fight in it, and that before a shorter one, so what was met on a way
through an encounter cannot be met on a way round it.

A walk stops at ``Limits``: at that many states no more are kept, and a way
that long is not followed further. ``Walk.cut`` says so. Nothing is then
called impossible because it was not seen, and ``Walk.unseen`` says why; so it
is when a turn stops with an error, when a roll was played at its ends only
and when a rule reads a player's own words. With ``Limits.early`` a walk ends
as soon as it finds more states than it may keep: it is cut then whatever it
would still meet, and to go on from all it has kept can take long
(``Walk.stopped``).

Where an evening ends and another follows (``galdr.pkg.evenings``), the walk
goes on into the next one from every state the evening can end in. It takes the
evenings in their order: nothing in a later one is played until all of the one
before it has been, and each has room for ``Limits.states`` of its own. What
the walk shows of an evening it finished (``Walk.finished``) therefore holds,
also when it was cut in a later one (``Walk.unseen_in``).

The walker records; ``galdr.prove.proofs`` says what it means. A game too large
to walk can be proved by random play alone: ``unwalked`` is the walk that met
nothing, for the report of that.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from heapq import heappop, heappush
from itertools import takewhile
from typing import Any

from galdr.core.state import GameState
from galdr.pkg.compiler import CheckedPackage
from galdr.pkg.evenings import played_in
from galdr.prove.ahead import Ahead, Kept
from galdr.prove.fights import FOUGHT, WITH, own_action, told_apart
from galdr.prove.reads import TURNS, Reads, reads
from galdr.prove.standing import standing
from galdr.prove.table import (
    Branch,
    Invariant,
    Move,
    Position,
    ProofEngine,
    Told,
    Turn,
    every,
    invariants,
    player_lines,
    quiet,
)
from galdr.regi.guards import GuardKind
from galdr.rules.checks import TierOdds
from galdr.rules.rulesets import spent_in
from galdr.rules.store import UNSET, VISIT_PREFIX, WEIGHT_PREFIX
from galdr.story.triggers import trigger_key

__all__ = ["Edge", "Limits", "Met", "Place", "Step", "Walk", "unwalked", "walk"]


@dataclass(frozen=True)
class Limits:
    """How far a walk goes.

    Attributes:
        states: The most states kept of an evening.
        turns: The most turns on a way.
        early: Stop at the first state that cannot be kept, and do not go on
            from the rest of those that were.
    """

    states: int = 20_000
    turns: int = 200
    early: bool = False


@dataclass(frozen=True)
class Step:
    """One turn on a way: the input, and what the dice gave."""

    move: Move
    gave: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.move} ({', '.join(self.gave)})" if self.gave else str(self.move)


@dataclass
class Place:
    """One state the walk reached.

    Attributes:
        node: The node the group stands in.
        before: The place a shortest way comes from; None at the start.
        step: The last turn of that way.
        turns: Its length, the start of an evening not counted.
        assumed: How many ways in an encounter it takes that no random run
            has met, and how many ways in an encounter in all: a round, an
            action of the encounter's own, an exit.
        told: What is said on it.
        ended: The evening is over here.
        evening: Which evening it is; empty in a game without evenings.
        open: The walk did not go on from here, or not in every way: a limit
            was reached.
        position: The session; None once the walk has gone on from it.
    """

    node: str
    before: int | None
    step: Step
    turns: int
    told: Told
    ended: bool
    evening: str = ""
    open: bool = False
    position: Position | None = None
    assumed: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class Edge:
    """One turn between two places; of several that change the same, the first.

    Attributes:
        source: The place it starts in.
        target: The place it ends in.
        step: The turn.
        changes: What it adds to or takes from the numbers that do not tell
            places apart, such as an ability weight.
    """

    source: int
    target: int
    step: Step
    changes: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class Met:
    """Where the walk first met something: the place before the turn, and the turn.

    Attributes:
        place: The place's index; None before the start.
        step: The turn, or None for something seen without playing one.
        note: What there is to say about it.
    """

    place: int | None
    step: Step | None = None
    note: str = ""


@dataclass
class Walk:
    """What an exhaustive walk met; every key is met first at its shortest way.

    A way that assumes fewer exits of encounters counts as shorter.

    Attributes:
        reads: What told places apart.
        limits: How far the walk could go.
        seats: The seats that were played.
        possible: What random play has met in the encounters: the exits, by
            encounter and exit, and, by ``encounters/<id>``, the actions of
            their own that were taken and the numbers of the rounds.
        evenings: The game's evenings, in their order.
        played: Which of them can come to each scene and to each
            ``encounters/<id>`` (``galdr.pkg.evenings.played_in``).
        short: Those in which something was left out at a limit.
        places: The places, in the order they were reached.
        edges: The turns between them.
        entered: The nodes entered, those the group only passed through too.
        taken: The actions taken, by scene and action, or by
            ``encounters/<id>`` for one of an encounter's own.
        left: The encounters ended, by encounter and exit.
        begun: The encounters begun, by id.
        fired: The triggers that ran, by key.
        walked: The exits taken, by scene and the node they lead to.
        given: The tiers each action's own check gave, by scene and action.
        odds: The tiers each check can give for each score, by scene,
            action, ability, difficulty, whether it has advantage and
            disadvantage, and what its player spends on it (``Reads.spends``),
            empty for nothing.
        giving: The turns that called a rule which gives what can be spent
            for advantage, each by the places it began and ended in. The key
            is where it was called, a scene or ``encounters/<id>``, by what,
            an action or an exit, empty for an effect of the place's own, and
            the rule.
        lines: The written lines said, by scene and the line as written:
            ``words`` with a player's words in it, ``said`` without, which
            for a line that inserts them is its fallback.
        broken: The ``never`` and ``at`` of ``proofs.yaml`` that did not hold.
        leaked: The variables the narrator's prompt depends on and must not.
        failed: The turns that stopped with an error, by scene and message.
        unasked: Why the narrator could not be asked, by scene and message.
        looped: The trigger chains the engine had to stop, by the chain.
        routed: The scenes a route went round in.
        rounds: The scenes one turn went round in, by the scenes; the note is
            the turn's whole way.
        refused: The actions, triggers and routes a scene's ``enter_when``
            stopped, by scene, what was stopped (empty for a route) and the
            scene it led to; an encounter's exit is ``encounters/<id>/<exit>``.
        shared: The ``match: any`` actions without examples that shared a menu.
        spans: The rolls played at their lowest and highest only.
        partial: Not every number of hit points a fight can leave was tried.
        counters: The lowest and highest value of each counter in each scene.
        stopped: From how many states it had gone on when it stopped early
            (``Limits.early``); 0 when it did not.
        made: False when no walk was asked for (``unwalked``).
    """

    reads: Reads
    limits: Limits
    seats: list[str]
    possible: AbstractSet[tuple[str, str]] = frozenset()
    evenings: list[str] = field(default_factory=list)
    played: dict[str, list[str]] = field(default_factory=dict)
    short: set[str] = field(default_factory=set)
    places: list[Place] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    entered: dict[str, Met] = field(default_factory=dict)
    taken: dict[tuple[str, str], Met] = field(default_factory=dict)
    left: dict[tuple[str, str], Met] = field(default_factory=dict)
    begun: dict[tuple[str, str], Met] = field(default_factory=dict)
    fired: dict[str, Met] = field(default_factory=dict)
    walked: dict[tuple[str, str], Met] = field(default_factory=dict)
    given: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    odds: dict[tuple[str, str, str, int, bool, bool, str], dict[int, list[TierOdds]]] = field(
        default_factory=dict)
    giving: dict[tuple[str, str, str], dict[tuple[int | None, int], Met]] = field(
        default_factory=dict)
    lines: dict[tuple[str, str], dict[str, Met]] = field(default_factory=dict)
    broken: dict[Invariant, Met] = field(default_factory=dict)
    leaked: dict[str, Met] = field(default_factory=dict)
    failed: dict[tuple[str, str], Met] = field(default_factory=dict)
    unasked: dict[tuple[str, str], Met] = field(default_factory=dict)
    looped: dict[str, Met] = field(default_factory=dict)
    routed: dict[str, Met] = field(default_factory=dict)
    rounds: dict[frozenset[str], Met] = field(default_factory=dict)
    refused: dict[tuple[str, str, str], Met] = field(default_factory=dict)
    shared: dict[tuple[str, str], Met] = field(default_factory=dict)
    spans: set[str] = field(default_factory=set)
    partial: bool = False
    counters: dict[str, dict[str, tuple[int, int]]] = field(default_factory=dict)
    stopped: int = 0
    made: bool = True

    @property
    def cut(self) -> bool:
        """Whether some way was not followed to its end."""
        return not self.made or any(place.open for place in self.places)

    @property
    def finished(self) -> list[str]:
        """The evenings that were walked to their end, up to the first that was not."""
        return list(takewhile(lambda one: one not in self.short, self.evenings))

    @property
    def unseen(self) -> str:
        """Why something the walk did not meet may still be possible; empty when it is not."""
        if not self.made:
            return "no walk was made"
        return "not met before the walk was cut" if self.cut else self.missed()

    def unseen_in(self, place: str) -> str:
        """``unseen`` for what is in one scene, or in ``encounters/<id>``.

        That the walk was cut leaves nothing open there when it finished
        every evening that can come to it.
        """
        there = self.played.get(place)
        return self.missed() if there and set(there) <= set(self.finished) else self.unseen

    def missed(self) -> str:
        """Why a walk that was not cut may have missed something."""
        if self.failed:
            return "not met, but a turn stopped with an error on the way"
        if self.spans:
            return "not met, but some rolls were played at their lowest and highest only"
        if self.partial:
            return "not met, but only some of the ways a fight can leave the party were tried"
        if self.reads.free:
            return (f"not met, but a rule reads a player's own words in "
                    f"{', '.join(self.reads.free)}, and only a few lines were tried")
        return ""

    def way(self, met: Met | int) -> list[Step]:
        """The turns that lead to a place, or to where something was met."""
        steps = []
        index: int | None = met
        if isinstance(met, Met):
            index = met.place
            if met.step is not None:
                steps.append(met.step)
        while index is not None:
            steps.append(self.places[index].step)
            index = self.places[index].before
        return steps[::-1]

    def assumes(self, move: Move) -> bool:
        """Whether a move goes a way in an encounter that random play has not met."""
        way = fought(move)
        return way is not None and way not in self.possible

    def assumed(self, before: tuple[int, int], move: Move) -> tuple[int, int]:
        """``Place.assumed`` of a place a move leads to, from that of the place before it."""
        return before[0] + self.assumes(move), before[1] + (fought(move) is not None)

    def told(self, met: Met | int) -> list[str]:
        """The turns that lead there as a report says them."""
        return [f"{step}, assumed" if self.assumes(step.move) else str(step)
                for step in self.way(met)]


def fought(move: Move) -> tuple[str, str] | None:
    """The way a move goes in an encounter that is not played, as ``Walk.possible`` holds it."""
    if move.kind == "leave":
        return move.action, move.to
    if move.kind == "round":
        return f"{FOUGHT}{move.action}", move.to
    return own_action(move.action) if move.kind == "act" else None


def _is_weight(path: str) -> bool:
    return path.startswith(f"counter.{WEIGHT_PREFIX}")


class _Walker:
    """One walk; see the module."""

    def __init__(self, checked: CheckedPackage, engine: ProofEngine, limits: Limits,
                 progress: Callable[[int, int], None] | None,
                 possible: AbstractSet[tuple[str, str]] = frozenset()) -> None:
        self.package = checked.package
        self.engine = engine
        self.rules = engine.rules
        self.store = self.rules.book.store
        self.progress = progress
        self.reads = reads(checked)
        self.rules.odds_read = self.reads.odds
        self.rules.spends, self.rules.fields = self.reads.spends, self.reads.fields
        ruleset = self.rules.book.ruleset
        spent = spent_in(self.package, ruleset)
        self.givers = {name for name, rule in ruleset.rules.items()
                       if spent and spent in ruleset.fields_in(rule.do, given=True)}
        self.ahead = Ahead(checked, ruleset, standing(checked, ruleset, self.reads.fields))
        self.standing = self.rules.standing = self.ahead.standing
        self.trigger_scenes = {
            trigger_key(self.package.game.id, ref, trigger.id): ref
            for ref, scene in self.package.scenes.items() for trigger in scene.triggers}
        seats = engine.seats
        # What hurts or heals whoever speaks makes who that is matter.
        self.reads.speaker |= self.standing is not None and len(seats) > 1
        evenings = [evening.id for evening in self.package.game.evenings]
        self.order = {ident: number for number, ident in enumerate(evenings)}
        self.held: Counter[str] = Counter()  # how many places are kept of each evening
        self.walk = Walk(self.reads, limits, seats if self.reads.speaker else seats[:1],
                         possible, evenings, played_in(self.package),
                         partial=self.standing is not None and self.standing.partial)
        self.rules.apart = self.reads.speaker or len(seats) < 2
        self.texts = [*player_lines(checked), *self.reads.words]
        # A scene's opening is read once, and it decides whom the table talks
        # to next when a cast member speaks in it.
        self.openings = [node for node in self.rules.scene_refs if self._opens(node)] \
            if self.reads.addressee else []
        self.invariants = invariants(checked, self.rules.node_ids)
        proofs = checked.checks.proofs
        self.hidden: list[str] = [
            *(f"flag.{name}" for name, flag in self.package.state.flags.items() if flag.secret),
            *(f"counter.{name}" for name, counter in self.package.state.counters.items()
              if counter.secret),
        ]
        if proofs is not None:
            self.hidden += [ref for ref in proofs.prompt_independent_of
                            if ref not in self.hidden]
        self.measured = [path for path in self.store.names() if path.startswith("counter.")
                         and not path.startswith(f"counter.{VISIT_PREFIX}")
                         and (path not in self.reads.variables or path in self.reads.bounds)]
        self.indexes: dict[tuple[Any, ...], int] = {}
        self.known: set[tuple[Any, ...]] = set()
        self.asked: set[tuple[Any, ...]] = set()
        # What is left to do, by evening and then the way that assumes least and is shortest
        # first: a place to go on from, an exit to leave its encounter by, or the next evening.
        self.queue: list[tuple[
            int, tuple[int, int], int, bool, int, int, Position | None, Move | None]] = []
        self.queued = 0
        self.full = False  # a place could not be kept
        self.playing: tuple[int | None, Move, Branch] = (None, Move("start"), Branch())

    def _opens(self, node: str) -> bool:
        """Whether a cast member who is present speaks in a scene's opening."""
        names = {names[0] for names in self.rules.addressees(node).values()}
        lines = self.engine._opening_lines(self.engine.scenario.nodes[node])
        return any(voice.character_name in names for voice, _ in lines)

    def run(self) -> Walk:
        """Walk from the start until nothing new is found or a limit is reached."""
        self.engine.entered = self._entered
        for branch, turn in every(lambda b: self._try(None, Move("start"), b,
                                                      lambda: self.engine.begin(b))):
            self.walk.spans.update(branch.spans)
            if turn is not None:
                step = Step(Move("start"), branch.gave)
                self._gave(None, self._arrive(None, step, turn), step, turn)
        walked = 0
        while self.queue and not (self.full and self.walk.limits.early):
            *_, index, position, move = heappop(self.queue)
            if move is not None and position is not None:
                self._play(index, position, move)
                continue
            place = self.walk.places[index]
            assert place.position is not None
            position, place.position = place.position, None
            if place.ended:
                if following := position.state.next_evening:
                    self._later(following, place.assumed, place.turns, index, position,
                                Move("start", to=following))
                continue
            if place.turns >= self.walk.limits.turns:
                place.open = True
                self.walk.short.add(place.evening)
                continue
            for move in self._moves(index, position):
                if fought(move) is not None:
                    self._later(place.evening, self.walk.assumed(place.assumed, move),
                                place.turns + 1, index, position, move)
                else:
                    self._play(index, position, move)
            walked += 1
            if self.progress is not None and walked % 500 == 0:
                self.progress(walked, len(self.walk.places))
        if self.queue:
            self.walk.stopped = walked
            for number, *_, left, _, _ in self.queue:
                self.walk.places[left].open = True
                self.walk.short.add(self._evening(number))
        return self.walk

    def _evening(self, number: int) -> str:
        """An evening by its number in the game; empty in a game without evenings."""
        return self.walk.evenings[number] if self.walk.evenings else ""

    def _later(self, evening: str, assumed: tuple[int, int], turns: int, index: int,
               position: Position | None = None, move: Move | None = None) -> None:
        """Queue a place to go on from, or a move to play from it.

        An evening's own come before the next one's. A move leads to a place as
        many turns away as its entry says, and a place to those one turn
        further, so the move is played first. The number of the entry keeps the
        order of those alike.
        """
        self.queued += 1
        heappush(self.queue, (self.order.get(evening, 0), assumed, turns, move is None,
                              self.queued, index, position, move))

    # Moves

    def _moves(self, index: int, position: Position) -> list[Move]:
        """Every input that can change something here, seat by seat."""
        node = position.state.current_node_id
        present = self.rules.addressees(node) if self.reads.addressee else []
        moves: dict[Move, None] = {}
        alike = position.state.mode is not None and not self._kept(position.state).speaker
        for seat in self.walk.seats:
            for member in ["", *present]:
                try:
                    menu = self.engine.menu(position, seat, member)
                except Exception as exc:  # noqa: BLE001  it stops this seat's next turn
                    self._fails(node, exc, Met(index))
                    continue
                if position.state.mode is None:
                    self._look_at_menu(index, seat, menu)
                found = self.engine.moves(position.state, menu, seat, member, self.texts)
                if alike and seat != self.walk.seats[0]:
                    found = [move for move in found if move.kind not in ("leave", "round")]
                moves.update(dict.fromkeys(found))
        return list(moves)

    def _look_at_menu(self, index: int, seat: str, menu: list[str]) -> None:
        """Note a ``match: any`` that shares the menu and has no examples (decision 36)."""
        if len(menu) < 2:
            return
        node = self.walk.places[index].node
        ref = self.rules.scene_refs[node]
        actions = {action.id: action for action in self.rules.scene(node).actions}
        for name in menu:
            if actions[name].match == "any" and not actions[name].examples:
                others = ", ".join(other for other in menu if other != name)
                self.walk.shared.setdefault(
                    (ref, name), Met(index, note=f"{seat or 'the player'} also has {others}"))

    # Turns

    def _met(self) -> Met:
        """The turn being played, with what its dice have given so far."""
        index, move, branch = self.playing
        return Met(index, Step(move, branch.gave))

    def _fails(self, node: str, exc: Exception, met: Met) -> None:
        self.walk.failed.setdefault(
            (self.rules.scene_refs[node], f"{type(exc).__name__}: {exc}"), met)

    def _try(self, index: int | None, move: Move, branch: Branch,
             play: Callable[[], Turn]) -> Turn | None:
        """Play a turn; one that stops with an error is noted and gives None."""
        self.playing = (index, move, branch)
        try:
            return play()
        except Exception as exc:  # noqa: BLE001  what stops it here stops it at the table
            node = self.walk.places[index].node if index is not None \
                else self.engine.scenario.start_node
            self._fails(node, exc, self._met())
            if move.kind == "act":
                self.walk.taken.setdefault(self._action(node, move.action), self._met())
            return None

    def _play(self, index: int, position: Position, move: Move) -> None:
        """Play a move in every way its dice can fall."""
        for branch, turn in every(lambda b: self._try(
                index, move, b, lambda: self.engine.play(position, move, b))):
            self.walk.spans.update(branch.spans)
            if turn is None:
                continue
            resolution = turn.result.resolution
            if move.kind != "start" and (resolution is None or resolution.asked):
                continue
            target = self._arrive(index, Step(move, branch.gave), turn)
            self._gave(index, target, Step(move, branch.gave), turn)
            if target is not None:
                changes = self._changes(position.state, turn.position.state)
                if (index, target, changes) not in self.known:
                    self.known.add((index, target, changes))
                    self.walk.edges.append(Edge(index, target, Step(move, branch.gave), changes))

    def _arrive(self, index: int | None, step: Step, turn: Turn) -> int | None:
        """Record a turn and the place it leads to; None when that place is not kept."""
        met = Met(index, step)
        walk = self.walk
        state = turn.position.state
        self._record(met, turn)
        self._hold(state, met)
        self._count(state)
        key = self._key(turn.position)
        self._ask(state, key, turn, met)
        found = self.indexes.get(key)
        if found is not None:
            return found
        source = walk.places[index] if index is not None else None
        if self.held[state.evening] >= walk.limits.states:
            (source or walk.places[0]).open = self.full = True
            walk.short.add(state.evening)
            return None
        self.held[state.evening] += 1
        self.indexes[key] = len(walk.places)
        assumed = walk.assumed(source.assumed if source is not None else (0, 0), step.move)
        turns = source.turns + (step.move.kind != "start") if source is not None else 0
        self._later(state.evening, assumed, turns, len(walk.places))
        told = self.engine.told(state, turn.telling)
        walk.places.append(Place(
            node=state.current_node_id, before=index, step=step,
            turns=turns, assumed=assumed,
            told=source.told + told if source is not None else told,
            ended=state.current_node_id in self.engine.scenario.end_nodes,
            evening=state.evening, position=turn.position))
        return len(walk.places) - 1

    def _gave(self, index: int | None, target: int | None, step: Step, turn: Turn) -> None:
        """Note where a turn called a rule that gives what can be spent."""
        move = step.move
        for ctx in turn.contexts:
            for rule in sorted(self.givers.intersection(ctx.output.called)):
                place, what = own_action(ctx.action) or (ctx.scene_ref, ctx.action)
                if ctx.action and move.kind in ("leave", "round"):
                    place = f"{FOUGHT}{move.action}"
                    what = move.to.partition(WITH)[0] if move.kind == "leave" else ""
                if target is not None:
                    self.walk.giving.setdefault((place, what, rule), {}).setdefault(
                        (index, target), Met(index, step))

    def _action(self, node: str, name: str) -> tuple[str, str]:
        """An action by its scene, or by the encounter it is one of."""
        return own_action(name) or (self.rules.scene_refs[node], name)

    def _record(self, met: Met, turn: Turn) -> None:
        """Note what a turn did."""
        walk, refs = self.walk, self.rules.scene_refs
        ref = refs[turn.from_node]
        move = met.step.move if met.step is not None else Move("start")
        resolution = turn.result.resolution
        if move.kind == "act" and resolution is not None and resolution.action is not None:
            taken = self._action(turn.from_node, move.action)
            walk.taken.setdefault(taken, met)
            if resolution.dice is not None:
                walk.given.setdefault(taken, set()).add(resolution.dice.tier)
            if resolution.blocked:
                walk.refused.setdefault((ref, move.action, refs[resolution.blocked]), met)
        left = turn.result.left
        for begun in turn.begun:
            walk.begun.setdefault(begun, met)
        for way in left:
            walk.left.setdefault(way, met)
        if left and resolution is not None and resolution.blocked:
            walk.refused.setdefault((ref, f"encounters/{'/'.join(left[0])}",
                                     refs[resolution.blocked]), met)
        if move.kind == "walk" and resolution is not None and not resolution.blocked:
            walk.walked.setdefault((ref, move.to), met)
        for key in turn.fired:
            walk.fired.setdefault(key, met)
        for key, target in turn.refused:
            walk.refused.setdefault((ref, key, refs[target]), met)
        for scene, made in turn.checks:
            rolled = made.result
            for tiers, spends in ((made.odds, ""), (made.better, self.reads.spends)):
                if tiers:
                    walk.odds.setdefault((
                        scene, made.action, rolled.ability, rolled.dc or 0,
                        rolled.advantage and not made.spent, rolled.disadvantage, spends,
                    ), {}).update(tiers)
        for ctx in turn.contexts:
            for line in (*ctx.output.lines, *ctx.output.closing):
                if line.announced or line.cue:
                    continue
                walk.lines.setdefault((ctx.scene_ref, line.template), {}).setdefault(
                    "words" if line.player_text else "said", met)
        for event in turn.result.guard_events:
            if event.kind == GuardKind.TRIGGER_CHAIN:
                walk.looped.setdefault(event.sentence, met)
        path = [refs[node] for node in turn.result.path]
        if len(set(path)) < len(path):
            walk.rounds.setdefault(frozenset(path),
                                   Met(met.place, met.step, " > ".join(path)))
        end = self.engine.scenario.nodes[turn.position.state.current_node_id]
        # A route is followed only from a scene the turn has just entered.
        if path and end.auto_next and not end.actions \
                and end.id not in self.engine.scenario.end_nodes:
            if end.auto_next in turn.result.blocked:
                walk.refused.setdefault((refs[end.id], "", refs[end.auto_next]), met)
            else:
                walk.routed.setdefault(refs[end.id], met)

    def _entered(self, state: GameState, node: str) -> None:
        """A scene has been entered: what must hold there is checked."""
        met = self._met()
        self.walk.entered.setdefault(node, met)
        self._hold(state, met)

    def _hold(self, state: GameState, met: Met) -> None:
        """Check every ``never``, and the ``at`` of the scene the group stands in."""
        due = [one for one in self.invariants if one not in self.walk.broken]
        for one, note in self.engine.breaks(state, due):
            self.walk.broken[one] = replace(met, note=note)

    # States

    def _key(self, position: Position) -> tuple[Any, ...]:
        """What tells this state from another; see ``galdr.prove.reads``."""
        state, found, kept = position.state, self.reads, self._kept(position.state)
        scenes = self.trigger_scenes
        parts: list[Any] = [state.current_node_id, state.evening, *sorted(
            key for key in state.fired_triggers if scenes.get(key) in kept.scenes)]
        if state.mode is not None:
            began = state.mode.fired  # which triggers the turn has left when it ends
            parts += [state.mode.id, None if began is None else tuple(sorted(began)),
                      *told_apart(self.rules.book, state)]
        for path in found.variables:
            if path not in kept.variables:
                continue
            for actor in state.party if path in found.weights else [None]:
                value = self.store.read(state, path, actor)
                bounds = found.bounds.get(path)
                parts.append(bounds.of(value) if bounds is not None else value)
        if kept.turns and self.rules.scene_refs[state.current_node_id] in found.turns:
            turns = state.turns_in_node
            parts.append(found.bounds[TURNS].of(turns) if TURNS in found.bounds else turns)
        if self.standing is not None and kept.conditions:
            parts += self.standing.told(state, hp=kept.hp, exact=kept.exact)
        if kept.rests:  # what a rest or a new level is reckoned from
            parts += [(pc.max_hp, *sorted(pc.numbers.items()), *sorted(pc.stats.items()))
                      for pc in state.party.values()]
        parts += [pc.level for pc in state.party.values()]  # it decides what a roll can give
        kinds = self.rules.book.ruleset.info.actor.fields
        parts += [pc.marks.get(name, kinds[name].default)
                  for name in found.fields for pc in state.party.values()]
        for ref in found.visited:
            if ref in kept.visited:
                room = state.world.locations.get(ref.rpartition("/")[2])
                parts.append(room is not None and room.visited)
        if found.crystallizes:
            parts += [pc.stats_crystallized for pc in state.party.values()]
        if found.addressee:
            parts += [position.seats.table_speaker,
                      *sorted(position.seats.last_addressee.items())]
            rooms = state.world.locations
            parts += [node in rooms and rooms[node].entries > 0 for node in self.openings]
        return tuple(parts)

    def _kept(self, state: GameState) -> Kept:
        """What can still be read from where a session stands."""
        return self.ahead.of(self.rules.scene_refs[state.current_node_id],
                             state.mode.id if state.mode is not None else "")

    def _count(self, state: GameState) -> None:
        """Widen the counters' intervals in the scene by a state.

        A counter that nothing ahead reads tells no states apart, so the walk
        cannot say all it can be there.
        """
        scene = self.walk.counters.setdefault(state.current_node_id, {})
        kept = self._kept(state).variables
        for path in self.reads.variables:
            if path.startswith("counter.") and path in kept and path not in self.reads.weights:
                value, bounds = self.store.read(state, path), self.reads.bounds.get(path)
                value = bounds.of(value) if bounds is not None else value
                low, high = scene.get(path, (value, value))
                scene[path] = (min(low, value), max(high, value))

    def _measure(self, state: GameState) -> Iterator[tuple[str, int]]:
        """The numbers that do not tell states apart, by what they are called in a report."""
        several = len(state.party) > 1
        for actor, pc in state.party.items():
            whose = f" of {actor}" if several else ""
            if self.standing is None or not self.standing.hp:
                yield f"hit points{whose}", pc.hp
            yield f"items{whose}", sum(item.quantity for item in pc.inventory)
            for path in self.measured:
                if _is_weight(path):
                    yield f"{path}{whose}", self.store.read(state, path, actor)
        creatures = self.rules.book.creatures
        for ident in creatures.lasting:
            yield f"hit points of {ident}", creatures.hp(state, ident)
        for path in self.measured:
            if not _is_weight(path):
                yield path, self.store.read(state, path)

    def _changes(self, before: GameState, after: GameState) -> tuple[tuple[str, int], ...]:
        old = dict(self._measure(before))
        return tuple((name, value - old[name]) for name, value in self._measure(after)
                     if value != old[name])

    def _ask(self, state: GameState, key: tuple[Any, ...], turn: Turn, met: Met) -> None:
        """Compose what the narrator is asked after a turn, scene by scene.

        The scenes are the one the group stands in and those the turn passed
        through where something is generated: a turn is told when all of it
        has happened, so each is told with the state the turn ended in.
        """
        here = state.current_node_id
        told = [beat.node.id for beat in turn.telling.beats or []
                if beat.kind not in ("opening", "listen", "lines")]
        if here not in self.engine.scenario.end_nodes:  # nobody is answered at an end
            told.append(here)
        for node in dict.fromkeys(told):
            if (node, *key) in self.asked:
                continue
            self.asked.add((node, *key))
            for seat in self.walk.seats:
                try:
                    self._depends(state, seat, node, met)
                except Exception as exc:  # noqa: BLE001  the table would get no reply
                    self.walk.unasked.setdefault(
                        (self.rules.scene_refs[node], f"{type(exc).__name__}: {exc}"), met)

    def _depends(self, state: GameState, seat: str, node: str, met: Met) -> None:
        """Compose the request again with each hidden variable at each other value."""
        real = self.engine.prompt(state, seat, node)
        for path in self.hidden:
            if path in self.walk.leaked:
                continue
            actor = self.rules.speaker(seat) if _is_weight(path) else None
            copy = state.model_copy(deep=True)
            for value in self._other_values(path, self.store.read(state, path, actor)):
                self.store.write(copy, path, value, actor)
                try:
                    same = self.engine.prompt(copy, seat, node) == real
                except Exception:  # noqa: BLE001  no request at all is another one too
                    same = False
                if not same:
                    self.walk.leaked[path] = replace(
                        met, note=f"another request when it is {value!r}")
                    break

    def _other_values(self, path: str, value: Any) -> list[Any]:
        """The values a variable could have instead; of a counter's, those a rule can tell apart."""
        counter, flag = self.store.counter(path), self.store.flag(path)
        if counter is not None:
            near = {n + d for n in self.reads.constants.get(path, []) for d in (-1, 0, 1)}
            values = sorted({counter.min, counter.max, *near} & set(range(counter.min,
                                                                          counter.max + 1)))
        else:
            assert flag is not None
            values = {"bool": [False, True], "enum": list(flag.values),
                      "actor": [None, *self.store.actors],
                      "text": ["", *(self._fit(text, flag.max_words) for text in self.texts)],
                      }[flag.type]
        return [other for other in values if value is UNSET or other != value]

    @staticmethod
    def _fit(text: str, most: int | None) -> str:
        return " ".join(text.split()[:most])


def walk(checked: CheckedPackage, engine: ProofEngine, limits: Limits | None = None,
         progress: Callable[[int, int], None] | None = None,
         possible: AbstractSet[tuple[str, str]] = frozenset()) -> Walk:
    """Walk every way a game can go.

    Args:
        checked: The package with its expressions, proofs and test lines.
        engine: An engine on the same package.
        limits: How far to go; the default ``Limits`` when None.
        progress: Told now and then how many states have been walked on from
            and how many are known.
        possible: What is known to be possible in the encounters, as
            ``Walk.possible`` holds it (``RandomPlay.fought``); the rest is
            assumed.

    Returns:
        What the walk met.
    """
    with quiet():
        return _Walker(checked, engine, limits or Limits(), progress, possible).run()


def unwalked(checked: CheckedPackage, engine: ProofEngine) -> Walk:
    """The walk of a game that nobody walked: it met nothing, and calls nothing impossible.

    Args:
        checked: The package.
        engine: An engine on the same package.
    """
    return Walk(reads(checked), Limits(states=0, turns=0), engine.seats, made=False)
