"""The rules context: what the effect interpreter and GEL read and change in a session.

``RulesContext`` is the protocol the plan names (section 4.3): ``get`` a
declared value, ``roll`` dice, make a ``check``, ``apply`` effects and
``direct`` the narrator. ``LiveContext`` is the implementation for a session being
played. The walker and the replay of the plan's later steps are two more
implementations of the same protocol.

``RuleBook`` is what a context shares for one package: the state store, the
declarations every expression is checked against, the language package's
words and the checked expressions and templates, each checked once.

A ``LiveContext`` is also the GEL ``World``: ``flag.``, ``counter.``,
``scene.id``, ``scene.player_turns`` (the player turns in the current scene,
as format 1 counts them), ``party``, ``speaker`` and ``actor`` (the player
character who spoke, or ``none``), ``addressee`` (the cast member the line
talks to, or ``none``; decision 32), and ``check.odds_permille`` and ``check.band`` inside a check's
outcomes: the chance the check had before its draw and the ruleset's band
for it (decision 33). ``mode.active`` says whether an encounter is being
played; what the encounter holds, such as ``current``, ``enemies`` and an
actor's hit points, is read by the ruleset's rules and modes and an item's
actions alone (``galdr.pkg.expressions``). A flag that nothing has set and a field of nobody, such
as ``speaker.name`` before anyone has spoken, raise an ``ExprError`` with the
code ``expr.unset``; ``holds`` treats it as a condition that does not hold, as
format 1 does. ``memory.`` comes with the save files (step
7.2) and raises until then, and so do the world functions other than
``visited`` and, in a rule, ``mod``, ``has``, ``distance``, ``engaged_with``
and ``zone`` (``galdr.rules.spatial``).

Checks are resolved by ``galdr.rules.checks.resolve_check`` under the
game's ruleset, with dice from the port ``game.yaml``'s ``dice`` names. The
proficiencies of whoever rolls and the conditions of everyone in the roll
(``galdr.rules.conditions``) are added up here first.

What a run of effects does that is not a state change is collected in
``TurnOutput``: the reported changes, the written lines to say, what the
narrator is told, the guard events of a line whose player text broke a
guard, the scene a ``goto`` names, the encounter a ``start`` begins, the
dice rolled for anything but a scene's check, the player text variables
written, and what the rules decided in an encounter, in words the narrator
is given.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from galdr.core.nodes import EffectEvent
from galdr.core.state import GameState
from galdr.expr.dice_grammar import Dice
from galdr.expr.evaluator import Value, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.templates import (
    CheckedHole,
    CheckedTemplate,
    TemplateWords,
    check_template,
    render,
)
from galdr.expr.typecheck import (
    BOOL,
    INT,
    Checked,
    Decl,
    GelType,
    Scope,
    Sink,
    TExpr,
    TField,
    TVar,
    check_assignment,
    check_expression,
)
from galdr.guardrails.filter import ContentFilter
from galdr.pkg.expressions import (
    IN_ENCOUNTER,
    PARAM_TYPES,
    RULE,
    SELF,
    SURPRISED,
    Local,
    Param,
    as_compiled,
    declarations,
    local_scope,
    mode_declarations,
    with_combatants,
    with_zones,
)
from galdr.pkg.schemas import (
    Check,
    CheckArgs,
    CombatNarration,
    EncounterAction,
    Item,
    Proficiencies,
    Slot,
    TacticTable,
    Zone,
)
from galdr.rules import announcer
from galdr.rules.actors import Creatures, hp_band, target_actor
from galdr.rules.checks import CheckError, CheckResult, Roller, resolve_check
from galdr.rules.conditions import RollSum, armour, has, roll_sum
from galdr.rules.rng import DiceMode, Rng, session_rng
from galdr.rules.rulesets import Ruleset, game_ruleset
from galdr.rules.spatial import distance, engaged_with
from galdr.rules.store import UNSET, WEIGHT_PREFIX, StateStore

if TYPE_CHECKING:
    from galdr.core.state import EncounterState
    from galdr.pkg.compiler import CompiledPackage
    from galdr.pkg.lang import Lang
    from galdr.pkg.schemas import Effect, EncounterFile, SceneFile

__all__ = [
    "Frame",
    "LiveContext",
    "Rolled",
    "RuleBook",
    "RulesContext",
    "SpokenLine",
    "TurnOutput",
]


@dataclass(frozen=True)
class SpokenLine:
    """A written line a ``line`` effect says.

    Attributes:
        cast: The cast member who says it.
        text: The words, rendered, or the fallback variant.
        history: The words as the dialog history holds them, with its
            marker in place of a player's words.
        player_text: The words insert player text.
        template: The line as the scene writes it, before its holes are
            filled; the prover counts which lines were said.
        announced: The key of a line the announcer says, which has no
            ``cast``; empty for a ``line`` effect's.
        last: Said when the turn has been told.
        cue: A sound in the line's place, which then has no words; empty
            for a line.
        outcome: What a creature's written line tells of, as its stat block's
            ``lines`` name it; empty for any other line.
        number: Which of the turn's lines it is, the first being 0. A line
            keeps it wherever in the turn it is said.
    """

    cast: str
    text: str
    history: str
    player_text: bool = False
    template: str = ""
    announced: str = ""
    last: bool = False
    cue: str = ""
    outcome: str = ""
    number: int = 0


@dataclass(frozen=True)
class Rolled:
    """Dice rolled for anything but a scene's check.

    Attributes:
        name: What they were for: the name of a ``roll`` or of a check in a
            rule, or ``turn_order``.
        sides: How many sides each die has.
        faces: The faces, in order.
    """

    name: str
    sides: int
    faces: tuple[int, ...]
    source: Literal["rng", "declared"] = "rng"


@dataclass(frozen=True)
class OwnPart:
    """How far a turn had come when somebody no player plays, or a round's clock, took over.

    Attributes:
        facts: How many facts the narrator had been given.
        directions: How many ``direct`` effects had run.
        line: The number of the next line.
        dead: Whether anybody in the encounter was beyond healing.
        state: The session as it was then.
    """

    facts: int
    directions: int
    line: int
    dead: bool
    state: GameState


@dataclass
class TurnOutput:
    """What a run of effects leaves besides state changes.

    Attributes:
        events: The state changes as data, in order.
        lines: The written lines to say, in order.
        closing: Those of the exit an encounter ended by, said after what ended it is told.
        guards: A ``(kind, line)`` for each line whose player text broke a
            guard; its fallback was said instead.
        goto: The scene the last ``goto`` named, or the one an encounter's exit leads to; or None.
        start: The encounter a ``start`` named, which begins when the effects have run.
        left: The encounter that ended and the exit it left by, or None.
        leaving: The exit an ``exit`` effect names, which the encounter ends
            by once the effects beside it have run; or None.
        dead: Whether anybody in the encounter is beyond healing when its
            turn is over; None outside an encounter.
        stood: How each player character was as the encounter ended: the hit
            points, and the conditions that last.
        rounds: The rounds that began, each with its encounter.
        called: The ruleset's rules that ran, by name, in order.
        rolls: The dice rolled for anything but a scene's check, in order.
        directions: What ``direct`` effects told the narrator, in order.
        facts: What the rules decided in an encounter, in the language
            package's words and without numbers, for the narrator; in order.
        kept: The player text variables ``keep_line`` wrote, in order.
        shown: Who made the last roll somebody at the table made, and the
            roll, for a player who asks the announcer for its numbers.
        checks: The checks made inside the effects.
        saved: A ``save`` ran: the turn reached a checkpoint.
        own: Where the player's part of a turn in an encounter ended, in a
            game that tells the two parts apart; None before that.
        ordered: Which of the facts came of a standing order, each from its
            first to the one after its last.
    """

    events: list[EffectEvent] = field(default_factory=list)
    lines: list[SpokenLine] = field(default_factory=list)
    closing: list[SpokenLine] = field(default_factory=list)
    guards: list[tuple[str, str]] = field(default_factory=list)
    goto: str | None = None
    start: str | None = None
    left: tuple[str, str] | None = None
    leaving: str | None = None
    dead: bool | None = None
    stood: dict[str, tuple[int, tuple[str, ...]]] = field(default_factory=dict)
    rounds: list[tuple[str, int]] = field(default_factory=list)
    called: list[str] = field(default_factory=list)
    rolls: list[Rolled] = field(default_factory=list)
    directions: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    shown: tuple[str, CheckResult] | None = None
    checks: list[CheckResult] = field(default_factory=list)
    saved: bool = False
    own: OwnPart | None = None
    ordered: list[tuple[int, int]] = field(default_factory=list)

    def say(self, line: SpokenLine) -> None:
        """Add a line to the lines, with its number."""
        self.lines.append(replace(line, number=len(self.lines) + len(self.closing)))

    def announce(self, key: str, text: str, *, last: bool = False) -> None:
        """Add a line the announcer says to the lines."""
        self.say(SpokenLine(cast="", text=text, history="", announced=key, last=last))

    def come_of(self, outcome: str, cast: str, text: str, template: str) -> None:
        """Add what a creature's stat block has written for an outcome to the lines."""
        self.say(SpokenLine(cast=cast, text=text, history=text, template=template, outcome=outcome))

    def sound(self, cue: str, *, last: bool = False) -> None:
        """Add a sound to the lines, in the place it is heard."""
        self.say(SpokenLine(cast="", text="", history="", cue=cue, last=last))

    @property
    def said(self) -> list[SpokenLine]:
        """Every line so far, in the order it was said."""
        return sorted([*self.lines, *self.closing], key=lambda line: line.number)


