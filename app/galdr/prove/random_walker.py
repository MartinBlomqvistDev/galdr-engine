"""The random walker: whole evenings played by personas, on the session's own dice.

Where the exhaustive walker sees every way once, this one plays the game as a
table does: each run is a session of its own with its own dice seed, played
through ``process_turn`` on the mock services, so the telling runs too. A run
goes on from the end of an evening into the next one, with the turn limit anew.
A ``Persona`` is a rule for what to do next. The share of its runs that reach
an end is the odds of that end for a table that plays like it, and for no other.

A run stops at the first thing that must not happen: a turn that stops with
an error, a narrator that could not be asked, a trigger chain the engine had
to stop, or a ``never`` or an ``at`` of ``proofs.yaml`` that does not hold. It
is then written as a turn journal
(``galdr.runtime.journal``), and ``replay`` plays that journal again and
comes to the same failure.

Every choice comes from ``random.Random.random`` with the base seed, the
persona and the run's number as its seed, so a run is the same on every
machine and does not change when more runs are asked for.

Several runs can come to the same failure. The one with the fewest turns is
kept with its dice seed and what was said in it, for whoever plays it again.

What a run met can be met, whatever a walk that was cut has to say. The first
run to come to a scene or to take an action is therefore kept as its
``Witness``, and what else the runs met as ``AlsoMet``.
"""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median_high
from typing import Any

from pydantic import BaseModel, Field, field_serializer

from galdr.core.state import GameState
from galdr.core.turn import (
    InputEvent,
    InputKind,
    RollWindow,
    Signal,
    TurnResolution,
    TurnResult,
)
from galdr.pkg.compiler import CheckedPackage
from galdr.prove.ahead import Ahead
from galdr.prove.fights import FOUGHT, WITH
from galdr.prove.standing import EVERYWHERE, minded, standing
from galdr.prove.table import (
    Invariant,
    Move,
    ProofEngine,
    Told,
    invariants,
    player_lines,
    quiet,
)
from galdr.regi.guards import GuardKind
from galdr.runtime.journal import TurnRecord, compare_turns, record_turn, replay_event

__all__ = ["PERSONAS", "ActionHits", "AlsoMet", "EncounterHits", "Failed", "Failure", "Persona",
           "PersonaRuns", "RandomPlay", "SceneHits", "Spread", "Witness", "play_at_random",
           "replay"]

# How often a seat names whom it talks to, and how often it says yes to a read-back.
_NAMES = 0.5
_YES = 0.75
# How often the one who speaks in an encounter is the player whose turn it is.
_IN_TURN = 0.9
# How often a player who can give a standing order does.
_IN_ADVANCE = 0.2


class _Luck:
    """Choices from one stream of ``random()``."""

    def __init__(self, *key: object) -> None:
        self._random = random.Random("/".join(map(str, key))).random

    def chance(self, share: float) -> bool:
        return self._random() < share

    def below(self, number: int) -> int:
        return int(self._random() * number)

    def one[T](self, options: Sequence[T]) -> T:
        return options[self.below(len(options))]


def _what(move: Move) -> tuple[str, str, str]:
    """What a move does, whoever says it, to whomever."""
    return (move.kind, move.action, move.to)


@dataclass
class _Past:
    """What a run has done: how often in each scene, and what last."""

    tried: Counter[tuple[str, tuple[str, str, str]]] = field(default_factory=Counter)
    last: tuple[str, str, str] | None = None


def _anything(moves: list[Move], node: str, past: _Past, luck: _Luck) -> list[Move]:
    del node, past, luck
    return moves


def _least_tried(moves: list[Move], node: str, past: _Past, luck: _Luck) -> list[Move]:
    del luck
    least = min(past.tried[node, _what(move)] for move in moves)
    return [move for move in moves if past.tried[node, _what(move)] == least]


def _talk(moves: list[Move], node: str, past: _Past, luck: _Luck) -> list[Move]:
    del node, past
    return [move for move in moves if move.kind == "line"] if luck.chance(0.5) else moves


def _again(moves: list[Move], node: str, past: _Past, luck: _Luck) -> list[Move]:
    del node
    same = [move for move in moves if _what(move) == past.last]
    return same if same and luck.chance(0.75) else moves


