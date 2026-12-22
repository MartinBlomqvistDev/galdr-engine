"""The exhaustive walker: every way a game can go, up to what its rules can tell apart.

Breadth first from the start of the evening. In each state every seat takes
every action on its menu, walks to every room among the exits and says a line
that means nothing there, with every tier a check can give. Two sessions are
one state when they stand in the same scene, the same ``once`` triggers have
fired and everything the rules read is the same (``galdr.prove.reads``), so
the way to a state is a shortest one, counted in turns.

A walk stops at ``Limits``: at that many states no more are kept, and a way
that long is not followed further. ``Walk.cut`` says so, and nothing is then
called impossible because it was not seen.

The walker records; ``galdr.prove.proofs`` says what it means.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from galdr.core.state import GameState
from galdr.pkg.compiler import CheckedPackage
from galdr.pkg.expressions import STATE
from galdr.pkg.proofs import seat_actors
from galdr.pkg.schemas import Action, nested
from galdr.prove.reads import TURNS, Reads, reads
from galdr.prove.table import Move, Position, ProofEngine, Told, Turn, every, quiet
from galdr.regi.guards import GuardKind
from galdr.rules.checks import TierOdds
from galdr.rules.context import Frame
from galdr.rules.store import UNSET, VISIT_PREFIX, WEIGHT_PREFIX

__all__ = ["Edge", "Limits", "Met", "Place", "Step", "Walk", "walk"]

# A line that breaks no guard and one that breaks the safety floor come from
# tests/lines.yaml; without it an action that keeps a line is said with this.
_NO_LINES = "…"


@dataclass(frozen=True)
class Limits:
    """How far a walk goes.

    Attributes:
        states: The most states kept.
        turns: The most turns on a way.
    """

    states: int = 20_000
    turns: int = 200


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
        turns: Its length, the start of the evening not counted.
        told: What is said on it.
        ended: The evening is over here.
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
    open: bool = False
    position: Position | None = None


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

    Attributes:
        reads: What told places apart.
        limits: How far the walk could go.
        seats: The seats that were played.
        places: The places, in the order they were reached.
        edges: The turns between them.
        entered: The nodes entered, those the group only passed through too.
        taken: The actions taken, by scene and action.
        fired: The triggers that ran, by key.
        walked: The exits taken, by scene and the node they lead to.
        given: The tiers each check gave, by scene and action.
        odds: The tiers each check can give for each score, by scene,
            action, ability and difficulty.
        lines: The written lines said, by scene and the line as written:
            ``words`` with a player's words in it, ``said`` without, which
            for a line that inserts them is its fallback.
        broken: The proofs that did not hold: ``never`` and ``at`` by their
            expression's place in ``proofs.yaml``, a variable the prompt
            depends on by its name.
        failed: The turns that stopped with an error, by scene and message.
        looped: The trigger chains the engine had to stop, by the chain.
        routed: The scenes a route went round in.
        rounds: The scenes one turn went round in, by the scenes; the note is
            the turn's whole way.
        refused: The actions and triggers a scene's ``enter_when`` stopped,
            by scene, what was stopped and the scene it led to.
        shared: The ``match: any`` actions without examples that shared a menu.
        spans: The rolls played at their lowest and highest only.
        counters: The lowest and highest value of each counter in each scene.
    """

    reads: Reads
    limits: Limits
    seats: list[str]
    places: list[Place] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    entered: dict[str, Met] = field(default_factory=dict)
    taken: dict[tuple[str, str], Met] = field(default_factory=dict)
    fired: dict[str, Met] = field(default_factory=dict)
    walked: dict[tuple[str, str], Met] = field(default_factory=dict)
    given: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    odds: dict[tuple[str, str, str, int], dict[int, list[TierOdds]]] = field(default_factory=dict)
    lines: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    broken: dict[tuple[Any, ...], Met] = field(default_factory=dict)
    failed: dict[tuple[str, str], Met] = field(default_factory=dict)
    looped: dict[str, Met] = field(default_factory=dict)
    routed: dict[str, Met] = field(default_factory=dict)
    rounds: dict[frozenset[str], Met] = field(default_factory=dict)
    refused: dict[tuple[str, str, str], Met] = field(default_factory=dict)
    shared: dict[tuple[str, str], Met] = field(default_factory=dict)
    spans: set[str] = field(default_factory=set)
    counters: dict[str, dict[str, tuple[int, int]]] = field(default_factory=dict)

    @property
    def cut(self) -> bool:
        """Whether some way was not followed to its end."""
        return any(place.open for place in self.places)

    @property
    def unseen(self) -> str:
        """Why something the walk did not meet may still be possible; empty when it is not."""
        if self.cut:
            return "not met before the walk was cut"
        if self.spans:
            return "not met, but some rolls were played at their lowest and highest only"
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


