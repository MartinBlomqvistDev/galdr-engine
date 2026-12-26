"""Every GEL expression in a game package, type-checked against its declarations.

``declarations`` turns a package's state, party, cast and scenes, and the
exported state of the packages it reads, into what an expression can read
(``galdr.expr.typecheck.Declarations``):

- ``flag.<id>``: ``bool``, an enum of its values, ``text`` (marked when it
  holds player text) or an actor id; ``counter.<id>``: a whole number;
- ``scene.id`` and ``scene.player_turns``, the scene the players are in and
  their turns in it;
- ``mode.active``, whether an encounter is being played;
- ``check.odds_permille`` (0 to 1000) and ``check.band`` after a check
  (decision 33); the band ids come from the ruleset, so until rulesets are
  packages ``check.band`` has no values;
- ``memory.<package>.<name>`` for every exported flag and counter of a
  package named under ``reads``, with its marks, and
  ``memory.<package>.played`` (decision 39);
- ``party``, the player characters; the ids of the scenes (``evening/scene``),
  the cast and the player characters; every actor's and cast member's
  ``name``.

``check_expressions`` walks every place an expression stands and checks it
with the names that place has and the sink its value goes to:

======================================  ==========================  =========
Where                                   Names                       Sink
======================================  ==========================  =========
renderings: a band's ``when``           state                       model
``{{ }}`` in a rendering, the game's    state                       model
direction, a cast member's
``direction`` and ``cover``, a scene's
``direction``, an action's ``label``,
``examples`` and ``narration``, a
``direct`` effect
``{{ }}`` in an ``opening``, a          as the effect               spoken
``line`` effect, a ``save`` line
``enter_when``, a trigger's ``when``,   state                       branch
``on_enter``, hooks, an encounter's
exits
``available_when``, ``advantage_when``  state, ``speaker``,          branch
and ``disadvantage_when``, ``do``       ``actor``, ``addressee``
an action's ``outcomes``                as ``do``, and ``check.``   branch
======================================  ==========================  =========

A ruleset's rules, actions and modes, the actions of a game's devices and the
tactics tables (``RuleWalker``) and nothing else read what an encounter holds
(``mode_declarations``): ``mode.round``, ``encounter.max_rounds``,
``encounter.surprised.<side>``, the collections ``enemies`` (the side against
the party), ``combatants`` and ``zones``, and an actor's ``side``, ``is_pc``,
``hp``, ``hp_max``, ``ac``, ``items``, ``multiattack``, ``reaction_weapon``, ``initiative``,
``init_fixed``, ``death_s``, ``death_f``, ``immune``, ``resist``,
``vulnerable``, ``budget``, the game's own ``numbers`` and the ruleset's
derived values. Where someone
stands is read with ``zone()``, ``distance()`` and ``engaged_with()``, how
far a weapon reaches as ``weapon.reach``, and whether a player character's
player is away for the evening as ``away``. Where a combatant of an encounter
begins is an expression on the state of the game that gives one of the
encounter's zones.
A mode's states also read ``current``, the combatant whose turn it is; the
``start`` state runs before there is an order, so its effects do not, and a
rule reads the parameters it is given. A game's other expressions read of it
only how a player character is when no fight is on: ``hp``, ``hp_max`` and
``has()`` with a condition that lasts. The prover tells two states apart by
them only in a game that reads them (``galdr.prove.standing``).
The exceptions are an encounter's clock and its own actions
(``EncounterWalker``) and the tactics tables, which read both.

Inside effects, ``if`` is a condition, a ``roll``'s ``plus``, an ``add``
amount and the ``amount`` of a ``damage`` or a ``heal`` are whole numbers,
and a ``set`` value is the variable's literal value (true or false, an enum
value, a whole number) or else an expression of the variable's type. A
value carries its marks into the variable only when the variable has them
(``check_assignment``). A ``roll`` names its result for the effects after it
in the same list, as ``name.total`` (gap 12); the name may not take a
namespace's, a collection's, a context name's or a name already bound.

A template is checked with ``galdr.expr.templates.check_template``, so each
hole must also be a value that can be said: text, a whole number, an actor
or cast member, a list of those, or an enum with a word for each value in
the language package's ``enum_words``. Player text is said only in a
``line`` effect with a written ``fallback``, which is said instead when the
rendered line breaks the safety floor or a forbidden topic (decision 34);
an opening or a save line has no fallback and cannot insert it. A
``roll``'s ``dice`` is a dice string (``galdr.expr.dice_grammar``).

An expression that calls a function this engine version cannot play yet,
one outside ``PURE`` and ``PLAYED``, is an ``err.not_playable`` issue
wherever it stands, so ``galdr validate`` finds it before a turn does.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

from galdr.expr.dice_grammar import parse_dice
from galdr.expr.evaluator import PURE
from galdr.expr.lexer import ExprError
from galdr.expr.parser import free_names, parse
from galdr.expr.templates import CheckedHole, CheckedTemplate, TemplateWords, check_template
from galdr.expr.typecheck import (
    BOOL,
    INT,
    TEXT,
    Checked,
    Decl,
    Declarations,
    Derived,
    GelType,
    Scope,
    Sink,
    TBinary,
    TCall,
    TConst,
    TExpr,
    TIf,
    TLocal,
    TUnary,
    check_assignment,
    check_expression,
    enum_of,
    id_of,
    list_of,
    nodes_of,
    record_of,
)
from galdr.pkg.lang import announcer_issues
from galdr.pkg.loader import DataPath, PackageIssue, SourceDoc, suggest
from galdr.pkg.schemas import (
    ID_PATTERN,
    Action,
    AnnounceArgs,
    ApplyArgs,
    CallArgs,
    CastFile,
    CheckArgs,
    Condition,
    Counter,
    Effect,
    EncounterAction,
    EncounterFile,
    FirstOf,
    Flag,
    ForEachArgs,
    GameFile,
    Item,
    ItemAction,
    ItemCharges,
    KeepLineArgs,
    PartyFile,
    PlaceArgs,
    RemoveArgs,
    RestoreArgs,
    RollArgs,
    RuleAction,
    SceneFile,
    Side,
    Slot,
    SpendArgs,
    StateFile,
    TacticStep,
    TacticTable,
    effect_name,
    nested,
)

if TYPE_CHECKING:
    from galdr.rules.rulesets import Ruleset

__all__ = [
    "ACTION",
    "CHARGES",
    "CHECK",
    "CHOICE",
    "GAME_EFFECTS",
    "IN_ENCOUNTER",
    "ITEM_KINDS",
    "MODE",
    "NUMBERS",
    "OF_THE_FIGHT",
    "OUTCOME",
    "PARAM_TYPES",
    "PLAYED",
    "ROUND",
    "RULE",
    "SELF",
    "SIDES",
    "STATE",
    "TURN",
    "Param",
    "RuleWalker",
    "Site",
    "actor_fields",
    "as_compiled",
    "check_conditions",
    "check_expressions",
    "check_start",
    "declarations",
    "every_actor",
    "is_literal_value",
    "memory_declarations",
    "mode_declarations",
    "needs_encounter",
    "rule_declarations",
    "scope_for",
    "with_combatants",
    "with_zones",
]

# The namespaces each place reads, and the context names it binds.
STATE = "state"
ACTION = "action"
OUTCOME = "outcome"
RULE = "rule"  # in an encounter, before or beside anyone's turn
MODE = "mode"  # in an encounter, on the turn of ``current``
# The same two where a game says what happens in its encounter: flags and counters are read too.
ROUND = "round"
TURN = "turn"
IN_ENCOUNTER = (RULE, MODE, ROUND, TURN)
_GLOBAL = frozenset({"flag", "counter", "scene", "memory", "mode"})

# The functions that read the session which this engine version can play, in a
# scene and in a ruleset's rules and modes. A scene's conditions do not read a
# score with ``mod``: the prover does not tell two states apart by the scores.
# In a scene ``has`` reads the conditions that last, such as death.
PLAYED = frozenset({"visited", "has"})
# Those that read the fight itself while there is one.
OF_THE_FIGHT = frozenset({"mod", "has", "distance", "engaged_with", "zone"})
PLAYED_IN_MODE = PLAYED | OF_THE_FIGHT

# The sides of an encounter; the player characters are always on ``party``.
SIDES: tuple[str, ...] = get_args(Side)
# Whether a side was taken by surprise as the encounter began, by the side.
SURPRISED = "encounter.surprised."
ITEM_KINDS = ("weapon", "device")
# The whole numbers of an actor that a rule may set.
SET_IN_RULES = frozenset({"hp", "initiative", "death_s", "death_f"})
# What a device's action costs of the device, beside its cost of the turn.
CHARGES = "charges"
# A rule also sets the game's own numbers, each by its name after this.
NUMBERS = "numbers."
# The effects a ruleset's rules, actions and modes can use, and an item's actions.
RULE_EFFECTS = frozenset({"set", "if", "for_each", "roll", "call", "check", "apply", "remove",
                          "spend", "restore", "place", "engage", "moment", "announce", "cue"})
# Those of a rule a scene calls.
_CALLED_BY_A_SCENE = frozenset({"set", "if", "for_each", "roll", "call", "spend", "restore",
                                "announce", "cue"})
# What such a rule reads of a player character beside the ruleset's own fields.
_KEPT_BETWEEN = ("name", "is_pc", "away", "hp", "hp_max", "hp_band", "level", "numbers")
# The effects of an encounter's clock and of its own actions.
ENCOUNTER_EFFECTS = (RULE_EFFECTS - {"check"}) | {"add", "line", "direct", "exit"}
# Those among them that reach out of the fight, into the game.
GAME_EFFECTS = frozenset({"set", "add", "line", "direct", "exit"})
# What a rule's parameter holds.
PARAM_TYPES: dict[str, GelType] = {
    "actor": id_of("actor"), "item": id_of("item"), "zone": id_of("zone"),
    "damage_type": id_of("damage_type"), "int": INT, "bool": BOOL,
}
# What the slots of an action choose between.
CHOICE = (id_of("actor"), id_of("item"), id_of("zone"))

# How hurt someone is; ``galdr.rules.actors.hp_band`` gives one of them.
HP_BANDS = ("unhurt", "hurt", "badly_hurt", "down")

# What the announcer says by its name.
NAMED = frozenset({"actor", "cast", "item", "zone"})

# What a row of a tactics table calls the one it is aimed at.
TARGET = "target"
ROLL = Decl(type=record_of("roll"))
CHECK = Decl(type=record_of("check"))

_ISSUE_CODES = {
    "expr.type": "err.type_mismatch",
    "expr.name": "err.unknown_ref",
    "expr.value_unknown": "err.unknown_ref",
    "expr.secret": "err.secret",
    "expr.player_text": "err.player_text",
    "expr.shadow": "err.shadow",
}


def flag_decl(name: str, flag: Flag) -> Decl:
    """The declaration of ``flag.<name>``."""
    if flag.type == "bool":
        kind = BOOL
    elif flag.type == "enum":
        kind = enum_of(flag.values, f"flag.{name}")
    elif flag.type == "text":
        kind = TEXT
    else:
        kind = id_of("actor")
    return Decl(type=kind, secret=flag.secret, player_text=flag.player_text,
                max_words=flag.max_words)


def counter_decl(counter: Counter) -> Decl:
    """The declaration of a counter."""
    return Decl(type=INT, secret=counter.secret, low=counter.min, high=counter.max)


def memory_declarations(package: str, state: StateFile) -> tuple[dict[str, Decl], tuple[str, ...]]:
    """What a reading package may read of an exporting package (decision 39).

    Args:
        package: The exporting package's id.
        state: Its ``state.yaml``.

    Returns:
        The declarations under ``memory.<package>.``, and the paths of what
        it declares without exporting.
    """
    prefix = f"memory.{package}."
    decls: dict[str, Decl] = {f"{prefix}played": Decl(type=BOOL)}
    hidden: list[str] = []
    for name, flag in state.flags.items():
        decl = flag_decl(name, flag)
        if decl.type.kind == "enum":
            decl = decl.model_copy(update={"type": enum_of(flag.values, f"{prefix}{name}")})
        if flag.export:
            decls[f"{prefix}{name}"] = decl
        else:
            hidden.append(f"{prefix}{name}")
    for name, counter in state.counters.items():
        if counter.export:
            decls[f"{prefix}{name}"] = counter_decl(counter)
        else:
            hidden.append(f"{prefix}{name}")
    return decls, tuple(hidden)


def declarations(
    state: StateFile,
    party: PartyFile | None,
    cast: CastFile,
    scene_refs: list[str],
    reads: dict[str, StateFile],
    ruleset: Ruleset | None = None,
) -> Declarations:
    """Everything an expression in this package can read.

    Args:
        state: The package's ``state.yaml``.
        party: Its ``party.yaml``, if it has one.
        cast: Its ``cast.yaml``.
        scene_refs: Its scenes as ``evening/scene``.
        reads: The ``state.yaml`` of each package it reads, by id.
        ruleset: The game's ruleset: its abilities, skills and odds bands
            are the ids ``mod``, ``proficient`` and ``check.band`` read.

    Returns:
        The declarations.
    """
    actor = id_of("actor")
    variables: dict[str, Decl] = {
        "scene.id": Decl(type=id_of("scene")),
        "scene.player_turns": Decl(type=INT, low=0),
        "mode.active": Decl(type=BOOL),
        "check.odds_permille": Decl(type=INT, low=0, high=1000),
        "check.band": Decl(type=enum_of(
            tuple(ruleset.band_ids) if ruleset is not None else (), "check.band",
        )),
        "party": Decl(type=list_of(actor)),
    }
    for name, flag in state.flags.items():
        variables[f"flag.{name}"] = flag_decl(name, flag)
    for name, counter in state.counters.items():
        variables[f"counter.{name}"] = counter_decl(counter)
    unexported: list[str] = []
    for package, read in sorted(reads.items()):
        decls, hidden = memory_declarations(package, read)
        variables.update(decls)
        unexported.extend(hidden)
    pcs = tuple(party.pcs) if party is not None else ()
    return Declarations(
        variables=variables,
        ids={
            "scene": tuple(sorted(scene_refs)), "cast": tuple(cast.members), "actor": pcs,
            "ability": tuple(ruleset.abilities) if ruleset is not None else (),
            "skill": tuple(ruleset.skills) if ruleset is not None else (),
            "condition": outlasting(ruleset) if ruleset is not None else (),
        },
        fields={
            "actor": {"name": Decl(type=TEXT), "hp": Decl(type=INT, low=0),
                      "hp_max": Decl(type=INT, low=1),
                      **{name: Decl(type=BOOL) for name in
                         (ruleset.info.actor.fields if ruleset is not None else ())}},
            "cast": {"name": Decl(type=TEXT)},
            "roll": {"total": Decl(type=INT)},
        },
        unexported=tuple(unexported),
    )


def outlasting(ruleset: Ruleset) -> tuple[str, ...]:
    """The conditions someone can have when no fight is on: those that last, and what they imply."""
    found = {one for name, condition in ruleset.conditions.items() if condition.lasting
             for one in brought(ruleset.conditions, name)}
    return tuple(name for name in ruleset.conditions if name in found)


def actor_fields(ruleset: Ruleset) -> dict[str, Decl]:
    """What a ruleset's rules and modes read of an actor, beside its derived values."""
    marks = {name: Decl(type=BOOL) for name in ruleset.info.actor.fields}
    return {**marks, **every_actor(ruleset)}