@dataclass(frozen=True)
class Persona:
    """A way to play.

    Attributes:
        name: What the report calls it.
        about: What it does.
        choose: The moves it picks from, each with the same chance, given
            those on offer.
        spends: How often it spends what gives a roll advantage, of the
            rolls it can spend it on.
    """

    name: str
    about: str
    choose: Callable[[list[Move], str, _Past, _Luck], list[Move]]
    spends: float = 0.0


PERSONAS = (
    Persona("wanderer", "takes anything on offer", _anything, spends=0.5),
    Persona("explorer", "takes what it has tried least often in the scene", _least_tried,
            spends=1.0),
    Persona("talker", "says something that means nothing there at least every other turn", _talk),
    Persona("lingerer", "does the same thing again at least three times out of four while it can",
            _again, spends=0.25),
)


class Failure(BaseModel):
    """What must not happen, and happened.

    Attributes:
        code: ``turn_fails``, ``no_reply``, ``trigger_loop``, ``never`` or
            ``at``.
        scene: The scene, as ``evening/scene``.
        message: What it is.
    """

    code: str
    scene: str
    message: str


class Spread(BaseModel):
    """An amount over several runs.

    Attributes:
        middle: The middle run's; of two in the middle, the larger.
        most: The largest.
    """

    middle: int
    most: int

    def __str__(self) -> str:
        return f"{self.middle} (at most {self.most})"


class PersonaRuns(BaseModel):
    """What a persona's runs came to.

    Attributes:
        persona: Its name.
        about: What it does.
        runs: How many it played.
        ended: How many reached each end.
        unfinished: How many were still going at the turn limit.
        failed: How many stopped at a failure.
        turns: The turns of the runs that ended; None when none did, here
            and below.
        written: Characters of authored speech in them.
        replies: Replies the narrator generates in them.
        words: The most words those replies hold together.
    """

    persona: str
    about: str
    runs: int
    ended: dict[str, int] = Field(default_factory=dict)
    unfinished: int = 0
    failed: int = 0
    turns: Spread | None = None
    written: Spread | None = None
    replies: Spread | None = None
    words: Spread | None = None


class Witness(BaseModel):
    """The first run that met something.

    Attributes:
        persona: Who played it.
        run: Its number among the persona's runs.
        turn: The turn, counted as in its journal: the start is 0, and an
            answer to a question of the engine's is one of its own.
    """

    persona: str
    run: int
    turn: int

    def __str__(self) -> str:
        return f"{self.persona} {self.run}, turn {self.turn}"


class ActionHits(BaseModel):
    """How often an action was taken, in all runs together.

    Attributes:
        action: The action; empty for the checks of other effects.
        taken: How many times.
        tiers: How many times its checks gave each tier.
        first: The first time; None when nobody took it, or nobody noted it.
    """

    action: str
    taken: int
    tiers: dict[str, int] = Field(default_factory=dict)
    first: Witness | None = None


class SceneHits(BaseModel):
    """What the runs did in a scene.

    Attributes:
        scene: The scene.
        runs: How many runs entered it.
        actions: Each of its actions, those nobody took with 0.
        first: The first run to enter it. None when none did, or only in a
            turn that stopped with an error before the scene had begun.
    """

    scene: str
    runs: int
    actions: list[ActionHits]
    first: Witness | None = None


class Failed(BaseModel):
    """One failure, and the runs that came to it.

    Attributes:
        failure: The failure.
        runs: How many runs stopped at it.
        first: The first of them, as persona and number.
        shortest: The one of them with the fewest turns, the first of several.
        turns: Its turns.
        seed: The seed of its dice.
        inputs: What was said in it, the start first (``_inputs``).
        journal: Its journal's path; empty when none was written.
    """

    failure: Failure
    runs: int
    first: str
    shortest: str = ""
    turns: int = 0
    seed: int | None = None
    inputs: list[str] = Field(default_factory=list)
    journal: str = ""


class Fallen(BaseModel):
    """A player character a fight left down or dead, whom the game says nothing of after it.

    Attributes:
        exit: The exit the fight ended by.
        who: The player character.
        how: The condition that keeps it from healing, such as ``dead``;
            empty for one at 0 hit points without any.
        scene: The first scene that lets it act as before.
        times: How many times it was so.
    """

    exit: str
    who: str
    how: str
    scene: str
    times: int = 0


