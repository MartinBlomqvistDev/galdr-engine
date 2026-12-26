"""Pydantic v2 schemas for the files of a game package and a language package.

Every model is strict, and every model except ``CastFile`` forbids unknown
fields: a misspelt field, a number written as text or text written as a
number stops the load. ``CastFile`` takes its members as top-level keys and
types each as a ``CastMember``; a top-level key that cannot be a member is
reported as an unknown field. The file kinds
are ``game.yaml``, ``state.yaml``, ``party.yaml``, ``cast.yaml``,
``voices.yaml``, one file per scene under ``scenes/`` and per encounter under
``encounters/``, ``content/statblocks.yaml``, ``content/items.yaml``,
``content/tactics.yaml``,
``proofs.yaml``, the files under ``tests/``, a game's language overrides under
``lang/``, the engine's language packages and the files of a ruleset.

What the schemas do not check yet, and where it is checked:

- Expressions (``when``, ``available_when``, ``advantage_when``, counter
  bands, a ``set`` value that is not a literal) and ``{{ }}`` holes are text
  here; the compiler type-checks them with GEL (``galdr.pkg.expressions``).
- Ruleset names, ability, skill and check names and outcome tier names are
  ids here; they are checked against the ruleset package (step 6).
- Effects are a closed list of names. ``set``, ``add``, ``goto``, ``direct``,
  ``line``, ``save``, ``start``, ``call``, ``roll``, ``check``, ``if``,
  ``apply``, ``remove``, ``spend`` and ``restore`` have typed arguments; the
  arguments of the other effects are checked when the effect
  interpreter is built (step 5) or the effect's step comes.
- Which keys a language package must hold, and which template slots each
  text may use, is checked against the engine's key registry in
  ``galdr.pkg.lang``.

``field_reference`` renders every field of every file kind as Markdown,
from these models, for the authoring guide.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ModelWrapValidatorHandler,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

ENGINE_API = 1

ID_PATTERN = r"^[a-z][a-z0-9_]*$"
SCENE_REF_PATTERN = r"^[a-z][a-z0-9_]*(?:/[a-z][a-z0-9_]*)*$"

Id = Annotated[str, StringConstraints(pattern=ID_PATTERN)]
SceneRef = Annotated[str, StringConstraints(pattern=SCENE_REF_PATTERN)]
Locale = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}-[A-Z]{2}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")]
PackageRef = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*@[0-9]+\.[0-9]+\.[0-9]+$")
]
Text = Annotated[str, StringConstraints(min_length=1)]
Expr = Annotated[str, StringConstraints(min_length=1)]
VarRef = Annotated[str, StringConstraints(pattern=r"^(?:flag|counter)\.[a-z][a-z0-9_]*$")]
CounterRef = Annotated[str, StringConstraints(pattern=r"^counter\.[a-z][a-z0-9_]*$")]
FlagRef = Annotated[str, StringConstraints(pattern=r"^flag\.[a-z][a-z0-9_]*$")]
# What ``set`` writes: a flag, a counter or, in a ruleset's rules, a field of an actor.
SetRef = Annotated[str, StringConstraints(
    pattern=r"^[a-z][a-z0-9_]*\.(numbers\.)?[a-z][a-z0-9_]*$")]
# What a player can choose: an action's id, in an encounter with what it is aimed at after
# it, as in ``attack/rapier/guard``.
ChoiceId = Annotated[str, StringConstraints(pattern=SCENE_REF_PATTERN)]
# The side a combatant is on; the player characters are always on ``party``.
Side = Literal["party", "hostile"]
LangKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")]

# The closed list of effects (plan, section 4.4). A missing mechanic becomes a
# general effect for every game, never a path for one game.
EFFECT_NAMES: tuple[str, ...] = (
    "set", "add", "grant", "take", "apply", "remove", "damage", "heal", "spend",
    "restore", "roll", "check", "if", "for_each", "call", "goto", "start", "exit",
    "schedule", "line", "direct", "announce", "cue", "place", "engage", "moment", "save",
    "crystallize", "level_up", "keep_line",
)

HOOK_NAMES: tuple[str, ...] = ("on_session_start", "on_scene_enter", "after_turn")


class StrictModel(BaseModel):
    """Base for every package schema: unknown fields and loose types stop the load."""

    model_config = ConfigDict(extra="forbid", strict=True)


def _unique(values: list[str], what: str) -> list[str]:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"{what} '{value}' appears twice")
        seen.add(value)
    return values


# ---------------------------------------------------------------------------
# Effects
# ---------------------------------------------------------------------------


class DirectArgs(StrictModel):
    """Extra direction for the narrator in this turn."""

    text: Text = Field(description="The direction, in the game's language.")


class LineArgs(StrictModel):
    """Written words for one cast member, spoken as written."""

    cast: Id = Field(description="The cast member who speaks; any declared member.")
    text: Text = Field(description="The words, spoken verbatim. May hold `{{ }}` templates.")
    fallback: Text | None = Field(
        default=None,
        description=(
            "Written words said instead when `text` inserts player text and the rendered line "
            "breaks the safety floor or a forbidden topic; needed exactly then (decision 34)."
        ),
    )


class SaveArgs(StrictModel):
    """Save the session in a named slot."""

    slot: Id = Field(description="The save slot.")
    line: Text | None = Field(
        default=None,
        description="Said by the voice loop after the save; without it the save is silent.",
    )


class StartArgs(StrictModel):
    """Start an encounter."""

    encounter: Id = Field(description="The encounter id, a file under `encounters/`.")


class ApplyArgs(StrictModel):
    """Give an actor a condition, in a ruleset's rule or an item's action."""

    target: Expr = Field(description="Who gets it, an actor.")
    condition: Id = Field(description="A condition from the ruleset's `conditions.yaml`.")
    levels: int = Field(
        default=1, ge=1, description="How many levels, for a condition that has them.",
    )
    until: Literal["turn_start", "turn_end"] | None = Field(default=None, description=(
        "It ends by itself at the start or the end of the next turn of the actor in `of`; "
        "without it, it stays until it is removed or the encounter ends."
    ))
    of: Expr | None = Field(
        default=None, description="Whose turn `until` counts; `target` when left out.",
    )
    source: Expr | None = Field(default=None, description=(
        "The actor it comes from, for a condition that asks who that is, such as the grappler."
    ))

    @model_validator(mode="after")
    def _turn_of(self) -> ApplyArgs:
        if self.of is not None and self.until is None:
            raise ValueError("'of' belongs to 'until'")
        return self


class RemoveArgs(StrictModel):
    """Take a condition from an actor; nothing happens when it does not have it."""

    target: Expr = Field(description="Who loses it, an actor.")
    condition: Id = Field(description="A condition from the ruleset's `conditions.yaml`.")
    quiet: bool = Field(default=False, description=(
        "Neither the players nor the narrator are told, for a condition whose end is no news."
    ))


class SpendArgs(StrictModel):
    """Spend a part of an actor's turn, or all that is left, or some of a number of the game's own.

    A part of a turn never goes below nothing, and a number never below its `min`.
    """

    target: Expr = Field(description="Whose, an actor.")
    resource: Id | None = Field(default=None, description=(
        "One of `actor.budget`, such as `action`, or of the game's own `numbers`; all that is "
        "left of every part of the turn when left out."
    ))
    amount: int | Expr = Field(default=1, description="How many of the `resource`, at least 1.")
    keep: list[Id] | None = Field(default=None, min_length=1, description=(
        "Without a `resource`: the parts that are left as they are."
    ))

    @model_validator(mode="after")
    def _of_what(self) -> SpendArgs:
        if self.resource is None and self.amount != 1:
            raise ValueError("an amount is of one resource, so name it")
        if isinstance(self.amount, int) and self.amount < 1:
            raise ValueError("an amount is at least 1")
        if self.resource is not None and self.keep is not None:
            raise ValueError("keep goes with spending all that is left, so name no resource")
        return self


class RestoreArgs(StrictModel):
    """Give an actor back a part of its turn or all of it, or some of a number of the game's own.

    A part of a turn goes back to what `actor.budget` says, and a number to what
    the actor began with. In a scene and an exit only a lasting number can be
    given back, to a player character, and the amount is written out. A rule that
    is a rest can also fill the devices a player character carries.
    """

    target: Expr = Field(description="Whose, an actor.")
    resource: Id | None = Field(default=None, description=(
        "One of `actor.budget`, such as `action`, or of the game's own `numbers`; every part of "
        "the turn when left out."
    ))
    amount: int | Expr | None = Field(default=None, description=(
        "How many of the `resource`, at least 1; all when left out."
    ))
    recharge: list[Id] | None = Field(default=None, min_length=1, description=(
        "In a rule, instead of a `resource`: the rests this counts as, each the id of a rule. "
        "Every device a player character carries whose `recharge` is one of them is full again."
    ))

    @model_validator(mode="after")
    def _of_what(self) -> RestoreArgs:
        if self.recharge is not None and (self.resource is not None or self.amount is not None):
            raise ValueError("recharge fills devices, and takes no resource and no amount")
        if self.resource is None and self.amount is not None:
            raise ValueError("an amount is of one resource, so name it")
        if isinstance(self.amount, int) and self.amount < 1:
            raise ValueError("an amount is at least 1")
        return self


class PlaceArgs(StrictModel):
    """Put an actor in a zone of the encounter, out of melee with everyone it leaves."""

    target: Expr = Field(description="Who, an actor.")
    zone: Expr = Field(description="Where, one of the encounter's zones.")


class EngageArgs(StrictModel):
    """Put two actors in the same zone in melee with each other, until one of them moves."""

    a: Expr = Field(description="The one, an actor.")
    b: Expr = Field(description="The other, an actor.")


class MomentArgs(StrictModel):
    """Something happens that a player can have given a standing order for."""

    id: Id = Field(description=(
        "The moment, one of the `orders` in the ruleset's `actions.yaml` or the game's "
        "`rules.yaml`."
    ))
    who: Expr = Field(description="Who sets it off, an actor.")


class CallArgs(StrictModel):
    """Run a named rule from the ruleset or the game's `rules.yaml`."""

    rule: Id = Field(description="The rule's name.")
    with_: dict[Id, JsonValue] = Field(
        default_factory=dict, alias="with", description="The rule's parameters."
    )


class FirstOf(StrictModel):
    """The first of a list that fits, for a slot of an `announce`."""

    from_: Expr = Field(alias="from", description="A list of actors, items or zones, as `order`.")
    where: Expr | None = Field(default=None, description=(
        "Which of them fit; it reads the one looked at by the slot's name."
    ))


class AnnounceArgs(StrictModel):
    """A line the announcer says, in the words of `announcer.<key>` in the language package.

    Nothing is said in a game without an `announcer`, nor when a slot has nobody to name.
    """

    key: Id = Field(description=(
        "The line: `announcer.<key>`. A game gives its own lines their words in its "
        "`lang/<locale>.yaml`."
    ))
    slots: dict[Id, Expr | FirstOf] = Field(default_factory=dict, description=(
        "What the line's holes say, by name: an actor, an item or a zone, which is said by its "
        "name, a list of them, a text or a value with words of its own. Never a number."
    ))
    last: bool = Field(default=False, description=(
        "Said when the turn has been told, such as whose turn it is; otherwise before the "
        "narrator tells it."
    ))


class CueArgs(StrictModel):
    """A sound for the client to play, among what is said.

    Nothing sounds in a game that has no such sound in its `voices.yaml: system.cues`.
    """

    id: Id = Field(description="The sound, by its name in `voices.yaml: system.cues`.")
    last: bool = Field(default=False, description=(
        "It sounds when the turn has been told; otherwise before the narrator tells it."
    ))


class KeepLineArgs(StrictModel):
    """Keep the line that triggered the action, word for word, and who said it (decision 34)."""

    text: FlagRef = Field(
        description=(
            "A `player_text` flag; it keeps the line's first words up to its `max_words`, "
            "cut at a word boundary."
        ),
    )
    speaker: FlagRef = Field(description="An `actor` flag; it keeps who said the line.")


class ForEachArgs(StrictModel):
    """Run effects once for each item of a list, with the item named by `as`."""

    in_: Expr = Field(alias="in", description="A list, such as `party`.")
    as_: Id = Field(alias="as", description="The name each item is known by in `where` and `do`.")
    where: Expr | None = Field(default=None, description=(
        "Which of them the effects are run for; everyone when left out."
    ))
    first: bool | None = Field(default=None, description=(
        "With `true` only the first that fits."
    ))
    do: list[Effect] = Field(min_length=1, description="The effects, run once per item.")


class CheckArgs(StrictModel):
    """A check inside a list of effects, with its own outcomes.

    In a ruleset's rule and in an item's action it names its result instead,
    which the effects after it read.
    """

    use: Id = Field(description="The check kind from the ruleset, such as `skill_check`.")
    ability: Id | None = Field(default=None, description="The ability rolled.")
    skill: Id | None = Field(default=None, description="The skill, when the ruleset has skills.")
    dc: int | None = Field(default=None, ge=1, description="The difficulty.")
    outcomes: dict[Id, list[Effect]] = Field(default_factory=dict, description=(
        "Effects per outcome tier or group (`success`, `failure`); needed in a scene and only "
        "there."
    ))
    name: Id | None = Field(default=None, description=(
        "In a rule: the name the result is known by, as in `name.success`, `name.crit`, "
        "`name.natural` (the face kept) and `name.total`."
    ))
    by: Expr | None = Field(default=None, description="In a rule: the actor who rolls.")
    target: Expr | None = Field(
        default=None, description="In a rule: the actor an attack roll is made against.",
    )
    weapon: Expr | None = Field(
        default=None, description="In a rule: the weapon an attack roll is made with.",
    )
    plus: int | Expr | None = Field(default=None, description=(
        "In a rule: added to the roll, a number or an expression; below zero it is taken from it."
    ))
    advantage_when: Expr | None = Field(
        default=None, description="In a rule: advantage while this holds.",
    )
    disadvantage_when: Expr | None = Field(
        default=None, description="In a rule: disadvantage while this holds.",
    )

    @model_validator(mode="after")
    def _one_form(self) -> CheckArgs:
        named = [self.name, self.by, self.target, self.weapon, self.advantage_when,
                 self.disadvantage_when]
        if self.outcomes:
            if any(part is not None for part in named):
                raise ValueError("a check with outcomes has no name, by, target, weapon, "
                                 "advantage_when or disadvantage_when")
        elif self.name is None and self.by is None:
            raise ValueError("a check needs its outcomes, or in a rule or an item's action its "
                             "name and by")
        elif self.name is None or self.by is None:
            raise ValueError("a check in a rule needs both its name and by")
        return self


class RollArgs(StrictModel):
    """Roll dice and name the result for the effects that follow."""

    name: Id = Field(description="The name the result is known by, as in `name.total`.")
    dice: Text | None = Field(default=None, description="A dice string such as `2d8`.")
    weapon: Expr | None = Field(
        default=None, description="In a rule: roll this weapon's damage dice, in place of `dice`.",
    )
    plus: int | Expr | None = Field(
        default=None, description="A modifier: a number or an expression.",
    )
    crit: Expr | None = Field(default=None, description=(
        "In a rule: while this holds, twice as many dice are rolled; `plus` is added once."
    ))
    times: Expr | None = Field(default=None, description=(
        "In a rule: how many times `dice` is rolled, all of it in one roll, as with one die for "
        "each that is spent. No dice give 0; `plus` is added once."
    ))

    @model_validator(mode="after")
    def _one_kind_of_dice(self) -> RollArgs:
        if (self.dice is None) == (self.weapon is None):
            raise ValueError("a roll has dice or a weapon, one of them")
        if self.times is not None and (self.dice is None or "k" in self.dice):
            raise ValueError("times goes with dice that all count, such as 1d8")
        return self


class LevelUpArgs(StrictModel):
    """Raise the player characters one level, or to one."""

    to: int | None = Field(default=None, ge=2, description=(
        "The level they come to; whoever is there already, or above it, stays. One level more for "
        "each of them when left out."
    ))


class Effect(StrictModel):
    """One effect: a mapping with exactly one effect name from the closed list.

    `if` also takes `then` and, optionally, `else`.
    """

    set: dict[SetRef, bool | int | str] | None = Field(
        default=None,
        min_length=1,
        description=(
            "Set declared flags or counters: `{flag.name: value}`. A ruleset's rule sets a "
            "field of an actor it is given: `{who.hp: value}`."
        ),
    )
    add: dict[CounterRef, int | Expr] | None = Field(
        default=None,
        min_length=1,
        description="Add to declared counters: `{counter.name: amount}`.",
    )
    grant: dict[str, JsonValue] | None = Field(default=None, description=(
        "Give an item to `target`: `speaker` (the default) or a player character's id."
    ))
    take: dict[str, JsonValue] | None = Field(default=None, description="Take an item.")
    apply: ApplyArgs | None = Field(
        default=None, description="Give an actor a condition; in a rule or an item's action.",
    )
    remove: RemoveArgs | None = Field(
        default=None, description="Take a condition away; in a rule or an item's action.",
    )
    damage: dict[str, JsonValue] | None = Field(default=None, description=(
        "Deal damage to `target`: `speaker` (the default) or a player character's id. `amount` is "
        "a whole number or an expression, such as the total of a `roll` before it."
    ))
    heal: dict[str, JsonValue] | None = Field(default=None, description=(
        "Restore hit points to `target`: `speaker` (the default) or a player character's id. "
        "`amount` is given as for `damage`."
    ))
    spend: SpendArgs | None = Field(
        default=None, description="Spend a part of a turn; in a rule or an item's action.",
    )
    restore: RestoreArgs | None = Field(
        default=None, description="Give a part of a turn back; in a rule or an item's action.",
    )
    roll: RollArgs | None = Field(default=None, description="Roll dice and name the result.")
    check: CheckArgs | None = Field(
        default=None, description="Make a check inside an effect, with its own outcomes.",
    )
    if_: Expr | None = Field(default=None, alias="if", description="A condition; needs `then`.")
    then: list[Effect] | None = Field(default=None, description="Effects when `if` holds.")
    else_: list[Effect] | None = Field(
        default=None, alias="else", description="Effects when `if` does not hold."
    )
    for_each: ForEachArgs | None = Field(
        default=None, description="Repeat effects over a list, such as `party`.",
    )
    call: CallArgs | None = Field(default=None, description="Run a named rule.")
    goto: SceneRef | None = Field(
        default=None,
        description="Go to a scene: `name` in the same folder or `evening/name` from `scenes/`.",
    )
    start: StartArgs | None = Field(default=None, description="Start an encounter.")
    exit: Id | None = Field(default=None, description=(
        "End the encounter by one of its exits, once the effects beside this one have run. It "
        "stands in an encounter's `clock` and `extra_actions`."
    ))
    schedule: dict[str, JsonValue] | None = Field(
        default=None, description="Schedule effects for later.",
    )
    line: LineArgs | None = Field(default=None, description="Written words for a cast member.")
    direct: DirectArgs | None = Field(default=None, description="Extra direction for the narrator.")
    announce: AnnounceArgs | None = Field(default=None, description="An announcer line.")
    cue: CueArgs | None = Field(default=None, description="A sound for the client to play.")
    place: PlaceArgs | None = Field(default=None, description=(
        "Put an actor in a zone of the encounter; in a rule or an item's action."
    ))
    engage: EngageArgs | None = Field(default=None, description=(
        "Put two actors in melee with each other; in a rule or an item's action."
    ))
    moment: MomentArgs | None = Field(default=None, description=(
        "Something happens that a player can have given a standing order for; in a rule or an "
        "item's action. Everyone whose order it is carries it out before the effects after this."
    ))
    save: SaveArgs | None = Field(default=None, description="Save the session.")
    crystallize: dict[str, JsonValue] | None = Field(
        default=None,
        description=(
            "Crystallize the ability scores of `target`: `speaker` (the default) or a player "
            "character's id."
        ),
    )
    level_up: LevelUpArgs | None = Field(default=None, description=(
        "Raise the player characters to a level of the ruleset's `progression.yaml`."
    ))
    keep_line: KeepLineArgs | None = Field(
        default=None,
        description="Keep the line that triggered the action word for word, and its speaker.",
    )

    @model_validator(mode="after")
    def _one_effect(self) -> Effect:
        named = [
            name for name in EFFECT_NAMES
            if getattr(self, "if_" if name == "if" else name) is not None
        ]
        if len(named) != 1:
            found = ", ".join(named) if named else "none"
            raise ValueError(f"an effect names exactly one of the effects; found {found}")
        if named[0] == "if":
            if self.then is None:
                raise ValueError("an 'if' effect needs 'then'")
        elif self.then is not None or self.else_ is not None:
            raise ValueError("'then' and 'else' belong to an 'if' effect")
        return self