def every_actor(ruleset: Ruleset) -> dict[str, Decl]:
    """What the engine itself knows of an actor, which no ruleset can name a field after."""
    kinds = Decl(type=list_of(id_of("damage_type")))
    fields = {
        "name": Decl(type=TEXT),
        "is_pc": Decl(type=BOOL),
        "away": Decl(type=BOOL),
        "side": Decl(type=enum_of(SIDES, "actor.side")),
        "hp": Decl(type=INT, low=0),
        "hp_max": Decl(type=INT, low=1),
        "hp_band": Decl(type=enum_of(HP_BANDS, "actor.hp_band")),
        "level": Decl(type=INT, low=1),
        "ac": Decl(type=INT, low=0),
        "initiative": Decl(type=INT),
        "init_fixed": Decl(type=INT),
        "death_s": Decl(type=INT, low=0),
        "death_f": Decl(type=INT, low=0),
        "items": Decl(type=list_of(id_of("item"))),
        "multiattack": Decl(type=list_of(id_of("item"))),
        "reaction_weapon": Decl(type=id_of("item")),
        "immune": kinds, "resist": kinds, "vulnerable": kinds,
    }
    if ruleset.info.actor.budget:
        fields["budget"] = Decl(type=record_of("budget"))
    if ruleset.numbers:
        fields["numbers"] = Decl(type=record_of("numbers"))
    return fields


def check_start(decls: Declarations, source: str,
                what: str = "what a number begins with") -> str:
    """What is wrong with the expression for what a number begins with; empty when nothing is.

    It reads of ``self`` only what no encounter changes, so that it has the
    same value whenever it is asked for.
    """
    fixed = decls.model_copy(update={
        "variables": {name: decl for name, decl in decls.variables.items()
                      if name.startswith("ruleset.")},
        "fields": {**decls.fields, "actor": {name: decls.fields["actor"][name]
                                             for name in ("is_pc", "hp_max", "level")}},
        "derived": {},
    })
    scope = Scope(fixed, frozenset({"ruleset"})).bind_param("self", SELF.decl)
    try:
        tree = check_expression(source, scope, INT, Sink.BRANCH).tree
    except ExprError as exc:
        return exc.render()
    called = sorted({node.func for node in nodes_of(tree) if isinstance(node, TCall)}
                    - PURE - {"mod"})
    if called:
        return (f"{', '.join(called)} can change in an encounter, and {what} cannot.")
    for node in nodes_of(tree):
        if isinstance(node, TBinary) and node.op in ("//", "%") and not _written(node.right):
            return (f"{what} has '{node.op}' only with a number other than 0 "
                    "after it, so that it has a value for everyone.")
        if isinstance(node, TCall) and node.func == "mod" \
                and not (isinstance(node.args[0], TLocal) and node.args[0].name == "self"):
            return f"{what} has mod only of self, whose number it is."
        if isinstance(node, TCall) and node.func == "clamp":
            return (f"{what} has max and min and not clamp, which has no value "
                    "when its limits cross.")
    return ""


def _written(tree: TExpr) -> bool:
    """Whether part of an expression is a number written out, and not 0."""
    return isinstance(tree, TConst) and bool(tree.value) \
        or isinstance(tree, TUnary) and _written(tree.operand)


def with_zones(decls: Declarations, zones: Collection[str]) -> Declarations:
    """Declarations with the ids of an encounter's zones, or of every encounter's."""
    return decls.model_copy(update={"ids": {**decls.ids, "zone": tuple(sorted(set(zones)))}})


def with_combatants(decls: Declarations, encounters: Iterable[EncounterFile], *,
                    in_all: bool = False) -> Declarations:
    """Declarations where an actor is also anyone who stands in one of some encounters.

    With ``in_all``, only those who stand in every one of them.
    """
    each = [{one.id or one.ref for one in encounter.combatants} for encounter in encounters]
    listed = set.intersection(*each) if in_all and each else set().union(*each)
    actors = (*decls.ids.get("actor", ()), *sorted(listed))
    return decls.model_copy(update={"ids": {**decls.ids, "actor": actors}})