class EncounterHits(BaseModel):
    """What the personas met of one encounter, which they play on real dice.

    Attributes:
        encounter: The encounter's id.
        begun: How many times it was begun.
        exits: How many times it ended by each of its exits, those never met too.
        left_with: How many times it left some player character with each
            condition that bars healing, such as death.
        rounds: The highest round it came to.
        actions: How many times each of its own actions was taken, those
            nobody took too.
        stood: The exits with how the player characters came out by them, as
            the walk names both; empty when no scene asks.
        fallen: Those it left down or dead, and the game forgot.
        firsts: The first time each of its own actions was taken.
    """

    encounter: str
    begun: int = 0
    exits: dict[str, int]
    left_with: dict[str, int] = Field(default_factory=dict)
    rounds: int = 0
    actions: dict[str, int] = Field(default_factory=dict)
    stood: list[str] = Field(default_factory=list)
    fallen: list[Fallen] = Field(default_factory=list)
    firsts: dict[str, Witness] = Field(default_factory=dict)


class AlsoMet(BaseModel):
    """What the runs met beside scenes and actions, each once, named as ``walker.Walk`` names it.

    Attributes:
        triggers: The keys of the triggers that ran.
        exits: The exits walked, by scene and node.
        tiers: What each action's own check gave, by scene or
            ``encounters/<id>``, action and tier.
        lines: The written lines said, by scene, line and ``words`` or ``said``.
    """

    triggers: set[str] = Field(default_factory=set)
    exits: set[tuple[str, str]] = Field(default_factory=set)
    tiers: set[tuple[str, str, str]] = Field(default_factory=set)
    lines: set[tuple[str, str, str]] = Field(default_factory=set)

    @field_serializer("*")
    def _in_order(self, met: set[Any]) -> list[Any]:
        """Sorted, so that the same runs always give the same report."""
        return sorted(met)


class RandomPlay(BaseModel):
    """What the personas met.

    Attributes:
        seed: The base seed.
        turns: The turn limit of a run, in each evening.
        ends: How many runs, of all personas, reached each of the game's
            ends, those nobody reached too.
        personas: Each persona's runs.
        scenes: What was met in each scene.
        encounters: What was met of each encounter.
        failures: What must not happen and did.
        also: What else they met.
    """

    seed: int
    turns: int
    ends: dict[str, int] = Field(default_factory=dict)
    personas: list[PersonaRuns]
    scenes: list[SceneHits]
    encounters: list[EncounterHits] = Field(default_factory=list)
    failures: list[Failed]
    also: AlsoMet = Field(default_factory=AlsoMet)

    @property
    def exits(self) -> frozenset[tuple[str, str]]:
        """The exits some run ended an encounter by, by encounter and exit."""
        return frozenset((one.encounter, name) for one in self.encounters
                         for name, number in one.exits.items() if number)

    @property
    def fought(self) -> frozenset[tuple[str, str]]:
        """What some run did in the encounters, as ``galdr.prove.walker.Walk.possible`` holds it."""
        return self.exits | frozenset(way for one in self.encounters for way in (
            *((one.encounter, name) for name in one.stood),
            *((f"{FOUGHT}{one.encounter}", str(number)) for number in range(1, one.rounds + 1)),
            *self._actions(one)))

    @staticmethod
    def _actions(one: EncounterHits) -> list[tuple[str, str]]:
        return [(f"{FOUGHT}{one.encounter}", name) for name, number in one.actions.items()
                if number]

    @property
    def met(self) -> frozenset[tuple[str, str]]:
        """The scenes some run came to, each with an empty name and with every action taken there.

        An encounter's own actions are among them, by ``encounters/<id>``.
        """
        return frozenset([*((one.scene, name) for one in self.scenes for name in (
            "" if one.runs else None, *(hits.action for hits in one.actions if hits.taken))
            if name is not None), *(way for one in self.encounters for way in self._actions(one))])

    def first(self, place: str, action: str = "") -> Witness | None:
        """The first run to come to a scene or, given an action, to take it there.

        Args:
            place: The scene, or ``encounters/<id>``.
            action: The action.
        """
        for one in self.scenes:
            if one.scene == place:
                return next((hits.first for hits in one.actions if hits.action == action), None) \
                    if action else one.first
        return next((one.firsts.get(action) for one in self.encounters
                     if f"{FOUGHT}{one.encounter}" == place), None)

    def broke(self, one: Invariant) -> bool:
        """Whether some run stopped at a broken invariant; a run stops at its first failure."""
        return self.breaking(one) is not None

    def breaking(self, one: Invariant) -> Failed | None:
        """The failure of the runs that broke an invariant; None when none did."""
        return next((failed for failed in self.failures if failed.failure.code == one.kind and
                     (failed.failure.message == one.what
                      or failed.failure.message.startswith(f"{one.what} ("))), None)