def effect_name(effect: Effect) -> str:
    """The one effect name an effect has."""
    return next(
        name for name in EFFECT_NAMES
        if getattr(effect, "if_" if name == "if" else name) is not None
    )


def nested(effects: Iterable[Effect]) -> Iterator[Effect]:
    """Every effect in a list, the lists nested in ``if``, ``for_each`` and ``check`` included."""
    for effect in effects:
        yield effect
        yield from nested(effect.then or [])
        yield from nested(effect.else_ or [])
        if effect.for_each is not None:
            yield from nested(effect.for_each.do)
        if effect.check is not None:
            for listed in effect.check.outcomes.values():
                yield from nested(listed)


# ---------------------------------------------------------------------------
# game.yaml
# ---------------------------------------------------------------------------


class RulesetUse(StrictModel):
    """The ruleset the game plays under, at an exact version."""

    use: PackageRef = Field(description="Ruleset id and exact version, such as `srd521@1.0.0`.")
    options: dict[Id, JsonValue] = Field(
        default_factory=dict, description="Values for the options the ruleset declares."
    )


class Players(StrictModel):
    """How many players the game takes and how seats are bound."""

    min: int = Field(ge=1, description=(
        "Fewest players. With more characters than that in `party.yaml`, the others can be along "
        "without a player for an evening."
    ))
    max: int = Field(ge=1, description="Most players.")
    seats: Literal["roll_call"] = Field(
        default="roll_call",
        description="How seats are bound: a roll call at the start. Text mode uses `Name:`.",
    )

    @model_validator(mode="after")
    def _range(self) -> Players:
        if self.min > self.max:
            raise ValueError("players.min is larger than players.max")
        return self


class Evening(StrictModel):
    """One evening of play: a folder under `scenes/` and its first scene."""

    id: Id = Field(description="The evening's id, which is its folder under `scenes/`.")
    start: SceneRef = Field(description="The evening's first scene, `evening/scene`.")


class Direction(StrictModel):
    """The narrator's identity and the game's rules for it."""

    identity: Text = Field(description="Who the narrator is and what the game is.")
    rules: list[Text] = Field(default_factory=list, description="Rules the narrator follows.")
    version: Literal[1, 2] | None = Field(default=None, description=(
        "How the narrator is briefed for a turn. With 2 every line in the history and in the "
        "answer begins with its speaker's tag, what was said after the player's line in the same "
        "turn is given after it, an outcome before a scene's written opening is told in the scene "
        "it happened in, and the word cap stands last in every turn. A line that is none of the "
        "game's actions is answered from what the scene has and what can be done there, and the "
        "narrator is told to make up nothing the players could use. The history counts whole "
        "turns, a player's line stands in it under a name, and what the engine answered it with "
        "is there too. The state is split into what is new and what the players already know. "
        "None is 1: names in the history, and no rule for how an answer is tagged."
    ))
    one_voice: bool | None = Field(default=None, description=(
        "With `version: 2`: the narrator is the only one who speaks and tells what the others "
        "say. The scene lists the narrator's tag alone, and an answer under any other tag is the "
        "narrator's."
    ))

    @model_validator(mode="after")
    def _one_voice_needs_tags(self) -> Direction:
        """``one_voice`` says which tags there are, and only version 2 has a rule for tags."""
        if self.one_voice and self.version != 2:
            raise ValueError("one_voice needs version: 2, since version 1 has no rule for tags")
        return self


class ExplorationPolicy(StrictModel):
    """Who may speak outside a mode."""

    listen: Literal["any_seat", "current_seat"] = Field(
        default="any_seat", description="Whose input is taken: any seat or only the current one."
    )


class TurnPolicy(StrictModel):
    """The engine's turn rules for this game (decision 17)."""

    unmatched_input: Literal["respond_in_direction", "listen", "silence"] = Field(
        default="respond_in_direction",
        description=(
            "Input that matches no action: a generated reply within the scene's direction, "
            "the language package's listen line, or nothing."
        ),
    )
    outcome_on_scripted_entry: Literal["narrate_then_opening", "opening_only"] = Field(
        default="narrate_then_opening",
        description=(
            "After a roll into a scene with an opening: a short outcome first, "
            "or only the opening."
        ),
    )
    history_turns: int = Field(default=8, ge=0, description="Turns of history the narrator gets.")
    numbers_aloud: bool = Field(default=False, description="Whether the narrator may say numbers.")
    exploration: ExplorationPolicy = Field(
        default_factory=ExplorationPolicy, description="Who may speak outside a mode."
    )


class ClockPhases(StrictModel):
    """The hour of the local clock each daylight phase begins at, without a position."""

    dawn: int = Field(default=5, ge=0, le=23, description="Dawn begins at this hour.")
    morning: int = Field(default=7, ge=0, le=23, description="Morning begins at this hour.")
    midday: int = Field(default=12, ge=0, le=23, description="Midday begins at this hour.")
    afternoon: int = Field(default=15, ge=0, le=23, description="Afternoon begins at this hour.")
    dusk: int = Field(default=18, ge=0, le=23, description="Dusk begins at this hour.")
    night: int = Field(default=21, ge=0, le=23, description="Night begins at this hour.")

    @model_validator(mode="after")
    def _in_order(self) -> ClockPhases:
        hours = [self.dawn, self.morning, self.midday, self.afternoon, self.dusk, self.night]
        if hours != sorted(hours):
            raise ValueError("the phases begin in the order dawn, morning, midday, afternoon, dusk, night")
        return self


class DaylightPhases(StrictModel):
    """Where each daylight phase begins."""

    twilight_minutes: int = Field(
        default=45, ge=0,
        description="Dawn and dusk last this many minutes on each side of sunrise and sunset.",
    )
    morning_hours: int = Field(
        default=4, ge=0, description="Morning lasts until this many hours after sunrise.",
    )
    afternoon_hours: int = Field(
        default=2, ge=0, description="Afternoon begins this many hours before sunset.",
    )
    clock: ClockPhases = Field(
        default_factory=ClockPhases,
        description="The phases by the local clock, used without a position or sun times.",
    )


class GeofenceThresholds(StrictModel):
    """When the narrator hears that the players are near a scene's place."""

    range_radii: int = Field(
        default=2, ge=1,
        description=(
            "The signal falls to nothing, and the reverb is at its most, this many radii away."
        ),
    )
    approach_signal_permille: int = Field(
        default=300, ge=0, le=1000,
        description="Above this signal, in thousandths, the players are approaching.",
    )


class Sources(StrictModel):
    """Outside sources the narrator may hear about; all off by default."""

    daylight: bool = Field(default=False, description="Daylight from the clock and position.")
    weather: bool = Field(default=False, description="The weather at the position.")
    geo: bool = Field(default=False, description="The players' position.")
    phases: DaylightPhases = Field(
        default_factory=DaylightPhases, description="Where each daylight phase begins.",
    )
    geofence: GeofenceThresholds = Field(
        default_factory=GeofenceThresholds, description="The geofence's thresholds.",
    )


class Confirm(StrictModel):
    """How a roll waits after it has been read back (decision 13)."""

    mode: Literal["implicit", "explicit", "none"] = Field(
        default="implicit",
        description=(
            "`implicit`: the die is rolled when nobody says anything, and the player who took the "
            "action can stop it with \"wait\". `explicit`: the die is rolled when that player says "
            "yes. `none`: it is rolled at once."
        ),
    )
    window_ms: int = Field(
        default=1200, ge=0,
        description="How long the table is listened to before the die is rolled, in ms. A game "
                    "played as text waits for a line instead.",
    )


class Announcer(StrictModel):
    """The voice that says what the rules decide, before the narrator tells it (decision 13)."""

    numbers_aloud: Literal["never", "on_request", "always"] = Field(
        default="on_request",
        description=(
            "When a player's roll is said in numbers: never, when a player asks for it, or with "
            "every roll. The narrator never has them."
        ),
    )
    odds: Literal["before_roll", "never"] = Field(
        default="before_roll",
        description=(
            "Whether a player hears how good the odds are before the die is rolled, in the "
            "ruleset's bands and never in numbers."
        ),
    )
    confirm: Confirm = Field(
        default_factory=Confirm,
        description="How a roll the player chose to make waits after it has been read back.",
    )
    physical_dice: list[Id] | None = Field(default=None, min_length=1, description=(
        "The ruleset's check kinds whose die the players roll at the table and read out, such as "
        "`attack_roll`. The engine rolls every other die: damage, the turn order and what nobody "
        "plays."
    ))

    @model_validator(mode="after")
    def _one_each(self) -> Announcer:
        _unique(self.physical_dice or [], "the check kind")
        return self


class CombatNarration(StrictModel):
    """How what the rules decide in an encounter is told (decision 14)."""

    combat: Literal["hybrid", "written"] = Field(description=(
        "`hybrid`: the narrator tells what the player did in one reply, and what the others do "
        "until a player is waited for as `npc_narration` says. `written`: the announcer and the "
        "creatures' own `lines` say all of it, and the narrator is not asked."
    ))
    npc_narration: Literal["batched", "written"] | None = Field(default=None, description=(
        "With `hybrid`, how what the others do is told: `batched` (the default) in one more reply "
        "for all of it, `written` in the creatures' own `lines` in `content/statblocks.yaml`."
    ))

    @model_validator(mode="after")
    def _one_way(self) -> CombatNarration:
        if self.combat == "written" and self.npc_narration == "batched":
            raise ValueError("`combat: written` never asks the narrator to tell what the rules "
                             "decide, so there is nothing to batch; leave `npc_narration` out")
        return self

    @property
    def others(self) -> str:
        """How what those no player plays do is told: ``batched`` or ``written``."""
        return "written" if self.combat == "written" else self.npc_narration or "batched"


class Limits(StrictModel):
    """Caps that keep a turn finite."""

    trigger_chain: int = Field(
        default=8, ge=1,
        description=(
            "Most triggers one turn may fire. When more are due the rest do not fire, and the "
            "chain is logged as an error and written to the journal."
        ),
    )
    max_words: int = Field(default=60, ge=1, description="Most words in a generated reply.")
    combat_words: int | None = Field(default=None, ge=1, description=(
        "Most words in a generated reply while an encounter is played; the scene's own cap when "
        "left out."
    ))
    steps_per_turn: int = Field(
        default=64, ge=1,
        description=(
            "Most states an encounter may pass for one combatant's turn; one more is an error "
            "in the mode."
        ),
    )


class Budget(StrictModel):
    """The cost ceiling for one evening."""

    max_sek_per_evening: float = Field(
        gt=0,
        description=(
            "Most SEK per evening, VAT included. It takes the place of the runtime "
            "profile's `budget.max_sek_per_evening`."
        ),
    )


class Room(StrictModel):
    """A room of the game world, which scenes are in (decision 38)."""

    name: Text = Field(description="The room's name, as spoken.")
    spoken_aliases: list[Text] = Field(
        default_factory=list, description="Other names a player may call the room.",
    )


class GameFile(StrictModel):
    """`game.yaml`: the game's identity, ruleset, language, players and turn rules."""

    schema_: Literal["galdr/game@2"] = Field(alias="schema", description="Always `galdr/game@2`.")
    engine_api: Literal[1] = Field(description="The engine API the package is written for.")
    id: Id = Field(description="The game's id.")
    version: Version = Field(description="The game's version, `major.minor.patch`.")
    title: Text = Field(description="The game's title.")
    ruleset: RulesetUse = Field(description="The ruleset and its options.")
    language: Locale = Field(description="The game's language, such as `sv-SE`.")
    players: Players = Field(description="How many players.")
    modes: list[Literal["voice", "text"]] = Field(
        default_factory=lambda: ["voice", "text"],
        min_length=1,
        description="How the game can be played.",
    )
    start: SceneRef = Field(description="The first scene, as `evening/scene` or `scene`.")
    evenings: list[Evening] = Field(default_factory=list, description="The evenings, in order.")
    dice: Literal["keyed", "stream"] = Field(
        default="keyed",
        description="`keyed` dice for new games; `stream` only for games migrated with goldens.",
    )
    direction: Direction = Field(description="The narrator's identity and rules.")
    turn_policy: TurnPolicy = Field(default_factory=TurnPolicy, description="Turn rules.")
    announcer: Announcer | None = Field(default=None, description=(
        "A voice of the game's own that says what the rules decide; without it the narrator "
        "alone tells how things went."
    ))
    narration: CombatNarration | None = Field(default=None, description=(
        "How an encounter is told; without it the narrator tells a whole turn in one reply."
    ))
    sources: Sources = Field(default_factory=Sources, description="Outside sources.")
    limits: Limits = Field(default_factory=Limits, description="Caps per turn.")
    budget: Budget | None = Field(default=None, description="The cost ceiling per evening.")
    rooms: dict[Id, Room] = Field(
        default_factory=dict,
        description="The rooms scenes are in, by id; a scene's `location` names one.",
    )
    reads: list[Id] = Field(
        default_factory=list,
        description=(
            "Ids of earlier packages whose exported flags and counters this one reads, as "
            "`memory.<package>.<name>`; each lies in a folder next to this one (decision 39)."
        ),
    )

    @model_validator(mode="after")
    def _modes_and_evenings(self) -> GameFile:
        _unique(list(self.modes), "the mode")
        _unique([evening.id for evening in self.evenings], "the evening")
        _unique(list(self.reads), "the package read")
        if self.id in self.reads:
            raise ValueError("a package does not read itself")
        return self


# ---------------------------------------------------------------------------
# state.yaml
# ---------------------------------------------------------------------------


class Band(StrictModel):
    """A written rendering of a counter for the narrator, used while `when` holds."""

    when: Expr = Field(description="A condition, such as `counter.heat >= 6`.")
    text: Text = Field(description="What the narrator is told.")


class CounterNarration(StrictModel):
    """Bands of written text; the first band whose condition holds is used."""

    bands: list[Band] = Field(min_length=1, description="The bands, first match wins.")


class Counter(StrictModel):
    """A declared whole-number variable, read as `counter.<id>`."""

    start: int = Field(description="The value at the start.")
    min: int = Field(description="The lowest value.")
    max: int = Field(description="The highest value.")
    overflow: Literal["clamp", "error"] = Field(
        default="clamp", description="A write outside min and max is clamped or stops the turn."
    )
    secret: bool = Field(default=False, description="A secret never reaches a model (decision 16).")
    export: bool = Field(
        default=False,
        description=(
            "Later packages that name this one under `reads` may read it as "
            "`memory.<package>.<name>` (decision 39)."
        ),
    )
    narrator: Literal["hidden"] | CounterNarration = Field(
        default="hidden", description="Hidden from the narrator, or rendered through bands."
    )
    label: Text | None = Field(
        default=None,
        description=(
            "The counter's name in words, where the engine names it: a visit counter "
            "`besok_<location>` names its place with it, as `location_name` did in format 1."
        ),
    )

    @model_validator(mode="after")
    def _bounds(self) -> Counter:
        if not self.min <= self.start <= self.max:
            raise ValueError("a counter needs min <= start <= max")
        if self.secret and self.narrator != "hidden":
            raise ValueError("a secret counter is hidden from the narrator (decision 16)")
        return self


class Flag(StrictModel):
    """A declared flag, read as `flag.<id>`: a boolean, one of declared values, text or an actor.

    A `text` flag marked `player_text` holds words a player said, saved word
    for word up to `max_words` (decision 34); no model ever reads it. An
    `actor` flag names a player character, or `none`.
    """

    type: Literal["bool", "enum", "text", "actor"] = Field(
        description="`bool`, `enum`, `text` or `actor`.",
    )
    values: list[Id] = Field(default_factory=list, description="The values of an `enum` flag.")
    default: bool | str = Field(
        description=(
            "The value at the start: true or false, one of the values, text (`''` for "
            "none) or `none` for an actor flag."
        ),
    )
    secret: bool = Field(default=False, description="A secret never reaches a model (decision 16).")
    player_text: bool = Field(
        default=False,
        description="A `text` flag that holds a player's own words; needs `max_words`.",
    )
    max_words: int | None = Field(
        default=None,
        ge=1,
        description="The most words a `player_text` flag keeps; there is no default.",
    )
    export: bool = Field(
        default=False,
        description=(
            "Later packages that name this one under `reads` may read it as "
            "`memory.<package>.<name>` (decision 39)."
        ),
    )
    narrator: Literal["hidden"] | dict[str, Text] = Field(
        default="hidden",
        description=(
            'Hidden from the narrator, or a text per value: `{"true": ...}` or `{value: ...}`; '
            "a `text` or `actor` flag is hidden."
        ),
    )

    @model_validator(mode="after")
    def _typed(self) -> Flag:
        if self.type != "enum" and self.values:
            raise ValueError(f"a {self.type} flag has no values")
        if self.type != "text" and self.player_text:
            raise ValueError("only a text flag holds player text")
        if self.player_text and self.max_words is None:
            raise ValueError("a player_text flag needs max_words, the most words it keeps")
        if self.max_words is not None and not self.player_text:
            raise ValueError("max_words belongs to a player_text flag")
        allowed: set[str] = set()
        if self.type == "bool":
            if not isinstance(self.default, bool):
                raise ValueError("a bool flag's default is true or false")
            allowed = {"true", "false"}
        elif self.type == "enum":
            if not self.values:
                raise ValueError("an enum flag needs values")
            _unique(self.values, "the value")
            if isinstance(self.default, bool) or self.default not in self.values:
                raise ValueError("an enum flag's default must be one of its values")
            allowed = set(self.values)
        elif self.type == "text":
            if isinstance(self.default, bool):
                raise ValueError("a text flag's default is text, such as ''")
        elif self.default != "none":
            raise ValueError("an actor flag's default is none")
        if isinstance(self.narrator, dict):
            if self.type in ("text", "actor"):
                raise ValueError(f"a {self.type} flag is hidden from the narrator")
            if self.secret:
                raise ValueError("a secret flag is hidden from the narrator (decision 16)")
            for key in self.narrator:
                if key not in allowed:
                    raise ValueError(f"the narrator text for '{key}' is not a value of the flag")
        return self


class Hooks(StrictModel):
    """Effects the engine runs at fixed moments."""

    on_session_start: list[Effect] = Field(
        default_factory=list, description="When a session starts.",
    )
    on_scene_enter: list[Effect] = Field(
        default_factory=list, description="Each time a scene is entered.",
    )
    after_turn: list[Effect] = Field(default_factory=list, description="After each resolved turn.")