def mode_declarations(decls: Declarations, ruleset: Ruleset,
                      items: Collection[str] = ()) -> Declarations:
    """What a ruleset's rules and modes read, beside what a package declares.

    Args:
        decls: The package's declarations; ``rule_declarations`` where there
            is no package.
        ruleset: The ruleset, whose derived values an actor has.
        items: The ids of the items in the package.

    Returns:
        The declarations with the encounter's own names.
    """
    actors = Decl(type=list_of(id_of("actor")))
    derived = {
        name: Derived(type=PARAM_TYPES[value.type], expr=value.expr)
        for name, value in ruleset.info.actor.derived.items()
    }
    options = {
        f"ruleset.{name}": Decl(type=BOOL if isinstance(option.default, bool)
                                else enum_of(option.values, f"ruleset.{name}"))
        for name, option in ruleset.info.options.items()
    }
    return decls.model_copy(update={
        "variables": {
            **decls.variables,
            **options,
            "mode.round": Decl(type=INT, low=1),
            "encounter.max_rounds": Decl(type=INT, low=1),
            **{f"{SURPRISED}{side}": Decl(type=BOOL) for side in SIDES},
            "enemies": actors,
            "combatants": actors,
            "order": actors,
            "zones": Decl(type=list_of(id_of("zone"))),
        },
        "ids": {
            **decls.ids, "condition": tuple(ruleset.conditions), "item": tuple(items),
            "damage_type": tuple(ruleset.info.damage_types),
        },
        "fields": {
            **decls.fields,
            "actor": actor_fields(ruleset),
            "budget": {name: Decl(type=INT, low=0) for name in ruleset.info.actor.budget},
            "numbers": {name: Decl(type=INT, low=number.min, high=number.max
                                   if isinstance(number.max, int) else None)
                        for name, number in ruleset.numbers.items()},
            "check": {"success": Decl(type=BOOL), "crit": Decl(type=BOOL),
                      "natural": Decl(type=INT), "total": Decl(type=INT)},
            "item": {
                "name": Decl(type=TEXT), "kind": Decl(type=enum_of(ITEM_KINDS, "item.kind")),
                "ranged": Decl(type=BOOL), "ability": Decl(type=id_of("ability")),
                "damage_type": Decl(type=id_of("damage_type")),
                **({"reach": Decl(type=INT, low=0)} if ruleset.info.range_bands else {}),
            },
        },
        "derived": {**decls.derived, "actor": derived},
    })


def brought(conditions: Mapping[str, Condition], name: str) -> set[str]:
    """A condition with every one it implies, directly or by way of another."""
    found: set[str] = set()
    left = [name]
    while left:
        one = left.pop()
        if one in conditions and one not in found:
            found.add(one)
            left += conditions[one].implies
    return found


def asks_source(conditions: Mapping[str, Condition], name: str) -> bool:
    """Whether what a condition does depends on whom it comes from."""
    return any(modifier.source is not None for one in brought(conditions, name)
               for modifier in conditions[one].modifiers)


def rule_declarations(ruleset: Ruleset) -> Declarations:
    """What a ruleset's rules and modes read on their own, without a game's variables."""
    return mode_declarations(Declarations(
        variables={"party": Decl(type=list_of(id_of("actor"))), "mode.active": Decl(type=BOOL)},
        ids={"ability": tuple(ruleset.abilities), "skill": tuple(ruleset.skills)},
        fields={"roll": {"total": Decl(type=INT)}},
    ), ruleset)


def scope_for(decls: Declarations, place: str) -> Scope:
    """The names an expression reads at a kind of place, such as an action or an outcome."""
    if place == STATE:
        return Scope(decls, _GLOBAL)
    if place in IN_ENCOUNTER:
        scope = Scope(decls, frozenset({"mode", "encounter", "ruleset"})
                      | (_GLOBAL if place in (ROUND, TURN) else frozenset()))
        return scope if place in (RULE, ROUND) \
            else scope.bind_context("current", Decl(type=id_of("actor")))
    readable = _GLOBAL | {"check"} if place == OUTCOME else _GLOBAL
    scope = Scope(decls, readable)
    for name, kind in (("speaker", "actor"), ("actor", "actor"), ("addressee", "cast")):
        scope = scope.bind_context(name, Decl(type=id_of(kind)))
    return scope


class Param(NamedTuple):
    """A rule's parameter: unlike other bound names it may take a context name."""

    name: str
    decl: Decl


# The one a row of a tactics table is aimed at, as its conditions and steps read it.
AIMED = Param(TARGET, Decl(type=PARAM_TYPES["actor"]))
# The one whose number an expression says the beginning of.
SELF = Param("self", Decl(type=PARAM_TYPES["actor"]))

# A name bound inside a rule: a roll's name, which reads as a roll result, or
# a name with its own declaration, such as the item a ``for_each`` names.
Local = str | tuple[str, Decl] | Param
# What someone can do on their turn: the ruleset's, a device's or the encounter's own.
Deed = RuleAction | ItemAction | EncounterAction


def local_scope(decls: Declarations, place: str, locals_: tuple[Local, ...] = ()) -> Scope:
    """The names an expression reads at a place, with the names bound before it.

    Args:
        decls: The package's declarations.
        place: ``STATE``, ``ACTION``, ``OUTCOME``, ``RULE``, ``MODE``,
            ``ROUND`` or ``TURN``.
        locals_: Names bound earlier in the rule, in order.

    Returns:
        The scope.

    Raises:
        ExprError: A bound name takes a namespace's or an earlier name.
    """
    scope = scope_for(decls, place)
    for local in locals_:
        name, decl = (local, ROLL) if isinstance(local, str) else local
        scope = scope.bind_param(name, decl) if isinstance(local, Param) \
            else scope.bind_local(name, decl)
    return scope


def is_literal_value(decl: Decl, value: Any) -> bool:
    """Whether a ``set`` value is the variable's literal rather than an expression.

    True or false, a whole number and a bare id for a bool or enum flag are
    literals; the compiler checks them against the variable's type. Text
    for a text or actor flag or a counter, and any other text, is an
    expression.
    """
    if not isinstance(value, str):
        return True
    return decl.type.kind in ("bool", "enum") and re.fullmatch(ID_PATTERN, value) is not None


@dataclass(frozen=True)
class Site:
    """One checked expression and where it stands.

    Attributes:
        file: The file, relative to the package.
        path: Its position in the file.
        line: Its line, or None.
        source: The expression as written.
        checked: The checked expression.
    """

    file: str
    path: DataPath
    line: int | None
    source: str
    checked: Checked