class _Session:
    """One session on the prover's engine, watched for what must not happen."""

    def __init__(self, engine: ProofEngine, checks: list[Invariant], seed: int | None) -> None:
        self.engine = engine
        self.checks = checks
        self.records: list[TurnRecord] = []
        self.failure: Failure | None = None
        self.state: GameState | None = None
        engine.waits = True  # as at the table, so its journal is replayed as one played there
        self.entered: set[str] = set()
        engine.entered = self._enter
        engine.fresh(None)
        start = engine.scenario.start_node
        try:
            self.state = engine.create_session(rng_seed=seed)
        except Exception as exc:  # noqa: BLE001  the evening does not begin at the table either
            self._fail("turn_fails", start, f"{type(exc).__name__}: {exc}")
            self.records.append(TurnRecord(
                session_id="none", seed=seed, player_turns=0, kind=InputKind.SIGNAL.value,
                signal=Signal.START.value, from_node=start, to_node=start))

    def close(self) -> None:
        """Let the engine drop the session."""
        self.engine.waits = False
        if self.state is not None:
            self.engine.forget(self.state.session_id)

    @property
    def ended(self) -> bool:
        return self.state is not None \
            and self.state.current_node_id in self.engine.scenario.end_nodes

    @property
    def scene(self) -> str:
        """The scene the session stands in."""
        assert self.state is not None
        return self.engine.rules.scene_refs[self.state.current_node_id]

    async def turn(self, event: InputEvent) -> TurnResult | None:
        """Play a turn and record it; one that stops with an error gives None."""
        state, engine = self.state, self.engine
        assert state is not None
        engine.fresh(None)
        if event.signal == Signal.START:
            engine.begin_next_evening(state)  # when one waits
        from_node = state.current_node_id
        try:
            result = await engine.process_turn(state.session_id, event)
            if state.mode is not None:  # what the one waited for now can do
                engine.menu(engine.position(state), state.mode.seat, "")
        except Exception as exc:  # noqa: BLE001  what stops it here stops it at the table
            self._fail("turn_fails", from_node, f"{type(exc).__name__}: {exc}")
            # The record has the walk, the addressee and that a roll was let go, or a replay
            # goes another way.
            self.records.append(record_turn(TurnResult(
                session_id=state.session_id, event=event, node_id=from_node,
                resolution=TurnResolution(
                    from_node=from_node, node_id=from_node, walk_to=event.walk_to,
                    addressee_id=event.addressee)), state, from_node).model_copy(
                        update={"meant": event.meant}))
            return None
        self.records.append(record_turn(result, state, from_node))
        if engine.unasked:
            self._fail("no_reply", state.current_node_id, engine.unasked)
        for guard in result.guard_events:
            if guard.kind == GuardKind.TRIGGER_CHAIN:
                self._fail("trigger_loop", guard.node_id, guard.sentence)
        self._hold(state)
        return result

    def _enter(self, state: GameState, node: str) -> None:
        self.entered.add(node)
        self._hold(state)

    def _hold(self, state: GameState) -> None:
        for broken, note in self.engine.breaks(state, self.checks):
            self._fail(broken.kind, state.current_node_id,
                       f"{broken.what} ({note})" if note else broken.what)

    def _fail(self, code: str, node: str, message: str) -> None:
        """Keep the first failure."""
        if self.failure is None:
            self.failure = Failure(code=code, scene=self.engine.rules.scene_refs[node],
                                   message=message)