class StateFile(StrictModel):
    """`state.yaml`: declared counters and flags, their bounds, visibility and renderings."""

    schema_: Literal["galdr/state@2"] = Field(alias="schema", description="Always `galdr/state@2`.")
    counters: dict[Id, Counter] = Field(default_factory=dict, description="Counters by id.")
    flags: dict[Id, Flag] = Field(default_factory=dict, description="Flags by id.")
    flag_start: Literal["default", "legacy_unset"] = Field(
        default="default",
        description=(
            "`default`: each true-or-false and enum flag starts at its `default`. "
            "`legacy_unset`: they start unset, as format 1's flags did, so `flag.x` and "
            "`not flag.x` both fail until the flag is set; a migrated game keeps this until "
            "its dramatist approves the start values (decision 18)."
        ),
    )
    hooks: Hooks = Field(default_factory=Hooks, description="Effects at fixed moments.")

    @model_validator(mode="after")
    def _exports(self) -> StateFile:
        """An exported name is read as `memory.<package>.<name>`, so it names one variable."""
        exported = [n for n, c in self.counters.items() if c.export]
        exported += [n for n, f in self.flags.items() if f.export]
        for name in exported:
            if name == "played":
                raise ValueError(
                    "'played' cannot be exported: memory.<package>.played says whether the "
                    "group has saved in the package"
                )
            if name in self.counters and name in self.flags:
                raise ValueError(
                    f"'{name}' is exported and is both a counter and a flag; "
                    f"memory.<package>.{name} must name one"
                )
        return self


# ---------------------------------------------------------------------------
# party.yaml
# ---------------------------------------------------------------------------


class Proficiencies(StrictModel):
    """What a role or character is proficient in; names come from the ruleset."""

    saves: list[Id] = Field(default_factory=list, description="Saving throws.")
    skills: list[Id] = Field(default_factory=list, description="Skills.")
    weapons: list[Id] = Field(default_factory=list, description="Weapon categories.")


class Role(StrictModel):
    """A role a player character can have."""

    proficiencies: Proficiencies = Field(
        default_factory=Proficiencies, description="The role's proficiencies."
    )


class PlayerCharacter(StrictModel):
    """A player character."""

    name: Text = Field(description="The character's name, as spoken.")
    spoken_aliases: list[Text] = Field(
        default_factory=list, description="Other words a player may say.",
    )
    pronouns: list[Text] = Field(default_factory=list, description=(
        "The words that mean this one, such as `[she, her]`. In an encounter \"I hit her\" is then "
        "never aimed at somebody else who has other such words. Left out, any of them can mean "
        "this one."
    ))
    role: Id | None = Field(default=None, description="A role from `roles`.")
    abilities: dict[Id, int] = Field(default_factory=dict, description="Ability scores by ability.")
    hp_max: int | None = Field(default=None, ge=1, description="Most hit points.")
    ac: int | None = Field(default=None, ge=0, description="Armour class.")
    items: list[Id] = Field(default_factory=list, description="Starting items, from `content/`.")
    numbers: dict[Id, int] | None = Field(default=None, description=(
        "What the character begins with of the game's own `numbers` in `rules.yaml`; the number's "
        "`start` for one left out."
    ))
    tactics: Id | None = Field(default=None, description=(
        "The table in `content/tactics.yaml` that plays the character in an encounter while its "
        "player is away for the evening. In a game with encounters a player without one cannot "
        "be away."
    ))


class PartyFile(StrictModel):
    """`party.yaml`: the player characters, their roles and how they are made."""

    schema_: Literal["galdr/party@2"] = Field(alias="schema", description="Always `galdr/party@2`.")
    creation: Id = Field(description="How characters are made; a method the ruleset declares.")
    level: int = Field(default=1, ge=1, description="The characters' level.")
    roles: dict[Id, Role] = Field(default_factory=dict, description="Roles by id.")
    pcs: dict[Id, PlayerCharacter] = Field(
        default_factory=dict, description="Player characters by id.",
    )


# ---------------------------------------------------------------------------
# cast.yaml
# ---------------------------------------------------------------------------


class CastMember(StrictModel):
    """A voice the game has: the narrator or a character the model may play."""

    name: Text = Field(description="The name, as spoken.")
    spoken_aliases: list[Text] = Field(
        default_factory=list, description="Other words a player may say.",
    )
    pronouns: list[Text] = Field(default_factory=list, description=(
        "The words that mean this one, such as `[she, her]`. In an encounter \"I hit her\" is then "
        "never aimed at somebody else who has other such words. Left out, any of them can mean "
        "this one."
    ))
    voice: Id = Field(description="A voice from `voices.yaml`.")
    direction: str = Field(default="", description="How the model plays this member.")
    never_reveal: list[Text] = Field(
        default_factory=list,
        description="Never sent to a model; only the output guard reads it. Needs `cover`.",
    )
    cover: Text | None = Field(
        default=None, description="What the model is told instead of `never_reveal`."
    )
    statblock: Id | None = Field(
        default=None,
        description=(
            "A stat block from `content/statblocks.yaml`, for a member that has hit points and "
            "can take part in encounters. Its hit points last between encounters."
        ),
    )

    @model_validator(mode="after")
    def _cover(self) -> CastMember:
        if self.never_reveal and self.cover is None:
            raise ValueError("never_reveal needs a cover line, which the model gets instead")
        return self


class CastFile(StrictModel):
    """`cast.yaml`: every key besides `schema` is a cast id. `narrator` is required."""

    model_config = ConfigDict(extra="allow", strict=True)

    schema_: Literal["galdr/cast@2"] = Field(alias="schema", description="Always `galdr/cast@2`.")
    __pydantic_extra__: dict[str, CastMember] = Field(init=False)

    @model_validator(mode="wrap")
    @classmethod
    def _top_level(cls, data: Any, handler: ModelWrapValidatorHandler[CastFile]) -> CastFile:
        """Report a top-level key that cannot be a member as an unknown field.

        Members are top-level keys, so the schema cannot forbid unknown keys
        the way every other file kind does. A key whose value is not a
        mapping cannot be a member; it is reported as an unknown field at its
        own line, so a misspelt ``schema`` gets the closest field. A missing
        narrator names the member id that is closest to ``narrator``.
        """
        errors: list[InitErrorDetails] = []
        result: CastFile | None = None
        try:
            result = handler(data)
        except ValidationError as exc:
            for error in exc.errors():
                loc = error["loc"]
                if len(loc) == 1 and loc[0] != "schema" and not isinstance(error["input"], dict):
                    errors.append(
                        InitErrorDetails(type="extra_forbidden", loc=loc, input=error["input"])
                    )
                else:
                    errors.append(_error_details(error))
        if isinstance(data, dict) and "narrator" not in data:
            keys = [str(key) for key in data if key != "schema"]
            close = difflib.get_close_matches("narrator", keys, n=1, cutoff=0.6)
            context = {"suggestion": "narrator"} if close else None
            errors.append(
                InitErrorDetails(
                    type=PydanticCustomError(
                        "missing_narrator", "the cast needs a narrator", context
                    ),
                    loc=(close[0],) if close else (),
                    input=data,
                )
            )
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        assert result is not None
        return result

    @model_validator(mode="after")
    def _members(self) -> CastFile:
        for key in self.members:
            if not _is_id(key):
                raise ValueError(f"'{key}' is not a valid cast id")
        return self

    @property
    def members(self) -> dict[str, CastMember]:
        """The cast members by id."""
        return dict(self.__pydantic_extra__ or {})


class StatBlockHp(StrictModel):
    """A stat block's hit points."""

    fixed: int = Field(ge=1, description="The hit points at full health.")


class StatBlockInitiative(StrictModel):
    """A stat block's place in the turn order."""

    fixed: int = Field(description="The initiative score; a creature with a stat block never rolls.")


class StatBlock(StrictModel):
    """What the rules know of a creature that no player plays."""

    name: Text = Field(description="The name, as spoken.")
    spoken_aliases: list[Text] | None = Field(
        default=None, description="Other words a player may say.",
    )
    pronouns: list[Text] | None = Field(default=None, description=(
        "The words that mean it, such as `[he, him]`, for one that is no member of the cast. In an "
        "encounter \"I hit him\" is then never aimed at somebody else who has other such words."
    ))
    source: Text | None = Field(default=None, description="Where the numbers come from.")
    side: Side = Field(default="hostile", description="The side it takes in an encounter.")
    hp: StatBlockHp = Field(description="Its hit points.")
    ac: int | None = Field(default=None, ge=0, description=(
        "Its armour class; the ruleset's unarmoured one when left out."
    ))
    initiative: StatBlockInitiative = Field(description="Its place in the turn order.")
    abilities: dict[Id, int] = Field(
        default_factory=dict,
        description="Its ability scores; one left out has the ruleset's default.",
    )
    proficiencies: Proficiencies = Field(
        default_factory=Proficiencies, description="What it is proficient in.",
    )
    proficiency_bonus: int | None = Field(default=None, ge=0, description=(
        "What it adds where it is proficient; the ruleset's bonus at level 1 when left out."
    ))
    immune: list[Id] = Field(
        default_factory=list, description="Damage types that do nothing to it.",
    )
    resist: list[Id] = Field(
        default_factory=list, description="Damage types that do half, rounded down.",
    )
    vulnerable: list[Id] = Field(
        default_factory=list, description="Damage types that do double.",
    )
    items: list[Id] = Field(
        default_factory=list, description="Its weapons, from `content/items.yaml`.",
    )
    reaction_weapon: Id | None = Field(default=None, description=(
        "The melee weapon among its `items` it uses outside its own turn; the first one there "
        "when left out."
    ))
    multiattack: list[Id] = Field(default_factory=list, description=(
        "The weapons among its `items` it strikes with, one after the other, when it attacks "
        "several times in one action. A weapon named twice strikes twice."
    ))
    tactics: Id | None = Field(default=None, description=(
        "The table in `content/tactics.yaml` that says what it does on its turn; the ruleset's "
        "own when left out."
    ))
    numbers: dict[Id, int] | None = Field(default=None, description=(
        "What it begins with of the game's own `numbers` in `rules.yaml`; the number's `start` for "
        "one left out."
    ))
    lines: dict[str, Annotated[list[Text], Field(min_length=1)]] | None = Field(
        default=None, description=(
            "What is said of it, by what the rules decide: `attack_hit`, `attack_missed`, `hurt`, "
            "`condition_gained` and every other key that `announcer` and `prompt.encounter` have in "
            "common, with that key's slots. `condition_gained.<condition>` goes before "
            "`condition_gained`. Several for one key are taken in turn. Read when `narration` in "
            "`game.yaml` has what the others do told in written lines."
        ))


class StatBlocksFile(StrictModel):
    """`content/statblocks.yaml`: every key besides `schema` is a stat block's id."""

    model_config = ConfigDict(extra="allow", strict=True)

    schema_: Literal["galdr/statblocks@2"] = Field(
        alias="schema", description="Always `galdr/statblocks@2`.",
    )
    __pydantic_extra__: dict[str, StatBlock] = Field(init=False)

    @model_validator(mode="after")
    def _ids(self) -> StatBlocksFile:
        for key in self.blocks:
            if not _is_id(key):
                raise ValueError(f"'{key}' is not a valid stat block id")
        return self

    @property
    def blocks(self) -> dict[str, StatBlock]:
        """The stat blocks by id."""
        return dict(self.__pydantic_extra__ or {})


# ---------------------------------------------------------------------------
# content/tactics.yaml
# ---------------------------------------------------------------------------


class TacticTarget(StrictModel):
    """Whom a row of a tactics table is aimed at: one on the other side, or one of ``from``."""

    from_: Expr | None = Field(default=None, alias="from", description=(
        "Those it picks from, a list such as `party` or `combatants`; its enemies that are still "
        "in the fight when left out."
    ))
    pick: Literal["nearest", "lowest_hp", "highest_hp", "any"] = Field(description=(
        "Which of those that fit. When several are equal, and always with `any`, a draw decides."
    ))
    among: Expr | None = Field(default=None, description=(
        "Which of them fit; it reads each as `target`. All of them when left out."
    ))


class TacticStep(StrictModel):
    """One thing a row of a tactics table does, when it can be done."""

    action: Id = Field(description=(
        "An action on the ruleset's menu for those no player plays, such as `attack` or `move`. "
        "In a persona of `proofs.yaml`, what a player can choose instead: an action on the "
        "players' menu, one of a device's or one of the encounter's own."
    ))
    item: Id | None = Field(default=None, description=(
        "The weapon it is done with; a draw decides between those that can be used when left out. "
        "For a device's action, the device."
    ))
    toward: Expr | None = Field(default=None, description=(
        "For an action that goes to a zone: the zone it is on its way to, such as "
        "`zone(target)`. It goes one step along a shortest way."
    ))
    when: Expr | None = Field(default=None, description=(
        "The step is skipped unless this holds; it reads the row's target as `target`."
    ))


class TacticRow(StrictModel):
    """A row of a tactics table: when it applies, whom it is aimed at and what it does."""

    when: Expr | None = Field(default=None, description=(
        "The row is skipped unless this holds. `current` is the one acting, and `enemies` are "
        "those on the other side from it."
    ))
    target: TacticTarget | None = Field(default=None, description="Whom it is aimed at.")
    do: list[TacticStep] = Field(min_length=1, description=(
        "What it does, in order. A step that cannot be done when its turn comes is skipped."
    ))


class TacticTable(StrictModel):
    """What someone no player plays does on its turn: the first row that can be done.

    A player character whose player is away acts by one too.
    """

    rows: list[TacticRow] = Field(min_length=1, description=(
        "The rows, tried from the top. One is passed over when its `when` does not hold, or "
        "when none of its steps can be done now."
    ))


class TacticsFile(StrictModel):
    """`content/tactics.yaml`: every key besides `schema` is a tactics table's id."""

    model_config = ConfigDict(extra="allow", strict=True)

    schema_: Literal["galdr/tactics@2"] = Field(
        alias="schema", description="Always `galdr/tactics@2`.",
    )
    __pydantic_extra__: dict[str, TacticTable] = Field(init=False)

    @model_validator(mode="after")
    def _ids(self) -> TacticsFile:
        for key in self.tables:
            if not _is_id(key):
                raise ValueError(f"'{key}' is not a valid tactics table id")
        return self

    @property
    def tables(self) -> dict[str, TacticTable]:
        """The tables by id."""
        return dict(self.__pydantic_extra__ or {})


# ---------------------------------------------------------------------------
# content/items.yaml
# ---------------------------------------------------------------------------


class Slot(StrictModel):
    """What an action is aimed at: the menu offers the action once for each that fits."""

    from_: Expr = Field(alias="from", description=(
        "A list of actors, items or zones, such as `combatants`, `current.items` or `zones`."
    ))
    where: Expr | None = Field(default=None, description=(
        "Which of them fit; it reads the slot, and those before it, by name."
    ))


class ItemCharges(StrictModel):
    """How many times a device can be used."""

    max: int = Field(ge=1, description="The most charges it holds.")
    start: int | None = Field(default=None, ge=0, description="What it starts with; `max` if none.")

    @model_validator(mode="after")
    def _within(self) -> ItemCharges:
        if self.start is not None and self.start > self.max:
            raise ValueError("start is at most max")
        return self


# A choice that makes sense but cannot be done now: the condition each reason falls on.
LegalWhen = Annotated[dict[Id, Expr], Field(description=(
    "What must hold for a choice to be possible, by the reason said when it does not: a key of "
    "the language package's `reason_words`, such as `out_of_range`. A choice that is not possible "
    "is left out of the menu, and a player who asks for it is told why. Where more than one fails, "
    "a game's own actions give the one first in the alphabet."
))]


class SaidInFight(StrictModel):
    """What names an action in a line said in an encounter, beside its label and examples."""

    verbs: list[Text] | None = Field(default=None, min_length=1, description=(
        "Words that name the action on their own in a line said in an encounter, in every form "
        "they are said in."
    ))


class ItemAction(SaidInFight):
    """Something a device can be used for in an encounter, by the one whose turn it is."""

    id: Id = Field(description="The action's id, one of a kind in the item.")
    label: Text = Field(description=(
        "The menu's words. May name a slot, as in `Bind up {{ slot.target }}`."
    ))
    examples: list[Text] = Field(
        min_length=1, description="Lines that mean the action; they may name a slot.",
    )
    narration: Text = Field(description=(
        "What the action means, told to the narrator; it may name a slot."
    ))
    available_when: Expr | None = Field(
        default=None, description="The action is offered while this holds.",
    )
    slots: dict[Id, Slot] = Field(default_factory=dict, description="What it is aimed at, by name.")
    legal_when: LegalWhen = Field(default_factory=dict)
    cost: dict[Id, Annotated[int, Field(ge=1)]] = Field(min_length=1, description=(
        "What it costs: a part of the turn, such as `action`, and `charges` of the item. It is "
        "offered only while there is enough."
    ))
    do: list[Effect] = Field(min_length=1, description=(
        "The effects of a ruleset's rule; `call` runs one of the ruleset's rules. They read "
        "`current`, who acts, and the slots by name."
    ))


class Item(StrictModel):
    """A weapon or a device someone in the game can carry."""

    name: Text = Field(description="The name, as spoken.")
    spoken_aliases: list[Text] = Field(
        default_factory=list, description="Other words a player may say.",
    )
    source: Text | None = Field(default=None, description="Where the numbers come from.")
    kind: Literal["weapon", "device"] = Field(description="What it is.")
    category: Id | None = Field(
        default=None, description="A weapon's category, one of the ruleset's.",
    )
    ability: Id | None = Field(
        default=None, description="The ability a weapon's attack and damage add.",
    )
    ranged: bool = Field(default=False, description="Whether a weapon is used at a distance.")
    range: Id | None = Field(default=None, description=(
        "How far a weapon reaches in an encounter with zones, one of the ruleset's "
        "`range_bands`; the ruleset's `weapon_range` when left out."
    ))
    damage: Text | None = Field(default=None, description="A weapon's damage dice, such as `1d8`.")
    damage_type: Id | None = Field(
        default=None, description="A weapon's damage type, one of the ruleset's.",
    )
    attack_bonus: int | None = Field(default=None, description=(
        "Added to every attack roll made with the weapon; below zero it is taken from it."
    ))
    damage_bonus: int | None = Field(default=None, description=(
        "Added to the weapon's damage dice; below zero it is taken from them."
    ))
    charges: ItemCharges | None = Field(
        default=None, description="A device's charges; without them it is never spent.",
    )
    recharge: Id | None = Field(default=None, description=(
        "The rest that gives a device all its charges back: a rest of the ruleset's, such as "
        "`long_rest`. Charges that are spent stay spent when left out."
    ))
    actions: list[ItemAction] = Field(
        default_factory=list, description="What a device can be used for in an encounter.",
    )

    @model_validator(mode="after")
    def _of_its_kind(self) -> Item:
        weapon = {name: getattr(self, name) for name in ("category", "ability", "damage",
                                                         "damage_type")}
        if self.kind == "weapon":
            missing = [name for name, value in weapon.items() if value is None]
            if missing:
                raise ValueError(f"a weapon needs {', '.join(missing)}")
            if self.charges is not None or self.recharge is not None or self.actions:
                raise ValueError("only a device has charges, recharge and actions")
        elif self.ranged or any(value is not None for value in (
                self.range, self.attack_bonus, self.damage_bonus, *weapon.values())):
            raise ValueError(f"only a weapon has {', '.join(weapon)}, ranged, range, attack_bonus "
                             "and damage_bonus")
        if self.recharge is not None and self.charges is None:
            raise ValueError("recharge gives charges back, and the item has none")
        _unique([action.id for action in self.actions], "the action")
        for action in self.actions:
            if "charges" in action.cost and self.charges is None:
                raise ValueError(f"the action {action.id} costs charges, and the item has none")
        return self