@dataclass
class _Walker:
    decls: Declarations
    words: TemplateWords | None = None
    sites: list[Site] = field(default_factory=list)
    issues: list[PackageIssue] = field(default_factory=list)
    played: frozenset[str] = PLAYED
    ruleset: Ruleset | None = None

    def scope(self, place: str, rolls: tuple[Local, ...] = ()) -> Scope:
        return local_scope(self.decls, place, rolls)

    def report(self, doc: SourceDoc, path: DataPath, source: str, exc: ExprError,
               field_name: str) -> None:
        where = "" if exc.column is None else f"column {exc.column}: "
        self.issues.append(PackageIssue(
            code=_ISSUE_CODES.get(exc.code, "err.expression"),
            file=doc.file,
            line=doc.line_of(path),
            message=f"{field_name} '{source.strip()}': {where}{exc.message}",
            suggestion=exc.suggestion,
        ))

    def expression(self, doc: SourceDoc, path: DataPath, source: str, place: str,
                   expected: GelType | None, sink: Sink, rolls: tuple[str, ...] = (),
                   *, given: bool = False) -> None:
        """Check an expression; ``given`` refuses one that is written to be ``none``."""
        # An item of a list is named after the list: "never", not "0".
        named = next(str(step) for step in reversed(path) if isinstance(step, str))
        try:
            checked = check_expression(source, self.scope(place, rolls), expected, sink)
        except ExprError as exc:
            self.report(doc, path, source, exc, named)
            return
        if given and _none_in(checked.tree):
            self.issue(doc, path, "err.type_mismatch", (
                f"{named} '{source}' can be none, and it has to name "
                f"{checked.type.describe()}."))
        self.sites.append(Site(doc.file, path, doc.line_of(path), source, checked))

    def condition(self, doc: SourceDoc, path: DataPath, source: str | None, place: str,
                  sink: Sink = Sink.BRANCH, rolls: tuple[str, ...] = ()) -> None:
        if source is not None:
            self.expression(doc, path, source, place, BOOL, sink, rolls)

    def templates(self, doc: SourceDoc, path: DataPath, text: str | None, place: str,
                  sink: Sink, rolls: tuple[str, ...] = ()) -> CheckedTemplate | None:
        if not text:
            return None
        try:
            template = check_template(text, self.scope(place, rolls), sink, self.words)
        except ExprError as exc:
            self.report(doc, path, text, exc, "the template")
            return None
        for part in template.parts:
            if isinstance(part, CheckedHole):
                source = part.hole.source
                self.sites.append(Site(doc.file, path, doc.line_of(path), source, part.checked))
        return template

    def issue(self, doc: SourceDoc, path: DataPath, code: str, message: str) -> None:
        self.issues.append(PackageIssue(code=code, file=doc.file, line=doc.line_of(path),
                                        message=message))

    def found(self) -> tuple[list[Site], list[PackageIssue]]:
        """Every checked expression, and the issues with the calls that cannot be played."""
        for site in self.sites:
            called = {node.func for node in nodes_of(site.checked.tree) if isinstance(node, TCall)}
            self.issues.extend(
                PackageIssue(code="err.not_playable", file=site.file, line=site.line, message=(
                    f"the function {func} can be read in a ruleset's rules and in a device's "
                    "actions, not here." if func in PLAYED_IN_MODE
                    else f"the function {func} cannot be played yet."))
                for func in sorted(called - PURE - self.played)
            )
        return self.sites, self.issues

    def unguarded(self, doc: SourceDoc, path: DataPath, text: str | None, place: str,
                  rolls: tuple[str, ...] = ()) -> None:
        """A written line without a fallback: an opening or a save line."""
        template = self.templates(doc, path, text, place, Sink.SPOKEN, rolls)
        if template is not None and template.player_text:
            self.issue(doc, path, "err.player_text", (
                f"the template '{template.text.strip()}' inserts player text, which is said only "
                "in a line effect with a fallback, said instead when the rendered line breaks "
                "the safety floor or a forbidden topic (decision 34)."
            ))

    def line(self, doc: SourceDoc, path: DataPath, text: str, fallback: str | None,
             place: str, rolls: tuple[str, ...]) -> None:
        """A line effect: player text needs a fallback, and the fallback inserts none."""
        template = self.templates(doc, (*path, "text"), text, place, Sink.SPOKEN, rolls)
        if template is not None and template.player_text and fallback is None:
            self.issue(doc, (*path, "text"), "err.player_text", (
                f"the line '{text.strip()}' inserts player text and needs a fallback: written "
                "words said instead when the rendered line breaks the safety floor or a "
                "forbidden topic (decision 34)."
            ))
        if fallback is None:
            return
        if template is not None and not template.player_text:
            self.issue(doc, (*path, "fallback"), "err.invalid",
                       "a fallback belongs to a line that inserts player text.")
        said = self.templates(doc, (*path, "fallback"), fallback, place, Sink.SPOKEN, rolls)
        if said is not None and said.player_text:
            self.issue(doc, (*path, "fallback"), "err.player_text",
                       "a fallback is said when the player's words broke a guard, so it "
                       "inserts no player text.")

    def set_value(self, doc: SourceDoc, path: DataPath, target: str, value: Any, place: str,
                  rolls: tuple[Local, ...]) -> None:
        """One ``set``: a literal is the compiler's to check, an expression is checked here."""
        decl = self.decls.variables.get(target)
        if decl is not None and not is_literal_value(decl, value):
            self.assignment(doc, path, target, value, place, rolls)

    def standing(self, doc: SourceDoc, encounter: EncounterFile, decls: Declarations) -> None:
        """Where everyone in an encounter begins; ``decls`` knows its zones."""
        package, self.decls = self.decls, decls
        begins: list[tuple[DataPath, str | None]] = [
            (("combatants", index, "zone"), one.zone)
            for index, one in enumerate(encounter.combatants)]
        if encounter.start_positions is not None:
            begins.append((("start_positions", "party"), encounter.start_positions.party))
        for path, source in begins:
            if source is not None:
                self.expression(doc, path, source, STATE, PARAM_TYPES["zone"], Sink.BRANCH,
                                given=True)
        self.decls = package

    def call(self, doc: SourceDoc, path: DataPath, args: CallArgs, place: str,
             rolls: tuple[Local, ...]) -> None:
        """A ``call``: the rule exists, and is given exactly what it asks for."""
        rule = self.ruleset.rules.get(args.rule) if self.ruleset is not None else None
        if rule is None:
            self.issue(doc, (*path, "rule"), "err.unknown_ref",
                       f"the rule '{args.rule}' does not exist.")
            return
        if set(args.with_) != set(rule.params):
            self.issue(doc, path, "err.invalid_ref", (
                f"the rule {args.rule} takes {', '.join(rule.params) or 'nothing'}, "
                f"not {', '.join(args.with_) or 'nothing'}."))
            return
        for name, value in args.with_.items():
            self.argument(doc, (*path, "with", name), value, PARAM_TYPES[rule.params[name]],
                          place, rolls, given=rule.params[name] == "zone")

    def argument(self, doc: SourceDoc, path: DataPath, value: Any, kind: GelType, place: str,
                 rolls: tuple[Local, ...], *, given: bool = False) -> None:
        """A value for a parameter or a field: text is an expression, the rest a literal."""
        if isinstance(value, str):
            self.expression(doc, path, value, place, kind, Sink.BRANCH, rolls, given=given)
        elif (kind, type(value)) not in ((INT, int), (BOOL, bool)):
            self.issue(doc, path, "err.type_mismatch", f"{value!r} is not {kind.describe()}.")

    def targets(self, doc: SourceDoc, path: DataPath, effect: Effect, place: str,
                rolls: tuple[Local, ...]) -> None:
        """An effect on an actor's conditions or turn, which no scene can have."""

    def assignment(self, doc: SourceDoc, path: DataPath, target: str, source: str,
                   place: str, rolls: tuple[str, ...]) -> None:
        decl = self.decls.variables.get(target)
        if decl is None:
            return  # the compiler reports an undeclared variable
        try:
            checked = check_assignment(target, decl, source, self.scope(place, rolls))
        except ExprError as exc:
            self.report(doc, path, source, exc, target)
            return
        self.sites.append(Site(doc.file, path, doc.line_of(path), source, checked))

    def effects(self, doc: SourceDoc, effects: list[Effect], path: DataPath, place: str,
                rolls: tuple[str, ...] = ()) -> None:
        for index, effect in enumerate(effects):
            here = (*path, index)
            for target, value in (effect.set or {}).items():
                self.set_value(doc, (*here, "set", target), target, value, place, rolls)
            if effect.call is not None:
                self.call(doc, (*here, "call"), effect.call, place, rolls)
            self.targets(doc, here, effect, place, rolls)
            for target, amount in (effect.add or {}).items():
                if isinstance(amount, str):
                    self.assignment(doc, (*here, "add", target), target, amount, place, rolls)
            for name in ("damage", "heal"):
                amount = (getattr(effect, name) or {}).get("amount")
                if isinstance(amount, str):
                    self.expression(doc, (*here, name, "amount"), amount, place, INT, Sink.BRANCH,
                                    rolls)
            if effect.if_ is not None:
                self.condition(doc, (*here, "if"), effect.if_, place, rolls=rolls)
                self.effects(doc, effect.then or [], (*here, "then"), place, rolls)
                self.effects(doc, effect.else_ or [], (*here, "else"), place, rolls)
            if effect.line is not None:
                self.line(doc, (*here, "line"), effect.line.text, effect.line.fallback, place,
                          rolls)
            if effect.save is not None:
                self.unguarded(doc, (*here, "save", "line"), effect.save.line, place, rolls)
            if effect.direct is not None:
                self.templates(doc, (*here, "direct", "text"), effect.direct.text, place,
                               Sink.MODEL, rolls)
            if effect.roll is not None:
                self.roll(doc, (*here, "roll"), effect.roll, place, rolls)
                rolls = self.named(doc, (*here, "roll", "name"), effect.roll.name, place, rolls)
            if effect.for_each is not None:
                self.for_each(doc, (*here, "for_each"), effect.for_each, place, rolls)
            if effect.check is not None:
                rolls = self.check(doc, (*here, "check"), effect.check, place, rolls)
            if effect.keep_line is not None:
                self.keep_line(doc, (*here, "keep_line"), effect.keep_line, place)
            if effect.announce is not None:
                self.announce(doc, (*here, "announce", "slots"), effect.announce, place, rolls)

    def announce(self, doc: SourceDoc, path: DataPath, args: AnnounceArgs, place: str,
                 rolls: tuple[Local, ...]) -> None:
        """An ``announce``: each slot is something that has a name or words of its own."""
        if self.words is not None:
            for message in announcer_issues(self.words.announcer, args.key, args.slots):
                self.issue(doc, path[:-1], "err.missing_lang_key", f"{message}.")
        for name, source in args.slots.items():
            first = isinstance(source, FirstOf)
            here = (*path, name, "from") if first else (*path, name)
            text = source.from_ if isinstance(source, FirstOf) else source
            try:
                checked = check_expression(text, self.scope(place, rolls), None, Sink.SPOKEN)
            except ExprError as exc:
                self.report(doc, here, text, exc, name)
                continue
            one = checked.type.of if checked.type.kind == "list" else checked.type
            assert one is not None
            if first and (checked.type.kind != "list" or one not in CHOICE):
                self.issue(doc, here, "err.type_mismatch", (
                    f"{name} takes the first of a list of actors, items or zones, not "
                    f"{checked.type.describe()}."))
                continue
            if wrong := self.unsaid(one, checked):
                self.issue(doc, here, "err.type_mismatch", f"{name}: {wrong}.")
                continue
            self.sites.append(Site(doc.file, here, doc.line_of(here), text, checked))
            if isinstance(source, FirstOf) and source.where is not None:
                local = Param(name, Decl(type=one))
                try:
                    self.scope(place, (*rolls, local))
                except ExprError as exc:
                    self.report(doc, here, name, exc, "the slot")
                    continue
                self.condition(doc, (*path, name, "where"), source.where, place,
                               rolls=(*rolls, local))

    def unsaid(self, one: GelType, checked: Checked) -> str:
        """Why the announcer cannot say a value; empty for one it can."""
        if checked.player_text:
            return "the announcer says nothing in a player's own words"
        if one in (INT, BOOL) or one.kind not in ("id", "enum", "text"):
            return ("the announcer says names and words, not "
                    f"{one.describe()}; the dice are said in numbers by announcer.numbers_aloud")
        if one.kind == "id" and one.name not in NAMED:
            return f"{one.describe()} has no name to say"
        if one.kind == "enum" and self.words is not None \
                and any(self.words.enum_word(one, value) is None for value in one.values):
            return f"{one.describe()} has no words under enum_words in the language package"
        return ""

    def named(self, doc: SourceDoc, path: DataPath, name: str, place: str,
              rolls: tuple[Local, ...], decl: Decl = ROLL) -> tuple[Local, ...]:
        """The names bound after a result has taken its own, which must be free."""
        local = (name, decl)
        try:
            self.scope(place, (*rolls, local))
        except ExprError as exc:
            self.report(doc, path, name, exc, "name")
            return rolls
        return (*rolls, local)

    def roll(self, doc: SourceDoc, path: DataPath, args: RollArgs, place: str,
             rolls: tuple[Local, ...]) -> None:
        """A ``roll``: its dice and what is added; a weapon's dice belong to a rule."""
        if args.dice is not None:
            try:
                parse_dice(args.dice)
            except ExprError as exc:
                self.report(doc, (*path, "dice"), args.dice, exc, "dice")
        if isinstance(args.plus, str):
            self.expression(doc, (*path, "plus"), args.plus, place, INT, Sink.BRANCH, rolls)
        self.in_a_rule(doc, path, args, ("weapon", "crit", "times"), place, rolls)

    def in_a_rule(self, doc: SourceDoc, path: DataPath, args: RollArgs | CheckArgs,
                  names: tuple[str, ...], place: str, rolls: tuple[Local, ...]) -> None:
        """The parts of a roll or a check that only a ruleset's rule may have."""
        for name in names:
            if getattr(args, name) is not None:
                self.issue(doc, (*path, name), "err.invalid",
                           f"{name} stands in a ruleset's rule or an item's action, not here.")

    def check(self, doc: SourceDoc, path: DataPath, args: CheckArgs, place: str,
              rolls: tuple[Local, ...]) -> tuple[Local, ...]:
        """A ``check`` with its outcomes; the names after it are the ones before it."""
        self.in_a_rule(doc, path, args, ("name", "by", "target", "weapon", "plus",
                                         "advantage_when", "disadvantage_when"), place, rolls)
        for tier, listed in args.outcomes.items():
            self.effects(doc, listed, (*path, "outcomes", tier), OUTCOME, rolls)
        return rolls

    def for_each(self, doc: SourceDoc, path: DataPath, args: ForEachArgs, place: str,
                 rolls: tuple[Local, ...]) -> None:
        """A ``for_each``: its list checks, and the rest sees the item under ``as``."""
        try:
            checked = check_expression(args.in_, self.scope(place, rolls), None, Sink.BRANCH)
        except ExprError as exc:
            self.report(doc, (*path, "in"), args.in_, exc, "in")
            return
        if checked.type.kind != "list" or checked.type.of is None:
            self.issue(doc, (*path, "in"), "err.type_mismatch",
                       f"for_each runs over a list, not {checked.type.describe()}.")
            return
        self.sites.append(Site(doc.file, (*path, "in"), doc.line_of((*path, "in")), args.in_,
                               checked))
        item = (args.as_, Decl(type=checked.type.of, secret=checked.secret,
                               player_text=checked.player_text))
        try:
            self.scope(place, (*rolls, item))
        except ExprError as exc:
            self.report(doc, (*path, "as"), args.as_, exc, "as")
            return
        self.condition(doc, (*path, "where"), args.where, place, rolls=(*rolls, item))
        self.effects(doc, args.do, (*path, "do"), place, (*rolls, item))

    def keep_line(self, doc: SourceDoc, path: DataPath, args: KeepLineArgs, place: str) -> None:
        """A ``keep_line``: in an action, into a player text flag and an actor flag."""
        if place == STATE:
            self.issue(doc, path, "err.invalid", (
                "keep_line keeps the line that triggered an action, so it stands in an "
                "action's do or outcomes."
            ))
        text = self.decls.variables.get(args.text)
        if text is not None and not text.player_text:
            self.issue(doc, (*path, "text"), "err.player_text", (
                f"{args.text} keeps a player's words, so it is a text flag marked "
                "player_text, with max_words (decision 34)."
            ))
        speaker = self.decls.variables.get(args.speaker)
        if speaker is not None and not (speaker.type.kind == "id"
                                        and speaker.type.name == "actor"):
            self.issue(doc, (*path, "speaker"), "err.type_mismatch",
                       f"{args.speaker} keeps who said the line, so it is an actor flag.")

    def action(self, doc: SourceDoc, action: Action, path: DataPath) -> None:
        self.templates(doc, (*path, "label"), action.label, ACTION, Sink.MODEL)
        for index, example in enumerate(action.examples):
            self.templates(doc, (*path, "examples", index), example, ACTION, Sink.MODEL)
        self.templates(doc, (*path, "narration"), action.narration, ACTION, Sink.MODEL)
        self.condition(doc, (*path, "available_when"), action.available_when, ACTION)
        if action.check is not None:
            check = action.check
            self.condition(doc, (*path, "check", "advantage_when"), check.advantage_when, ACTION)
            self.condition(doc, (*path, "check", "disadvantage_when"), check.disadvantage_when,
                           ACTION)
        self.effects(doc, action.do, (*path, "do"), ACTION)
        for tier, effects in action.outcomes.items():
            self.effects(doc, effects, (*path, "outcomes", tier), OUTCOME)

    def scene(self, doc: SourceDoc, scene: SceneFile) -> None:
        self.templates(doc, ("direction",), scene.direction, STATE, Sink.MODEL)
        for index, segment in enumerate(scene.opening):
            for speaker, text in segment.items():
                self.unguarded(doc, ("opening", index, speaker), text, STATE)
        self.condition(doc, ("enter_when",), scene.enter_when, STATE)
        self.effects(doc, scene.on_enter, ("on_enter",), STATE)
        for index, action in enumerate(scene.actions):
            self.action(doc, action, ("actions", index))
        for index, trigger in enumerate(scene.triggers):
            self.condition(doc, ("triggers", index, "when"), trigger.when, STATE)
            self.effects(doc, trigger.do, ("triggers", index, "do"), STATE)

    def state(self, doc: SourceDoc, state: StateFile) -> None:
        for name, flag in state.flags.items():
            if isinstance(flag.narrator, dict):
                for value, text in flag.narrator.items():
                    path = ("flags", name, "narrator", value)
                    self.templates(doc, path, text, STATE, Sink.MODEL)
        for name, counter in state.counters.items():
            if counter.narrator == "hidden":
                continue
            for index, band in enumerate(counter.narrator.bands):
                path = ("counters", name, "narrator", "bands", index)
                self.condition(doc, (*path, "when"), band.when, STATE, Sink.MODEL)
                self.templates(doc, (*path, "text"), band.text, STATE, Sink.MODEL)
        for hook in ("on_session_start", "on_scene_enter", "after_turn"):
            self.effects(doc, getattr(state.hooks, hook), ("hooks", hook), STATE)

    def game(self, doc: SourceDoc, game: GameFile) -> None:
        self.templates(doc, ("direction", "identity"), game.direction.identity, STATE, Sink.MODEL)
        for index, rule in enumerate(game.direction.rules):
            self.templates(doc, ("direction", "rules", index), rule, STATE, Sink.MODEL)

    def cast(self, doc: SourceDoc, cast: CastFile) -> None:
        for member_id, member in cast.members.items():
            self.templates(doc, (member_id, "direction"), member.direction, STATE, Sink.MODEL)
            self.templates(doc, (member_id, "cover"), member.cover, STATE, Sink.MODEL)