@dataclass
class _Run:
    """One run, played to its end, its failure or the turn limit."""

    session: _Session
    turns: int
    told: Told


class _Runner:
    """Plays the runs and counts what they meet."""

    def __init__(self, checked: CheckedPackage, engine: ProofEngine, seed: int,
                 turns: int) -> None:
        self.engine = engine
        self.seed = seed
        self.turns = turns
        self.seats = engine.seats
        self.texts = player_lines(checked)
        self.checks = invariants(checked, engine.rules.node_ids)
        ruleset = engine.rules.book.ruleset
        self.standing = Ahead(checked, ruleset, standing(checked, ruleset)).standing
        self.minded = minded(checked)
        self.entered: Counter[str] = Counter()
        self.taken: Counter[tuple[str, str]] = Counter()
        self.tiers: dict[tuple[str, str], Counter[str]] = {}
        self.first: dict[tuple[str, str], Witness] = {}
        self.also = AlsoMet()
        self.encounters = {
            ident: EncounterHits(
                encounter=ident, exits=dict.fromkeys(encounter.exits, 0),
                actions={action.id: 0 for action in encounter.extra_actions or ()})
            for ident, encounter in (checked.package.encounters or {}).items()}

    async def run(self, persona: Persona, number: int) -> _Run:
        """Play one run."""
        luck = _Luck(self.seed, persona.name, number)
        session = _Session(self.engine, self.checks, luck.below(2**32))
        past, told, turns, most = _Past(), Told(), 0, self.turns
        if session.state is None:
            return _Run(session, turns, told)
        visited: set[str] = set()
        came: dict[str, tuple[str, str]] = {}
        event = InputEvent.start()
        while True:
            before = session.state.mode
            result = await session.turn(event)
            here = Witness(persona=persona.name, run=number, turn=len(session.records) - 1)
            left = result.left if result is not None else []
            now = session.state.mode
            played = [ident for ident, _ in left] + ([now.id] if now is not None else [])
            for ident in played if before is None else played[1:]:
                self.encounters[ident].begun += 1
            for ident, way in left:
                self.encounters[ident].exits[way] += 1
            visited.add(session.state.current_node_id)
            if result is not None:
                told += self.engine.said
                visited |= set(result.path)
            for ctx in self.engine.rules.contexts:
                for ident, come in ctx.output.rounds:
                    hits = self.encounters[ident]
                    hits.rounds = max(hits.rounds, come)
            for node in session.entered:
                self.first.setdefault((self.engine.rules.scene_refs[node], ""), here)
            self._note(result, before.id if before is not None else "")
            self._stood(session, came)
            if before is None:  # what is done in an encounter is none of the scene's actions
                self._count(result, here)
            elif result is not None and result.resolution is not None \
                    and result.resolution.action is not None and result.window is None:
                name = result.resolution.action.id.partition("/")[0]
                if name in self.encounters[before.id].actions:
                    self.encounters[before.id].actions[name] += 1
                    self.encounters[before.id].firsts.setdefault(name, here)
            if session.failure is not None or (session.ended and not session.state.next_evening):
                break
            if session.ended:
                event, most = InputEvent.start(), turns + self.turns
                continue
            if result is not None and result.window is not None:
                event = self._at_roll(result.window, persona, luck)
                continue
            if turns >= most:
                break
            event = self._next(session, event.seat, persona, past, luck)
            turns += 1
        self.entered.update(visited)
        session.close()
        return _Run(session, turns, told)

    def _stood(self, session: _Session, came: dict[str, tuple[str, str]]) -> None:
        """Note how a fight left the player characters, and whom the game then forgets.

        Args:
            session: The run, after a turn.
            came: The encounter and the exit each one who is down or dead came
                out by; kept from turn to turn.
        """
        state, rules = session.state, self.engine.rules
        assert state is not None
        conditions = rules.book.ruleset.conditions

        def barred(names: Iterable[str]) -> str:
            return next((name for name in names if conditions[name].bars_healing), "")

        for ctx in rules.contexts:
            if ctx.output.left is None:
                continue
            ident, exit_ = ctx.output.left
            stood, left_with = self.encounters[ident].stood, self.encounters[ident].left_with
            for name in {name for _, held in ctx.output.stood.values() for name in held}:
                if conditions[name].bars_healing:
                    left_with[name] = left_with.get(name, 0) + 1
            asked = self.standing.after(ident, exit_) if self.standing is not None else None
            if asked is not None:
                how = asked.name(rules.book.ruleset, state, ctx.output.stood)
                if (name := f"{exit_}{WITH}{how}") not in stood:
                    stood.append(name)
            came.update({actor: ctx.output.left for actor, (hp, held) in ctx.output.stood.items()
                         if not hp or barred(held)})
        if state.mode is not None or session.ended or session.failure is not None:
            return
        forgot: dict[tuple[str, str, str], str] = {}
        for actor, (ident, exit_) in list(came.items()):
            pc = state.party[actor]
            how = barred(pc.conditions)
            if pc.hp and not how:
                del came[actor]
                continue
            if any(hp or (has and how) for hp, has in (
                    self.minded.get(place, (False, False))
                    for place in (EVERYWHERE, session.scene, f"{FOUGHT}{ident}/{exit_}"))):
                continue
            if actor in state.away or not self.engine.menu(self.engine.position(state), actor):
                continue
            del came[actor]
            forgot.setdefault((ident, exit_, how), actor)
        for (ident, exit_, how), who in forgot.items():
            fallen = self.encounters[ident].fallen
            same = next((one for one in fallen if (one.exit, one.how) == (exit_, how)), None)
            if same is None:
                same = Fallen(exit=exit_, who=who, how=how, scene=session.scene)
                fallen.append(same)
            same.times += 1

    def _at_roll(self, roll: RollWindow, persona: Persona, luck: _Luck) -> InputEvent:
        """What is said while a roll waits: nothing, or what spends something on it."""
        if roll.phase == "dice":
            faces = [luck.below(roll.sides) + 1 for _ in range(2 if roll.keep else 1)]
            face = min(faces) if roll.keep == "lowest" else max(faces)
            seat = next(seat for seat in self.seats if self.engine.rules.speaker(seat) == roll.by)
            return Move("line", seat).event().model_copy(update={"text": str(face)})
        if roll.inspiration != "held" or not luck.chance(persona.spends):
            return InputEvent.let_go()
        seat = next(seat for seat in self.seats if self.engine.rules.speaker(seat) == roll.by)
        return Move("line", seat).event().model_copy(update={
            "text": self.engine.lang.phrases("meta.spend_inspiration")[0]})

    def _next(self, session: _Session, last_seat: str, persona: Persona, past: _Past,
              luck: _Luck) -> InputEvent:
        """What the persona does now; the seat the engine asked something answers first."""
        engine, state = self.engine, session.state
        assert state is not None
        node = state.current_node_id
        waiting = engine.waiting(state.session_id)
        if waiting is not None:
            return Move("line", last_seat).event().model_copy(update={
                "text": self._answer(waiting.candidates, luck)})
        present = list(engine.rules.addressees(node))
        seat = luck.one(self.seats)
        if state.mode is not None and luck.chance(_IN_TURN):
            seat = state.mode.seat
        orders = list(engine.rules.orders(state, node, seat))
        if orders and luck.chance(_IN_ADVANCE):
            return Move("line", seat).event().model_copy(update={
                "kind": InputKind.CHOOSE, "action_id": luck.one(orders), "text": ""})
        member = luck.one(present) if present and luck.chance(_NAMES) else ""
        menu = engine.menu(engine.position(state), seat, member)
        moves = engine.moves(state, menu, seat, member, self.texts)
        move = luck.one(persona.choose(moves, node, past, luck))
        past.tried[node, _what(move)] += 1
        past.last = _what(move)
        if move.kind == "act" and move.addressee != member and luck.chance(_NAMES):
            move = replace(move, addressee="")  # the engine then asks whom, or knows
        # A ``match: any`` action alone on the menu takes every line.
        alone = len(menu) == 1 and engine.rules.matches_any(state, node, menu[0])
        return move.event().model_copy(update={
            "confirmed": False, "match_input": move.kind != "line" or alone})

    def _answer(self, candidates: dict[str, list[str]], luck: _Luck) -> str:
        """An answer to the engine's question: a name, a yes or a no."""
        if candidates:
            return luck.one(list(candidates.values()))[0]
        words = self.engine.lang.pack
        return luck.one(words.yes_words if luck.chance(_YES) else words.no_words)

    def _note(self, result: TurnResult | None, encounter: str) -> None:
        """Note what else a turn met, which began in an encounter or in none."""
        rules, also = self.engine.rules, self.also
        also.triggers.update(rules.fired)
        also.lines.update(
            (ctx.scene_ref, line.template, "words" if line.player_text else "said")
            for ctx in rules.contexts for line in (*ctx.output.lines, *ctx.output.closing)
            if not (line.announced or line.cue))
        resolution = result.resolution if result is not None else None
        if resolution is None or resolution.asked:
            return
        scene = rules.scene_refs[resolution.from_node]
        if resolution.walk_to and not resolution.blocked:
            also.exits.add((scene, resolution.walk_to))
        if resolution.action is not None and resolution.dice is not None:
            also.tiers.add((f"{FOUGHT}{encounter}" if encounter else scene,
                            resolution.action.id.partition("/")[0], resolution.dice.tier))

    def _count(self, result: TurnResult | None, here: Witness) -> None:
        """Count what a turn took and rolled, also in one that stopped with an error."""
        refs = self.engine.rules.scene_refs
        acted: tuple[str, str] | None = None
        if result is None:
            acted = next(((ctx.scene_ref, ctx.action) for ctx in self.engine.rules.contexts
                          if ctx.action), None)
        elif (resolution := result.resolution) is not None and resolution.action is not None \
                and not resolution.asked:
            acted = refs[resolution.from_node], resolution.action.id
        if acted is not None:
            self.taken[acted] += 1
            self.first.setdefault(acted, here)
        for ctx in self.engine.rules.contexts:
            for made in ctx.made:
                given = self.tiers.setdefault((ctx.scene_ref, made.action), Counter())
                given[made.result.tier] += 1

    def scenes(self) -> list[SceneHits]:
        """What was met in each scene, in the package's order, the best tier first."""
        order = self.engine.ruleset.tier_ids
        listed = []
        for node, ref in self.engine.rules.scene_refs.items():
            names = [action.id for action in self.engine.rules.scene(node).actions]
            if (ref, "") in self.tiers:
                names.append("")
            hits = []
            for name in names:
                given = self.tiers.get((ref, name), Counter())
                hits.append(ActionHits(action=name, taken=self.taken[ref, name],
                                       tiers={tier: given[tier] for tier in order if given[tier]},
                                       first=self.first.get((ref, name)) if name else None))
            listed.append(SceneHits(scene=ref, runs=self.entered[node], actions=hits,
                                    first=self.first.get((ref, ""))))
        return listed


