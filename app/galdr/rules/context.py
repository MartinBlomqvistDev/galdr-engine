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
actor's hit points, is read by the ruleset's rules and modes alone
(``galdr.pkg.expressions``). A flag that nothing has set and a field of nobody, such
as ``speaker.name`` before anyone has spoken, raise an ``ExprError`` with the
code ``expr.unset``; ``holds`` treats it as a condition that does not hold, as
format 1 does. ``memory.`` comes with the save files (step
7.2) and raises until then, and so do the world functions other than
``visited`` and, in a rule, ``mod``.

Checks are resolved by ``galdr.rules.checks.resolve_check`` under the
game's ruleset, with dice from the port ``game.yaml``'s ``dice`` names.

What a run of effects does that is not a state change is collected in
``TurnOutput``: the reported changes, the written lines to say, the guard
events of a line whose player text broke a guard, the scene a ``goto``
names, the encounter a ``start`` begins, the dice rolled for anything but a
check, and the player text variables written.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from galdr.core.nodes import EffectEvent
from galdr.core.state import GameState
from galdr.expr.dice_grammar import Dice
from galdr.expr.evaluator import Value, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.templates import CheckedTemplate, TemplateWords, check_template
from galdr.expr.typecheck import (
    BOOL,
    Checked,
    Decl,
    GelType,
    Scope,
    Sink,
    check_assignment,
    check_expression,
)
from galdr.guardrails.filter import ContentFilter
from galdr.pkg.expressions import (
    MODE,
    RULE,
    Local,
    declarations,
    local_scope,
    mode_declarations,
)
from galdr.pkg.schemas import Check, CheckArgs
from galdr.rules.actors import Creatures, target_actor
from galdr.rules.checks import CheckResult, Roller, resolve_check
from galdr.rules.rng import DiceMode, Rng, session_rng
from galdr.rules.rulesets import load_ruleset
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
    """

    cast: str
    text: str
    history: str
    player_text: bool = False
    template: str = ""


@dataclass(frozen=True)
class Rolled:
    """Dice rolled for anything but a check.

    Attributes:
        name: What they were for: a ``roll`` effect's name, or ``turn_order``.
        sides: How many sides each die has.
        faces: The faces, in order.
    """

    name: str
    sides: int
    faces: tuple[int, ...]


@dataclass
class TurnOutput:
    """What a run of effects leaves besides state changes.

    Attributes:
        events: The state changes as data, in order.
        lines: The written lines to say, in order.
        guards: A ``(kind, line)`` for each line whose player text broke a
            guard; its fallback was said instead.
        goto: The scene the last ``goto`` named, or the one an encounter's exit leads to; or None.
        start: The encounter a ``start`` named, which begins when the effects have run.
        left: The encounter that ended and the exit it left by, or None.
        rolls: The dice rolled for anything but a check, in order.
        directions: Extra direction for the narrator.
        kept: The player text variables ``keep_line`` wrote, in order.
        checks: The checks made inside the effects.
        saved: A ``save`` ran: the turn reached a checkpoint.
    """

    events: list[EffectEvent] = field(default_factory=list)
    lines: list[SpokenLine] = field(default_factory=list)
    guards: list[tuple[str, str]] = field(default_factory=list)
    goto: str | None = None
    start: str | None = None
    left: tuple[str, str] | None = None
    rolls: list[Rolled] = field(default_factory=list)
    directions: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    saved: bool = False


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


def _key(locals_: tuple[Local, ...]) -> tuple[object, ...]:
    return tuple(n if isinstance(n, str) else (n[0], n[1].model_dump_json()) for n in locals_)


class RuleBook:
    """What every context of one package shares.

    Args:
        compiled: The compiled package.
        lang: The language package the game is played in.

    Attributes:
        dice: Gives the port a session's dice come from: ``session_rng``, the
            session's own seed. Only the prover and the tests put another
            here, to force the faces; nothing a game is played with can.
    """

    def __init__(self, compiled: CompiledPackage, lang: Lang) -> None:
        self.compiled = compiled
        self.lang = lang
        self.ruleset = load_ruleset(compiled.game.ruleset.use)
        self.store = StateStore(compiled.state, compiled.party, self.ruleset.abilities)
        self.options = dict(compiled.game.ruleset.options)
        self.decls = declarations(
            compiled.state, compiled.party, compiled.cast, list(compiled.scenes), {}, self.ruleset,
        )
        self.mode_decls = mode_declarations(self.decls, self.ruleset)
        self.creatures = Creatures(compiled)
        self.words: TemplateWords = lang.words
        self.dice: Callable[[GameState, DiceMode], Rng] = session_rng
        self._expressions: dict[tuple[object, ...], Checked] = {}
        self._assignments: dict[tuple[object, ...], Checked] = {}
        self._templates: dict[tuple[object, ...], CheckedTemplate] = {}

    def scope(self, frame: Frame) -> Scope:
        """The names an expression reads where it stands."""
        decls = self.mode_decls if frame.place in (RULE, MODE) else self.decls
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
        current: The combatant ``current`` names while the turn order is
            made; otherwise the one whose turn it is.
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
        if self.state.mode is not None and path in ("current", "combatants", "enemies",
                                                    "mode.round", "encounter.max_rounds"):
            return self._encounter_value(self.state.mode, path)
        if path == "check.odds_permille" and self.odds_permille is not None:
            return self.odds_permille
        if path == "check.band" and self.band is not None:
            return self.band
        raise ExprError("expr.value", f"{path} cannot be read in play yet.")

    def field(self, kind: str, ident: str, name: str) -> Value:
        """A field of an actor or a cast member; most of an actor's are read in a mode alone."""
        compiled = self.book.compiled
        if name == "name" and kind == "actor" and compiled.party and ident in compiled.party.pcs:
            return compiled.party.pcs[ident].name
        if name == "name" and kind == "cast" and ident in compiled.cast.members:
            return compiled.cast.members[ident].name
        if kind == "actor":
            return self._actor_field(ident, name)
        raise ExprError("expr.value", f"the {kind} {ident} has no {name} in play yet.")

    def _encounter_value(self, fight: EncounterState, path: str) -> Value:
        """What a rule or a mode reads of the encounter being played."""
        if path == "current":
            return self.current if self.current is not None else fight.order[fight.turn]
        if path == "mode.round":
            return fight.round
        if path == "encounter.max_rounds":
            return self.book.encounter(fight.id).max_rounds
        return tuple(ident for ident, combatant in fight.combatants.items()
                     if path == "combatants" or combatant.side != "party")

    def _actor_field(self, ident: str, name: str) -> Value:
        """A field of a player character or a creature, as a rule or a mode reads it."""
        state, creatures = self.state, self.book.creatures
        pc = state.party.get(ident)
        if name == "is_pc":
            return pc is not None
        combatant = state.mode.combatants.get(ident) if state.mode is not None else None
        if name == "side" and combatant is not None:
            return combatant.side
        if name == "initiative" and combatant is not None and combatant.initiative is not None:
            return combatant.initiative
        if pc is not None:
            known: dict[str, Value] = {"name": pc.name, "hp": pc.hp, "hp_max": pc.max_hp}
        else:
            block = creatures.block(state, ident)
            known = {} if block is None else {
                "name": creatures.name(state, ident), "hp": creatures.hp(state, ident),
                "hp_max": block.hp.fixed, "init_fixed": block.initiative.fixed,
            }
        if name in known:
            return known[name]
        raise ExprError("expr.unset", f"{ident} has no {name}.")

    def call(self, func: str, args: tuple[Value, ...]) -> Value:
        """A function that reads the session; ``PLAYED`` (expressions.py) names those played."""
        if func == "visited" and len(args) == 1 and isinstance(args[0], str):
            place = self.state.world.locations.get(args[0].rpartition("/")[2])
            return place is not None and place.visited
        if func == "mod" and len(args) == 2 and isinstance(args[0], str) \
                and isinstance(args[1], str):
            pc = self.state.party.get(args[0])
            block = self.book.creatures.block(self.state, args[0])
            if pc is not None or block is not None:
                scores = pc.stats if pc is not None else block.abilities
                return self.book.ruleset.modifier(scores, args[1])
        raise ExprError("expr.value", f"the function {func} cannot be played yet.")

    # Expressions

    def evaluate(self, source: str, frame: Frame, expected: GelType | None = None) -> Value:
        """Evaluate an expression where it stands."""
        checked = self.book.expression(source, frame, expected)
        return evaluate(checked.tree, self, frame.names)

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

    def roll(self, dice: Dice, key: str) -> tuple[int, list[int]]:
        """Roll dice through the game's random number port; ``key`` names the purpose.

        The port keys a draw by its index in the session; the name is for
        the journal.
        """
        rng = self.book.dice(self.state, self.book.compiled.game.dice)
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
        roller, terms = self.terms(args, frame)
        assert args.ability is not None
        result = resolve_check(self.book.ruleset, args.use, args.ability, [roller],
                               self.book.dice(self.state, self.book.compiled.game.dice), **terms)
        self.output.checks.append(result)
        return result

    def terms(self, args: CheckArgs | Check, frame: Frame) -> tuple[Roller, dict[str, Any]]:
        """Who rolls a check and on what terms.

        The speaking player character's score in the ability rolls; ``advantage_when``
        and ``disadvantage_when`` are read where the check stands.

        Args:
            args: The check, as an action or an effect writes it.
            frame: Where it stands.

        Returns:
            The roller, and the skill, difficulty, advantage, disadvantage
            and ruleset options as ``resolve_check`` takes them.
        """
        book = self.book
        assert args.ability is not None
        advantage = isinstance(args, Check) and args.advantage_when is not None \
            and self.holds(args.advantage_when, frame)
        disadvantage = isinstance(args, Check) and args.disadvantage_when is not None \
            and self.holds(args.disadvantage_when, frame)
        roller = Roller(score=book.ruleset.score(self.state.party[self.acting()].stats,
                                                 args.ability))
        return roller, {
            "skill": args.skill, "dc": args.dc, "advantage": advantage,
            "disadvantage": disadvantage, "options": book.options,
        }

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