@dataclass
class RuleWalker(_Walker):
    """Checks the effects and expressions of a ruleset's rules, actions and modes.

    An item's actions in a package are checked in the same way: they run the
    ruleset's rules.

    Attributes:
        ruleset: The ruleset.
    """

    played: frozenset[str] = PLAYED_IN_MODE
    allowed: frozenset[str] = RULE_EFFECTS
    where: str = "in a rule or an item's action"
    # What is checked is played outside encounters alone, so it can call such a rule.
    outside: bool = False

    @property
    def rules(self) -> Ruleset:
        """The ruleset, which every rule walker has."""
        assert self.ruleset is not None
        return self.ruleset

    def effects(self, doc: SourceDoc, effects: list[Effect], path: DataPath, place: str,
                rolls: tuple[Local, ...] = ()) -> None:
        """The effects of a rule: only those a ruleset can use so far."""
        for index, effect in enumerate(effects):
            name = effect_name(effect)
            if name not in self.allowed:
                self.issue(doc, (*path, index), "err.not_playable",
                           f"the effect {name} cannot stand {self.where} yet.")
            here = (*path, index, name)
            for args in (effect.spend, effect.restore):
                if args is not None:
                    self.resource(doc, here, args)
            for held in (effect.apply, effect.remove):
                if held is not None:
                    self.condition_of(doc, here, held)
            if effect.moment is not None:
                self.known(doc, (*here, "moment", "id"), "the order", effect.moment.id,
                           self.rules.orders)
        super().effects(doc, effects, path, place, rolls)

    def call(self, doc: SourceDoc, path: DataPath, args: CallArgs, place: str,
             rolls: tuple[Local, ...]) -> None:
        """A ``call``: in an encounter not of a rule that is for the time between them."""
        super().call(doc, path, args, place, rolls)
        rule = self.rules.rules.get(args.rule)
        if rule is not None and rule.outside_encounters and not self.outside:
            self.issue(doc, path, "err.invalid_ref",
                       f"the rule {args.rule} is called outside encounters alone.")

    def targets(self, doc: SourceDoc, path: DataPath, effect: Effect, place: str,
                rolls: tuple[Local, ...]) -> None:
        """The expressions of an effect on an actor's conditions or turn."""
        for name in ("apply", "remove", "spend", "restore", "place", "engage", "moment"):
            args = getattr(effect, name)
            for key in ("target", "of", "source", "a", "b", "who"):
                source = getattr(args, key, None)
                if source is not None:
                    self.argument(doc, (*path, name, key), source, PARAM_TYPES["actor"], place,
                                  rolls, given=True)
            if isinstance(args, PlaceArgs):
                self.argument(doc, (*path, name, "zone"), args.zone, PARAM_TYPES["zone"], place,
                              rolls, given=True)
            amount = getattr(args, "amount", None)
            if amount is not None:
                self.argument(doc, (*path, name, "amount"), amount, INT, place, rolls)

    def resource(self, doc: SourceDoc, path: DataPath, args: SpendArgs | RestoreArgs) -> None:
        """What a ``spend`` or a ``restore`` names is a part of the turn or an own number."""
        parts = self.rules.info.actor.budget
        if args.resource is not None:
            self.known(doc, (*path, "resource"), self.payable, args.resource,
                       {*parts, *self.rules.numbers})
        for index, part in enumerate(getattr(args, "keep", None) or ()):
            self.known(doc, (*path, "keep", index), "the part of a turn", part, parts)
        for index, rest in enumerate(getattr(args, "recharge", None) or ()):
            self.known(doc, (*path, "recharge", index), "the rule", rest, self.rules.rules)

    @property
    def payable(self) -> str:
        """What an action can cost, in words."""
        return "the part of a turn or number" if self.rules.numbers else "the part of a turn"

    def condition_of(self, doc: SourceDoc, path: DataPath, args: ApplyArgs | RemoveArgs) -> None:
        """What an ``apply`` or a ``remove`` names is a condition, with what it asks for."""
        condition = self.rules.conditions.get(args.condition)
        self.known(doc, (*path, "condition"), "the condition", args.condition,
                   self.rules.conditions)
        if condition is None or not isinstance(args, ApplyArgs):
            return
        if args.levels != 1 and condition.levels is None:
            self.issue(doc, (*path, "levels"), "err.invalid", f"{args.condition} has no levels.")
        if args.until is not None and (condition.levels is not None or condition.lasting):
            what = "has levels" if condition.levels is not None else "lasts"
            self.issue(doc, (*path, "until"), "err.invalid",
                       f"{args.condition} {what}, and does not end with a turn.")
        if args.source is None and asks_source(self.rules.conditions, args.condition):
            self.issue(doc, path, "err.missing_field",
                       f"{args.condition} needs its source: the actor it comes from.")

    def known(self, doc: SourceDoc, path: DataPath, what: str, name: str,
              names: Collection[str]) -> None:
        """Report a name that is none of those there are."""
        if name not in names:
            self.issues.append(PackageIssue(
                code="err.unknown_ref", file=doc.file, line=doc.line_of(path),
                message=f"{what} '{name}' does not exist.", suggestion=suggest(name, list(names)),
            ))

    def slots(self, doc: SourceDoc, path: DataPath, slots: Mapping[str, Slot],
              place: str = MODE) -> tuple[Local, ...]:
        """The slots of an action: each goes over a list of actors, items or zones.

        Returns:
            The slots as the names the action's effects read.
        """
        bound: tuple[Local, ...] = ()
        for name, slot in slots.items():
            here = (*path, name)
            try:
                over = check_expression(slot.from_, self.scope(place, bound), None, Sink.BRANCH)
            except ExprError as exc:
                self.report(doc, (*here, "from"), slot.from_, exc, "from")
                continue
            if over.type.of not in CHOICE:
                self.issue(doc, (*here, "from"), "err.type_mismatch", (
                    f"a slot goes over a list of actors, items or zones, not "
                    f"{over.type.describe()}."))
                continue
            self.sites.append(Site(doc.file, (*here, "from"), doc.line_of((*here, "from")),
                                   slot.from_, over))
            local = Param(name, Decl(type=over.type.of))
            try:
                self.scope(place, (*bound, local))
            except ExprError as exc:
                self.report(doc, here, name, exc, "the slot")
                continue
            bound = (*bound, local)
            self.condition(doc, (*here, "where"), slot.where, place, rolls=bound)
        return bound

    def items(self, doc: SourceDoc, items: Mapping[str, Item]) -> None:
        """What the devices of a package can be used for."""
        for item_id, item in items.items():
            for index, action in enumerate(item.actions):
                here = (item_id, "actions", index)
                self.condition(doc, (*here, "available_when"), action.available_when, MODE)
                self.cost(doc, (*here, "cost"), action.cost, item.charges)
                slots = self.slots(doc, (*here, "slots"), action.slots)
                self.legal(doc, (*here, "legal_when"), action.legal_when, slots)
                self.effects(doc, action.do, (*here, "do"), MODE, slots)

    def tactics(self, doc: SourceDoc, tables: Mapping[str, TacticTable], path: DataPath = (),
                played: Mapping[str, Mapping[str, Deed]] | None = None) -> None:
        """The rows of tactics tables: what is on the menu, with what its action asks for.

        Args:
            doc: The file they stand in.
            tables: The tables by id.
            path: Where in the file the ids stand.
            played: For the player characters' tables, what a player can
                choose (``chosen_by_players``); None for everyone else's.
        """
        for table_id, table in tables.items():
            for index, row in enumerate(table.rows):
                here = (*path, table_id, "rows", index)
                self.condition(doc, (*here, "when"), row.when, TURN)
                aimed: tuple[Local, ...] = () if row.target is None else (AIMED,)
                if row.target is not None:
                    if row.target.from_ is not None:
                        self.expression(doc, (*here, "target", "from"), row.target.from_, TURN,
                                        list_of(PARAM_TYPES["actor"]), Sink.BRANCH)
                    self.condition(doc, (*here, "target", "among"), row.target.among, TURN,
                                   rolls=aimed)
                for number, step in enumerate(row.do):
                    self.tactic(doc, (*here, "do", number), step, aimed, played)

    def chosen_by_players(self, items: Mapping[str, Item],
                          encounters: Iterable[EncounterFile]) -> dict[str, dict[str, Deed]]:
        """What a player can choose in some encounters: by the action's id, then its device.

        The device is empty for one of the ruleset's actions or the encounter's own.
        """
        ruleset = self.rules
        listed = [name for mode in ruleset.modes.values() for state in mode.states.values()
                  if state.await_ is not None for name in ruleset.menus.get(state.await_.menu, ())
                  if name in ruleset.actions]
        chosen: dict[str, dict[str, Deed]] = {}
        for name in listed:
            if ruleset.actions[name].expand is None:
                chosen.setdefault(name, {})[""] = ruleset.actions[name]
            else:
                for device, item in items.items():
                    for action in item.actions:
                        chosen.setdefault(action.id, {})[device] = action
        for encounter in encounters:
            for own in encounter.extra_actions or ():
                chosen.setdefault(own.id, {})[""] = own
        return chosen

    def tactic(self, doc: SourceDoc, path: DataPath, step: TacticStep, aimed: tuple[Local, ...],
               played: Mapping[str, Mapping[str, Deed]] | None = None) -> None:
        """One step of a row in a tactics table."""
        ruleset = self.rules
        menu = list(played) if played is not None else [
            action for mode in ruleset.modes.values() for state in mode.states.values()
            if state.choose is not None for action in ruleset.menus.get(state.choose.menu, ())
            if action not in ruleset.actions or ruleset.actions[action].expand is None]
        who = "a player" if played is not None else "someone no player plays"
        if step.action in ruleset.actions and step.action not in menu:
            why = "stands for what its items can be used for" + (
                ", so the step names one of their actions" if played is not None
                else ", which a table cannot choose") \
                if ruleset.actions[step.action].expand is not None \
                else "is not on the menu they choose from"
            self.issues.append(PackageIssue(
                code="err.unknown_ref", file=doc.file, line=doc.line_of((*path, "action")),
                message=f"{who} cannot take the action '{step.action}': it {why}."))
        else:
            self.known(doc, (*path, "action"), f"the action for {who}", step.action, menu)
        self.condition(doc, (*path, "when"), step.when, TURN, rolls=aimed)
        if step.toward is not None:
            self.expression(doc, (*path, "toward"), step.toward, TURN, PARAM_TYPES["zone"],
                            Sink.BRANCH, aimed)
        if step.item is not None:
            self.known(doc, (*path, "item"), "the item", step.item, self.decls.ids.get("item", ()))
        deeds = {"": ruleset.actions[step.action]} if step.action in ruleset.actions else {}
        if step.action not in menu or not (deeds := (played or {}).get(step.action, deeds)):
            return
        deed = deeds.get(step.item or "", deeds.get(""))
        if deed is None:
            self.issue(doc, path, "err.missing_field",
                       f"{step.action} is what a device is used for, so the step names it with "
                       f"item: {' or '.join(deeds)}.")
            return
        if step.item in deeds:
            step = step.model_copy(update={"item": None})  # the device, and not what a slot holds
        kinds = self.kinds(deed)
        for key, kind, what in (("item", "item", "is done with no item"),
                                ("toward", "zone", "goes to no zone")):
            if getattr(step, key) is not None and kind not in kinds:
                self.issue(doc, (*path, key), "err.invalid", f"{step.action} {what}.")
        if "zone" in kinds and step.toward is None:
            self.issue(doc, path, "err.missing_field",
                       f"{step.action} goes to a zone, so the step says toward which.")
        if "actor" in kinds and not aimed:
            self.issue(doc, path, "err.missing_field",
                       f"{step.action} is aimed at someone, so the row needs a target.")

    def kinds(self, action: Deed) -> set[str]:
        """What an action's slots go over: ``actor``, ``item`` and ``zone``."""
        place = TURN if isinstance(action, EncounterAction) else MODE
        bound: tuple[Local, ...] = ()
        for name, slot in action.slots.items():
            try:
                over = check_expression(slot.from_, self.scope(place, bound), None, Sink.BRANCH)
            except ExprError:
                continue  # its own file says so
            if over.type.of in CHOICE:
                bound = (*bound, Param(name, Decl(type=over.type.of)))
        return {local[1].type.name for local in bound if not isinstance(local, str)}

    def legal(self, doc: SourceDoc, path: DataPath, legal_when: Mapping[str, str],
              slots: tuple[Local, ...], place: str = MODE) -> None:
        """The conditions of ``legal_when``, which read what the choice is aimed at."""
        for reason, source in legal_when.items():
            self.condition(doc, (*path, reason), source, place, rolls=slots)

    def cost(self, doc: SourceDoc, path: DataPath, cost: Mapping[str, int],
             charges: ItemCharges | None = None) -> None:
        """What an action costs: parts of the turn, own numbers and an item's charges.

        It costs no more than there can be, and of a number no more than leaves it at its least.
        """
        there = dict(self.rules.info.actor.budget)
        if charges is not None:
            there[CHARGES] = charges.max
        numbers = self.rules.numbers
        there.update({name: number.max - number.min for name, number in numbers.items()
                      if isinstance(number.max, int)})
        for name, amount in cost.items():
            self.known(doc, (*path, name), self.payable, name,
                       {*there, *numbers})
            if amount > there.get(name, amount):
                self.issue(doc, (*path, name), "err.invalid", (
                    f"the action costs {amount} of {name}, and there is never more than "
                    f"{there[name]}."))

    def in_a_rule(self, doc: SourceDoc, path: DataPath, args: RollArgs | CheckArgs,
                  names: tuple[str, ...], place: str, rolls: tuple[Local, ...]) -> None:
        """The parts of a roll or a check that only a rule has, as expressions."""
        kinds = {"weapon": PARAM_TYPES["item"],
                 **dict.fromkeys(("crit", "advantage_when", "disadvantage_when"), BOOL),
                 "times": INT}
        for name in names:
            source = getattr(args, name)
            if source is not None:
                self.expression(doc, (*path, name), source, place,
                                kinds.get(name, PARAM_TYPES["actor"]), Sink.BRANCH, rolls)

    def check(self, doc: SourceDoc, path: DataPath, args: CheckArgs, place: str,
              rolls: tuple[Local, ...]) -> tuple[Local, ...]:
        """A named check: who rolls it, and what its kind asks for."""
        if args.name is None:
            self.issue(doc, path, "err.invalid",
                       "a check in a rule has a name, which the effects after it read, and by.")
            return rolls
        self.in_a_rule(doc, path, args, ("by", "target", "weapon", "advantage_when",
                                         "disadvantage_when"), place, rolls)
        if args.plus is not None:
            self.argument(doc, (*path, "plus"), args.plus, INT, place, rolls)
        if not self.rules.checks.advantage:
            for key in ("advantage_when", "disadvantage_when"):
                if getattr(args, key) is not None:
                    self.issue(doc, (*path, key), "err.invalid_ref",
                               f"{self.rules.ref} has no advantage or disadvantage.")
        kinds = self.rules.checks.kinds
        self.known(doc, (*path, "use"), "the check kind", args.use, kinds)
        if args.use in kinds:
            for key, message in _asked(self.rules, args):
                self.issue(doc, (*path, key) if getattr(args, key) is not None else path,
                           "err.invalid_ref", message)
        return self.named(doc, (*path, "name"), args.name, place, rolls, CHECK)

    def set_value(self, doc: SourceDoc, path: DataPath, target: str, value: Any, place: str,
                  rolls: tuple[Local, ...]) -> None:
        """A ``set`` on a field of an actor the rule knows by name."""
        owner, _, name = target.partition(".")
        marks = self.rules.info.actor.fields
        fields = {*SET_IN_RULES, *(f"{NUMBERS}{number}" for number in self.rules.numbers), *marks}
        wrong = (f"a rule or an item's action sets {', '.join(sorted(fields))} of an actor, "
                 f"not '{target}'.")
        if owner in _GLOBAL:
            self.issue(doc, path, "err.unknown_ref", wrong)
            return
        try:
            known = check_expression(owner, self.scope(place, rolls), None, Sink.BRANCH).type
        except ExprError as exc:
            self.report(doc, path, target, exc, "set")
            return
        if known != id_of("actor") or name not in fields:
            self.issue(doc, path, "err.unknown_ref", wrong)
            return
        self.argument(doc, path, value, BOOL if name in marks else INT, place, rolls)