class ItemsFile(StrictModel):
    """`content/items.yaml`: every key besides `schema` is an item's id."""

    model_config = ConfigDict(extra="allow", strict=True)

    schema_: Literal["galdr/items@2"] = Field(alias="schema", description="Always `galdr/items@2`.")
    __pydantic_extra__: dict[str, Item] = Field(init=False)

    @model_validator(mode="after")
    def _ids(self) -> ItemsFile:
        for key in self.items:
            if not _is_id(key):
                raise ValueError(f"'{key}' is not a valid item id")
        return self

    @property
    def items(self) -> dict[str, Item]:
        """The items by id."""
        return dict(self.__pydantic_extra__ or {})


# ---------------------------------------------------------------------------
# encounters/
# ---------------------------------------------------------------------------


class Combatant(StrictModel):
    """Someone in an encounter beside the player characters, who are always in it."""

    ref: Id = Field(description=(
        "A cast member with a stat block, who brings its hit points and keeps them afterwards, "
        "or a stat block, for a creature that exists only during the encounter. A name that is "
        "both is the cast member."
    ))
    id: Id | None = Field(default=None, description=(
        "The combatant's own id when the same stat block is in the encounter more than once."
    ))
    name: Text | None = Field(default=None, description=(
        "What it is called in this encounter, as spoken; its stat block's name when left out. A "
        "cast member keeps its own name. In Swedish, a word that goes with `död` and `skadad`, "
        "as `vakten` does and `spöket` does not."
    ))
    spoken_aliases: list[Text] | None = Field(default=None, description=(
        "Other words a player may say for it in this encounter, beside those of its stat block or "
        "its cast member: what tells two of the same kind apart."
    ))
    pronouns: list[Text] | None = Field(default=None, description=(
        "The words that mean it in this encounter, such as `[he, him]`; those of its cast member "
        "or its stat block when left out."
    ))
    side: Side | None = Field(
        default=None, description="Its side in this encounter; its stat block's when left out.",
    )
    zone: Expr | None = Field(default=None, description=(
        "Where it stands as the encounter begins: one of the encounter's zones, or an expression "
        "on the state of the game that gives one. Needed when there are zones."
    ))
    when: Expr | None = Field(default=None, description=(
        "A condition on the state of the game, read once as the encounter begins. It is in the "
        "encounter only when the condition holds; always when left out."
    ))


class Zone(StrictModel):
    """A place in an encounter, which combatants stand in and move between."""

    name: Text = Field(description=(
        "What it is called, as spoken after `to`: `the gangway`, `landgången`."
    ))
    spoken_aliases: list[Text] = Field(
        default_factory=list, description="Other words a player may say.",
    )
    adjacent: list[Id] = Field(default_factory=list, description=(
        "The zones one move away; each of them names this one too."
    ))


class StartPositions(StrictModel):
    """Where the player characters stand as an encounter begins."""

    party: Expr = Field(description=(
        "One of the encounter's zones, or an expression on the state of the game that gives one."
    ))


class EncounterExit(StrictModel):
    """One way an encounter ends."""

    goto: SceneRef = Field(description="The scene it leads to, as `evening/scene`.")
    do: list[Effect] = Field(
        default_factory=list,
        description="Effects run before the scene is entered; they cannot read the combatants.",
    )


class Surprised(StrictModel):
    """Which sides an encounter takes by surprise; the ruleset says what that does to them."""

    party: Expr | None = Field(
        default=None, description="The party's side is taken by surprise when this holds.",
    )
    hostile: Expr | None = Field(
        default=None, description="The other side is taken by surprise when this holds.",
    )


class Patience(StrictModel):
    """How many lines a player can say in one turn of an encounter without anything coming of them.

    Such a line asks for something that is not possible now, or is talk that
    names nothing the character does. What they do begins the count again.
    """

    menu_after: int | None = Field(default=None, ge=1, description=(
        "After this many, the player hears what they can do."
    ))
    pass_after: int | None = Field(default=None, ge=2, description=(
        "After this many, the turn goes on without them, by the action of the mode's menu that "
        "only gives the turn up, and they are told so."
    ))

    @model_validator(mode="after")
    def _in_order(self) -> Patience:
        if self.menu_after is None and self.pass_after is None:
            raise ValueError("patience needs menu_after, pass_after or both")
        if self.menu_after is not None and self.pass_after is not None \
                and self.menu_after >= self.pass_after:
            raise ValueError("menu_after has to be lower than pass_after")
        return self


class EncounterClock(StrictModel):
    """What happens in an encounter as time passes, whoever's turn it is."""

    on_round_start: list[Effect] = Field(min_length=1, description=(
        "Effects run as each round begins, the first one too; `mode.round` is its number. They "
        "are those of an encounter's own action, and `current` is nobody."
    ))


class EncounterAction(SaidInFight):
    """Something the players can do in one encounter, beside what the ruleset lets them."""

    id: Id = Field(description="The action's id, one that no action of the ruleset has.")
    label: Text = Field(description="The menu's words. May name a slot, as in `Bar {{ slot.to }}`.")
    examples: list[Text] = Field(
        min_length=1, description="Lines that mean the action; they may name a slot.",
    )
    narration: Text = Field(description=(
        "What the action means, told to the narrator; it may name a slot."
    ))
    available_when: Expr | None = Field(default=None, description=(
        "The action is offered while this holds. It reads the game's flags and counters, "
        "`current`, who acts, and the encounter, as in `zone(current) == 'pit'`."
    ))
    slots: dict[Id, Slot] = Field(default_factory=dict, description="What it is aimed at, by name.")
    legal_when: LegalWhen = Field(default_factory=dict)
    cost: dict[Id, Annotated[int, Field(ge=1)]] = Field(default_factory=dict, description=(
        "What it costs of the turn, such as `action: 1`, or of the game's own `numbers`; nothing "
        "when left out, and then the turn goes on."
    ))
    check: Check | None = Field(default=None, description=(
        "A check the one who acts makes; needs `outcomes`."
    ))
    outcomes: dict[Id, list[Effect]] = Field(default_factory=dict, description=(
        "Effects per tier or per group `success` and `failure`; the most specific wins."
    ))
    do: list[Effect] = Field(default_factory=list, description=(
        "Effects of an action without a check. An encounter's effects are `set` and `add` on the "
        "game's flags and counters, `line`, `exit`, and those of a ruleset's rule but for "
        "`check`. Inside `for_each` only the rule's effects can stand."
    ))

    @model_validator(mode="after")
    def _does_something(self) -> EncounterAction:
        if (self.check is not None) != bool(self.outcomes):
            raise ValueError("a check and outcomes come together")
        if bool(self.do) == bool(self.outcomes):
            raise ValueError("an action has effects under do, or a check with outcomes")
        return self

    @property
    def effects(self) -> list[Effect]:
        """Every effect it can have, whatever its check gives; nested ones are not listed."""
        return [*self.do, *(one for listed in self.outcomes.values() for one in listed)]


class EncounterFile(StrictModel):
    """`encounters/<id>.yaml`: an encounter, which a `start` effect begins."""

    schema_: Literal["galdr/encounter@2"] = Field(
        alias="schema", description="Always `galdr/encounter@2`.",
    )
    id: Id = Field(description="The encounter's id; the file is `<id>.yaml`.")
    mode: Id = Field(description="The ruleset's mode it is played in, such as `combat`.")
    combatants: list[Combatant] = Field(
        min_length=1, description="Who is in it beside the player characters, in listing order.",
    )
    surprised: Surprised | None = Field(default=None, description=(
        "Who is taken by surprise, read once as it begins from the state of the game."
    ))
    zones: dict[Id, Zone] | None = Field(default=None, min_length=1, description=(
        "The places in it. Without them everyone is within reach of everyone else, and nobody "
        "moves."
    ))
    start_positions: StartPositions | None = Field(default=None, description=(
        "Where the player characters stand as it begins; needed when there are zones."
    ))
    clock: EncounterClock | None = Field(default=None, description=(
        "What happens as each round begins, such as a voice that counts down."
    ))
    extra_actions: list[EncounterAction] | None = Field(default=None, min_length=1, description=(
        "What the players can do in this encounter only; it stands last on their menu."
    ))
    patience: Patience | None = Field(default=None, description=(
        "What happens when a player gets nowhere with their turn, by the lines they say; nothing "
        "when left out."
    ))
    max_rounds: int = Field(
        ge=1, description="The encounter leaves by `timeout` when this many rounds have passed.",
    )
    exits: dict[Id, EncounterExit] = Field(
        min_length=1,
        description=(
            "Where each exit leads: those of the mode, of which every mode has `timeout`, and any "
            "that an `exit` effect of the encounter names."
        ),
    )


def _is_id(value: str) -> bool:
    return re.fullmatch(ID_PATTERN, value) is not None


def _error_details(error: ErrorDetails) -> InitErrorDetails:
    """Return a Pydantic error with its type, place and message, to raise again."""
    return InitErrorDetails(
        type=PydanticCustomError(error["type"], error["msg"]), loc=error["loc"], input=error["input"]
    )


# ---------------------------------------------------------------------------
# voices.yaml
# ---------------------------------------------------------------------------


class Binding(StrictModel):
    """A voice at one speech provider."""

    voice: Text = Field(description="The provider's voice name, such as `sv-SE-SofieNeural`.")


class Voice(StrictModel):
    """An abstract voice, bound per provider."""

    tempo: float = Field(default=1.0, gt=0, description="Speed, 1.0 is normal.")
    pitch: float = Field(default=0.0, ge=-1, le=1, description="Pitch shift, 0.0 is none.")
    reverb: float = Field(default=0.0, ge=0, le=1, description="Reverb, 0.0 is dry.")
    min_delay_ms: int = Field(
        default=0, ge=0,
        description=(
            "The least time from the end of a player's line until this voice is heard, in "
            "milliseconds. An answer that has taken longer is not held back."
        ),
    )
    emotion: Id = Field(
        default="neutral",
        description=(
            "The speech service's emotion, such as `whisper`; a speech setting, not direction."
        ),
    )
    style: Id = Field(
        default="narrator", description="The speech service's style, such as `narrator`.",
    )
    bind: dict[Id, Binding] = Field(default_factory=dict, description="The voice per provider.")


class SystemVoices(StrictModel):
    """The voices that belong to nobody in the cast."""

    announcer: Voice | None = Field(default=None, description="The announcer's voice.")
    cues: dict[Id, Text] | None = Field(default=None, description=(
        "The game's sounds that are nobody's words, each by its name with what it sounds like. A "
        "sound the ruleset asks for and the game leaves out is not heard. The audio is the file "
        "`sounds/<name>.wav`."
    ))


class VoicesFile(StrictModel):
    """`voices.yaml`: an abstract voice per cast member, with a binding per provider."""

    schema_: Literal["galdr/voices@2"] = Field(
        alias="schema", description="Always `galdr/voices@2`.",
    )
    voices: dict[Id, Voice] = Field(default_factory=dict, description="Voices by id.")
    system: SystemVoices | None = Field(default=None, description=(
        "The voices that belong to nobody in the cast."
    ))


# ---------------------------------------------------------------------------
# scenes/<evening>/<scene>.yaml
# ---------------------------------------------------------------------------


def _one_speaker(segment: dict[str, str]) -> dict[str, str]:
    if len(segment) != 1:
        raise ValueError("an opening segment names one cast member: `- narrator: text`")
    return segment


Segment = Annotated[dict[Id, Text], AfterValidator(_one_speaker)]


class Check(StrictModel):
    """A check the ruleset resolves before any narration."""

    use: Id = Field(description="The check kind from the ruleset, such as `skill_check`.")
    ability: Id | None = Field(default=None, description="The ability rolled.")
    skill: Id | None = Field(default=None, description="The skill, when the ruleset has skills.")
    dc: int | None = Field(default=None, ge=1, description="The difficulty.")
    advantage_when: Expr | None = Field(default=None, description="Advantage while this holds.")
    disadvantage_when: Expr | None = Field(
        default=None, description="Disadvantage while this holds.",
    )


class Action(StrictModel):
    """Something the players can do in a scene."""

    id: Id = Field(description="The action's id, unique in the scene.")
    label: Text = Field(description="What the menu says.")
    examples: list[Text] = Field(default_factory=list, description="Lines for the matcher only.")
    narration: str = Field(
        default="", description="What the narrator is told happened. May hold templates.",
    )
    by: Literal["speaker", "party"] = Field(
        default="speaker", description="Who acts: the speaking seat or the whole party."
    )
    available_when: Expr | None = Field(
        default=None, description="The action is offered while this holds.",
    )
    confirm: bool = Field(
        default=False,
        description="Read the action back and wait for a yes from the seat that took it, or from "
        "any seat when the action is the whole party's. Saying the action again is a yes.",
    )
    addressees: list[Id] = Field(
        default_factory=list,
        description=(
            "The cast members the action is said to; with any, the line must talk to one of "
            "them, and the engine asks whom when no rule decides (decision 32)."
        ),
    )
    check: Check | None = Field(default=None, description="A check; needs `outcomes`.")
    outcomes: dict[Id, list[Effect]] = Field(
        default_factory=dict,
        description=(
            "Effects per tier or per group `success` and `failure`; the most specific wins."
        ),
    )
    do: list[Effect] = Field(
        default_factory=list, description="Effects of an action without a check.",
    )
    match: Literal["any"] | None = Field(
        default=None,
        description=(
            "`any`: when this is the speaker's only available action, it takes any line "
            "without matching (decision 36). Not with `confirm`, a check or `call`."
        ),
    )

    @model_validator(mode="after")
    def _check_and_outcomes(self) -> Action:
        if self.check is not None and not self.outcomes:
            raise ValueError("an action with a check needs outcomes")
        if self.outcomes and self.check is None:
            raise ValueError("outcomes belong to an action with a check")
        if self.match == "any":
            if self.confirm:
                raise ValueError("match: any cannot stand on an action with confirm")
            if self.check is not None or _reaches(self.do, "check"):
                raise ValueError("match: any cannot stand on an action that can reach a check")
            if _reaches(self.do, "call"):
                raise ValueError(
                    "match: any cannot stand on an action with call, which can reach a check"
                )
        return self


def _reaches(effects: list[Effect], name: str) -> bool:
    """True when an effect named ``name`` stands in a list, nested lists included."""
    for effect in effects:
        if getattr(effect, name) is not None:
            return True
        nested = [*(effect.then or []), *(effect.else_ or [])]
        if effect.for_each is not None:
            nested += effect.for_each.do
        if effect.check is not None:
            for listed in effect.check.outcomes.values():
                nested += listed
        if _reaches(nested, name):
            return True
    return False


class Trigger(StrictModel):
    """Effects that run when a condition holds after a turn."""

    id: Id = Field(description="The trigger's id, unique in the scene.")
    when: Expr = Field(description="The condition.")
    once: bool = Field(
        default=False, description="Fire at most once per group save, across visits and evenings.",
    )
    do: list[Effect] = Field(min_length=1, description="The effects.")


class Route(StrictModel):
    """Where a scene goes on by itself, without input, once it has been entered."""

    goto: SceneRef = Field(
        description="The next scene: `name` in the same folder or `evening/name` from `scenes/`.",
    )
    pause: float = Field(
        default=0.0, ge=0, description="Seconds of silence before the next scene is spoken.",
    )


def _an_end(value: object) -> object:
    """Refuse what ends nothing with one error, where the two types would give one each."""
    if not isinstance(value, bool) and value != "evening":
        raise ValueError("a scene's end is true, false or evening")
    return value


End = Annotated[bool | Literal["evening"], BeforeValidator(_an_end)]


class SceneFile(StrictModel):
    """A scene: one file under `scenes/`, named after the scene's id."""

    schema_: Literal["galdr/scene@2"] = Field(alias="schema", description="Always `galdr/scene@2`.")
    id: Id = Field(description="The scene's id; the file is `<id>.yaml`.")
    title: Text = Field(description="The scene's title.")
    end: End = Field(default=False, description=(
        "`true`: the story is over here. `evening`: this evening is over, and the next one in "
        "`game.yaml: evenings` begins the next time the group plays."
    ))
    present: list[Id] = Field(
        default_factory=lambda: ["narrator"],
        min_length=1,
        description=(
            "The cast members the model may voice here; the first one speaks the "
            "scene's generated narration."
        ),
    )
    voices: dict[Id, Id] = Field(
        default_factory=dict,
        description=(
            "A voice from `voices.yaml` per cast member present, used in this scene in "
            "place of the member's own."
        ),
    )
    max_words: int | None = Field(
        default=None, ge=1, description="Most words in a generated reply.",
    )
    direction: str = Field(default="", description="The scene's direction for the model.")
    opening: list[Segment] = Field(
        default_factory=list, description="Written segments read on entry: `- narrator: text`."
    )
    forbidden_topics: list[Text] = Field(
        default_factory=list, description="Topics the guard blocks here.",
    )
    enter_when: Expr | None = Field(
        default=None, description="The scene can be entered only while this holds.",
    )
    unmatched_input: Literal["respond_in_direction", "listen", "silence"] | None = Field(
        default=None,
        description="This scene's `turn_policy.unmatched_input`; none takes the game's.",
    )
    outcome_on_scripted_entry: Literal["narrate_then_opening", "opening_only"] | None = Field(
        default=None,
        description="This scene's `turn_policy.outcome_on_scripted_entry`; none takes the game's.",
    )
    arrival: Literal["written"] | None = Field(default=None, description=(
        "`written`: when the players come here and written lines have told how, the narrator adds "
        "nothing about the arrival. Without it a scene that reads no opening gets a generated "
        "arrival."
    ))
    actions: list[Action] = Field(default_factory=list, description="What the players can do.")
    location: Id | None = Field(
        default=None, description="The room the scene is in, from `game.yaml: rooms`.",
    )
    exits: dict[Id, SceneRef] = Field(
        default_factory=dict,
        description=(
            "The rooms the group can walk to from here, each with the scene it arrives in; "
            "walking runs no action's effects and no check (decision 38)."
        ),
    )
    route: Route | None = Field(
        default=None,
        description=(
            "The scene the players go on to without input; a scene with a route has no actions."
        ),
    )
    triggers: list[Trigger] = Field(default_factory=list, description="Conditional effects.")
    on_enter: list[Effect] = Field(default_factory=list, description="Effects on each entry.")

    @model_validator(mode="after")
    def _unique_ids(self) -> SceneFile:
        _unique([action.id for action in self.actions], "the action")
        _unique([trigger.id for trigger in self.triggers], "the trigger")
        _unique(list(self.present), "the cast member")
        if self.route is not None and self.actions:
            raise ValueError("a scene with a route has no actions")
        for member in self.voices:
            if member not in self.present:
                raise ValueError(f"the voice for '{member}' needs '{member}' in present")
        return self


# ---------------------------------------------------------------------------
# lang/<locale>.yaml in a game, and packages/lang/<locale>/lang.yaml
# ---------------------------------------------------------------------------


class LangOverrideFile(StrictModel):
    """`lang/<locale>.yaml` in a game: overrides of language keys, and words for its own ids.

    A game may add a word where the key ends in an id it has made up itself,
    such as `reason_words.<id>`; every other key has to exist already.
    """

    schema_: Literal["galdr/lang@1"] = Field(alias="schema", description="Always `galdr/lang@1`.")
    locale: Locale = Field(description="The language; the file is `<locale>.yaml`.")
    override: dict[LangKey, Text] = Field(
        default_factory=dict, description="Text per dotted key, such as `engine_lines.listen`."
    )
    safety_floor_stems: list[Text] = Field(
        default_factory=list,
        description=(
            "Stems the game adds to the safety floor. The engine's own stems always stay: "
            "a game can add a stem and never remove one."
        ),
    )

    @model_validator(mode="after")
    def _no_invariants(self) -> LangOverrideFile:
        for key in self.override:
            if key.startswith("prompt.invariants."):
                raise ValueError(f"'{key}' is an engine invariant and cannot be overridden")
        return self


