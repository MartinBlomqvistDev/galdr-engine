"""A walk of its own for one ``never`` or ``at``: only what can touch it is told apart.

A game with many flags has more states than any walk can keep, and most of
them differ in what has nothing to do with the condition to prove. When the
walk of the whole game was cut and left a condition open, ``slices`` walks the
game again for that condition alone. It keeps the variables the condition
reads and what those are set from, and forgets the rest: the other flags and
counters, which scenes have been visited, the turns taken in a scene and which
``once`` triggers have run.

It is the same walker on the same engine, and what is forgotten may have any
value (``_Context``, ``_Rules``):

- a condition that reads something forgotten goes both ways, unless what it
  reads beside that settles it, and each way is noted as ``supposing``;
- the turns taken in a scene are known to be none in the turn that comes into it;
- an action is on the menu when it may be, and taking it supposes that it was;
- a trigger with ``once`` may have run before, or not;
- a value that is worked out from something forgotten is never guessed, and
  neither is a condition in an encounter or one that can stop the turn. What
  it reads is kept from then on, and the walk begins again.

So whatever the game can do, this walk does too, up to what it has forgotten,
and a condition that never breaks here never breaks in the game. To be quick
it leaves out what cannot matter: a write to something forgotten and a written
line, unless one can stop the turn, an action that does nothing else, since a
line that means nothing takes the same turn, and one that comes to no more
than others on the menu do. An ``at`` is followed as long as its scene lies ahead.

The other way round nothing follows: a break on a way that supposed something,
or a turn that stops there with an error, may be one the game cannot come to.
The same way is then played again with nothing left out, up to the first
supposition that is wrong. What shows it to be wrong is kept from then on, and
the walk begins again. When none is wrong, the real engine plays the way, and
only a break there makes the condition ``broken``; an error there is the
game's own, and the report lists it. More is kept each time, so it ends:
``proven``, ``broken``, or ``open`` when the turns one condition may take
(``MOST_TURNS``) are used up or the walk has another reason for doubt
(``Walk.unseen``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from math import prod
from typing import Any, Literal

from galdr.core.nodes import NarrativeNode, NodeAction
from galdr.core.state import GameState
from galdr.expr import ExprError
from galdr.expr.evaluator import Value, evaluate
from galdr.expr.templates import Hole, parse_template
from galdr.expr.typecheck import BOOL, TBinary, TCall, TConst, TExpr, TUnary, TVar, nodes_of
from galdr.pkg.compiler import CheckedPackage
from galdr.pkg.expressions import ACTION, MODE, RULE, STATE, is_literal_value
from galdr.pkg.schemas import Action, Effect, Trigger
from galdr.prove.fights import SUPPOSED, reasoned
from galdr.prove.reads import TURNS, deciding, unset_flags
from galdr.prove.table import (
    Branch,
    Chooser,
    ChosenContext,
    Invariant,
    Move,
    Position,
    ProofEngine,
    ProofRules,
    Turn,
    invariants,
    quiet,
)
from galdr.prove.walker import Limits, Met, Step, Walk, _Walker
from galdr.rules.announcer import Desk
from galdr.rules.context import Frame, LiveContext, TurnOutput
from galdr.rules.play import Resolution, TriggerPass
from galdr.rules.store import VISIT_PREFIX
from galdr.story.triggers import trigger_key

__all__ = ["MOST_TURNS", "Slice", "slices"]

# The most turns played for one condition, all its walks together; more when the walk of
# the whole game may keep more states than this.
MOST_TURNS = 60_000


@dataclass(frozen=True)
class Slice:
    """What the walks of its own say of one condition.

    Attributes:
        status: ``proven``, ``broken`` or ``open``.
        follows: What the last of them told apart, by name.
        states: How many states it reached.
        came: It came to the scene of an ``at``.
        note: Why the condition is left open; empty when it is not.
        walk: The way that breaks it, or that stops with an error before it is
            settled, as the real engine played it; None when there is none.
        met: Where on that way it broke; None when it did not.
    """

    status: Literal["proven", "broken", "open"]
    follows: tuple[str, ...]
    states: int
    came: bool = False
    note: str = ""
    walk: Walk | None = None
    met: Met | None = None


def _visit(ref: str) -> str:
    """What a slice calls that a scene has been visited."""
    return f"visited('{ref}')"


class _Names:
    """What the expressions of a package read and set, by the names a slice can forget.

    A name is a flag or a counter by its path, ``scene.player_turns``, a
    scene that has been visited (``_visit``) or the key of a ``once`` trigger.
    """

    def __init__(self, checked: CheckedPackage, engine: ProofEngine,
                 strict: Iterable[str]) -> None:
        package = checked.package
        self.scenes = list(package.scenes)
        self.flags = {f"flag.{name}": flag for name, flag in package.state.flags.items()}
        self.counters = {f"counter.{name}": one for name, one in package.state.counters.items()}
        self.decls = engine.rules.book.decls.variables
        self.unset = unset_flags(package)
        # By the id of an expression's tree, which is held too so that no other gets it.
        self._read: dict[int, tuple[TExpr, frozenset[str]]] = {}
        self._stops: dict[int, tuple[TExpr, bool]] = {}
        can_stop = {site.source for site in checked.sites if self.can_stop(site.checked.tree)}
        self.sure = {site.source for site in checked.sites} - can_stop
        # Whether an evening can go on depends on these, whatever is to be proved.
        self.strict = set(strict)
        self._from: dict[str, set[str]] = {}
        for site in checked.sites:
            if len(site.path) > 1 and site.path[-2] in ("set", "add"):
                self._from.setdefault(str(site.path[-1]), set()).update(
                    self.read_by(site.checked.tree))
        for ref in self.scenes:
            # Writing a visit counter visits its scene, so the two are kept together.
            counter = f"counter.{VISIT_PREFIX}{ref.rpartition('/')[2]}"
            if counter in self.counters:
                self._from[_visit(ref)] = {counter}

    def can_stop(self, tree: TExpr) -> bool:
        """Whether working out an expression can stop the turn, or find a flag nothing has set."""
        known = self._stops.get(id(tree))
        if known is None:
            known = self._stops[id(tree)] = (tree, bool(deciding(tree, self.unset)))
        return known[1]

    def read_by(self, tree: TExpr) -> frozenset[str]:
        """What an expression reads that a slice can forget."""
        known = self._read.get(id(tree))
        if known is not None:
            return known[1]
        names: set[str] = set()
        for node in nodes_of(tree):
            if isinstance(node, TVar) and self.can_forget(node.path):
                names.add(node.path)
            elif isinstance(node, TCall) and node.func == "visited":
                named = [arg.value for arg in node.args if isinstance(arg, TConst)]
                names.update(map(_visit, map(str, named or self.scenes)))
        self._read[id(tree)] = (tree, frozenset(names))
        return self._read[id(tree)][1]

    def can_forget(self, path: str) -> bool:
        """Whether a name an expression reads is one a slice can forget."""
        return path in self.flags or path in self.counters or path == TURNS

    def behind(self, names: Iterable[str]) -> frozenset[str]:
        """Some names and everything their values are worked out from."""
        found: set[str] = set()
        left = list(names)
        while left:
            name = left.pop()
            if name not in found:
                found.add(name)
                left += self._from.get(name, ())
        return frozenset(found)

    def harmless(self, path: str, value: Any) -> bool:
        """Whether giving a variable a value can neither stop the turn nor change anything else.

        A counter in ``strict`` is not asked for: it is always kept.
        """
        counter, flag = self.counters.get(path), self.flags.get(path)
        known = path in self.decls and is_literal_value(self.decls[path], value) \
            or value in self.sure
        if counter is not None:
            return known
        if flag is None:
            return False  # a rule's own, such as someone's hit points
        if flag.type == "actor":
            return value in ("none", *_SPEAKER)
        return known and (flag.type != "text" or flag.max_words is None)

    def silent(self, *texts: str) -> bool:
        """Whether written texts can always be filled in, so that saying them only tells."""
        holes = [part.source for text in texts
                 for part in parse_template(text) if isinstance(part, Hole)]
        return all(source in self.sure for source in holes)


_SPEAKER = ("speaker", "actor")


@dataclass
class _Memory:
    """What one walk keeps of a session, and what it finds it cannot do without.

    Attributes:
        names: The package's names.
        kept: What is told apart; everything else is forgotten.
        needed: What a value was to be worked out from and is not kept. The
            walk is of no use when there is any.
        supposed: What each supposition is about, by its words.
        ran: The ``once`` triggers that have run, on a way played again to
            find its first wrong supposition: nothing is left out there, and
            the session holds what the game would. None in a walk.
    """

    names: _Names
    kept: frozenset[str]
    needed: set[str] = field(default_factory=set)
    supposed: dict[str, set[str]] = field(default_factory=dict)
    ran: set[str] | None = None
    _trimmed: dict[int, tuple[Effect, Effect | None]] = field(default_factory=dict)

    def forgotten(self, tree: TExpr) -> frozenset[str]:
        """What an expression reads that is not kept."""
        return self.names.read_by(tree) - self.kept

    def need(self, names: Iterable[str]) -> None:
        """Note what had to be read as it is."""
        self.needed.update(name for name in names if name not in self.kept)

    def trimmed(self, effects: Iterable[Effect]) -> list[Effect]:
        """Some effects without what only tells, or only changes what is forgotten."""
        return [left for effect in effects if (left := self._trim(effect)) is not None]

    def _trim(self, effect: Effect) -> Effect | None:
        known = self._trimmed.get(id(effect))
        if known is None:
            known = self._trimmed[id(effect)] = (effect, self._left_of(effect))
        return known[1]

    def _left_of(self, effect: Effect) -> Effect | None:
        """What an effect does that matters; None for nothing."""
        for name in ("set", "add"):
            given = getattr(effect, name)
            if given is not None:
                left = {path: value for path, value in given.items()
                        if path in self.kept or not self.names.harmless(path, value)}
                return effect if len(left) == len(given) else \
                    effect.model_copy(update={name: left}) if left else None
        if effect.keep_line is not None:
            return effect if {effect.keep_line.text, effect.keep_line.speaker} & self.kept \
                else None
        if effect.line is not None:
            return None if self.names.silent(effect.line.text, effect.line.fallback or "") \
                else effect
        if effect.direct is not None:
            return None if self.names.silent(effect.direct.text) else effect
        if effect.if_ is not None and effect.if_ in self.names.sure \
                and not self.trimmed([*(effect.then or ()), *(effect.else_ or ())]):
            return None
        return effect

    def comes_to(self, action: Action) -> frozenset[str] | None:
        """What an action can do that matters, a text for each way its check can go.

        Two ways with the same text leave the session alike. The empty text is
        for a way that does nothing. A roll may never go one of its ways, when
        the check is too hard or too easy for it. None when working out the
        check can stop the turn, or when what it does reads how the check went.
        """
        check = action.check
        if check is None:
            ways = [action.do]
        elif all(when is None or when in self.names.sure
                 for when in (check.advantage_when, check.disadvantage_when)):
            ways = list(action.outcomes.values())
        else:
            return None
        found = {"\n".join(effect.model_dump_json(exclude_none=True)
                           for effect in self.trimmed(way)) for way in ways}
        return None if check is not None and any("check." in way for way in found) \
            else frozenset(found)


@dataclass
class _Context(ChosenContext):
    """A rules context that reads nothing forgotten: a condition on it goes both ways.

    Attributes:
        memory: What the walk keeps; set when the context is made.
        entered: Asked for whether the turn has come into a scene, where
            nobody has taken a turn yet; set when the context is made.
    """

    memory: _Memory = None  # type: ignore[assignment]
    entered: Callable[[], bool] = bool

    def _begun(self) -> bool:
        """Whether the turns taken in the scene are known: none, in the turn that came into it.

        A menu is read of every session a state stands for, and only this one is new there.
        """
        return self.chooser is not None and self.entered()

    def forgotten(self, tree: TExpr) -> frozenset[str]:
        """What an expression reads that is not known."""
        names = self.memory.forgotten(tree)
        return names - {TURNS} if self._begun() else names

    def value(self, path: str) -> Value:
        """A variable's value, which has to be known to be read."""
        if self.memory.names.can_forget(path) and not (path == TURNS and self._begun()):
            self.memory.need([path])
        return super().value(path)

    def call(self, func: str, args: tuple[Value, ...]) -> Value:
        """A function of the session, where a visit has to be kept to be read."""
        if func == "visited":
            self.memory.need(map(_visit, map(str, args)))
        return super().call(func, args)

    def filled(self, text: str, frame: Frame, *, spoken: bool = False) -> str:
        """A written text, left as it is written when filling it in only tells."""
        return text if self.memory.names.silent(text) \
            else super().filled(text, frame, spoken=spoken)

    def ways(self) -> int:
        """In how many ways the dice could have gone; what is supposed is no roll of theirs."""
        assert isinstance(self.chooser, Branch)
        return prod(number for _, gave, _, number in self.chooser.picked
                    if gave not in self.memory.supposed)

    def apply(self, effects: Sequence[Effect], frame: Frame) -> None:
        """Run a game's effects without those that cannot matter; a ruleset's as they are."""
        whole = frame.place in (RULE, MODE) or self.memory.ran is not None
        super().apply(effects if whole else self.memory.trimmed(effects), frame)

    def settled(self, source: str | None, frame: Frame) -> tuple[bool | None, frozenset[str]]:
        """Whether a condition holds, and what it reads that is forgotten.

        Returns:
            None for whether it holds when that is for what is forgotten to say.
        """
        if source is None:
            return True, frozenset()
        tree = self.book.expression(source, frame, BOOL).tree
        read = self.forgotten(tree)
        if read and self.state.mode is None and not self.memory.names.can_stop(tree):

            def told(part: TExpr) -> bool | None:
                return None if self.forgotten(part) \
                    else evaluate(part, self, frame.names) is True

            try:
                return reasoned(tree, told), read
            except ExprError:
                pass  # what is read before it can keep it from being read
        self.memory.need(read)
        return super().holds(source, frame), read

    def holds(self, source: str | None, frame: Frame) -> bool:
        """Whether a condition holds; one that something forgotten decides goes both ways.

        Without a chooser it is asked for a menu, where what may hold does.
        """
        holds, read = self.settled(source, frame)
        if holds is None:
            return self.chooser is None \
                or self.suppose(str(source), read, lambda: self.really(str(source), frame))
        return holds

    def suppose(self, what: str, read: AbstractSet[str],
                really: Callable[[], tuple[bool, AbstractSet[str]]], *, only: bool = False) -> bool:
        """Take something forgotten to be so, and then not to be so.

        Args:
            what: What is supposed.
            read: The forgotten names it is about.
            really: Whether it is so in the session, and the names that make
                it so; asked on a way that is played again.
            only: It is so, since the turn has come this way already.

        Raises:
            _Wrong: The way that is played again supposed what is not so.
        """
        said = [f"{SUPPOSED}{what}", *([] if only else [f"{SUPPOSED}not ({what})"])]
        if self.memory.ran is not None:
            holds, names = really()
            assert isinstance(self.chooser, _Same)
            if self.chooser.wanted[:1] == [f"{SUPPOSED}not ({what})" if holds else said[0]]:
                raise _Wrong(names)
            self.chooser.wanted[:1] = [one for one in self.chooser.wanted[:1] if one not in said]
            return holds
        for words in said:
            self.memory.supposed.setdefault(words, set()).update(read)
        assert self.chooser is not None
        return self.chooser.pick(what, said) == 0

    def really(self, source: str, frame: Frame) -> tuple[bool, frozenset[str]]:
        """Whether a condition holds in the session as it is, and the forgotten names that
        are enough to make it so."""

        def because(tree: TExpr) -> tuple[bool, frozenset[str]]:
            holds = evaluate(tree, self, frame.names) is True
            if isinstance(tree, TUnary) and tree.op == "not":
                return holds, because(tree.operand)[1]
            if isinstance(tree, TBinary) and tree.op in ("and", "or"):
                sides = [because(tree.left), because(tree.right)]
                alone = [names for value, names in sides if value == (tree.op == "or")]
                return holds, min(alone, key=len) if alone else sides[0][1] | sides[1][1]
            return holds, self.forgotten(tree)

        return because(self.book.expression(source, frame, BOOL).tree)