class _SceneRule(RuleWalker):
    """Checks a ruleset's rule as a scene plays it, where there is no encounter."""

    def __init__(self, ruleset: Ruleset) -> None:
        fields, marks = actor_fields(ruleset), ruleset.info.actor.fields
        rules = rule_declarations(ruleset)
        self.lasting = {name for name, number in ruleset.numbers.items() if number.lasting}
        super().__init__(rules.model_copy(update={
            "variables": {name: decl for name, decl in rules.variables.items()
                          if name == "party" or name.startswith("ruleset.")},
            "fields": {**rules.fields, "actor": {
                name: fields[name] for name in (*_KEPT_BETWEEN, *marks) if name in fields},
                "numbers": {name: decl for name, decl in rules.fields["numbers"].items()
                            if name in self.lasting}},
            "derived": {},
        }), ruleset=ruleset, played=PLAYED | {"mod"}, allowed=_CALLED_BY_A_SCENE,
            where="in a rule a scene calls", outside=True)
        self.seen: set[str] = set()

    def rule(self, name: str) -> None:
        """Check a rule and those it calls, each once."""
        rule = self.rules.rules.get(name)
        if rule is None or name in self.seen:
            return
        self.seen.add(name)
        self.effects(SourceDoc(file="", data=None), rule.do, (), RULE, tuple(
            Param(param, Decl(type=PARAM_TYPES[kind])) for param, kind in rule.params.items()))

    def set_value(self, doc: SourceDoc, path: DataPath, target: str, value: Any, place: str,
                  rolls: tuple[Local, ...]) -> None:
        """A ``set``: of what a player character keeps between the scenes."""
        if target.partition(".")[2] not in {
                "hp", *self.rules.info.actor.fields, *(f"{NUMBERS}{one}" for one in self.lasting)}:
            self.issue(doc, path, "err.not_playable",
                       f"{target} is set in an encounter alone.")
            return
        super().set_value(doc, path, target, value, place, rolls)

    def resource(self, doc: SourceDoc, path: DataPath, args: SpendArgs | RestoreArgs) -> None:
        """What a ``spend`` or a ``restore`` names: what is kept between the scenes."""
        if isinstance(args, RestoreArgs) and args.recharge is not None:
            return
        if args.resource not in self.lasting:
            self.issue(doc, path, "err.not_playable",
                       f"{args.resource or 'a turn'} is spent and given back in an encounter alone.")

    def call(self, doc: SourceDoc, path: DataPath, args: CallArgs, place: str,
             rolls: tuple[Local, ...]) -> None:
        super().call(doc, path, args, place, rolls)
        self.rule(args.rule)