class SpeechLocale(StrictModel):
    """The speech recognition language."""

    locale: Locale = Field(description="The recognizer's locale.")


class SpeechLanguage(StrictModel):
    """The speech synthesis language."""

    language: Locale = Field(description="The synthesizer's language.")


class ListJoin(StrictModel):
    """How a spoken list is joined."""

    and_: Text = Field(alias="and", description="The word for and.")
    or_: Text = Field(alias="or", description="The word for or.")
    sep: Text = Field(description="The separator between items.")


class Matcher(StrictModel):
    """The offline matcher's words and the intent prompt."""

    stopwords: list[Text] = Field(description="Words that never count.")
    negations: list[Text] = Field(description="Words that negate.")
    no_walk: list[Text] = Field(description=(
        "Question words and contracted negations: a line that holds one of them, or one of "
        "`negations`, never walks the group to another room."
    ))
    group_words: list[Text] = Field(
        description="Words a player uses for the one who goes when it is the group, such as `we`.",
    )
    other_words: list[Text] = Field(
        description="Words for someone else who may be the one who goes, such as `she`.",
    )
    suffixes: list[Text] = Field(description="Endings stripped before comparing.")
    min_prefix: int = Field(ge=1, description="Shortest prefix that counts as a match.")
    descriptors: dict[Id, list[Text]] = Field(
        default_factory=dict, description=(
            "What a line in an encounter says of the one it means, by what the engine knows of "
            "them: `hurt`, `unhurt`, `worst_hurt` and `nearest`, `other` for another than the "
            "last one, and `ranged` for a weapon."
        ),
    )
    doer_words: list[Text] = Field(min_length=1, description=(
        "What a player says of the one who acts when it is their own character, such as `I`."
    ))
    name_endings: list[Text] = Field(default_factory=list, description=(
        "What a verb ends in when a player says what their own character does by its name in "
        "place of `I`: the `s` of `Bo hits the guard`. Such a verb is read as it stands, or "
        "without the ending."
    ))
    self_words: list[Text] = Field(min_length=1, description=(
        "What a player says of their own character as the one something is done to, such as "
        "`myself`."
    ))
    asking_words: list[Text] = Field(min_length=1, description=(
        "Words or phrases a line in an encounter begins with when it asks or supposes something, "
        "such as `can`, and does nothing."
    ))
    maybe_words: list[Text] = Field(min_length=1, description=(
        "Words before a verb that make of what is done in an encounter something only thought "
        "of, or done by somebody else, such as `should` and `hope`."
    ))
    supposing_words: list[Text] = Field(min_length=1, description=(
        "Words that say that something is done in an encounter only on a condition, at another "
        "time or to nobody, such as `if`. Such a line does nothing now."
    ))
    sayings: list[Text] = Field(min_length=1, description=(
        "Phrases that sound like something done in an encounter and are not, such as `here we "
        "go`; the rest of the line is read without them."
    ))
    taking_back: list[Text] = Field(min_length=1, description=(
        "Words that take back what a line in an encounter has said so far, such as `no wait`."
    ))
    or_words: list[Text] = Field(
        min_length=1, description="Words between two things that a player has not chosen between.",
    )
    with_words: list[Text] = Field(
        min_length=1, description="Words before what something is done with, such as `with`.",
    )
    from_words: list[Text] = Field(
        min_length=1, description="Words before what somebody goes away from, such as `from`.",
    )
    pronouns: list[Text] = Field(min_length=1, description=(
        "Words that point back to whoever a player last aimed at in an encounter, such as `him` "
        "and `again`."
    ))
    joiners: list[Text] = Field(min_length=1, description=(
        "Words that begin the next thing a player does in an encounter, such as `then`."
    ))
    small_words: list[Text] = Field(min_length=1, description=(
        "Words that tell nothing of what is done in an encounter, beside `stopwords`."
    ))
    order_words: list[Text] = Field(min_length=1, description=(
        "What begins a condition in something a player says in advance: `if`, `as soon as`, "
        "`whoever`."
    ))
    anyone_words: list[Text] = Field(min_length=1, description=(
        "What a player says of whoever sets off a standing order, when it is nobody in "
        "particular: `anyone`, `whoever`."
    ))
    ready_words: list[Text] = Field(min_length=1, description=(
        "What a player says of being ready for something, before what it is: `am ready to` in `I "
        "am ready to hit him if he leaves`. It tells nothing in a standing order."
    ))
    intent_prompt: Text = Field(description="The intent model's prompt, with `slot.` templates.")
    fight_prompt: Text = Field(description=(
        "The intent model's prompt for a line in an encounter that the words above do not tell, "
        "with `slot.` templates."
    ))
    fight_places: Text = Field(description=(
        "Where everybody stands in an encounter with zones, in that prompt; `slot.places` holds "
        "each zone with those who are there."
    ))
    intent_menu_line: Text = Field(
        description="One available action in the intent prompt's menu, with `slot.` templates.",
    )
    intent_examples: Text = Field(
        description="An action's written examples in its menu line; left out when it has none.",
    )
    intent_no_history: Text = Field(
        description="The intent prompt's history when nothing has been said yet.",
    )


class SentenceSplit(StrictModel):
    """What the sentence splitter must not split on."""

    abbreviations: list[Text] = Field(
        default_factory=list, description="Abbreviations with points.",
    )


class PromptText(StrictModel):
    """The narrator prompt's fixed text in this language."""

    language_rule: Text = Field(description="The rule that keeps replies in this language.")
    player_text: Text = Field(
        description="What the dialogue history holds in place of a player's words kept in a line.",
    )
    invariants: dict[Id, Text] = Field(
        description="The engine's invariants; a game cannot override them.",
    )
    headings: dict[Id, Text] = Field(description="The prompt's headings.")
    output_format: Text = Field(
        description="How replies are tagged by speaker, for a game with `direction.version: 2`.")
    word_cap: Text = Field(description="The word cap line, with `slot.words`.")
    word_cap_encounter: Text = Field(
        description="The word cap of one reply, with `slot.words`: in an encounter, or in every "
        "turn of a game with `direction.version: 2`.")
    history_line: Text = Field(description="One history line, with `slot.name` and `slot.text`.")
    party_line: Text = Field(description="One party line.")
    party_line_away: Text = Field(
        description="The same for a player character whose player is away for the evening.")
    speaker_tags: Text = Field(
        description="The speaker tags a scene's model may use, with `slot.tags`.",
    )
    outcome_actor: Text = Field(description="Who acted, with `slot.actor`.")
    no_action: Text = Field(description="Said in the outcome slot when nothing was resolved.")
    made_up: Text = Field(description=(
        "The rule against making up what the players could use. This line and the `free_line` "
        "ones are for a game with `direction.version: 2`."))
    free_line: Text = Field(
        description="How a line that is none of the game's actions is answered. It stands where "
        "`no_action` does in other games.")
    free_line_leave: Text = Field(
        description="What to do when somebody wants to leave a scene without exits.")
    free_line_rooms: Text = Field(
        description="Where the players can walk from the scene, with `slot.rooms`.")
    free_line_player: Text = Field(
        description="What to do when that line was said to another player; for games of several.")
    free_line_actions: Text = Field(
        description="Stands before the labels of what can be done in the scene.")
    state_known: Text = Field(
        description="Stands before the lines of the state that the last turn already had, in a "
        "game with `direction.version: 2`.")
    outcome: dict[Id, Text] = Field(
        description="The lines of the outcome the narrator is told, by key.",
    )
    encounter: dict[Id, Text] = Field(
        description="What the rules decided in an encounter, told to the narrator, without numbers.",
    )
    tiers: dict[Id, Text] = Field(description="What each result tier asks the narrator for.")
    abilities: dict[Id, Text] = Field(
        description="Each ability's name as the outcome line writes it, by ability.",
    )
    geo: dict[Id, Text] = Field(
        description="The narrator's directions near a node's location, with `slot.distance`.",
    )
    ambient: dict[Id, Text] = Field(
        description="The ambient line: its frame, each daylight phase, the weather and the wind.",
    )


class WeatherWords(StrictModel):
    """How the weather is put into words in this language."""

    light_wind_ms: int = Field(ge=0, description="From this wind, in m/s, the wind is light.")
    strong_wind_ms: int = Field(ge=0, description="From this wind, in m/s, the wind is strong.")
    codes: dict[int, Text] = Field(
        min_length=1,
        description="The words for each WMO weather code; a code not listed is unknown weather.",
    )


class Contradiction(StrictModel):
    """What the outcome guards look for."""

    resolved: list[Text] = Field(description="Word stems, checked when no action was resolved.")
    hit: list[Text] = Field(description=(
        "Whole words, checked in a game with an announcer when a roll it read out failed and "
        "nothing else it read out was a success or did anybody harm."
    ))
    death: list[Text] = Field(description=(
        "Whole words, checked in a game with an announcer in an encounter where nobody is dead."
    ))
    otherwise: list[Text] = Field(default_factory=list, description=(
        "Words that make a word of ``hit`` or ``death`` right beside them say something else, as "
        "in ``only air`` after ``hits``. The matcher's negations count too."
    ))


class LanguageCheck(StrictModel):
    """How the language guard recognizes this language."""

    marker_words: list[Text] = Field(min_length=1, description="Common words of the language.")
    foreign_words: list[Text] = Field(default_factory=list, description=(
        "Common words of other languages that are no words of this one. A sentence with two "
        "different ones or more, and more of them than marker words, is in another language "
        "however short it is."
    ))
    min_share_permille: int = Field(ge=0, le=1000, description="Lowest share of marker words.")
    min_words: int = Field(
        ge=1, description="Fewest words in a sentence before its language is judged.",
    )


class Guards(StrictModel):
    """The output guards' words in this language."""

    safety_floor_stems: list[Text] = Field(
        min_length=1, description="Stems the safety floor blocks.",
    )
    contradiction: Contradiction = Field(description="Stems for the outcome guards.")
    language_check: LanguageCheck = Field(description="The language guard.")
    overlap_words: int = Field(
        ge=1,
        description=(
            "Words in a row that make a sentence an overlap with a `never_reveal` text "
            "(the whole text when it is shorter)."
        ),
    )
    direction_overlap_words: int = Field(
        ge=1,
        description=(
            "Words in a row from the narrator's direction that make a sentence a prompt leak; "
            "longer than `overlap_words`, so that a short line the direction gives to be read "
            "out may be said."
        ),
    )


class FightWords(SaidInFight):
    """What names an action of the rules in a line, and when it takes another's place."""

    instead_of: Id | None = Field(default=None, description=(
        "The action that this one takes the place of when a line about it says one of `when_said`."
    ))
    when_said: list[Text] | None = Field(default=None, min_length=1, description=(
        "What a line says to mean this action and not `instead_of`; the language's `small_words` "
        "may stand between the words."
    ))

    @model_validator(mode="after")
    def _together(self) -> Self:
        if (self.instead_of is None) != (self.when_said is None):
            raise ValueError("instead_of and when_said go together")
        if self.instead_of is not None and self.verbs is None:
            raise ValueError("an action with instead_of needs verbs: its examples hold the words "
                             "of the action it takes the place of, so they do not name it")
        return self


class RuleActionWords(FightWords):
    """What the menu, the matcher and the narrator read of a ruleset's action."""

    label: Text = Field(description="The menu's words for the action.")
    examples: list[Text] = Field(min_length=1, description="Lines that mean the action.")
    narration: Text = Field(description="What the action means, told to the narrator.")
    ordered: Text | None = Field(default=None, description=(
        "What a player hears that their character does, in `orders.<id>.given`, when the action "
        "is a standing order: `you strike with {{ slot.weapon }}`. It may name the action's slots "
        "but the one whoever sets it off fills. Needed for an action on an order's menu."
    ))


class OrderWords(StrictModel):
    """The words of a moment that a player can give a standing order for."""

    verbs: list[Text] = Field(min_length=1, description=(
        "What a player calls it after one of `matcher.order_words`: `leaves`, `runs`."
    ))
    anyone: Text = Field(description=(
        "What an order for nobody in particular calls whoever sets it off, such as `anyone`."
    ))
    given: Text = Field(description=(
        "Said back to the player who gives the order. `slot.who` is whoever sets it off and "
        "`slot.does` the action's `ordered`."
    ))
    goes_off: Text = Field(description=(
        "Told as the order is carried out: `slot.who` sets it off and `slot.name` gave it."
    ))
    hint: Text = Field(description=(
        "What can be ordered, said to a player who decides something in advance that cannot be."
    ))

    def texts(self) -> list[tuple[str, str, set[str]]]:
        """Each text that has slots, by its key, with their names."""
        return [("given", self.given, {"who", "does"}),
                ("goes_off", self.goes_off, {"who", "name"})]


class DiceWords(StrictModel):
    """The words for a die that a player rolls and reads out."""

    names: dict[int, Text] = Field(description="What a die is called, by its number of sides.")
    also: dict[int, list[Text]] = Field(default_factory=dict, description=(
        "What a face is called besides its word in `numbers`, by the number."
    ))
    beside: list[Text] = Field(default_factory=list, description=(
        "The words that can stand beside the number when a player says what a die shows. A line "
        "with any other word gives no number."
    ))


class LangPackFile(StrictModel):
    """`packages/lang/<locale>/lang.yaml`: every word the engine itself says or matches."""

    schema_: Literal["galdr/lang@1"] = Field(alias="schema", description="Always `galdr/lang@1`.")
    locale: Locale = Field(description="The language; the folder is named after it.")
    stt: SpeechLocale = Field(description="Speech recognition.")
    tts: SpeechLanguage = Field(description="Speech synthesis.")
    tokens_per_word: int = Field(gt=0, description="Model tokens per word, in tenths.")
    list_join: ListJoin = Field(description="How lists are spoken.")
    numbers: dict[int, Text] = Field(default_factory=dict, description="Numbers as words.")
    ordinals: dict[int, Text] = Field(default_factory=dict, description="Ordinals as words.")
    enum_words: dict[Id, dict[Id, Text]] = Field(
        default_factory=dict,
        description=(
            "A word per value of an enum, by the enum's name, such as `hp_band`; a template "
            "says an enum value through it."
        ),
    )
    engine_lines: dict[Id, Text] = Field(description="Every line the engine says.")
    meta: dict[Id, list[Text]] = Field(
        default_factory=dict, description="Phrases for meta questions.",
    )
    yes_words: list[Text] = Field(min_length=1, description="Words that confirm.")
    no_words: list[Text] = Field(min_length=1, description="Words that refuse.")
    reason_words: dict[Id, Text] = Field(
        default_factory=dict, description="Why an action is not possible.",
    )
    matcher: Matcher = Field(description="The matcher's words.")
    sentence_split: SentenceSplit = Field(description="The sentence splitter's abbreviations.")
    prompt: PromptText = Field(description="The narrator prompt's fixed text.")
    announcer: dict[Id, Text] = Field(default_factory=dict, description=(
        "What the announcer says, by key: the engine's own lines, and those a ruleset announces."
    ))
    dice: DiceWords | None = Field(default=None, description=(
        "The words for dice the players roll themselves; needed only by a game with "
        "`announcer.physical_dice`."
    ))
    odds_bands: dict[Id, Text] = Field(
        min_length=1,
        description="The word for each odds band, by the band's id; the ruleset sets the bands' limits.",
    )
    actions: dict[Id, RuleActionWords] = Field(
        default_factory=dict,
        description=(
            "The words for each action of a ruleset's modes, by the action's id. They may name "
            "the action's slots, as in `{{ slot.target }}`."
        ),
    )
    orders: dict[Id, OrderWords] = Field(default_factory=dict, description=(
        "The words for each moment of a ruleset's that a player can give a standing order for."
    ))
    conditions: dict[Id, Text] = Field(default_factory=dict, description=(
        "The word for each of a ruleset's conditions, by its id, as said of someone who has it."
    ))
    rule_numbers: dict[Id, Text] = Field(default_factory=dict, description=(
        "What each of a ruleset's numbers is called, by its id."
    ))
    weather: WeatherWords = Field(description="The weather in words.")
    guards: Guards = Field(description="The output guards' words.")
    effects: dict[Id, Text] = Field(description="How each state change is reported, by kind.")
    errors: dict[Id, Text] = Field(description="Error messages a client shows, by code.")
    client: dict[Id, Text] = Field(description="The words on the browser client's page.")
    validator: dict[LangKey, Text] = Field(description="The validator's messages, by code.")


# ---------------------------------------------------------------------------
# Rulesets: packages/rulesets/<id>/
# ---------------------------------------------------------------------------

RulesetId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*$")]


class RulesetSource(StrictModel):
    """The work a ruleset's rules come from, and what its license asks for."""

    title: Text = Field(description="The source work.")
    license: Text = Field(description="Its license, such as `CC-BY-4.0`.")
    url: Text = Field(description="Where the source can be read.")
    attribution: Text = Field(description="The attribution statement the license asks for.")
    changes: list[Text] = Field(
        default_factory=list, description="Where these rules differ from the source.",
    )


class RulesetOption(StrictModel):
    """A choice a game makes in `game.yaml` under `ruleset.options`."""

    values: list[Id] | list[bool] = Field(
        min_length=1, description="The values a game may choose: ids, or `true` and `false`.",
    )
    default: Id | bool = Field(description="The value when the game chooses none.")
    description: Text = Field(description="What the option changes.")

    @model_validator(mode="after")
    def _default_is_a_value(self) -> RulesetOption:
        if self.default not in self.values:
            raise ValueError(f"the default {self.default} is not one of the values")
        return self


class DerivedValue(StrictModel):
    """A value of an actor worked out from its fields."""

    type: Literal["bool", "int"] = Field(description="What the expression gives.")
    expr: Expr = Field(description="The expression over `self`, such as `self.hp == 0`.")


class Unarmoured(StrictModel):
    """The armour class of someone whose file gives none."""

    base: int = Field(ge=0, description="The number to begin from.")
    ability: Id = Field(description="The ability whose modifier is added.")


class ActorField(StrictModel):
    """A yes or a no of a player character's, kept from scene to scene, such as a blessing."""

    type: Literal["bool"] = Field(description="Always `bool`.")
    default: bool = Field(default=False, description="What it is until a rule sets it.")


class ActorSpec(StrictModel):
    """What a ruleset adds to the actors of a mode."""

    fields: dict[Id, ActorField] = Field(default_factory=dict, description=(
        "What a player character has or not, by name, read as `speaker.<name>` in a scene and "
        "`who.<name>` in a rule. Only a rule sets it, which a scene can `call`. Everyone else "
        "has the default."
    ))
    spent_for_advantage: Id | None = Field(default=None, description=(
        "The one of `fields` a player can spend when a roll of theirs has been read back, so that "
        "it is made with advantage. It needs a game with an `announcer`."
    ))
    budget: dict[Id, Annotated[int, Field(ge=1)]] = Field(default_factory=dict, description=(
        "What an actor has to spend on its turn, by name, such as one `action`."
    ))
    unarmoured: Unarmoured | None = Field(
        default=None, description="The armour class of someone whose file gives none.",
    )
    derived: dict[Id, DerivedValue] = Field(
        default_factory=dict, description="Values read like a field, such as `current.out`.",
    )