def _inputs(records: Iterable[TurnRecord]) -> list[str]:
    """What was said in a run, a turn at a time, as the report says a way.

    A roll that nobody said anything about is left out: it is what follows.
    """
    said = []
    for record in records:
        if record.kind == InputKind.SIGNAL.value:
            if record.signal == Signal.START.value:
                said.append(str(Move("start")))
        elif record.answer or record.meant is not None or record.stopped:
            who = f"{record.seat}: " if record.seat else ""
            said.append(f'{who}"{record.answer or record.text}"')
        elif record.matched or record.action_id:
            said.append(str(Move("act", record.seat, record.matched or record.action_id,
                                 text=record.text, addressee=record.addressee)))
        else:
            said.append(str(Move("walk" if record.walk_to else "line", record.seat,
                                 to=record.walk_to, addressee=record.addressee)))
    return said


def _spread(values: list[int]) -> Spread | None:
    return Spread(middle=median_high(values), most=max(values)) if values else None


async def _play(runner: _Runner, runs: int, journals: Path | None,
                progress: Callable[[int, int], None] | None = None) -> RandomPlay:
    played: list[PersonaRuns] = []
    failures: list[Failed] = []
    if journals is not None and journals.is_dir():
        for old in [path for one in PERSONAS for path in journals.glob(f"{one.name}-*.jsonl")]:
            old.unlink()  # an earlier call's failures, perhaps fixed since
    for before, persona in enumerate(PERSONAS):
        ends: Counter[str] = Counter()
        ended: list[tuple[int, Told]] = []  # a run holds all it recorded, so it is not kept
        failed = 0
        for number in range(1, runs + 1):
            run = await runner.run(persona, number)
            session = run.session
            if session.failure is not None:
                failed += 1
                name = f"{persona.name} {number}"
                now = Failed(
                    failure=session.failure, runs=1, first=name, shortest=name, turns=run.turns,
                    seed=session.records[0].seed, inputs=_inputs(session.records),
                    journal=_save(session.records, journals, f"{persona.name}-{number}"))
                place = next((place for place, one in enumerate(failures)
                              if one.failure == session.failure), None)
                if place is None:
                    failures.append(now)
                else:
                    same = failures[place]
                    failures[place] = (now if now.turns < same.turns else same).model_copy(
                        update={"runs": same.runs + 1, "first": same.first})
            elif session.ended:
                ended.append((run.turns, run.told))
                ends[session.scene] += 1
            if progress is not None:
                progress(before * runs + number, len(PERSONAS) * runs)
        played.append(PersonaRuns(
            persona=persona.name, about=persona.about, runs=runs, ended=dict(ends.most_common()),
            unfinished=runs - failed - len(ended), failed=failed,
            turns=_spread([turns for turns, _ in ended]),
            written=_spread([told.written for _, told in ended]),
            replies=_spread([told.replies for _, told in ended]),
            words=_spread([told.words for _, told in ended])))
    reached: Counter[str] = Counter()
    for one in played:
        reached.update(one.ended)
    scenes = runner.engine.rules.scene_refs
    return RandomPlay(seed=runner.seed, turns=runner.turns, personas=played,
                      ends={scenes[node]: reached[scenes[node]] for node in scenes
                            if node in runner.engine.scenario.end_nodes
                            and (reached[scenes[node]] or runner.engine.rules.book.compiled.scenes[
                                scenes[node]].end is True)},
                      scenes=runner.scenes(), encounters=list(runner.encounters.values()),
                      failures=failures, also=runner.also)