class _Rules(ProofRules):
    """The rules of a walk that forgets.

    Attributes:
        memory: What it keeps.
        entered: The turn being played has come into a scene.
    """

    context_type = _Context
    memory: _Memory
    entered = False

    def enter(self, state: GameState, node_id: str, seat: str = "") -> TurnOutput:
        """Enter a scene, whose turns are known to be none for the rest of this turn."""
        self.entered = True
        return super().enter(state, node_id, seat)

    def context(self, state: GameState, node_id: str, **said: Any) -> _Context:
        """A context that knows what is kept."""
        ctx = super().context(state, node_id, **said)
        assert isinstance(ctx, _Context)
        ctx.memory = self.memory
        ctx.entered = lambda: self.entered
        return ctx

    def available(self, state: GameState, node: NarrativeNode, seat: str = "",
                  addressee: str | None = None) -> list[NodeAction]:
        """The actions that may be on offer. A menu is read outside a turn too, so none is chosen."""
        chooser, self.chooser = self.chooser, None
        try:
            return super().available(state, node, seat, addressee)
        finally:
            self.chooser = chooser

    def resolve(self, state: GameState, node_id: str, action_id: str, *, line: str, seat: str,
                addressee: str | None = None, desk: Desk | None = None) -> Resolution:
        """Resolve an action, supposing first that it was on offer."""
        if state.mode is None:
            offered = self._action(node_id, action_id).available_when
            ctx = self.context(state, node_id, speaker=self.speaker(seat), addressee=addressee)
            holds, read = ctx.settled(offered, Frame(ACTION))
            if holds is None:
                ctx.suppose(str(offered), read,
                            lambda: ctx.really(str(offered), Frame(ACTION)), only=True)
        return super().resolve(state, node_id, action_id, line=line, seat=seat,
                               addressee=addressee, desk=desk)

    def fires(self, ctx: LiveContext, trigger: Trigger) -> bool:
        """Whether a trigger runs; one that may have run before does and does not."""
        assert isinstance(ctx, _Context)
        holds, read = ctx.settled(trigger.when, Frame(STATE))
        key = trigger_key(self.book.compiled.game.id, ctx.scene_ref, trigger.id)
        before = {key} - self.memory.kept if trigger.once else set()
        if holds is False or (holds and not before):
            return holds

        def really() -> tuple[bool, AbstractSet[str]]:
            if key in (self.memory.ran or ()):
                return False, before
            runs, names = ctx.really(trigger.when, Frame(STATE))
            return runs, names or before

        return ctx.suppose(f"{key} runs", before | (read if holds is None else set()), really)

    def triggers(self, state: GameState, node_id: str, fired: list[str], budget: int,
                 seat: str = "") -> TriggerPass:
        """Fire a scene's triggers, and forget which ran for good, but for those kept."""
        done = super().triggers(state, node_id, fired, budget, seat)
        if self.memory.ran is not None:
            self.memory.ran.update(state.fired_triggers)
        state.fired_triggers[:] = [key for key in state.fired_triggers if key in self.memory.kept]
        return done