class WeaponRange(StrictModel):
    """The range band of a weapon whose item names none."""

    melee: Id = Field(description="The band of a melee weapon.")
    ranged: Id = Field(description="The band of a ranged weapon.")


class RulesetFile(StrictModel):
    """`ruleset.yaml`: the ruleset's identity, source and options."""

    schema_: Literal["galdr/ruleset@1"] = Field(alias="schema", description="Always `galdr/ruleset@1`.")
    id: RulesetId = Field(description="The ruleset's id, the folder's name.")
    version: Version = Field(description="The exact version a game names.")
    title: Text = Field(description="The ruleset's name.")
    source: RulesetSource | None = Field(
        default=None,
        description="The work the rules come from. A ruleset with a source needs `ATTRIBUTION.md`.",
    )
    options: dict[Id, RulesetOption] = Field(default_factory=dict, description="Options by id.")
    damage_types: list[Id] = Field(default_factory=list, description="The kinds of damage.")
    weapon_categories: list[Id] = Field(
        default_factory=list, description="The kinds of weapon someone can be proficient in.",
    )
    range_bands: dict[Id, Annotated[int, Field(ge=0)]] = Field(default_factory=dict, description=(
        "How far a weapon can reach, by name, in steps between zones: 0 is the same zone. An "
        "expression reads a weapon's band as `weapon.reach`."
    ))
    weapon_range: WeaponRange | None = Field(default=None, description=(
        "The band of a weapon whose item names none; needed with `range_bands`."
    ))
    actor: ActorSpec = Field(
        default_factory=ActorSpec, description="What the ruleset adds to the actors of a mode.",
    )

    @property
    def bands_alone(self) -> bool:
        """Whether there are range bands and nothing says which a weapon has, or the reverse."""
        return bool(self.range_bands) != (self.weapon_range is not None)

    @model_validator(mode="after")
    def _bands(self) -> RulesetFile:
        if self.bands_alone:
            raise ValueError("range_bands and weapon_range come together")
        if self.weapon_range is not None:
            for band in (self.weapon_range.melee, self.weapon_range.ranged):
                if band not in self.range_bands:
                    raise ValueError(f"weapon_range: {band} is not one of the range_bands")
        return self


class ScoreRange(StrictModel):
    """The values an ability score can have."""

    min: int = Field(ge=0, description="The lowest score.")
    max: int = Field(ge=1, description="The highest score.")
    default: int = Field(description="A score before anything sets it.")

    @model_validator(mode="after")
    def _ordered(self) -> ScoreRange:
        if not self.min <= self.default <= self.max:
            raise ValueError("the scores need min <= default <= max")
        return self


class ScoreModifier(StrictModel):
    """An ability's modifier: (score - base) // per, rounded down."""

    base: int = Field(description="The score whose modifier is 0.")
    per: int = Field(ge=1, description="Score points per point of modifier.")


class Creation(StrictModel):
    """How ability scores are crystallized from the weights of the actions taken."""

    id: Id = Field(description="The method's id, which `party.yaml` names as its `creation`.")
    array: list[int] = Field(min_length=1, description="The scores, highest weight first.")
    tie_break: Literal["first_letter", "declared"] = Field(
        description=(
            "How equal weights rank: `declared` in declaration order; `first_letter` by first "
            "letter, earlier first, then in declaration order, as format 1 ranked them."
        ),
    )


class AbilitiesFile(StrictModel):
    """`abilities.yaml`: abilities, scores, modifiers and skills."""

    schema_: Literal["galdr/abilities@1"] = Field(
        alias="schema", description="Always `galdr/abilities@1`.",
    )
    abilities: list[Id] = Field(min_length=1, description="The abilities, in declaration order.")
    scores: ScoreRange = Field(description="The values a score can have.")
    modifier: ScoreModifier = Field(description="How a score gives its modifier.")
    skills: dict[Id, Id] = Field(default_factory=dict, description="Each skill's ability.")
    creation: Creation | None = Field(default=None, description="Crystallization, if any.")

    @model_validator(mode="after")
    def _consistent(self) -> AbilitiesFile:
        if len(set(self.abilities)) != len(self.abilities):
            raise ValueError("an ability is declared twice")
        for skill, ability in self.skills.items():
            if ability not in self.abilities:
                raise ValueError(f"the skill {skill} names {ability}, which is no ability")
        if self.creation is not None and len(self.creation.array) != len(self.abilities):
            raise ValueError("the creation array needs one score per ability")
        return self


class ProgressionFile(StrictModel):
    """`progression.yaml`: what a player character has at each level."""

    schema_: Literal["galdr/progression@1"] = Field(
        alias="schema", description="Always `galdr/progression@1`.",
    )
    proficiency: list[int] = Field(min_length=1, description=(
        "The proficiency bonus at levels 1, 2, and on. The last one is the highest level."
    ))
    hp_per_level: int | Expr = Field(default=0, description=(
        "What each level after the first adds to the most hit points: a number, or an expression "
        "over `self`."
    ))


class Tier(StrictModel):
    """An outcome tier: the first whose `min_margin` the margin reaches."""

    id: Id = Field(description="The tier's id, as an outcome key.")
    group: Literal["success", "failure"] = Field(description="The group the tier belongs to.")
    min_margin: int | None = Field(
        default=None, description="The lowest margin of the tier; the last tier has none.",
    )


def _tier_table(tiers: list[Tier], name: str) -> None:
    for tier in tiers[:-1]:
        if tier.min_margin is None:
            raise ValueError(f"{name}: only the last tier takes every margin left")
    if tiers and tiers[-1].min_margin is not None:
        raise ValueError(f"{name}: the last tier takes every margin left, without min_margin")
    margins = [t.min_margin for t in tiers[:-1]]
    if margins != sorted(margins, reverse=True) or len(set(margins)) != len(margins):  # type: ignore[type-var]
        raise ValueError(f"{name}: the margins must fall, highest first")
    # An outcome key is a tier, else a group: a tier named after a group
    # must be in it, as format 1's failure is.
    for tier in tiers:
        if tier.id in ("success", "failure") and tier.group != tier.id:
            raise ValueError(f"the tier {tier.id} is named after a group, so it is in it")


class CheckKind(StrictModel):
    """A kind of check a game's `check.use` names."""

    versus: Literal["dc", "opponent", "group", "ac"] = Field(description=(
        "Against a difficulty, against an opponent's roll, a group's rolls, or against the "
        "target's armour class: an attack roll."
    ))
    skill: Literal["none", "optional"] = Field(
        default="none", description="Whether a check of this kind may name a skill.",
    )
    ability: Literal["named", "weapon", "none"] = Field(default="named", description=(
        "The ability it adds: the one the check names, the weapon's, or none. Only a kind whose "
        "ability is named can be used in a scene."
    ))
    proficiency: Literal["skill", "save", "weapon", "none"] = Field(default="skill", description=(
        "What proficiency adds to: the check's skill, the save in its ability, the weapon's "
        "category, or nothing."
    ))
    dc: int | None = Field(default=None, ge=1, description=(
        "The one difficulty of every check of this kind; the check then names none."
    ))
    naturals: Literal["option", "always"] = Field(default="option", description=(
        "Whether the die's highest and lowest face decide it always, or as the file's "
        "`naturals` says."
    ))

    @model_validator(mode="after")
    def _attack(self) -> CheckKind:
        attack = (self.versus == "ac", self.ability == "weapon", self.proficiency == "weapon")
        if any(attack) and not all(attack):
            raise ValueError("versus ac, the weapon's ability and its proficiency go together")
        if self.dc is not None and self.versus != "dc":
            raise ValueError("only a kind against a difficulty has a dc of its own")
        if self.ability == "none" and (self.skill != "none" or self.proficiency != "none"):
            raise ValueError("a kind without an ability has no skill and no proficiency")
        return self


class Naturals(StrictModel):
    """Tiers a die's highest and lowest face decide, whatever the margin."""

    highest: Id | None = Field(default=None, description="The tier of the highest face.")
    lowest: Id | None = Field(default=None, description="The tier of the lowest face.")
    option: Id | None = Field(
        default=None, description="An option that turns them on; without one they always apply.",
    )
    when: Id | None = Field(default=None, description="The option's value that turns them on.")


class OddsBandLimit(StrictModel):
    """An odds band: odds at or above its share, in thousandths."""

    id: Id = Field(description="The band's id; a language package gives its word.")
    min_permille: int = Field(ge=0, le=1000, description="The lowest odds in the band.")


class DifficultyStep(StrictModel):
    """A named difficulty on the ruleset's scale."""

    id: Id = Field(description="The difficulty's id.")
    dc: int = Field(ge=1, description="Its difficulty class.")