def _save(records: list[TurnRecord], folder: Path | None, name: str) -> str:
    """Write a run's journal and give its path; empty when there is no folder for it."""
    if folder is None:
        return ""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.jsonl"
    path.write_text("".join(record.model_dump_json() + "\n" for record in records),
                    encoding="utf-8", newline="\n")
    return str(path)


def play_at_random(checked: CheckedPackage, engine: ProofEngine, *, seed: int = 0,
                   runs: int = 100, turns: int = 100, journals: Path | None = None,
                   progress: Callable[[int, int], None] | None = None) -> RandomPlay:
    """Let every persona play a package.

    Args:
        checked: The package with its proofs and test lines.
        engine: An engine on the same package.
        seed: The base seed.
        runs: How many runs each persona plays.
        turns: The most turns of a run.
        journals: The folder failed runs are written to; None writes none.
        progress: Told after each run how many have been played, and of how
            many.

    Returns:
        What they met.
    """
    with quiet():
        return asyncio.run(_play(_Runner(checked, engine, seed, turns), runs, journals, progress))


def replay(checked: CheckedPackage, engine: ProofEngine,
           records: list[TurnRecord]) -> tuple[Failure, int] | None:
    """Play a failed run's journal again.

    Args:
        checked: The package with its proofs.
        engine: An engine on the same package.
        records: The run's records, in order.

    Returns:
        The failure it comes to and the number of its turn, the start being
        0; None when nothing goes wrong. The turns after it are not played.

    Raises:
        ReplayMismatch: A turn came out differently from its record, as when
            the package has changed since.
        ValueError: The records are empty or belong to several sessions.
    """
    if len({record.session_id for record in records}) != 1:
        raise ValueError("the journal of a run holds the turns of one session")

    async def play() -> tuple[Failure, int] | None:
        session = _Session(engine, invariants(checked, engine.rules.node_ids), records[0].seed)
        try:
            for number, record in enumerate(records):
                if session.state is not None:
                    session.state.away = list(record.away)
                    await session.turn(replay_event(record))
                if session.failure is not None:
                    return session.failure, number
                compare_turns(number, record, session.records[-1])
        finally:
            session.close()
        return None

    with quiet():
        return asyncio.run(play())