class _Engine(ProofEngine):
    """The prover's engine with rules that forget."""

    rules_type = _Rules
    rules: _Rules

    def fresh(self, chooser: Chooser | None, *, assumes: bool = False) -> None:
        """Forget what the last turn's rules did, and that it came into a scene."""
        super().fresh(chooser, assumes=assumes)
        self.rules.entered = False


class _Enough(BaseException):  # not an error of the game, so nothing on the way may catch it
    """The walk needs to go no further."""


class _Wrong(_Enough):
    """A way supposed what is not so.

    Attributes:
        names: The forgotten names that show it.
    """

    def __init__(self, names: AbstractSet[str]) -> None:
        super().__init__()
        self.names = names


class _Sliced(_Walker):
    """One walk for one condition; it stops at the first break and at the first need.

    Attributes:
        memory: What it keeps.
        left: How many turns it may still play.
        spent: They did not last.
    """

    def __init__(self, checked: CheckedPackage, engine: _Engine, limits: Limits, whole: Walk,
                 one: Invariant, memory: _Memory, left: int) -> None:
        engine.rules.memory = memory
        super().__init__(checked, engine, limits, None, whole.possible)
        self.memory, self.left, self.spent = memory, left, False
        self._listed: dict[str, tuple[dict[str, frozenset[str] | None], dict[str, int]]] = {}
        self.invariants = [one]
        kept, found = memory.kept, self.reads
        found.variables = [path for path in found.variables
                           if path in kept or not memory.names.can_forget(path)]
        found.weights = [path for path in found.weights if path in kept]
        found.turns = found.turns if TURNS in kept else []
        found.visited = [ref for ref in found.visited if _visit(ref) in kept]
        found.free = [path for path in found.free if path in kept]
        if not any(flag.player_text for path, flag in memory.names.flags.items() if path in kept):
            self.texts = self.texts[:1]

    def run(self) -> Walk:
        """Walk until nothing new is found, the condition breaks or something is needed."""
        try:
            super().run()
        except _Enough:
            pass
        return self.walk

    def _try(self, index: int | None, move: Move, branch: Branch,
             play: Callable[[], Turn]) -> Turn | None:
        """Play a turn, if there is any use in it."""
        self._go_on()
        if not self.left:
            self.spent = True
            raise _Enough
        self.left -= 1
        turn = super()._try(index, move, branch, play)
        self._go_on()
        return turn

    def _go_on(self) -> None:
        if self.memory.needed or self.walk.broken:
            raise _Enough

    def _moves(self, index: int, position: Position) -> list[Move]:
        """The inputs that can change something, one for all that come to the same.

        A line stands for the actions that do nothing, and an action that can go
        only one way for others that go that way. One whose roll decides stands
        for none, since the roll may never go every way. Where whom a line talks
        to matters, or what a roll spends, each action is taken all the same.
        None is played where the scene of an ``at`` lies behind the group for good.
        """
        [one] = self.invariants
        if one.node and self.rules.scene_refs[one.node] not in self._kept(position.state).scenes:
            return []
        moves = super()._moves(index, position)
        self._go_on()
        if position.state.mode is not None or self.reads.addressee or self.reads.spends:
            return moves
        node = position.state.current_node_id
        if node not in self._listed:
            self._listed[node] = self._by_use(node)
        ways, order = self._listed[node]
        covered: dict[tuple[str, str], set[str]] = {}
        taken: list[Move] = []
        for move in sorted((move for move in moves if move.kind == "act"),
                           key=lambda move: order[move.action]):
            comes_to = ways[move.action]
            known = covered.setdefault((move.seat, move.text), {""})
            if comes_to is None or not comes_to <= known:
                taken.append(move)
                if comes_to is not None and len(comes_to) == 1:
                    known |= comes_to
        return [move for move in moves if move.kind != "act" or move in taken]

    def _by_use(self, node: str) -> tuple[dict[str, frozenset[str] | None], dict[str, int]]:
        """What each action of a scene comes to, and in which order to take them.

        Those that suppose nothing to be on offer come first, then those that roll nothing.
        """
        actions = self.rules.scene(node).actions
        supposed = {action.id: action.available_when is not None and bool(self.memory.forgotten(
            self.rules.book.expression(action.available_when, Frame(ACTION), BOOL).tree))
            for action in actions}
        first = sorted(actions, key=lambda action: (supposed[action.id], action.check is not None))
        return {action.id: self.memory.comes_to(action) for action in actions}, \
            {action.id: place for place, action in enumerate(first)}

    # What the walk of the whole game notes beside the conditions is not asked of this one.

    def _record(self, met: Met, turn: Turn) -> None:
        pass

    def _gave(self, index: int | None, target: int | None, step: Step, turn: Turn) -> None:
        pass

    def _look_at_menu(self, index: int, seat: str, menu: list[str]) -> None:
        pass

    def _count(self, state: GameState) -> None:
        pass

    def _changes(self, before: GameState, after: GameState) -> tuple[tuple[str, int], ...]:
        return ()

    def _ask(self, state: GameState, key: tuple[Any, ...], turn: Turn, met: Met) -> None:
        pass