def needs_encounter(ruleset: Ruleset, name: str) -> str:
    """Why a scene cannot call a ruleset's rule; empty when it can.

    A scene has no turns, sides or zones and nobody's conditions change in
    it, so a rule it calls only reads who the player characters are and
    how they stand, rolls dice, sets their hit points, their numbers that
    last and the ruleset's own fields of theirs, and has the announcer say
    so.
    """
    walker = _SceneRule(ruleset)
    walker.rule(name)
    return next((issue.message for issue in walker.found()[1]), "")


def _none_in(tree: TExpr) -> bool:
    """Whether an expression is ``none`` as it is written, in a branch of its own or alone."""
    if isinstance(tree, TIf):
        return _none_in(tree.then_) or _none_in(tree.else_)
    return isinstance(tree, TConst) and tree.value is None


def in_reading_order(slots: Mapping[str, Slot]) -> dict[str, Slot]:
    """An action's slots, each after those its ``from`` and ``where`` read by name.

    A compiled package holds them by the alphabet, whatever their order was
    where they were written and checked.
    """
    reads = {name: {read for source in (slot.from_, slot.where or "true")
                    for read in free_names(parse(source))} - {name}
             for name, slot in slots.items()}
    left, ordered = dict(slots), {}
    while left:
        name = next((one for one in left if not reads[one] & set(left)), next(iter(left)))
        ordered[name] = left.pop(name)
    return ordered


def as_compiled[T: RuleAction | ItemAction | EncounterAction](action: T) -> T:
    """A game's own action as it is played, from its files or compiled.

    A compiled package holds every map by the alphabet. The slots are put back
    in the order they are read in, and of the reasons that fail the one first
    in the alphabet is said, whichever way the package was loaded.
    """
    return action.model_copy(update={"slots": in_reading_order(action.slots),
                                     "legal_when": dict(sorted(action.legal_when.items()))})


def _asked(ruleset: Ruleset, args: CheckArgs) -> list[tuple[str, str]]:
    """What a named check has too much or too little of for its kind, by field."""
    use, kind = args.use, ruleset.kind(args.use)
    if kind.versus not in ("dc", "ac"):
        return [("use", f"a {use} cannot be rolled in a rule yet.")]
    wants = {
        "ability": kind.ability == "named",
        "dc": kind.versus == "dc" and kind.dc is None,
        "target": kind.versus == "ac",
        "weapon": kind.versus == "ac",
    }
    faults = []
    for key, needed in wants.items():
        if needed != (getattr(args, key) is not None):
            faults.append((key, f"a {use} needs its {key}." if needed else
                           f"a {use} takes no {key}."))
    if args.ability is not None and args.ability not in ruleset.abilities:
        faults.append(("ability", f"the ability '{args.ability}' does not exist."))
    if args.skill is not None:
        if kind.skill == "none":
            faults.append(("skill", f"a {use} names no skill."))
        elif args.skill not in ruleset.skills:
            faults.append(("skill", f"the skill '{args.skill}' does not exist."))
    return faults