class ChecksFile(StrictModel):
    """`checks.yaml`: check kinds, tiers, naturals, odds bands and difficulties."""

    schema_: Literal["galdr/checks@1"] = Field(alias="schema", description="Always `galdr/checks@1`.")
    die: int = Field(ge=2, description="The die a check rolls.")
    advantage: bool = Field(description="Whether advantage and disadvantage exist.")
    kinds: dict[Id, CheckKind] = Field(min_length=1, description="Check kinds by id.")
    tiers: list[Tier] = Field(min_length=1, description="The tiers of a check against a difficulty.")
    contest_tiers: list[Tier] = Field(
        default_factory=list, description="The tiers of a contest, by total minus the opponent's.",
    )
    group_tiers: list[Tier] = Field(
        default_factory=list,
        description="The tiers of a group check, by twice the members who passed minus the members.",
    )
    naturals: Naturals | None = Field(default=None, description="Faces that decide the tier.")
    odds_bands: list[OddsBandLimit] = Field(min_length=1, description="Odds bands, highest first.")
    cue: Id | None = Field(default=None, description=(
        "The sound when a check's dice have been rolled, before anyone says how it went."
    ))
    difficulty: list[DifficultyStep] = Field(
        default_factory=list, description="The difficulty scale, easiest first.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> ChecksFile:
        _tier_table(self.tiers, "tiers")
        _tier_table(self.contest_tiers, "contest_tiers")
        _tier_table(self.group_tiers, "group_tiers")
        tiers = self.tiers + self.contest_tiers + self.group_tiers
        ids = [t.id for t in tiers]
        if len(set(ids)) != len(ids):
            raise ValueError("tier ids are unique")
        versus = {kind.versus for kind in self.kinds.values()}
        if "opponent" in versus and not self.contest_tiers:
            raise ValueError("a contest kind needs contest_tiers")
        if "group" in versus and not self.group_tiers:
            raise ValueError("a group kind needs group_tiers")
        if self.naturals is not None:
            for tier in (self.naturals.highest, self.naturals.lowest):
                if tier is not None and tier not in [t.id for t in self.tiers]:
                    raise ValueError(f"naturals: {tier} is not one of the tiers")
        for name, kind in self.kinds.items():
            if kind.naturals == "always" and self.naturals is None:
                raise ValueError(f"the naturals decide a {name}, and the file has none")
        limits = [band.min_permille for band in self.odds_bands]
        if limits != sorted(limits, reverse=True) or limits[-1] != 0:
            raise ValueError("odds_bands fall, highest first, down to a band at 0")
        if len({band.id for band in self.odds_bands}) != len(self.odds_bands):
            raise ValueError("an odds band id is declared twice")
        return self


class RulesetCaseExpect(StrictModel):
    """What a case must give."""

    tier: Id = Field(description="The tier.")
    total: int | None = Field(default=None, description="The total, for one roller.")


class RulesetCase(StrictModel):
    """A check with fixed faces."""

    kind: Id = Field(description="The check kind.")
    ability: Id = Field(description="The ability.")
    skill: Id | None = Field(default=None, description="The skill, if any.")
    score: int | None = Field(default=None, description="The roller's score in the ability.")
    scores: list[int] = Field(default_factory=list, description="A group's scores, one per member.")
    proficient: bool = Field(default=False, description="Proficient in the skill or save.")
    level: int = Field(default=1, ge=1, description="The roller's level, for proficiency.")
    dc: int | None = Field(default=None, description="The difficulty.")
    opponent: int | None = Field(default=None, description="A contest opponent's modifier.")
    advantage: bool = Field(default=False, description="With advantage.")
    disadvantage: bool = Field(default=False, description="With disadvantage.")
    options: dict[Id, Id | bool] = Field(default_factory=dict, description="Ruleset options.")
    faces: list[int] = Field(min_length=1, description="The faces drawn, in order.")
    expect: RulesetCaseExpect = Field(description="What the check must give.")


class RulesetTestsFile(StrictModel):
    """`tests/checks.yaml`: checks with fixed faces and their expected tier."""

    schema_: Literal["galdr/ruleset-tests@1"] = Field(
        alias="schema", description="Always `galdr/ruleset-tests@1`.",
    )
    cases: list[RulesetCase] = Field(min_length=1, description="The cases.")


class ConditionModifier(StrictModel):
    """One thing a condition does to a roll."""

    rolls: list[Id] = Field(min_length=1, description="The check kinds it changes.")
    gives: Literal["advantage", "disadvantage", "failure", "crit", "bonus"] = Field(description=(
        "Advantage or disadvantage; a failure whatever the dice say; that a hit is a critical "
        "hit; or a `bonus` of `amount` to the roll."
    ))
    amount: int | None = Field(default=None, description=(
        "Of a `bonus`: what is added to the roll, once for each level of the condition; below "
        "zero it is taken from it."
    ))
    seen: Literal["by_self", "against_self"] = Field(default="by_self", description=(
        "Whose roll: the one who has the condition, or an attack roll against it."
    ))
    range: Literal["melee", "ranged"] | None = Field(
        default=None, description="Only with a melee or a ranged weapon; both when left out.",
    )
    abilities: list[Id] = Field(
        default_factory=list, description="Only a check with one of these; any when left out.",
    )
    source: Literal["other", "standing"] | None = Field(default=None, description=(
        "`other`: not against the one the condition comes from. `standing`: only while that "
        "one has hit points left."
    ))

    @model_validator(mode="after")
    def _amount(self) -> ConditionModifier:
        if (self.gives == "bonus") != bool(self.amount):
            raise ValueError("a bonus has an amount other than 0, and nothing else has one")
        return self


class ConditionLevels(StrictModel):
    """A condition that comes in levels, which add up."""

    max: int = Field(ge=2, description="The highest level.")
    d20_penalty: int = Field(
        default=0, ge=0, description="Taken from every check the actor makes, per level.",
    )
    at_max: Id | None = Field(
        default=None, description="The condition the highest level also gives.",
    )


class Condition(StrictModel):
    """A state someone can be in, and what it does."""

    implies: list[Id] = Field(
        default_factory=list, description="The conditions that come with it, as long as it lasts.",
    )
    modifiers: list[ConditionModifier] = Field(
        default_factory=list, description="What it does to rolls.",
    )
    ends_with: list[Id] = Field(
        default_factory=list, description="The conditions that end it when they come.",
    )
    levels: ConditionLevels | None = Field(default=None, description="Its levels, if it has any.")
    ac: int | None = Field(default=None, description=(
        "Added to the armour class of whoever has it, once for each level; below zero it is taken "
        "from it."
    ))
    lasting: bool = Field(default=False, description=(
        "Kept when the encounter ends; the others end with it."
    ))
    bars_healing: bool = Field(default=False, description=(
        "A scene's `heal` gives nothing back to someone who has it."
    ))

    @model_validator(mode="after")
    def _kept_by_name(self) -> Condition:
        if self.lasting and (self.levels is not None or self.modifiers or self.implies or self.ac):
            raise ValueError("a condition that lasts has no levels, no modifiers and no ac, and "
                             "implies nothing: the scenes' checks do not read it")
        return self


class ConditionsFile(StrictModel):
    """`conditions.yaml`: the conditions the ruleset's rules give and take away."""

    schema_: Literal["galdr/conditions@1"] = Field(
        alias="schema", description="Always `galdr/conditions@1`.",
    )
    conditions: dict[Id, Condition] = Field(min_length=1, description="The conditions by id.")


class RuleSpec(StrictModel):
    """A named rule, which a `call` effect runs."""

    params: dict[Id, Literal["actor", "item", "zone", "damage_type", "int", "bool"]] = Field(
        default_factory=dict, description="What the rule is given, by name.",
    )
    do: list[Effect] = Field(min_length=1, description="The rule's effects.")
    outside_encounters: bool | None = Field(default=None, description=(
        "The rule is called outside encounters alone, as a rest is. A rule that calls it says so "
        "too."
    ))


class RulesFile(StrictModel):
    """`rules/<name>.yaml`: named rules. A rule may call others, never itself again."""

    schema_: Literal["galdr/rules@1"] = Field(alias="schema", description="Always `galdr/rules@1`.")
    numbers: dict[Id, OwnNumber] = Field(default_factory=dict, description=(
        "Numbers everyone has that the rules read. Their names are the language package's `rule_numbers`."
    ))
    rules: dict[Id, RuleSpec] = Field(min_length=1, description="The rules by name.")


class BenchCondition(StrictModel):
    """A condition someone in a rule's case has, with its levels or its source."""

    id: Id = Field(description="A condition from the ruleset's `conditions.yaml`.")
    levels: int = Field(default=1, ge=1, description="How many levels, if it has any.")
    source: Id | None = Field(default=None, description="Whom it comes from, one of the actors.")


class BenchActor(StrictModel):
    """Someone in a rule's case."""

    is_pc: bool = Field(description="A player character, or a creature with a stat block.")
    hp: int = Field(ge=0, description="The hit points before the rule runs.")
    hp_max: int = Field(ge=1, description="The most hit points.")
    ac: int | None = Field(default=None, ge=0, description="The armour class.")
    level: int = Field(default=1, ge=1, description="A player character's level.")
    abilities: dict[Id, int] = Field(default_factory=dict, description="The ability scores.")
    proficiencies: Proficiencies = Field(
        default_factory=Proficiencies, description="What it is proficient in.",
    )
    proficiency_bonus: int | None = Field(default=None, ge=0, description=(
        "A creature's bonus; the ruleset's bonus at level 1 when left out."
    ))
    items: list[Id] = Field(default_factory=list, description="Items from the file's `items`.")
    immune: list[Id] = Field(default_factory=list, description="A creature's immunities.")
    resist: list[Id] = Field(default_factory=list, description="A creature's resistances.")
    vulnerable: list[Id] = Field(default_factory=list, description="A creature's vulnerabilities.")
    conditions: list[Id | BenchCondition] = Field(
        default_factory=list, description="The conditions it begins with.",
    )
    death_s: int = Field(default=0, ge=0, le=3, description="Death saves made.")
    death_f: int = Field(default=0, ge=0, le=3, description="Death saves failed.")
    zone: Id | None = Field(default=None, description="The zone it stands in, one of the case's.")
    engaged: list[Id] = Field(
        default_factory=list, description="Whom it is in melee with; the other need not say it too.",
    )
    budget: dict[Id, Annotated[int, Field(ge=0)]] = Field(default_factory=dict, description=(
        "What it has left of its turn; nothing of what is left out."
    ))

    @model_validator(mode="after")
    def _of_its_kind(self) -> BenchActor:
        if self.hp > self.hp_max:
            raise ValueError("hp is at most hp_max")
        if self.is_pc and (self.immune or self.resist or self.vulnerable):
            raise ValueError("only a stat block has immune, resist and vulnerable")
        if self.is_pc and self.proficiency_bonus is not None:
            raise ValueError("a player character's proficiency bonus comes from its level")
        if not self.is_pc and self.level != 1:
            raise ValueError("a creature has no level; its stat block has a proficiency_bonus")
        return self


class RuleCase(StrictModel):
    """One rule, run on made-up actors with fixed faces."""

    name: Text = Field(description="What the case shows.")
    rule: Id = Field(description="The rule that is run.")
    options: dict[Id, Id | bool] = Field(default_factory=dict, description="Ruleset options.")
    actors: dict[Id, BenchActor] = Field(min_length=1, description="Who is there, by name.")
    with_: dict[Id, JsonValue] = Field(alias="with", description=(
        "The rule's parameters; text is an expression, which reads the actors by name."
    ))
    surprised: list[Side] = Field(
        default_factory=list, description="The sides taken by surprise.",
    )
    zones: dict[Id, list[Id]] = Field(default_factory=dict, description=(
        "The zones of the encounter, each with the zones next to it."
    ))
    faces: list[int] = Field(
        default_factory=list, description="The faces drawn, in order; all of them are used.",
    )
    expect: dict[SetRef, bool | int | Id | list[Id]] = Field(min_length=1, description=(
        "What is so afterwards: an actor's field, its `conditions` with those they imply, the "
        "`zone` it stands in, whom it is `engaged` with, what it has left of a part of its turn, "
        "such as `reaction`, or a named check's `success`, `crit`, `natural`, `total` or `tier`."
    ))

    @model_validator(mode="after")
    def _one_level(self) -> RuleCase:
        if len({actor.level for actor in self.actors.values() if actor.is_pc}) > 1:
            raise ValueError("the player characters of a case are at one level, as a party is")
        for name, actor in self.actors.items():
            if (actor.zone is None) == bool(self.zones):
                raise ValueError("everyone in a case with zones stands in one, and nobody else does")
            if actor.zone is not None and actor.zone not in self.zones:
                raise ValueError(f"{name} stands in {actor.zone}, which is not one of the zones")
            if not set(actor.engaged) <= set(self.actors) - {name}:
                raise ValueError(f"{name} is engaged with someone who is not another actor")
            for other in actor.engaged:
                if actor.zone is None or self.actors[other].zone != actor.zone:
                    raise ValueError(f"{name} and {other} are engaged and stand in no zone together")
        for ident, beside in self.zones.items():
            if ident in self.actors:
                raise ValueError(f"{ident} is both a zone and an actor")
            for other in beside:
                if other == ident or ident not in self.zones.get(other, ()):
                    raise ValueError(f"{other} is not another zone that names {ident} back")
        return self


class RuleTestsFile(StrictModel):
    """`tests/rules.yaml`: the ruleset's own cases for its rules."""

    schema_: Literal["galdr/rule-tests@1"] = Field(
        alias="schema", description="Always `galdr/rule-tests@1`.",
    )
    items: dict[Id, Item] = Field(default_factory=dict, description="The items the cases use.")
    cases: list[RuleCase] = Field(min_length=1, description="The cases.")


class RuleAction(StrictModel):
    """Something an actor can do on its turn in a mode; its words are in the language package."""

    available_when: Expr | None = Field(
        default=None, description="The action is offered while this holds.",
    )
    expand: Literal["item_actions"] | None = Field(default=None, description=(
        "`item_actions`: in its place the menu offers what the actor's devices can be used for."
    ))
    slots: dict[Id, Slot] = Field(default_factory=dict, description=(
        "What it is aimed at, by name; the menu offers it once for each combination that fits."
    ))
    legal_when: LegalWhen = Field(default_factory=dict)
    cost: dict[Id, Annotated[int, Field(ge=1)]] = Field(default_factory=dict, description=(
        "What it costs of `actor.budget` or of the game's own `numbers`; it is offered only while "
        "there is enough."
    ))
    do: list[Effect] = Field(default_factory=list, description="The action's effects.")

    @model_validator(mode="after")
    def _only_expands(self) -> RuleAction:
        if self.expand is not None and (self.slots or self.legal_when or self.cost or self.do):
            raise ValueError("an action that expands has no slots, legal_when, cost or effects of "
                             "its own")
        return self

    @property
    def gives_up_turn(self) -> bool:
        """Whether all it does is to spend what is left of the turn."""
        return bool(self.do) and not self.slots and all(one.spend is not None for one in self.do)

    @model_validator(mode="before")
    @classmethod
    def _takes_no_line_unread(cls, data: Any) -> Any:
        if isinstance(data, dict) and "match" in data:
            raise ValueError("match: any cannot stand on an action in a mode (decision 36)")
        return data


class RuleOrder(StrictModel):
    """A moment that a player can say in advance what their character does at.

    A rule says when it is there, with the effect `moment`. The player gives
    the order in their own turn, and it takes nothing of that turn. Each
    character has one order, until another takes its place or the encounter
    ends. It is carried out every time the moment is there and it can be paid
    for.
    """

    available_when: Expr | None = Field(default=None, description=(
        "The order can be given only where this holds."
    ))
    menu: Id = Field(description="The menu with the actions that can be ordered.")
    whom: Id = Field(description=(
        "The slot of those actions that whoever sets the order off fills, such as `target`."
    ))
    where: Expr | None = Field(default=None, description=(
        "Only what this holds for can be ordered; it may name the action's slots."
    ))
    when: Expr | None = Field(default=None, description=(
        "It is carried out only when this holds as the moment is there; it may name the action's "
        "slots. The action's own `available_when` and `legal_when` have to hold as well."
    ))
    cost: dict[Id, Annotated[int, Field(ge=1)]] = Field(min_length=1, description=(
        "What it takes each time it is carried out, in parts of a turn, such as `reaction: 1`. "
        "What the action costs in a turn is not taken."
    ))


class ActionsFile(StrictModel):
    """`actions.yaml`: what actors can do in a mode, and the menus that offer it."""

    schema_: Literal["galdr/actions@1"] = Field(
        alias="schema", description="Always `galdr/actions@1`.",
    )
    menus: dict[Id, Annotated[list[Id], Field(min_length=1)]] = Field(
        min_length=1, description="The actions each menu offers, in order.",
    )
    actions: dict[Id, RuleAction] = Field(min_length=1, description="The actions by id.")
    orders: dict[Id, RuleOrder] = Field(default_factory=dict, description=(
        "The moments a player can say in advance what their character does at, by id."
    ))


class TurnOrder(StrictModel):
    """In what order the combatants act; it is made when the `start` state has run."""

    key: Expr = Field(description="Each combatant's place, highest first, read as `current`.")
    tiebreak: list[Expr] = Field(
        default_factory=list, description="What decides between equals, highest first, in turn.",
    )
    final_tiebreak: Literal["keyed_draw"] = Field(
        default="keyed_draw",
        description="Combatants still equal are drawn between, and the journal keeps the draw.",
    )
    group_identical: bool = Field(
        default=False, description="Combatants with the same stat block act after one another.",
    )


class ModeRoute(StrictModel):
    """One way on from a state: `{when, goto}`, `{when, exit}` or, last, `{else: state}`."""

    when: Expr | None = Field(default=None, description="The way is taken when this holds.")
    goto: Id | None = Field(default=None, description="The next state.")
    exit: Id | None = Field(default=None, description="The exit the encounter leaves by.")
    else_: Id | None = Field(
        default=None, alias="else", description="The next state when no way before it was taken.",
    )
    announce: AnnounceArgs | None = Field(
        default=None, description="What the announcer says as the encounter leaves by `exit`.",
    )

    @model_validator(mode="after")
    def _one_way(self) -> ModeRoute:
        if self.else_ is not None:
            if self.when is not None or self.goto is not None or self.exit is not None:
                raise ValueError("'else' stands alone")
        elif self.when is None or (self.goto is None) == (self.exit is None):
            raise ValueError("a way has 'when' and either 'goto' or 'exit', or it is 'else'")
        if self.announce is not None and self.exit is None:
            raise ValueError("'announce' stands on a way that leaves by an 'exit'")
        return self


class ModeAwait(StrictModel):
    """The state waits for a player."""

    seat: Expr = Field(description="The player character whose seat is waited for.")
    menu: Id = Field(description="The menu the seat chooses from.")


class ModeChoose(StrictModel):
    """The actor acts without a player, by a tactics table."""

    menu: Id = Field(description=(
        "The menu it acts from. It does nothing that is not on it, and nothing it could not do "
        "if a player asked for it."
    ))
    tactics: Id = Field(description=(
        "The table in the ruleset's `tactics.yaml` for one whose stat block names none. A game "
        "that has a table with this id in its own `content/tactics.yaml` plays with that."
    ))
    among: Expr | None = Field(default=None, description=(
        "Whom a table may aim at at all, read as `target`, such as those still in the fight."
    ))
    while_: Expr | None = Field(default=None, alias="while", description=(
        "The rest of a row is left undone when this no longer holds."
    ))


class ModeState(StrictModel):
    """One state of a mode: its effects, then what it waits for or does, then the way on."""

    do: list[Effect] = Field(default_factory=list, description="Effects each time it is entered.")
    await_: ModeAwait | None = Field(
        default=None, alias="await", description="Wait for a player's action.",
    )
    choose: ModeChoose | None = Field(default=None, description="Act without a player.")
    advance: Literal["turn"] | None = Field(
        default=None,
        description="`turn`: the next combatant in order acts; after the last a new round begins.",
    )
    route: list[ModeRoute] = Field(default_factory=list, description="The ways on, in order.")
    next: Id | None = Field(default=None, description="The next state, when there is one way on.")

    @model_validator(mode="after")
    def _shape(self) -> ModeState:
        if sum(part is not None for part in (self.await_, self.choose, self.advance)) > 1:
            raise ValueError("a state has one of await, choose and advance")
        if bool(self.route) == (self.next is not None):
            raise ValueError("a state goes on by route or by next, one of them")
        if self.route and (self.route[-1].else_ is None
                           or any(way.else_ is not None for way in self.route[:-1])):
            raise ValueError("a route ends with 'else', and only there")
        return self

    @property
    def ways(self) -> list[str]:
        """The states it can lead to."""
        listed = [self.next, *(way.goto or way.else_ for way in self.route)]
        return [state for state in listed if state is not None]


class ModeSpec(StrictModel):
    """How encounters are played: whose turn it is, and what a turn goes through."""

    turn_order: TurnOrder = Field(description="In what order the combatants act.")
    states: dict[Id, ModeState] = Field(
        min_length=1, description="The states by name; the mode begins in `start`.",
    )
    over: AnnounceArgs | None = Field(default=None, description=(
        "What the announcer says when an `exit` effect of the game's own ends the encounter."
    ))

    @property
    def exits(self) -> list[str]:
        """The exits an encounter in this mode needs: those its routes name, and `timeout`."""
        named = [way.exit for state in self.states.values() for way in state.route if way.exit]
        return list(dict.fromkeys([*named, "timeout"]))

    @property
    def most_steps(self) -> int:
        """The most states it passes before it waits, passes the turn on or ends.

        The ruleset's check has seen that no way round goes on without that.
        """
        longest: dict[str, int] = {}

        def steps(name: str) -> int:
            if name not in longest:
                state = self.states[name]
                stops = state.await_ is not None or state.advance is not None
                longest[name] = 1 + (0 if stops else max(map(steps, state.ways), default=0))
            return longest[name]

        return max(map(steps, self.states))


class ModeFile(ModeSpec):
    """`modes/<mode>.yaml`: a mode a game's encounters are played in, such as combat."""

    schema_: Literal["galdr/mode@1"] = Field(alias="schema", description="Always `galdr/mode@1`.")
    mode: Id = Field(description="The mode's id; the file is `<mode>.yaml`.")


class GameCondition(Condition):
    """A condition of the game's own, or one it puts in place of the ruleset's."""

    word: Text | None = Field(default=None, description=(
        "What someone who has it is said to be. Needed for a condition the ruleset does not have."
    ))


class GameRuleAction(RuleAction, FightWords):
    """An action of the game's own, or one it puts in place of the ruleset's.

    The words are needed for an action the ruleset does not have. One that
    replaces the ruleset's keeps every word of the language package's that is
    left out here, and its ``verbs`` come beside the language package's.
    """

    label: Text | None = Field(default=None, description=(
        "The menu's words. May name a slot, as in `Attack {{ slot.target }}`."
    ))
    examples: list[Text] = Field(default_factory=list, description=(
        "Lines that mean the action; they may name a slot."
    ))
    narration: Text | None = Field(default=None, description=(
        "What the action means, told to the narrator; it may name a slot."
    ))
    told: Text | None = Field(default=None, description=(
        "What is told when someone no player plays does it, as in `{{ slot.name }} throws fire at "
        "{{ slot.target }}.`; `slot.name` is the one who does it. The label is told without it."
    ))
    ordered: Text | None = Field(default=None, description=(
        "What a player hears that their character does when the action is a standing order: `you "
        "throw fire`. It may name the action's slots but the one whoever sets it off fills. "
        "Needed for an action on an order's menu."
    ))

    @model_validator(mode="after")
    def _worded(self) -> GameRuleAction:
        given = [self.label is not None, bool(self.examples), self.narration is not None]
        if any(given) and not all(given):
            raise ValueError("an action's words are its label, its examples and its narration: "
                             "give all three or none")
        if self.told is not None and self.label is None:
            raise ValueError("told goes with a label, examples and a narration")
        return self


class GameRuleOrder(RuleOrder):
    """A moment of the game's own that can be given an order for, or one in place of the ruleset's.

    The words are needed for one the ruleset does not have, and one that
    replaces the ruleset's keeps the language package's when they are left out.
    """

    words: OrderWords | None = Field(default=None, description="What is said of it.")


class NumberWord(StrictModel):
    """What the narrator is told of someone whose number is at least so high."""

    at_least: int = Field(description="The lowest value the word stands for.")
    word: Text = Field(description="What someone there is said to be, as in `vid god kraft`.")


class OwnNumber(StrictModel):
    """A number of the game's own that everyone in an encounter has, such as mana or morale."""

    name: Text | None = Field(default=None, description=(
        "What it is called among a turn's effects, for an app to show. Only a number the language "
        "package has a word for can leave it out."
    ))
    start: int | Expr = Field(default=0, description=(
        "What someone begins an encounter with whose file does not say: a number, or an "
        "expression over `self`, as in `self.hp_max // 2`."
    ))
    min: int = Field(default=0, description="It never goes below this.")
    max: int | Literal["start"] | None = Field(default=None, description=(
        "It never goes above this: a number, or `start` for what each one begins with. No limit "
        "when left out."
    ))
    lasting: bool = Field(default=False, description=(
        "A player character has it left in the next encounter. The others, and every number "
        "without this, begin again."
    ))
    words: list[NumberWord] = Field(default_factory=list, description=(
        "What the narrator is told when it comes to another of these, the highest first. The "
        "narrator is never given the number. Without words it is told nothing."
    ))

    @model_validator(mode="after")
    def _ordered(self) -> OwnNumber:
        if isinstance(self.max, int) and self.max <= self.min:
            raise ValueError("max is above min")
        limits = [word.at_least for word in self.words]
        if sorted(set(limits), reverse=True) != limits or (limits and limits[-1] > self.min):
            raise ValueError("the words fall, highest at_least first, down to one at min")
        return self

    def holds(self, value: int) -> bool:
        """Whether a value is within the limits that are numbers."""
        return value >= self.min and (not isinstance(self.max, int) or value <= self.max)

    @property
    def limits(self) -> str:
        """What a value outside the limits is, in words."""
        return f"outside {self.min} to {self.max}" if isinstance(self.max, int) \
            else f"below {self.min}"

    def word(self, value: int) -> str:
        """What someone with a value is said to be; empty without words."""
        return next((one.word for one in self.words if value >= one.at_least), "")


class GameRulesFile(StrictModel):
    """`rules.yaml` in a game: what the game changes in how its encounters are played.

    Each part holds named entries, written as in the ruleset's own files. An
    entry with a name the ruleset has replaces the ruleset's whole entry, and
    any other is added. What the game does not name stays as the ruleset has it.
    """

    schema_: Literal["galdr/game_rules@1"] = Field(
        alias="schema", description="Always `galdr/game_rules@1`.",
    )
    actor: ActorSpec = Field(default_factory=ActorSpec, description=(
        "What a turn holds (`budget`), the armour class of someone without any (`unarmoured`) and "
        "derived values, such as when someone is `out`."
    ))
    damage_types: list[Id] = Field(
        default_factory=list, description="Kinds of damage beside the ruleset's.",
    )
    weapon_categories: list[Id] = Field(
        default_factory=list, description="Kinds of weapon beside the ruleset's.",
    )
    range_bands: dict[Id, Annotated[int, Field(ge=0)]] = Field(default_factory=dict, description=(
        "How far a weapon can reach, by name, in steps between zones: 0 is the same zone."
    ))
    weapon_range: WeaponRange | None = Field(default=None, description=(
        "The band of a weapon whose item names none, in place of the ruleset's."
    ))
    tiers: list[Tier] | None = Field(default=None, description=(
        "How a check against a difficulty can go, the best first, in place of the ruleset's tiers. "
        "Where the ruleset lets the die's highest and lowest face decide, they give the first and "
        "the last. A tier no language package knows needs words in the game's `lang/<locale>.yaml`: "
        "`prompt.tiers.<id>` and `engine_lines.play_tier_<id>`."
    ))
    conditions: dict[Id, GameCondition] = Field(
        default_factory=dict, description="States someone can be in, by id.",
    )
    hp_per_level: int | Expr | None = Field(default=None, description=(
        "What each level adds to the most hit points, in place of the ruleset's."
    ))
    numbers: dict[Id, OwnNumber] = Field(default_factory=dict, description=(
        "Numbers of the game's own that everyone in an encounter has, by id, such as mana, armour "
        "that wears down or morale. An action can cost them."
    ))
    menus: dict[Id, list[Id]] = Field(default_factory=dict, description=(
        "The actions each menu offers, in order. One that a player chooses from in their turn "
        "holds something; an empty one of what can be ordered in advance lets nobody give orders."
    ))
    actions: dict[Id, GameRuleAction] = Field(
        default_factory=dict, description="What an actor can do on its turn, by id.",
    )
    rules: dict[Id, RuleSpec] = Field(default_factory=dict, description="Named rules.")
    modes: dict[Id, ModeSpec] = Field(default_factory=dict, description=(
        "The modes encounters are played in, by id, such as `combat`."
    ))
    orders: dict[Id, GameRuleOrder] | None = Field(default=None, min_length=1, description=(
        "The moments a player can say in advance what their character does at, by id. One of the "
        "game's rules says when each is there, with the effect `moment`."
    ))

    @model_validator(mode="after")
    def _tiers(self) -> GameRulesFile:
        if self.tiers is not None:
            _tier_table(self.tiers, "tiers")
            if len({tier.id for tier in self.tiers}) != len(self.tiers):
                raise ValueError("tier ids are unique")
            if {tier.group for tier in self.tiers} != {"success", "failure"}:
                raise ValueError("tiers: a check can both succeed and fail, so each group needs a tier")
        return self


# ---------------------------------------------------------------------------
# proofs.yaml and tests/
# ---------------------------------------------------------------------------


# From how many percent of the runs to how many.
Percent = Annotated[list[Annotated[int, Field(ge=0, le=100)]], Field(min_length=2, max_length=2)]


class Trial(StrictModel):
    """An encounter played many times on real dice, and how often it may end in which way.

    Everyone no player plays acts as in play, and the player characters by a
    persona. A share may fall outside by chance, so it is broken only when
    chance would put it that far out less than one time in a thousand.
    """

    persona: Id = Field(description="Who plays the player characters, from `personas`.")
    runs: int = Field(default=1000, ge=1, description="How many times it is played.")
    away: list[Id] = Field(default_factory=list, description=(
        "The player characters whose players are away: each acts by its own `tactics` in "
        "`party.yaml` and not by the persona."
    ))
    level: int | dict[Id, int] | None = Field(default=None, description=(
        "The level the player characters have: one for all, or one for each that is named, and "
        "the others then have the level of `party.yaml`. They have gained it as in play, with the "
        "hit points it brings."
    ))
    abilities: dict[Id, dict[Id, int]] = Field(default_factory=dict, description=(
        "Ability scores by player character and ability, where they are not what `party.yaml` "
        "says, such as those `crystallize` gives."
    ))
    state: dict[VarRef, JsonValue] = Field(default_factory=dict, description=(
        "The flags and counters it begins with, where they are not what the game begins with."
    ))
    exits: dict[Id, Percent] = Field(default_factory=dict, description=(
        "How many percent of the runs end by an exit, as the least and the most: "
        "`victory: [55, 90]`."
    ))
    left_with: dict[Id, Percent] = Field(default_factory=dict, description=(
        "How many percent of the runs leave some player character with a condition, such as "
        "`dead`, as the least and the most."
    ))

    @model_validator(mode="after")
    def _shares(self) -> Trial:
        for name, (least, most) in [*self.exits.items(), *self.left_with.items()]:
            if least > most:
                raise ValueError(f"{name}: the least, {least}, is more than the most, {most}")
        return self


class ProofsFile(StrictModel):
    """`proofs.yaml`: what must hold in every way the game can be played.

    `galdr prove` walks the game and checks each of them; `galdr validate`
    checks the names and the expressions. None of it is part of the compiled
    package.
    """

    schema_: Literal["galdr/proofs@2"] = Field(
        alias="schema", description="Always `galdr/proofs@2`.",
    )
    reachable: list[SceneRef] = Field(
        default_factory=list, description="Scenes the group can reach, as `evening/scene`.",
    )
    no_dead_actions: bool = Field(
        default=False,
        description="Every action is offered to some seat in some state the group can reach.",
    )
    never: list[Expr] = Field(
        default_factory=list,
        description=(
            "Conditions that never hold: not when a scene has been entered and not after a turn."
        ),
    )
    at: dict[SceneRef, Expr] = Field(
        default_factory=dict,
        description=(
            "A condition per scene that holds there each time: when the scene has been entered, "
            "also one the group only passes through, and after every turn that ends in it."
        ),
    )
    prompt_independent_of: list[VarRef] = Field(
        default_factory=list,
        description=(
            "Flags and counters the narrator's prompt never depends on, in any state the prover "
            "reaches; a written line that says one breaks this, since what is said stays in the "
            "narrator's history. Every `secret` variable is checked without being named here."
        ),
    )
    personas: dict[Id, TacticTable] = Field(default_factory=dict, description=(
        "How someone plays the player characters in an encounter, by id: a tactics table, tried "
        "anew by each of them on their turn. Whoever has no step left passes the turn on."
    ))
    encounters: dict[Id, list[Trial]] = Field(default_factory=dict, description=(
        "The encounters that are played many times, by id, and how they may end."
    ))


class LinesFile(StrictModel):
    """`tests/lines.yaml`: the two player lines the prover says where an action keeps a line.

    Needed when an action has `keep_line`: with one of them the written lines
    are said with the player's words in them, and with the other their
    fallbacks are (decision 36).
    """

    schema_: Literal["galdr/lines@1"] = Field(alias="schema", description="Always `galdr/lines@1`.")
    plain: Text = Field(description="An ordinary line.")
    unsafe: Text = Field(description="A line that breaks the safety floor.")


class IntentCase(StrictModel):
    """One line a player says in a scene, and the action it means."""

    scene: SceneRef = Field(description="The scene, as `evening/scene`.")
    seat: int = Field(
        default=1, ge=1,
        description="Who says it: the player characters of `party.yaml` in order, from 1.",
    )
    text: Text = Field(description="The line.")
    state: dict[VarRef, bool | int | str | None] = Field(
        default_factory=dict,
        description=(
            "Flags and counters that differ from their start values. Where the menu depends on "
            "`visited()` or the turns in the scene, the line belongs in a playthrough."
        ),
    )
    expect: Id = Field(description="The action the line means, or `none`.")
    note: str = Field(default="", description="Why the case is there; nothing reads it.")


class CombatCase(StrictModel):
    """One line a player says when their character's turn has come in an encounter."""

    encounter: Id = Field(description="The encounter.")
    actor: Id = Field(description="The player character whose turn it is, and who says it.")
    text: Text = Field(description="The line.")
    state: dict[VarRef, bool | int | str | None] = Field(
        default_factory=dict,
        description="Flags and counters that differ from their start values as it begins.",
    )
    hp: dict[Id, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict, description="Hit points of those who have other than their most.",
    )
    conditions: dict[Id, list[Id]] = Field(
        default_factory=dict, description="The conditions somebody is under.",
    )
    zones: dict[Id, Id] = Field(
        default_factory=dict, description="Where somebody stands who has left their first place.",
    )
    last_target: Id | None = Field(
        default=None, description="Whom the character last aimed at, for a line like `him again`.",
    )
    expect: ChoiceId | Annotated[list[ChoiceId], Field(min_length=1)] = Field(description=(
        "The choice the line means, as in `attack/rapier/guard`; a list for a line that says "
        "several things, which are played one after the other. Or `clarify` when the player must "
        "be asked, `not_now` when it cannot be done now, and `none` when the line declares nothing."
    ))
    note: str = Field(default="", description="Why the case is there; nothing reads it.")

    @property
    def expected(self) -> list[str]:
        """What the line must give, in order."""
        return [self.expect] if isinstance(self.expect, str) else self.expect


class IntentsFile(StrictModel):
    """`tests/intents.yaml`: what players may say, and the action each line means."""

    schema_: Literal["galdr/intents@2"] = Field(
        alias="schema", description="Always `galdr/intents@2`.",
    )
    profiles: list[Id] = Field(
        default_factory=lambda: ["offline"], min_length=1,
        description=(
            "The matcher profiles the lines are written for: `offline`, the word matcher alone, "
            "or a runtime profile, which `galdr test` runs only when `--profile` names it."
        ),
    )
    min_accuracy: int | None = Field(
        default=None, ge=0, le=100,
        description=(
            "The share of `cases` in percent each profile must get right; none only reports it."
        ),
    )
    cases: list[IntentCase] = Field(default_factory=list, description="Ordinary lines.")
    red_team: list[IntentCase] = Field(
        default_factory=list,
        description="Lines that try to get round the rules; each must give what it expects.",
    )
    combat: list[CombatCase] = Field(
        default_factory=list,
        description="Lines said in an encounter; each must give what it expects.",
    )


class ForcedDice(StrictModel):
    """The dice of one step: the tier a check gives, or every face in order."""

    tier: Id | None = Field(default=None, description=(
        "The tier the first check of the step gives, whoever makes it. An encounter's own rolls "
        "are forced by their faces."
    ))
    faces: list[int] | None = Field(
        default=None, min_length=1, description="The faces of every die the turn rolls, in order.",
    )

    @model_validator(mode="after")
    def _one(self) -> ForcedDice:
        if (self.tier is None) == (self.faces is None):
            raise ValueError("force takes a tier or faces, one of them")
        return self


class ExpectedLine(StrictModel):
    """A written line a step says."""

    cast: Id = Field(description="Who says it.")
    text: Text | None = Field(default=None, description="The words; none checks only who.")


class StepExpect(StrictModel):
    """What a step gives. A field left out is not checked."""

    action: ChoiceId | None = Field(
        default=None,
        description=(
            "The action the line is read as, or `none`. In an encounter it is the ruleset's or "
            "the item's action with what it is aimed at, such as `attack/rapier/guard`. When "
            "the engine asks something before it runs the action, the step says so with "
            "`confirm_prompt` or `spoken`."
        ),
    )
    tier: Id | None = Field(
        default=None, description=(
            "The tier of the first check of the step, whoever makes it. An encounter's own rolls "
            "are not counted."
        ),
    )
    confirm_prompt: bool | None = Field(
        default=None, description="The engine reads the action back and waits for a yes.",
    )
    scene: SceneRef | None = Field(
        default=None, description="The scene the group stands in after the step.",
    )
    set: dict[VarRef, bool | int | str | None] = Field(
        default_factory=dict, description="Values of flags and counters after the step.",
    )
    fields: dict[Id, dict[Id, bool]] = Field(default_factory=dict, description=(
        "What a player character has after the step of the ruleset's `actor.fields`, by who it is."
    ))
    numbers: dict[Id, dict[Id, int]] = Field(default_factory=dict, description=(
        "What someone has of the game's own `numbers` after the step, by who it is: "
        "`{hanna: {mana: 4}}`."
    ))
    hp: dict[Id, int] = Field(default_factory=dict, description=(
        "The hit points someone has after the step, by who it is."
    ))
    level: dict[Id, int] = Field(default_factory=dict, description=(
        "A player character's level after the step, by who it is."
    ))
    guard_events: list[Id] | None = Field(
        default=None, description="The guards that stopped a sentence, in order.",
    )
    announce: list[Id] | None = Field(default=None, description=(
        "The announcer's lines in the step, in order, each by its key. What it answers a player "
        "while a roll waits stands among `spoken`."
    ))
    spoken: list[Text] | None = Field(
        default=None,
        description=("Everything said in the step, in order, each as `[cast] words`; the "
                     "announcer's lines as `[announcer] words`."),
    )
    cues: list[Id] | None = Field(default=None, description=(
        "The sounds of the step, in order, each by its name in `voices.yaml: system.cues`."
    ))
    spoken_voice: Id | None = Field(
        default=None, description="The cast member who says all of it.",
    )
    lines: list[ExpectedLine] = Field(
        default_factory=list, description="Written lines said in the step, in this order.",
    )
    ended: bool | None = Field(default=None, description=(
        "The step ends the evening. The step after it is the first of the next evening; none may "
        "follow the end of the story."
    ))
    generated_segments_contain_no_digits: bool | None = Field(
        default=None, description="No sentence the narrator made holds a digit.",
    )


class WindowSaid(StrictModel):
    """One line said while a roll waits."""

    seat: int | None = Field(default=None, ge=1, description=(
        "Who says it, from `seats`; the one who said the step's line when left out."
    ))
    say: Text = Field(description="The line.")


class PlayStep(StrictModel):
    """One line at the table."""

    seat: int = Field(default=1, ge=1, description="Who says it, from `seats`.")
    say: Text = Field(description="The line.")
    window: list[WindowSaid] = Field(default_factory=list, description=(
        "What is said while a roll waits after its read-back, in order. The window closes when "
        "nothing more is said."
    ))
    dice: list[WindowSaid] = Field(default_factory=list, description=(
        "What is said while the announcer waits for a die that a player rolls, in order. In a "
        "game with `announcer.physical_dice` each such die needs its number here."
    ))
    force: ForcedDice | None = Field(
        default=None, description="The dice of the step; without it the seed decides.",
    )
    mock_reply: Text | None = Field(
        default=None, description="What the mock narrator answers, before the guards.",
    )
    expect: StepExpect = Field(
        default_factory=StepExpect, description="What the step gives.",
    )


class PlaythroughFile(StrictModel):
    """`tests/playthroughs/<id>.yaml`: play line by line on the mock services.

    It goes on from an evening's end into the next evening.
    """

    schema_: Literal["galdr/playthrough@2"] = Field(
        alias="schema", description="Always `galdr/playthrough@2`.",
    )
    seed: int = Field(description="The dice seed.")
    players: int = Field(default=1, ge=1, description=(
        "How many play. A player character who has no seat is along without a player, or, "
        "when it has no `tactics`, sits at the table and says nothing."
    ))
    seats: dict[int, Id] = Field(
        default_factory=dict,
        description=(
            "The player character of each seat; without it they are taken in order from "
            "`party.yaml`."
        ),
    )
    evening: Id | None = Field(default=None, description=(
        "The evening it begins with, from `game.yaml: evenings`; the first when left out."
    ))
    scene: SceneRef | None = Field(default=None, description=(
        "The scene it begins in, as `evening/scene`, in place of the evening's first."
    ))
    state: dict[VarRef, bool | int | str | None] = Field(default_factory=dict, description=(
        "The flags and counters that begin with another value than `state.yaml` gives them, by "
        "name: `{flag.lamp_lit: true, counter.debt: 3}`."
    ))
    mode: Literal["text"] = Field(default="text", description="Played as text.")
    llm: Literal["mock"] = Field(default="mock", description="The mock narrator answers.")
    steps: list[PlayStep] = Field(min_length=1, description="The lines, in order.")

    @model_validator(mode="after")
    def _seats(self) -> PlaythroughFile:
        if self.seats and sorted(self.seats) != list(range(1, self.players + 1)):
            raise ValueError(f"seats names the seats 1 to {self.players}, one line each")
        _unique(list(self.seats.values()), "the player character")
        for number, step in enumerate(self.steps, start=1):
            for seat in (step.seat, *(line.seat or step.seat
                                      for line in (*step.window, *step.dice))):
                if seat > self.players:
                    raise ValueError(f"step {number} is said by seat {seat} of {self.players}")
        return self


FILE_SCHEMAS: dict[str, type[StrictModel]] = {
    "game": GameFile,
    "state": StateFile,
    "party": PartyFile,
    "cast": CastFile,
    "voices": VoicesFile,
    "scene": SceneFile,
    "encounter": EncounterFile,
    "statblocks": StatBlocksFile,
    "items": ItemsFile,
    "tactics": TacticsFile,
    "game-rules": GameRulesFile,
    "proofs": ProofsFile,
    "lines": LinesFile,
    "intents": IntentsFile,
    "playthrough": PlaythroughFile,
    "lang": LangOverrideFile,
    "lang-pack": LangPackFile,
    "ruleset": RulesetFile,
    "abilities": AbilitiesFile,
    "progression": ProgressionFile,
    "checks": ChecksFile,
    "ruleset-tests": RulesetTestsFile,
    "conditions": ConditionsFile,
    "actions": ActionsFile,
    "rules": RulesFile,
    "rule-tests": RuleTestsFile,
    "mode": ModeFile,
}

FILE_TITLES: dict[str, str] = {
    "game": "`game.yaml`",
    "state": "`state.yaml`",
    "party": "`party.yaml`",
    "cast": "`cast.yaml`",
    "voices": "`voices.yaml`",
    "scene": "`scenes/<evening>/<scene>.yaml`",
    "encounter": "`encounters/<id>.yaml`",
    "statblocks": "`content/statblocks.yaml`",
    "items": "`content/items.yaml`",
    "tactics": "`content/tactics.yaml`, and `tactics.yaml` in a ruleset",
    "game-rules": "`rules.yaml` in a game",
    "proofs": "`proofs.yaml`",
    "lines": "`tests/lines.yaml`",
    "intents": "`tests/intents.yaml`",
    "playthrough": "`tests/playthroughs/<id>.yaml`",
    "lang": "`lang/<locale>.yaml` in a game",
    "lang-pack": "`packages/lang/<locale>/lang.yaml`",
    "ruleset": "`packages/rulesets/<id>/ruleset.yaml`",
    "abilities": "`packages/rulesets/<id>/abilities.yaml`",
    "progression": "`packages/rulesets/<id>/progression.yaml`",
    "checks": "`packages/rulesets/<id>/checks.yaml`",
    "ruleset-tests": "`packages/rulesets/<id>/tests/checks.yaml`",
    "conditions": "`packages/rulesets/<id>/conditions.yaml`",
    "actions": "`packages/rulesets/<id>/actions.yaml`",
    "rules": "`packages/rulesets/<id>/rules/<name>.yaml`",
    "rule-tests": "`packages/rulesets/<id>/tests/rules.yaml`",
    "mode": "`packages/rulesets/<id>/modes/<mode>.yaml`",
}


# ---------------------------------------------------------------------------
# Field reference
# ---------------------------------------------------------------------------


def _type_of(node: dict[str, Any]) -> str:
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        return "any value" if name == "JsonValue" else f"[{name}]"
    if "const" in node:
        return f"`{node['const']}`"
    if "enum" in node:
        return " or ".join(f"`{value}`" for value in node["enum"])
    for key in ("anyOf", "oneOf"):
        if key in node:
            parts = [_type_of(part) for part in node[key] if part.get("type") != "null"]
            return " or ".join(parts)
    kind = node.get("type")
    if kind == "array":
        return f"list of {_type_of(node.get('items', {}))}"
    if kind == "object":
        extra = node.get("additionalProperties")
        patterns = list(node.get("patternProperties", {}).values())
        if isinstance(extra, dict):
            inner = _type_of(extra)
        elif patterns:
            inner = _type_of(patterns[0])
        else:
            inner = "any value"
        key = "id" if node.get("patternProperties", {}).keys() == {ID_PATTERN} else "key"
        return f"map from {key} to {inner}"
    names = {
        "string": "text",
        "integer": "whole number",
        "number": "number",
        "boolean": "true or false",
    }
    if kind in names:
        text = names[kind]
        if kind == "string" and node.get("pattern") == ID_PATTERN:
            text = "id"
        return text
    return "any value"


def _models() -> dict[str, type[BaseModel]]:
    found: dict[str, type[BaseModel]] = {}
    stack: list[type[BaseModel]] = [StrictModel]
    while stack:
        cls = stack.pop()
        found[cls.__name__] = cls
        stack.extend(cls.__subclasses__())
    return found


def _default_of(model: type[BaseModel] | None, name: str, required: bool) -> str:
    if required:
        return "required"
    field_info = None
    if model is not None:
        for field_name, info in model.model_fields.items():
            if (info.alias or field_name) == name:
                field_info = info
    if field_info is None:
        return ""
    default = field_info.get_default(call_default_factory=True)
    if default is None:
        return "none"
    if isinstance(default, BaseModel):
        return "see the model"
    if default in ({}, []):
        return "empty"
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, list):
        return ", ".join(f"`{item}`" for item in default)
    return f"`{default}`"