def keeps_line(action: Action) -> bool:
    """Whether an action keeps the player's words."""
    listed = [action.do, *action.outcomes.values()]
    return any(effect.keep_line is not None for effects in listed for effect in nested(effects))


def _is_weight(path: str) -> bool:
    return path.startswith(f"counter.{WEIGHT_PREFIX}")


class _Walker:
    """One walk; see the module."""

    def __init__(self, checked: CheckedPackage, engine: ProofEngine, limits: Limits,
                 progress: Callable[[int, int], None] | None) -> None:
        self.package = checked.package
        self.engine = engine
        self.rules = engine.rules
        self.store = self.rules.book.store
        self.progress = progress
        self.reads = reads(checked)
        self.rules.odds_read = self.reads.odds
        seats = seat_actors(self.package.party)
        self.walk = Walk(self.reads, limits, seats if self.reads.speaker else seats[:1])
        lines = checked.checks.lines
        self.texts = [lines.plain, lines.unsafe] if lines is not None else [_NO_LINES]
        self.never: list[tuple[tuple[Any, ...], str]] = []
        self.at: dict[str, tuple[tuple[Any, ...], str]] = {}
        proofs = checked.checks.proofs
        self.hidden: list[str] = [
            *(f"flag.{name}" for name, flag in self.package.state.flags.items() if flag.secret),
            *(f"counter.{name}" for name, counter in self.package.state.counters.items()
              if counter.secret),
        ]
        if proofs is not None:
            self.never = [(("never", i), source) for i, source in enumerate(proofs.never)]
            self.at = {self.rules.node_ids[ref]: (("at", ref), source)
                       for ref, source in proofs.at.items()}
            self.hidden += [ref for ref in proofs.prompt_independent_of
                            if ref not in self.hidden]
        self.measured = [path for path in self.store.names() if path.startswith("counter.")
                         and not path.startswith(f"counter.{VISIT_PREFIX}")
                         and (path not in self.reads.variables or path in self.reads.bounds)]
        self.indexes: dict[tuple[Any, ...], int] = {}
        self.known: set[tuple[Any, ...]] = set()
        self.queue: deque[int] = deque()
        self.met = Met(None)

    def run(self) -> Walk:
        """Walk from the start until nothing new is found or a limit is reached."""
        self.engine.entered = self._entered
        for branch, turn in every(lambda b: self._try(None, Step(Move("start")),
                                                      lambda: self.engine.begin(b))):
            if turn is not None:
                self._arrive(None, Step(Move("start"), branch.gave), turn)
        walked = 0
        while self.queue:
            index = self.queue.popleft()
            place = self.walk.places[index]
            assert place.position is not None
            position, place.position = place.position, None
            if place.ended:
                continue
            if place.turns >= self.walk.limits.turns:
                place.open = True
                continue
            for move in self._moves(index, position):
                self._play(index, position, move)
            walked += 1
            if self.progress is not None and walked % 500 == 0:
                self.progress(walked, len(self.walk.places))
        return self.walk

    # Moves

    def _moves(self, index: int, position: Position) -> list[Move]:
        """Every input that can change something here, seat by seat."""
        node = position.state.current_node_id
        scene = self.rules.scene(node)
        present = list(self.rules.addressees(node))
        actions = {action.id: action for action in scene.actions}
        moves: dict[Move, None] = {}
        for seat in self.walk.seats:
            for member in ["", *present] if self.reads.addressee else [""]:
                menu = self.engine.menu(position, seat, member)
                self._look_at_menu(index, seat, menu, actions)
                for name in menu:
                    action = actions[name]
                    texts = self.texts if keeps_line(action) else [""]
                    members = [m for m in action.addressees if m in present] \
                        if action.addressees else [member]
                    for text, to in product(texts, members):
                        moves[Move("act", seat, action=name, text=text, addressee=to)] = None
                moves[Move("line", seat, addressee=member)] = None
            for to in sorted(self.rules.ways_out(node)):
                moves[Move("walk", seat, to=to)] = None
        return list(moves)

    def _look_at_menu(self, index: int, seat: str, menu: list[str],
                      actions: dict[str, Action]) -> None:
        """Note a ``match: any`` that shares the menu and has no examples (decision 36)."""
        if len(menu) < 2:
            return
        ref = self.rules.scene_refs[self.walk.places[index].node]
        for name in menu:
            if actions[name].match == "any" and not actions[name].examples:
                others = ", ".join(other for other in menu if other != name)
                self.walk.shared.setdefault(
                    (ref, name), Met(index, note=f"{seat or 'the player'} also has {others}"))

    # Turns

    def _try(self, index: int | None, step: Step, play: Callable[[], Turn]) -> Turn | None:
        """Play a turn; one that stops with an error is noted and gives None."""
        self.met = Met(index, step)
        try:
            return play()
        except Exception as exc:  # noqa: BLE001  what stops it here stops it at the table
            node = self.walk.places[index].node if index is not None \
                else self.engine.scenario.start_node
            message = f"{type(exc).__name__}: {exc}"
            self.walk.failed.setdefault((self.rules.scene_refs[node], message), self.met)
            return None

    def _play(self, index: int, position: Position, move: Move) -> None:
        """Play a move in every way its dice can fall."""
        for branch, turn in every(lambda b: self._try(
                index, Step(move), lambda: self.engine.play(position, move, b))):
            self.walk.spans.update(branch.spans)
            if turn is None:
                continue
            resolution = turn.result.resolution
            if resolution is None or resolution.asked:
                continue
            target = self._arrive(index, Step(move, branch.gave), turn)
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
        key = self._key(turn.position)
        found = self.indexes.get(key)
        if found is not None:
            return found
        source = walk.places[index] if index is not None else None
        if len(walk.places) >= walk.limits.states:
            assert source is not None
            source.open = True
            return None
        self.indexes[key] = len(walk.places)
        self.queue.append(len(walk.places))
        told = self.engine.told(turn.telling)
        walk.places.append(Place(
            node=state.current_node_id, before=index, step=step,
            turns=source.turns + 1 if source is not None else 0,
            told=source.told + told if source is not None else told,
            ended=state.current_node_id in self.engine.scenario.end_nodes,
            position=turn.position))
        self._count(state)
        self._ask_the_prompt(state, len(walk.places) - 1)
        return len(walk.places) - 1

    def _record(self, met: Met, turn: Turn) -> None:
        """Note what a turn did."""
        walk, refs = self.walk, self.rules.scene_refs
        ref = refs[turn.from_node]
        move = met.step.move if met.step is not None else Move("start")
        resolution = turn.result.resolution
        if move.kind == "act" and resolution is not None and resolution.action is not None:
            walk.taken.setdefault((ref, move.action), met)
            if resolution.blocked:
                walk.refused.setdefault((ref, move.action, refs[resolution.blocked]), met)
        if move.kind == "walk" and resolution is not None and not resolution.blocked:
            walk.walked.setdefault((ref, move.to), met)
        for key in turn.fired:
            walk.fired.setdefault(key, met)
        for key, target in turn.refused:
            walk.refused.setdefault((ref, key, refs[target]), met)
        for scene, made in turn.checks:
            walk.given.setdefault((scene, made.action), set()).add(made.result.tier)
            odds = walk.odds.setdefault(
                (scene, made.action, made.result.ability, made.result.dc or 0), {})
            odds.update(made.odds)
        for ctx in turn.contexts:
            for line in ctx.output.lines:
                walk.lines.setdefault((ctx.scene_ref, line.template), set()).add(
                    "words" if line.player_text else "said")
        for event in turn.result.guard_events:
            if event.kind == GuardKind.TRIGGER_CHAIN:
                walk.looped.setdefault(event.sentence, met)
        path = [refs[node] for node in turn.result.path]
        if len(set(path)) < len(path):
            walk.rounds.setdefault(frozenset(path),
                                   Met(met.place, met.step, " > ".join(path)))
        end = self.engine.scenario.nodes[turn.position.state.current_node_id]
        if end.auto_next and not end.actions and end.auto_next not in turn.result.blocked \
                and end.id not in self.engine.scenario.end_nodes:
            walk.routed.setdefault(refs[end.id], met)

    def _entered(self, state: GameState, node: str) -> None:
        """A scene has been entered: what must hold there is checked."""
        self.walk.entered.setdefault(node, self.met)
        self._hold(state, self.met)

    def _hold(self, state: GameState, met: Met) -> None:
        """Check every ``never``, and the ``at`` of the scene the group stands in."""
        due = [proof for proof in self.never if proof[0] not in self.walk.broken]
        here = self.at.get(state.current_node_id)
        if here is not None and here[0] not in self.walk.broken:
            due.append(here)
        if not due:
            return
        ctx = self.rules.context(state, state.current_node_id)
        self.rules.contexts.pop()  # it is none of the turn's
        for name, source in due:
            if ctx.holds(source, Frame(STATE)) == (name[0] == "never"):
                self.walk.broken[name] = met

    # States

    def _key(self, position: Position) -> tuple[Any, ...]:
        """What tells this state from another; see ``galdr.prove.reads``."""
        state, found = position.state, self.reads
        parts: list[Any] = [state.current_node_id, *sorted(state.fired_triggers)]
        for path in found.variables:
            for actor in state.party if path in found.weights else [None]:
                value = self.store.read(state, path, actor)
                bounds = found.bounds.get(path)
                parts.append(bounds.of(value) if bounds is not None else value)
        if self.rules.scene_refs[state.current_node_id] in found.turns:
            turns = state.turns_in_node
            parts.append(found.bounds[TURNS].of(turns) if TURNS in found.bounds else turns)
        for ref in found.visited:
            room = state.world.locations.get(ref.rpartition("/")[2])
            parts.append(room is not None and room.visited)
        if found.crystallizes:
            parts += [pc.stats_crystallized for pc in state.party.values()]
        if found.addressee:
            parts += [position.seats.table_speaker,
                      *sorted(position.seats.last_addressee.items())]
        return tuple(parts)

    def _count(self, state: GameState) -> None:
        """Widen the counters' intervals in the scene by a new state."""
        scene = self.walk.counters.setdefault(state.current_node_id, {})
        for path in self.reads.variables:
            if path.startswith("counter.") and path not in self.reads.weights:
                value = self.store.read(state, path)
                low, high = scene.get(path, (value, value))
                scene[path] = (min(low, value), max(high, value))

    def _measure(self, state: GameState) -> Iterator[tuple[str, int]]:
        """The numbers that do not tell states apart, by what they are called in a report."""
        several = len(state.party) > 1
        for actor, pc in state.party.items():
            whose = f" of {actor}" if several else ""
            yield f"hit points{whose}", pc.hp
            yield f"items{whose}", sum(item.quantity for item in pc.inventory)
            for path in self.measured:
                if _is_weight(path):
                    yield f"{path}{whose}", self.store.read(state, path, actor)
        for path in self.measured:
            if not _is_weight(path):
                yield path, self.store.read(state, path)

    def _changes(self, before: GameState, after: GameState) -> tuple[tuple[str, int], ...]:
        old = dict(self._measure(before))
        return tuple((name, value - old[name]) for name, value in self._measure(after)
                     if value != old[name])

    def _ask_the_prompt(self, state: GameState, index: int) -> None:
        """Compose the narrator's request with each hidden variable at each other value."""
        due = [path for path in self.hidden if ("prompt", path) not in self.walk.broken]
        for path, seat in product(due, self.walk.seats):
            real = self.engine.prompt(state, seat)
            actor = self.rules.speaker(seat) if _is_weight(path) else None
            copy = state.model_copy(deep=True)
            for value in self._other_values(path, self.store.read(state, path, actor)):
                self.store.write(copy, path, value, actor)
                if self.engine.prompt(copy, seat) != real:
                    self.walk.broken.setdefault(
                        ("prompt", path), Met(index, note=f"another request when it is {value!r}"))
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
         progress: Callable[[int, int], None] | None = None) -> Walk:
    """Walk every way a game can go.

    Args:
        checked: The package with its expressions, proofs and test lines.
        engine: An engine on the same package.
        limits: How far to go; the default ``Limits`` when None.
        progress: Told now and then how many states have been walked on from
            and how many are known.

    Returns:
        What the walk met.
    """
    with quiet():
        return _Walker(checked, engine, limits or Limits(), progress).run()