@dataclass(frozen=True)
class Frame:
    """Where in a rule an effect runs.

    Attributes:
        place: ``state``, ``action``, ``outcome``, ``rule`` or ``mode``: the names it reads.
        locals_: The names bound before it, for the type check.
        names: Their values.
    """

    place: str
    locals_: tuple[Local, ...] = ()
    names: Mapping[str, Value] = field(default_factory=dict)

    def bind(self, local: Local, value: Value) -> Frame:
        """The frame with one more bound name."""
        name = local if isinstance(local, str) else local[0]
        return Frame(self.place, (*self.locals_, local), {**self.names, name: value})

    def kind(self, name: str) -> str:
        """What a bound name holds the id of, such as ``actor`` or ``item``."""
        return next(local[1].type.name for local in self.locals_
                    if not isinstance(local, str) and local[0] == name)


class RulesContext(Protocol):
    """What rules read and change in a session (plan, section 4.3)."""

    def get(self, name: str) -> Any:
        """The value of a declared variable."""
        ...

    def roll(self, dice: Dice, key: str) -> tuple[int, list[int]]:
        """Roll dice for a named purpose: the total and the faces."""
        ...

    def check(self, args: CheckArgs | Check, frame: Frame) -> CheckResult:
        """Make a check."""
        ...

    def apply(self, effects: Sequence[Effect], frame: Frame) -> None:
        """Run effects."""
        ...

    def direct(self, text: str) -> None:
        """Add direction for the narrator this turn."""
        ...