class EncounterWalker(RuleWalker):
    """Checks an encounter's clock and its own actions.

    Their conditions read the game's flags and counters beside what a mode
    reads. What they write and say reads nothing of the fight but the round
    and who acts, so that ``galdr prove`` can follow it without playing the
    fight.
    """

    def __init__(self, decls: Declarations, words: TemplateWords | None, ruleset: Ruleset,
                 told: Declarations) -> None:
        super().__init__(decls, words, ruleset=ruleset, allowed=ENCOUNTER_EFFECTS,
                         where="in an encounter")
        # Hit points are the fight's as long as it is on.
        self.told = told.model_copy(update={
            "variables": {**told.variables, "mode.round": decls.variables["mode.round"]},
            "fields": {**told.fields, "actor": {"name": told.fields["actor"]["name"]}}})

    def encounter(self, doc: SourceDoc, encounter: EncounterFile) -> None:
        """The clock and the actions of one encounter."""
        if encounter.clock is not None:
            self.effects(doc, encounter.clock.on_round_start, ("clock", "on_round_start"), ROUND)
        for index, action in enumerate(encounter.extra_actions or ()):
            here = ("extra_actions", index)
            self.condition(doc, (*here, "available_when"), action.available_when, TURN)
            self.cost(doc, (*here, "cost"), action.cost)
            slots = self.slots(doc, (*here, "slots"), action.slots, TURN)
            self.legal(doc, (*here, "legal_when"), action.legal_when, slots, TURN)
            if action.check is not None:
                for key in ("advantage_when", "disadvantage_when"):
                    self.condition(doc, (*here, "check", key), getattr(action.check, key), TURN,
                                   rolls=slots)
            self.effects(doc, action.do, (*here, "do"), TURN, slots)
            for tier, listed in action.outcomes.items():
                self.effects(doc, listed, (*here, "outcomes", tier), TURN, slots)

    def set_value(self, doc: SourceDoc, path: DataPath, target: str, value: Any, place: str,
                  rolls: tuple[Local, ...]) -> None:
        """A ``set`` on a flag or a counter of the game, as in a scene."""
        _Walker.set_value(self, doc, path, target, value, place, rolls)

    def assignment(self, doc: SourceDoc, path: DataPath, target: str, source: str,
                   place: str, rolls: tuple[Local, ...]) -> None:
        """A value for a flag or a counter of the game."""
        with self._told():
            super().assignment(doc, path, target, source, place, ())

    def templates(self, doc: SourceDoc, path: DataPath, text: str | None, place: str,
                  sink: Sink, rolls: tuple[Local, ...] = ()) -> CheckedTemplate | None:
        """Words that are said, or told to the narrator."""
        with self._told():
            return super().templates(doc, path, text, place, sink, ())

    @contextmanager
    def _told(self) -> Iterator[None]:
        """Check something against what the game knows, the round and who acts."""
        fight, self.decls, before = self.decls, self.told, len(self.sites)
        try:
            yield
        finally:
            self.decls = fight
        for site in self.sites[before:]:
            for node in nodes_of(site.checked.tree):
                if isinstance(node, TCall) and node.func in OF_THE_FIGHT:
                    self.issues.append(PackageIssue(
                        code="err.not_playable", file=site.file, line=site.line, message=(
                            f"the function {node.func} reads the fight, which nothing an "
                            "encounter sets or says can do.")))

    def for_each(self, doc: SourceDoc, path: DataPath, args: ForEachArgs, place: str,
                 rolls: tuple[Local, ...]) -> None:
        """A ``for_each``: who it goes over depends on the fight, so the game is none of it."""
        for effect in nested(args.do):
            if effect_name(effect) in GAME_EFFECTS:
                self.issue(doc, path, "err.invalid", (
                    f"the effect {effect_name(effect)} stands outside for_each in an encounter, "
                    "so that galdr prove can follow it."))
        super().for_each(doc, path, args, place, rolls)


def check_expressions(
    docs: dict[str, SourceDoc],
    game: GameFile,
    state: StateFile,
    party: PartyFile | None,
    cast: CastFile,
    scenes: dict[str, tuple[str, SceneFile]],
    reads: dict[str, StateFile],
    words: TemplateWords | None = None,
    ruleset: Ruleset | None = None,
    encounters: dict[str, tuple[str, EncounterFile]] | None = None,
    items: Mapping[str, Item] | None = None,
    tactics: Mapping[str, TableUse] | None = None,
) -> tuple[list[Site], list[PackageIssue]]:
    """Type-check every expression and template hole in a package.

    Args:
        docs: The package's loaded files by relative path, for lines.
        game: Its ``game.yaml``.
        state: Its ``state.yaml``, or an empty one.
        party: Its ``party.yaml``, if it has one.
        cast: Its ``cast.yaml``.
        scenes: Its scenes by ``evening/scene``, each with its file.
        reads: The ``state.yaml`` of each package it reads, by id.
        words: The game's language package's words, which an enum hole
            needs; without them an enum hole is not checked for words.
        ruleset: The game's ruleset, whose abilities, skills and odds bands
            ``mod``, ``proficient`` and ``check.band`` read; None when it
            does not load, which the compiler reports.
        encounters: Its encounters by id, each with its file.
        items: Its items by id, whose actions read what a mode does.
        tactics: Its tactics tables by id, each with where it is used.

    Returns:
        Every checked expression with its place, one issue per expression
        that does not check, and one per function in it that cannot be
        played yet.
    """
    decls = declarations(state, party, cast, list(scenes), reads, ruleset)
    walker = _Walker(decls, words, ruleset=ruleset)
    empty = SourceDoc(file="state.yaml", data=None)
    walker.game(docs["game.yaml"], game)
    walker.state(docs.get("state.yaml", empty), state)
    walker.cast(docs["cast.yaml"], cast)
    for _, (rel, scene) in sorted(scenes.items()):
        walker.scene(docs[rel], scene)
    for rel, encounter in (encounters or {}).values():
        if encounter.surprised is not None:
            for side in SIDES:
                walker.condition(docs[rel], ("surprised", side),
                                 getattr(encounter.surprised, side), STATE)
        for index, one in enumerate(encounter.combatants):
            if one.when is not None:
                walker.condition(docs[rel], ("combatants", index, "when"), one.when, STATE)
        for name, way in encounter.exits.items():
            walker.effects(docs[rel], way.do, ("exits", name, "do"), STATE)
        if encounter.zones is not None:
            walker.standing(docs[rel], encounter, with_zones(decls, encounter.zones))
    sites, issues = walker.found()
    if items and ruleset is not None:
        # No zone's id: a device is used in any encounter, and finds its zones in ``zones``.
        used = RuleWalker(mode_declarations(decls, ruleset, items), words, ruleset=ruleset)
        used.items(docs["content/items.yaml"], items)
        more_sites, more_issues = used.found()
        sites, issues = [*sites, *more_sites], [*issues, *more_issues]
    for rel, encounter in (encounters or {}).values():
        if ruleset is None or (encounter.clock is None and encounter.extra_actions is None):
            continue
        own = with_zones(with_combatants(mode_declarations(decls, ruleset, items or {}),
                                         [encounter]), encounter.zones or ())
        fought = EncounterWalker(own, words, ruleset, decls)
        fought.encounter(docs[rel], encounter)
        more_sites, more_issues = fought.found()
        sites, issues = [*sites, *more_sites], [*issues, *more_issues]
    for table_id, use in (tactics or {}).items():
        assert ruleset is not None
        for by_player in [False] * use.others + [True] * use.players:
            read = RuleWalker(with_zones(with_combatants(
                mode_declarations(decls, ruleset, items or {}), use.where), use.zones),
                words, ruleset=ruleset)
            read.tactics(docs["content/tactics.yaml"], {table_id: use.table}, played=(
                read.chosen_by_players(items or {}, use.where) if by_player else None))
            more_sites, more_issues = read.found()
            sites += [one for one in more_sites if one not in sites]
            issues += [one for one in more_issues if one not in issues]
    return sites, issues


class TableUse(NamedTuple):
    """A tactics table and where it is used.

    Attributes:
        table: The table.
        zones: The zones there are in every encounter where someone acts by it.
        where: Those encounters; every one for a table nobody acts by.
        others: Someone no player plays acts by it, or nobody does.
        players: A player character does, while its player is away.
    """

    table: TacticTable
    zones: Collection[str]
    where: Collection[EncounterFile]
    others: bool
    players: bool


def check_personas(doc: SourceDoc, personas: Mapping[str, TacticTable],
                   tried: Mapping[str, Collection[str]], encounters: Mapping[str, EncounterFile],
                   items: Mapping[str, Item], decls: Declarations,
                   ruleset: Ruleset) -> tuple[list[Site], list[PackageIssue]]:
    """Type-check the tables the player characters are played by in a package's trials.

    Args:
        doc: ``proofs.yaml``.
        personas: The tables by id.
        tried: The encounters each one plays, by its id.
        encounters: The package's encounters by id.
        items: Its items by id.
        decls: What an expression in the package can read.
        ruleset: The game's ruleset.

    Returns:
        Every checked expression with its place, and one issue for each thing
        that could not be done in one of those encounters.
    """
    sites: list[Site] = []
    issues: list[PackageIssue] = []
    for name, table in personas.items():
        for ident in tried.get(name, ()):
            fight = encounters[ident]
            read = RuleWalker(with_zones(with_combatants(
                mode_declarations(decls, ruleset, items), [fight]), fight.zones or ()),
                None, ruleset=ruleset)
            read.tactics(doc, {name: table}, ("personas",),
                         read.chosen_by_players(items, [fight]))
            found, wrong = read.found()
            sites += found
            issues += [one for one in wrong if one not in issues]
    return sites, issues


def check_conditions(doc: SourceDoc, conditions: dict[DataPath, str],
                     decls: Declarations) -> tuple[list[Site], list[PackageIssue]]:
    """Type-check conditions that hold between the turns, as a proof's do.

    Args:
        doc: The file they stand in.
        conditions: The conditions by their position in the file.
        decls: What an expression in the package can read.

    Returns:
        Every checked condition with its place, one issue per condition that
        does not check, and one per function in it that cannot be played
        yet. A condition may read a secret: its value picks
        a branch and goes to nobody.
    """
    walker = _Walker(decls)
    for path, source in conditions.items():
        walker.condition(doc, path, source, STATE)
    return walker.found()