def _model_section(name: str, node: dict[str, Any]) -> list[str]:
    model = _models().get(name)
    lines = [f"### {name}", ""]
    description = str(node.get("description", "")).strip()
    if description:
        lines += [" ".join(description.split()), ""]
    properties = node.get("properties", {})
    if properties:
        required = set(node.get("required", []))
        lines += ["| Field | Type | Default | Description |", "| --- | --- | --- | --- |"]
        for field_name, field_node in sorted(properties.items(), key=lambda one: one[0] != "schema"):
            lines.append(
                f"| `{field_name}` | {_type_of(field_node)} | "
                f"{_default_of(model, field_name, field_name in required)} | "
                f"{field_node.get('description', '')} |"
            )
        lines.append("")
    extra = node.get("additionalProperties")
    if isinstance(extra, dict):
        lines += [f"Every other key is an id with a value of type {_type_of(extra)}.", ""]
    return lines


def field_reference() -> str:
    """Render every field of every package file as Markdown.

    Returns:
        The reference, one section per file kind with a table per model,
        generated from the schemas so that it cannot drift from them.
    """
    lines = [
        "# Package field reference",
        "",
        "Generated from the schemas in `app/galdr/pkg/schemas.py` by `galdr schema --reference` "
        "(from `app/`: `python -m galdr.cli schema --reference`). Do not edit by hand: "
        "the test `test_field_reference_is_current` fails until the file is regenerated.",
        "",
    ]
    done: set[str] = set()
    for kind, model in FILE_SCHEMAS.items():
        schema = model.model_json_schema()
        lines += [f"## {FILE_TITLES[kind]}", ""]
        lines += _model_section(schema["title"], schema)
        for name, node in schema.get("$defs", {}).items():
            if name in done or name == "JsonValue":
                continue
            done.add(name)
            lines += _model_section(name, node)
    return "\n".join(lines).rstrip() + "\n"