def _speakers_name(tree: TExpr) -> bool:
    """Whether an expression is the name of whoever speaks, and nothing else."""
    return isinstance(tree, TField) and tree.name == "name" and isinstance(tree.obj, TVar) \
        and tree.obj.path in ("speaker", "actor")


def _key(locals_: tuple[Local, ...]) -> tuple[object, ...]:
    return tuple(n if isinstance(n, str) else (n[0], n[1].model_dump_json()) for n in locals_)


class NotThereError(ExprError):
    """Something reads or names a combatant who is not in the encounter being played.

    A condition that does so does not hold, as with a value that is not set,
    and an effect that does so does nothing.
    """

    def __init__(self, ident: str) -> None:
        super().__init__("expr.unset", f"{ident} is not in this encounter.")


class RuleBook:
    """What every context of one package shares.

    Args:
        compiled: The compiled package.
        lang: The language package the game is played in.
        ruleset: The game's ruleset; the one ``game.yaml`` names when None.

    Attributes:
        dice: Gives the port a session's dice come from: ``session_rng``, the
            session's own seed. Only the prover and the tests put another
            here, to force the faces; nothing a game is played with can.
    """

    def __init__(self, compiled: CompiledPackage, lang: Lang,
                 ruleset: Ruleset | None = None) -> None:
        self.compiled = compiled
        self.lang = lang
        self.ruleset = ruleset or game_ruleset(compiled)
        self.store = StateStore(compiled.state, compiled.party, self.ruleset.abilities)
        self.options = dict(compiled.game.ruleset.options)
        self.decls = with_zones(declarations(
            compiled.state, compiled.party, compiled.cast, list(compiled.scenes), {}, self.ruleset,
        ), [zone for one in (compiled.encounters or {}).values() for zone in one.zones or ()])
        self.items: Mapping[str, Item] = {
            ident: item.model_copy(update={"actions": [as_compiled(one) for one in item.actions]})
            for ident, item in (compiled.items or {}).items()}
        self.extra_actions: Mapping[str, list[EncounterAction]] = {
            ident: [as_compiled(one) for one in encounter.extra_actions or ()]
            for ident, encounter in (compiled.encounters or {}).items()}
        self.mode_decls = with_combatants(mode_declarations(self.decls, self.ruleset, self.items),
                                          (compiled.encounters or {}).values())
        self.tactics: Mapping[str, TacticTable] = {
            **self.ruleset.tactics, **(compiled.tactics or {})}
        self.stand_ins: Mapping[str, TacticTable] = {
            actor: self.tactics[pc.tactics] for actor, pc in (
                compiled.party.pcs if compiled.party is not None else {}).items()
            if pc.tactics is not None}
        self.creatures = Creatures(compiled)
        self.words: TemplateWords = lang.words
        self.announcer = compiled.game.announcer
        self.written_fights = False
        system = compiled.voices.system
        self.cues = frozenset((system.cues if system is not None else None) or ())
        self.dice: Callable[[GameState, DiceMode], Rng] = session_rng
        self._expressions: dict[tuple[object, ...], Checked] = {}
        self._assignments: dict[tuple[object, ...], Checked] = {}
        self._templates: dict[tuple[object, ...], CheckedTemplate] = {}

    @property
    def narration(self) -> CombatNarration | None:
        """How the game's encounters are told; None for one reply to a whole turn.

        A runtime profile's ``written_fights`` puts written lines in the place of what the game
        asks for, in a game that says how its encounters are told and has an announcer.
        """
        own = self.compiled.game.narration
        if own is not None and self.written_fights and self.announcer is not None:
            return CombatNarration(combat="written")
        return own

    def scope(self, frame: Frame) -> Scope:
        """The names an expression reads where it stands."""
        decls = self.mode_decls if frame.place in IN_ENCOUNTER else self.decls
        return local_scope(decls, frame.place, frame.locals_)

    def expression(self, source: str, frame: Frame, expected: GelType | None) -> Checked:
        """An expression checked for where it stands, checked once."""
        key = (source, frame.place, _key(frame.locals_), expected)
        checked = self._expressions.get(key)
        if checked is None:
            checked = check_expression(source, self.scope(frame), expected, Sink.BRANCH)
            self._expressions[key] = checked
        return checked

    def assignment(self, target: str, source: str, frame: Frame) -> Checked:
        """A value for a declared variable checked for where it stands, checked once."""
        key = (target, source, frame.place, _key(frame.locals_))
        checked = self._assignments.get(key)
        if checked is None:
            checked = check_assignment(target, self.decls.variables[target], source,
                                       self.scope(frame))
            self._assignments[key] = checked
        return checked

    def template(self, text: str, frame: Frame, spoken: bool = True) -> CheckedTemplate:
        """A template checked for where it stands, checked once.

        Args:
            text: The template.
            frame: Where it stands.
            spoken: A written line a listener hears; otherwise a direction
                the model reads.
        """
        key = (text, frame.place, _key(frame.locals_), spoken)
        template = self._templates.get(key)
        if template is None:
            sink = Sink.SPOKEN if spoken else Sink.MODEL
            template = check_template(text, self.scope(frame), sink, self.words)
            self._templates[key] = template
        return template

    @staticmethod
    def item_decl(checked: Checked) -> Decl:
        """The declaration of one item of a list, with the list's marks."""
        assert checked.type.of is not None
        return Decl(type=checked.type.of, secret=checked.secret,
                    player_text=checked.player_text)

    def guard(self, scene: SceneFile) -> ContentFilter:
        """The safety floor and the scene's forbidden topics, for a line with player text."""
        pack = self.lang.pack
        return ContentFilter(pack.guards.safety_floor_stems, scene.forbidden_topics, pack.matcher)

    def encounter(self, ident: str) -> EncounterFile:
        """An encounter of the package."""
        return (self.compiled.encounters or {})[ident]

    def zones(self, ident: str) -> Mapping[str, Zone]:
        """The zones of an encounter; none when everyone in it is in one place."""
        return self.encounter(ident).zones or {}

    def weapon(self, items: Sequence[str]) -> str | None:
        """The first melee weapon among what someone carries, or None."""
        return next((one for one in items
                     if self.items[one].kind == "weapon" and not self.items[one].ranged), None)

    def reach(self, ident: str) -> int:
        """How many steps a weapon reaches: its own range band, or that of its kind."""
        item, info = self.items[ident], self.ruleset.info
        if item.kind != "weapon" or info.weapon_range is None:
            raise ExprError("expr.unset", f"{ident} has no reach.")
        band = item.range or (info.weapon_range.ranged if item.ranged else info.weapon_range.melee)
        return info.range_bands[band]

    def proficiencies(self, pc_id: str) -> Proficiencies:
        """What a player character is proficient in: its role's proficiencies."""
        party = self.compiled.party
        pc = party.pcs.get(pc_id) if party is not None else None
        if party is None or pc is None or pc.role is None:
            return Proficiencies()
        return party.roles[pc.role].proficiencies

    def actor_name(self, ident: str | None) -> str:
        """A player character's name, or ``none``."""
        party = self.compiled.party
        if ident is None or party is None or ident not in party.pcs:
            return "none"
        return party.pcs[ident].name