@dataclass
class _Same(Branch):
    """The way through a turn's dice where they give what they gave in another turn.

    Attributes:
        wanted: What they gave there, in order. A pick that turn did not have
            goes the first way.
    """

    wanted: list[str] = field(default_factory=list)

    def pick(self, what: str, options: Sequence[str]) -> int:
        """The option the other turn got."""
        index = options.index(self.wanted.pop(0)) \
            if self.wanted and self.wanted[0] in options else 0
        self.picked.append((what, options[index], index, len(options)))
        return index


class _Again(_Walker):
    """Plays a way again with nothing forgotten."""

    def follow(self, way: Sequence[Step], supposed: AbstractSet[str],
               one: Invariant) -> Met | None:
        """Play a way until it breaks a condition.

        Args:
            way: The turns, the start first.
            supposed: What they supposed of the forgotten and the engine does
                not ask.
            one: The condition.

        Returns:
            Where it broke; None when it does not, or the way cannot be gone.
        """
        self.engine.entered = self._entered
        self.invariants = [one]
        index, position = None, None
        for step in way:
            branch = _Same(wanted=[gave for gave in step.gave if gave not in supposed])
            turn = self._again(index, position, step.move, branch)
            if turn is not None:
                index = self._arrive(index, Step(step.move, branch.gave), turn)
                position = turn.position
            if one in self.walk.broken:
                return self.walk.broken[one]
            if turn is None or index is None:
                return None
            resolution = turn.result.resolution
            if step.move.kind != "start" and (
                    resolution is None or resolution.asked
                    or (resolution.action is None and step.move.kind not in ("line", "walk"))):
                return None
        return None

    def _again(self, index: int | None, position: Position | None, move: Move,
               branch: Branch) -> Turn | None:
        if position is None:
            return self._try(index, move, branch, lambda: self.engine.begin(branch))
        return self._try(index, move, branch, lambda: self.engine.play(position, move, branch))

    def _ask(self, state: GameState, key: tuple[Any, ...], turn: Turn, met: Met) -> None:
        pass