@dataclass
class LiveContext:
    """The rules context of a session being played.

    Attributes:
        book: The package's rule book.
        state: The session.
        scene_ref: The scene being played, as ``evening/scene``.
        speaker: The player character who spoke, or None.
        addressee: The cast member the line talks to, or None (decision 32).
        line: The words that triggered the action, as heard.
        output: What the effects leave besides state changes.
        odds_permille: The chance of the check whose outcomes run, in
            thousandths; None outside a check's outcomes.
        band: That check's odds band, by id; None outside its outcomes.
        named: The latest result of each named check in a rule, by its name.
        current: The combatant ``current`` names while the turn order is
            made; otherwise the one whose turn it is.
        facing: The one whose enemies ``enemies`` names while it acts by its
            tactics table; otherwise those on the side against the party.
        between: Whether an encounter's clock runs, between two turns.
        desk: What the announcer knows of the action a player takes; None
            for effects no player's action runs.
        ordered: Whether a standing order is being carried out.
        run: The effect interpreter; ``galdr.rules.effects.run``.
    """

    book: RuleBook
    state: GameState
    scene_ref: str
    run: Callable[[Sequence[Effect], LiveContext, Frame], None]
    speaker: str | None = None
    line: str = ""
    addressee: str | None = None
    output: TurnOutput = field(default_factory=TurnOutput)
    odds_permille: int | None = None
    band: str | None = None
    current: str | None = None
    facing: str | None = None
    between: bool = False
    desk: announcer.Desk | None = None
    ordered: bool = False
    named: dict[str, CheckResult] = field(default_factory=dict)

    @property
    def narration(self) -> CombatNarration | None:
        """How the encounter is told: for a player's action as it was when the turn began."""
        return self.desk.narration if self.desk is not None else self.book.narration

    @property
    def scene(self) -> SceneFile:
        """The scene being played."""
        return self.book.compiled.scenes[self.scene_ref]

    # World

    def value(self, path: str) -> Value:
        """A declared variable or a context name, as GEL reads it.

        An ability weight belongs to the player character who spoke, so it
        has no value while a party of several has no speaker.
        """
        namespace = path.partition(".")[0]
        if namespace in ("flag", "counter"):
            if self.speaker is None and len(self.state.party) > 1 \
                    and path.startswith(f"counter.{WEIGHT_PREFIX}"):
                raise ExprError("expr.unset", f"{path} has no value yet: nobody has spoken.")
            value = self.book.store.read(self.state, path, self.speaker)
            if value is UNSET:
                raise ExprError("expr.unset", f"{path} has no value yet: nothing has set it.")
            return value
        if path == "scene.id":
            return self.scene_ref
        if path == "scene.player_turns":
            return self.state.turns_in_node
        if path == "party":
            return self.book.store.actors
        if path in ("speaker", "actor"):
            return self.speaker
        if path == "addressee":
            return self.addressee
        if path == "mode.active":
            return self.state.mode is not None
        if self.state.mode is not None and (
                path in ("current", "combatants", "enemies", "order", "zones", "mode.round")
                or namespace == "encounter"):
            return self._encounter_value(self.state.mode, path)
        if path.startswith("ruleset."):
            return self.book.ruleset.option(self.book.options, path.removeprefix("ruleset."))
        if path == "check.odds_permille" and self.odds_permille is not None:
            return self.odds_permille
        if path == "check.band" and self.band is not None:
            return self.band
        raise ExprError("expr.value", f"{path} cannot be read in play yet.")

    def field(self, kind: str, ident: str, name: str) -> Value:
        """A field of an actor, a cast member or an item; most are read in a mode alone."""
        compiled = self.book.compiled
        if name == "name" and kind == "actor" and compiled.party and ident in compiled.party.pcs:
            return compiled.party.pcs[ident].name
        if name == "name" and kind == "cast" and ident in compiled.cast.members:
            return compiled.cast.members[ident].name
        if kind == "actor":
            return self._actor_field(ident, name)
        if kind == "item" and name == "reach":
            return self.book.reach(ident)
        if kind == "item":
            value = getattr(self.book.items[ident], name)
            if value is None:
                raise ExprError("expr.unset", f"{ident} has no {name}.")
            return value
        raise ExprError("expr.value", f"the {kind} {ident} has no {name} in play yet.")

    def _encounter_value(self, fight: EncounterState, path: str) -> Value:
        """What a rule or a mode reads of the encounter being played."""
        if path == "current":
            return self.current if self.current is not None else fight.order[fight.turn]
        if path == "mode.round":
            return fight.round
        if path == "encounter.max_rounds":
            return self.book.encounter(fight.id).max_rounds
        if path == "order":  # from the one whose turn it is
            return (*fight.order[fight.turn:], *fight.order[:fight.turn])
        if path == "zones":
            return tuple(self.book.zones(fight.id))
        if path.startswith(SURPRISED):
            return path.removeprefix(SURPRISED) in fight.surprised
        own = "party" if self.facing is None else fight.combatants[self.facing].side
        return tuple(ident for ident, combatant in fight.combatants.items()
                     if path == "combatants" or combatant.side != own)

    def _actor_field(self, ident: str, name: str) -> Value:
        """A field of a player character or a creature, as a rule or a mode reads it."""
        state, creatures = self.state, self.book.creatures
        if name == "name" and creatures.absent(state, ident):
            return creatures.name(state, ident)
        self.there(ident)
        pc = state.party.get(ident)
        if name == "is_pc":
            return pc is not None
        if name == "away":
            return ident in state.away
        if name in self.book.ruleset.info.actor.fields:
            return self.mark(ident, name)
        combatant = state.mode.combatants.get(ident) if state.mode is not None else None
        if name == "side" and combatant is not None:
            return combatant.side
        if name == "initiative" and combatant is not None and combatant.initiative is not None:
            return combatant.initiative
        if name in ("death_s", "death_f") and combatant is not None:
            return combatant.death_s if name == "death_s" else combatant.death_f
        if name == "budget" and combatant is not None:
            return {part: combatant.budget.get(part, 0)
                    for part in self.book.ruleset.info.actor.budget}
        if name == "level":
            return self.level(ident)
        if name == "numbers":
            return {number: value for number in self.book.ruleset.numbers
                    if (value := self.number_now(ident, number)) is not None}
        if name == "ac":
            return self._armour_class(ident)
        if name == "hp_band":
            hp, most = self._actor_field(ident, "hp"), self._actor_field(ident, "hp_max")
            assert isinstance(hp, int) and isinstance(most, int)
            return hp_band(hp, most)
        if pc is not None:
            listed = self.book.compiled.party.pcs.get(ident) if self.book.compiled.party else None
            known: dict[str, Value] = {
                "name": pc.name, "hp": pc.hp, "hp_max": pc.max_hp,
                "items": tuple(listed.items) if listed is not None else (), "multiattack": (),
                "immune": (), "resist": (), "vulnerable": (),
            }
            if name == "reaction_weapon":
                return self.book.weapon(listed.items) if listed is not None else None
        else:
            block = creatures.block(state, ident)
            known = {} if block is None else {
                "name": creatures.name(state, ident), "hp": creatures.hp(state, ident),
                "hp_max": block.hp.fixed, "init_fixed": block.initiative.fixed,
                "items": tuple(block.items), "multiattack": tuple(block.multiattack),
                "immune": tuple(block.immune),
                "resist": tuple(block.resist), "vulnerable": tuple(block.vulnerable),
                "reaction_weapon": block.reaction_weapon or self.book.weapon(block.items),
            }
        if name in known:
            return known[name]
        raise ExprError("expr.unset", f"{ident} has no {name}.")

    def there(self, ident: str) -> None:
        """Stop at a combatant whose ``when`` did not hold as the encounter began.

        Raises:
            NotThereError: The encounter lists them, and they are not in it.
        """
        if self.book.creatures.absent(self.state, ident):
            raise NotThereError(ident)

    def _armour_class(self, ident: str) -> int:
        """An actor's armour class: its file's or the ruleset's, with what its conditions add."""
        return max(0, self._armour(ident) + armour(self.book.ruleset, self.state, ident))

    def _armour(self, ident: str) -> int:
        """What an actor's file gives as its armour class, else the ruleset for someone without."""
        party, block = self.book.compiled.party, self.book.creatures.block(self.state, ident)
        own = block if block is not None else party.pcs.get(ident) if party is not None else None
        if own is not None and own.ac is not None:
            return own.ac
        bare = self.book.ruleset.info.actor.unarmoured
        if bare is None:
            raise ExprError("expr.unset", f"{ident} has no ac.")
        return bare.base + self.book.ruleset.modifier(self._scores(ident), bare.ability)

    def mark(self, ident: str, name: str) -> bool:
        """One of the ruleset's yes or no fields: a player character's, else the default."""
        pc, default = self.state.party.get(ident), self.book.ruleset.info.actor.fields[name].default
        return default if pc is None else pc.marks.get(name, default)

    def set_mark(self, ident: str, name: str, value: bool) -> None:
        """Set a yes or no field of a player character.

        Nobody else has any. A client hears of the one that is spent for
        advantage; the narrator is told nothing.
        """
        pc = self.state.party.get(ident)
        if pc is None or self.mark(ident, name) == value:
            return
        pc.marks[name] = value
        if name == self.book.ruleset.info.actor.spent_for_advantage:
            self.output.events.append(EffectEvent(
                kind="inspiration_gained" if value else "inspiration_spent",
                slots={"name": pc.name}))

    def level(self, ident: str) -> int:
        """A player character's level: what it has been raised to, else its file's; 1 for others."""
        pc, party = self.state.party.get(ident), self.book.compiled.party
        if pc is not None and pc.level is not None:
            return pc.level
        return 1 if pc is None or party is None else party.level

    def number(self, ident: str, name: str) -> int:
        """Someone's number of the game's own: what it has come to, else what it began with."""
        kept = self.kept_numbers(ident, name).get(name)
        return self.number_start(ident, name) if kept is None \
            else self.number_within(ident, name, kept)

    def number_now(self, ident: str, name: str) -> int | None:
        """Someone's number as the session stands; None for one nobody keeps now.

        Outside an encounter only a player character's lasting number is kept.
        """
        fight = self.state.mode
        kept = ident in self.state.party and self.book.ruleset.numbers[name].lasting
        there = kept or fight is not None and ident in fight.combatants
        return self.number(ident, name) if there else None

    def number_start(self, ident: str, name: str) -> int:
        """What someone begins with of a number: what its file says, else the number's start."""
        spec, party = self.book.ruleset.numbers[name], self.book.compiled.party
        block = self.book.creatures.block(self.state, ident)
        own = block if block is not None else party.pcs.get(ident) if party is not None else None
        begins = (own.numbers or {}).get(name, spec.start) if own is not None else spec.start
        if isinstance(begins, str):
            begins = self.evaluate(begins, Frame(RULE).bind(SELF, ident), INT)
        assert isinstance(begins, int)
        return max(spec.min, begins if not isinstance(spec.max, int) else min(begins, spec.max))

    def number_within(self, ident: str, name: str, value: int) -> int:
        """A value for someone's number, kept within the number's limits."""
        spec = self.book.ruleset.numbers[name]
        most = self.number_start(ident, name) if spec.max == "start" else spec.max
        return max(spec.min, value if most is None else min(value, int(most)))

    def kept_numbers(self, ident: str, name: str) -> dict[str, int]:
        """Where someone's number is kept once it has changed: with a player character if it lasts."""
        if ident in self.state.party and self.book.ruleset.numbers[name].lasting:
            return self.state.party[ident].numbers
        assert self.state.mode is not None
        return self.state.mode.combatants[ident].numbers

    def _scores(self, ident: str) -> dict[str, int]:
        """The ability scores of a player character or a creature."""
        pc = self.state.party.get(ident)
        if pc is not None:
            return pc.stats
        block = self.book.creatures.block(self.state, ident)
        if block is None:
            raise ExprError("expr.unset", f"{ident} has no ability scores.")
        return block.abilities

    def charges(self, ident: str, item: str) -> int:
        """The charges left in a device a player character carries; 0 for one without any."""
        spec = self.book.items[item].charges
        pc = self.state.party.get(ident)
        if spec is None or pc is None:
            return 0
        # A saved value may be over the most the item holds after an update.
        return min(pc.charges.get(item, spec.max if spec.start is None else spec.start), spec.max)

    def call(self, func: str, args: tuple[Value, ...]) -> Value:
        """A function that reads the session; ``PLAYED`` (expressions.py) names those played.

        Asked of nobody, such as an actor flag nobody has set, it has no value.
        """
        if None in args:
            raise ExprError("expr.unset", f"{func} was asked of none.")
        if func == "visited" and len(args) == 1 and isinstance(args[0], str):
            place = self.state.world.locations.get(args[0].rpartition("/")[2])
            return place is not None and place.visited
        for arg in args:
            if isinstance(arg, str):
                self.there(arg)
        if func == "mod" and len(args) == 2 and isinstance(args[0], str) \
                and isinstance(args[1], str):
            return self.book.ruleset.modifier(self._scores(args[0]), args[1])
        if func == "has" and len(args) == 2 and isinstance(args[0], str) \
                and isinstance(args[1], str):
            return has(self.book.ruleset, self.state, args[0], args[1])
        fight = self.state.mode
        if fight is not None and all(isinstance(arg, str) for arg in args):
            named = [str(arg) for arg in args]
            if not set(named) <= {*fight.combatants, *self.book.zones(fight.id)}:
                raise ExprError("expr.unset", f"{func} was asked of someone who is not there.")
            if func == "distance":
                return distance(self.book.zones(fight.id), fight, *named)
            if func == "engaged_with":
                return engaged_with(fight, *named)
            if func == "zone":
                # Without zones everyone stands in the same one, which has no id.
                return fight.combatants[named[0]].zone or ""
        raise ExprError("expr.value", f"the function {func} cannot be played yet.")

    # Expressions

    def evaluate(self, source: str, frame: Frame, expected: GelType | None = None) -> Value:
        """Evaluate an expression where it stands."""
        checked = self.book.expression(source, frame, expected)
        return evaluate(checked.tree, self, frame.names)

    def each(self, source: str, frame: Frame) -> tuple[Decl, tuple[Value, ...]]:
        """What a list holds, and what one of it is; a list with no value holds nothing."""
        checked = self.book.expression(source, frame, None)
        try:
            over = evaluate(checked.tree, self, frame.names)
        except ExprError as exc:
            if exc.code != "expr.unset":
                raise
            over = ()
        assert isinstance(over, tuple)
        return self.book.item_decl(checked), over

    def slot_ways(self, slots: Mapping[str, Slot],
                  frame: Frame) -> list[tuple[dict[str, str], Frame]]:
        """Every combination of what an action's slots go over, with the frame that holds it."""
        found: list[tuple[dict[str, str], Frame]] = [({}, frame)]
        for name, slot in slots.items():
            longer = []
            for held, at in found:
                decl, over = self.each(slot.from_, at)
                local = Param(name, decl)
                for value in dict.fromkeys(map(str, over)):
                    bound = at.bind(local, value)
                    if self.holds(slot.where, bound):
                        longer.append(({**held, name: value}, bound))
            found = longer
        return found

    def holds(self, source: str | None, frame: Frame) -> bool:
        """Whether a condition holds; no condition holds, and an unset flag does not."""
        if source is None:
            return True
        try:
            return self.evaluate(source, frame, BOOL) is True
        except ExprError as exc:
            if exc.code == "expr.unset":
                return False
            raise

    # RulesContext

    def get(self, name: str) -> Any:
        """The value of a declared variable, or ``UNSET``."""
        return self.book.store.read(self.state, name, self.speaker)

    def port(self) -> Rng:
        """Where the turn's dice come from, counted when an announcer reads its rolls back."""
        port = self.book.dice(self.state, self.book.compiled.game.dice)
        return announcer.Counted(port, self.desk) if self.desk is not None else port

    def roll(self, dice: Dice, key: str) -> tuple[int, list[int]]:
        """Roll dice through the game's random number port; ``key`` names the purpose.

        The port keys a draw by its index in the session; the name is for
        the journal.
        """
        rng = self.port()
        faces = [rng.draw(dice.sides) for _ in range(dice.count)]
        self.output.rolls.append(Rolled(key, dice.sides, tuple(faces)))
        return dice.total(faces), faces

    def check(self, args: CheckArgs | Check, frame: Frame) -> CheckResult:
        """Resolve a check under the game's ruleset.

        Args:
            args: The check, as an action or an effect writes it.
            frame: Where it stands.

        Returns:
            The result, which ``output.checks`` also keeps.
        """
        if isinstance(args, CheckArgs) and args.name is not None:
            return self._named_check(args, frame)
        roller, terms = self.terms(args, frame)
        assert args.ability is not None
        terms["advantage"] |= self.read_back(args, roller, terms)
        declared = announcer.ask_die(
            self, args.use, args.ability, self.acting(), roller,
            advantage=terms["advantage"], disadvantage=terms["disadvantage"])
        result = resolve_check(self.book.ruleset, args.use, args.ability, [roller], self.port(),
                               declared=declared, **terms)
        self.output.checks.append(result)
        self.verdict(result)
        return result

    def read_back(self, args: CheckArgs | Check, roller: Roller, terms: Mapping[str, Any]) -> bool:
        """Have the announcer say what a scene's check is, before its die is drawn.

        Returns:
            The player spends what gives the roll advantage (``announcer.read_back``).
        """
        return announcer.read_back(self, args.use, args.ability, self.acting(), roller, **terms)

    def verdict(self, result: CheckResult) -> None:
        """Have the announcer say how a scene's check went."""
        announcer.show_dice(self, self.acting(), result)
        announcer.say(self, "made" if result.success else "failed")

    def _named_check(self, args: CheckArgs, frame: Frame) -> CheckResult:
        """Resolve a check in a rule: ``by`` rolls, against a difficulty or a target's armour."""
        book = self.book
        kind = book.ruleset.kind(args.use)
        assert args.name is not None and args.by is not None
        by = self.evaluate(args.by, frame, PARAM_TYPES["actor"])
        target = self.evaluate(args.target, frame, PARAM_TYPES["actor"]) \
            if args.target is not None else None
        held = self.evaluate(args.weapon, frame, PARAM_TYPES["item"]) \
            if args.weapon is not None else None
        assert isinstance(by, str) and not isinstance(target, int)
        weapon = book.items[str(held)] if held is not None else None
        if weapon is not None and weapon.kind != "weapon":
            raise CheckError(f"{weapon.name} is no weapon")
        ability = weapon.ability if weapon is not None else args.ability
        aimed = str(target) if target is not None else None
        roller, total = self.roller(by, args.use, ability, args.skill, aimed, weapon)
        if args.plus is not None:
            plus = self.evaluate(args.plus, frame, INT) if isinstance(args.plus, str) else args.plus
            assert isinstance(plus, int)
            roller = roller.model_copy(update={"plus": roller.plus + plus})
        terms = {
            "skill": args.skill,
            "dc": self._armour_class(aimed) if kind.versus == "ac" and aimed else args.dc,
            "advantage": total.advantage or self._given(args.advantage_when, frame),
            "disadvantage": total.disadvantage or self._given(args.disadvantage_when, frame),
            "options": book.options,
        }
        terms["advantage"] |= announcer.read_back(
            self, args.use, ability, by, roller, target=aimed,
            weapon=str(held) if held is not None else None, name=args.name, **terms)
        declared = announcer.ask_die(
            self, args.use, ability, by, roller, target=aimed, name=args.name,
            advantage=terms["advantage"], disadvantage=terms["disadvantage"])
        result = resolve_check(book.ruleset, args.use, ability, [roller], self.port(),
                               crits=total.crits, declared=declared, **terms)
        announcer.show_dice(self, by, result)
        self.output.checks.append(result)
        self.output.rolls.append(Rolled(args.name, book.ruleset.checks.die, tuple(result.faces),
                                        "rng" if declared is None else "declared"))
        self.named[args.name] = result
        return result

    def roller(self, ident: str, use: str, ability: str | None, skill: str | None = None,
               target: str | None = None, weapon: Item | None = None) -> tuple[Roller, RollSum]:
        """Who rolls a check: the score, the proficiency and what conditions do.

        Args:
            ident: The player character or creature.
            use: The check kind.
            ability: The ability it adds; None for a kind without one.
            skill: The skill, if any.
            target: Whom an attack roll is made against.
            weapon: The weapon it is made with.

        Returns:
            The roller, with what the conditions and the weapon add, and the conditions'
            advantage, disadvantage and critical hits.
        """
        book, state = self.book, self.state
        block = None if ident in state.party else book.creatures.block(state, ident)
        known = book.proficiencies(ident) if block is None else block.proficiencies
        proficient = {
            "skill": skill in known.skills, "save": ability in known.saves,
            "weapon": weapon is not None and weapon.category in known.weapons, "none": False,
        }[book.ruleset.kind(use).proficiency]
        fight = state.mode.combatants if state.mode is not None else {}
        # A shot at someone in melee with the shooter is made from as near as a blow,
        # and a blow that reaches into the next zone from as far as a shot.
        away = False
        if weapon is not None and target is not None and state.mode is not None:
            away = not engaged_with(state.mode, ident, target) and (
                weapon.ranged or distance(book.zones(state.mode.id), state.mode, ident, target) > 0)
        total = roll_sum(
            book.ruleset, state, ident, use, ability=ability, target=target,
            ranged=away,
            standing={one for one in fight if self._actor_field(one, "hp")},
        )
        return Roller(
            score=0 if ability is None else book.ruleset.score(self._scores(ident), ability),
            proficient=proficient, level=self.level(ident),
            bonus=block.proficiency_bonus if block is not None else None,
            penalty=total.penalty, fails=total.fails,
            plus=total.bonus + ((weapon.attack_bonus or 0) if weapon is not None else 0),
        ), total

    def terms(self, args: CheckArgs | Check, frame: Frame) -> tuple[Roller, dict[str, Any]]:
        """Who rolls a scene's check and on what terms.

        The speaking player character rolls; ``advantage_when`` and
        ``disadvantage_when`` are read where the check stands.

        Args:
            args: The check, as an action or an effect writes it.
            frame: Where it stands.

        Returns:
            The roller, and the skill, difficulty, advantage, disadvantage
            and ruleset options as ``resolve_check`` takes them.
        """
        book = self.book
        assert args.ability is not None
        advantage = self._given(args.advantage_when, frame)
        disadvantage = self._given(args.disadvantage_when, frame)
        roller, total = self.roller(self.acting(), args.use, args.ability, args.skill)
        return roller, {
            "skill": args.skill, "dc": args.dc, "advantage": advantage or total.advantage,
            "disadvantage": disadvantage or total.disadvantage, "options": book.options,
        }

    def _given(self, when: str | None, frame: Frame) -> bool:
        """Whether a check's ``advantage_when`` or ``disadvantage_when`` is there and holds."""
        return when is not None and self.holds(when, frame)

    def acting(self, selector: Any = None) -> str:
        """The actor id a target selector names this turn; ``speaker`` when None.

        Raises:
            ActorError: It names no player character, or the turn has no
                speaker and the party has more than one.
        """
        return target_actor(self.state, None if selector is None else str(selector), self.speaker)

    def apply(self, effects: Sequence[Effect], frame: Frame) -> None:
        """Run effects through the interpreter."""
        self.run(effects, self, frame)

    def direct(self, text: str) -> None:
        """Add direction for the narrator this turn."""
        self.output.directions.append(text)

    def filled(self, text: str, frame: Frame, *, spoken: bool = False) -> str:
        """A written text with its ``{{ }}`` holes filled from the session.

        The name of who speaks is the language package's word for a player
        while nobody has, as when a menu is read before the first line.

        Args:
            text: The text, checked by the compiler for where it stands.
            frame: Where it stands.
            spoken: A listener hears it; otherwise the model reads it.

        Returns:
            The text; one without a hole as it is written.
        """
        if "{{" not in text:
            return text
        template = self.book.template(text, frame, spoken)
        if self.speaker is None:
            player = self.book.lang.text("prompt.headings.player")
            template = replace(template, parts=tuple(
                player if isinstance(part, CheckedHole) and _speakers_name(part.checked.tree)
                else part for part in template.parts))
        return render(template, self, self.book.words, frame.names)