def _judge(checked: CheckedPackage, engine: ProofEngine, forgetful: _Engine, names: _Names,
           whole: Walk, one: Invariant) -> Slice:
    """Walk for one condition, each time with more kept, until something can be said of it."""
    tree = next(site.checked.tree for site in checked.checks.sites if site.source == one.source)
    kept = names.behind(names.read_by(tree) | names.strict)
    most = left = max(MOST_TURNS, whole.limits.states)
    limits = replace(whole.limits, states=most, early=False)
    while True:
        memory = _Memory(names, kept)
        walker = _Sliced(checked, forgetful, limits, whole, one, memory, left)
        walk = walker.run()
        left = walker.left
        so_far = Slice("open", tuple(sorted(kept)), len(walk.places),
                       came=one.node in walk.entered)
        if memory.needed:
            kept = names.behind(kept | memory.needed)
            continue
        if walker.spent:
            return replace(so_far, note=f"nor in the {most} turns a walk of its own may play")
        # A turn that stops may have supposed too much, just as a break may.
        met = walk.broken.get(one) or next(iter(walk.failed.values()), None)
        if met is None and not walk.unseen:
            return replace(so_far, status="proven")
        unsettled = replace(so_far, note=f"a walk of its own did not settle it: {walk.unseen}")
        if met is None:
            return unsettled
        way = walk.way(met)
        more: AbstractSet[str]
        try:
            forgetful.rules.memory = _Memory(names, kept, ran=set())
            _Again(checked, forgetful, limits, None, whole.possible).follow(way, set(), one)
        except _Wrong as wrong:
            more = wrong.names
        else:
            again = _Again(checked, engine, limits, None, whole.possible)
            broke = again.follow(way, memory.supposed.keys(), one)
            if broke is not None:
                return replace(so_far, status="broken", walk=again.walk, met=broke)
            if one not in walk.broken:
                return replace(unsettled, walk=again.walk if again.walk.failed else None)
            more = {name for step in way for gave in step.gave
                    for name in memory.supposed.get(gave, ())}
        if more <= kept:
            return replace(so_far, note="a walk of its own breaks it on a way the game does not go")
        kept = names.behind(kept | more)


def slices(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
           known: Callable[[Invariant], bool] | None = None) -> dict[Invariant, Slice]:
    """Walk for each ``never`` and ``at`` that a cut walk left open.

    Args:
        checked: The package with its expressions and proofs.
        engine: An engine on the same package, which plays the ways again.
        walk: The walk of the whole game. One that was not cut has said what
            there is to say, so there is nothing to do.
        known: Whether a condition is known to break already, as one that a
            random run broke is.

    Returns:
        What each of them came to.
    """
    if not walk.cut:
        return {}
    with quiet():
        names = _Names(checked, engine, walk.reads.strict)
        forgetful = _Engine(engine.package)
        refs = engine.rules.scene_refs
        return {one: _judge(checked, engine, forgetful, names, walk, one)
                for one in invariants(checked, engine.rules.node_ids)
                if one not in walk.broken and not (known is not None and known(one))
                and not (one.node and not walk.unseen_in(refs[one.node]))}
