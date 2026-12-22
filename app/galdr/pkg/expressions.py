"""Every GEL expression in a game package, type-checked against its declarations.

``declarations`` turns a package's state, party, cast and scenes, and the
exported state of the packages it reads, into what an expression can read
(``galdr.expr.typecheck.Declarations``):

- ``flag.<id>``: ``bool``, an enum of its values, ``text`` (marked when it
  holds player text) or an actor id; ``counter.<id>``: a whole number;
- ``scene.id`` and ``scene.player_turns``, the scene the players are in and
  their turns in it;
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
``on_enter``, hooks
``available_when``, ``advantage_when``  state, ``speaker``,          branch
and ``disadvantage_when``, ``do``       ``actor``, ``addressee``
an action's ``outcomes``                as ``do``, and ``check.``   branch
======================================  ==========================  =========

Inside effects, ``if`` is a condition, a ``roll``'s ``plus`` and an ``add``
amount are whole numbers, and a ``set`` value is the variable's literal
value (true or false, an enum value, a whole number) or else an expression
of the variable's type. A value carries its marks into the variable only
when the variable has them (``check_assignment``). A ``roll`` names its
result for the effects after it in the same list, as ``name.total`` (gap
12); the name may not take a namespace's, a collection's, a context name's
or a name already bound.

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
from dataclasses import dataclass, field
from typing import Any

from galdr.expr.dice_grammar import parse_dice
from galdr.expr.evaluator import PURE
from galdr.expr.lexer import ExprError
from galdr.expr.templates import CheckedHole, CheckedTemplate, TemplateWords, check_template
from galdr.expr.typecheck import (
    BOOL,
    INT,
    TEXT,
    Checked,
    Decl,
    Declarations,
    GelType,
    Scope,
    Sink,
    TCall,
    check_assignment,
    check_expression,
    enum_of,
    id_of,
    list_of,
    nodes_of,
    record_of,
)
from galdr.pkg.loader import DataPath, PackageIssue, SourceDoc
from galdr.pkg.schemas import (
    ID_PATTERN,
    Action,
    CastFile,
    Counter,
    Effect,
    Flag,
    ForEachArgs,
    GameFile,
    KeepLineArgs,
    PartyFile,
    SceneFile,
    StateFile,
)
from galdr.rules.rulesets import Ruleset

__all__ = [
    "ACTION",
    "OUTCOME",
    "PLAYED",
    "STATE",
    "Site",
    "check_conditions",
    "check_expressions",
    "declarations",
    "is_literal_value",
    "memory_declarations",
    "scope_for",
]

# The namespaces each place reads, and the context names it binds.
STATE = "state"
ACTION = "action"
OUTCOME = "outcome"
_GLOBAL = frozenset({"flag", "counter", "scene", "memory"})

# The functions that read the session which this engine version can play.
PLAYED = frozenset({"visited"})

ROLL = Decl(type=record_of("roll"))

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
        },
        fields={
            "actor": {"name": Decl(type=TEXT)},
            "cast": {"name": Decl(type=TEXT)},
            "roll": {"total": Decl(type=INT)},
        },
        unexported=tuple(unexported),
    )


def scope_for(decls: Declarations, place: str) -> Scope:
    """The names an expression reads at a kind of place: state, action or outcome."""
    if place == STATE:
        return Scope(decls, _GLOBAL)
    readable = _GLOBAL | {"check"} if place == OUTCOME else _GLOBAL
    scope = Scope(decls, readable)
    for name, kind in (("speaker", "actor"), ("actor", "actor"), ("addressee", "cast")):
        scope = scope.bind_context(name, Decl(type=id_of(kind)))
    return scope


# A name bound inside a rule: a roll's name, which reads as a roll result, or
# a name with its own declaration, such as the item a ``for_each`` names.
Local = str | tuple[str, Decl]


def local_scope(decls: Declarations, place: str, locals_: tuple[Local, ...] = ()) -> Scope:
    """The names an expression reads at a place, with the names bound before it.

    Args:
        decls: The package's declarations.
        place: ``STATE``, ``ACTION`` or ``OUTCOME``.
        locals_: Names bound earlier in the rule, in order.

    Returns:
        The scope.

    Raises:
        ExprError: A bound name takes a namespace's or an earlier name.
    """
    scope = scope_for(decls, place)
    for local in locals_:
        name, decl = (local, ROLL) if isinstance(local, str) else local
        scope = scope.bind_local(name, decl)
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
                   expected: GelType | None, sink: Sink, rolls: tuple[str, ...] = ()) -> None:
        try:
            checked = check_expression(source, self.scope(place, rolls), expected, sink)
        except ExprError as exc:
            # An item of a list is named after the list: "never", not "0".
            self.report(doc, path, source, exc,
                        next(str(step) for step in reversed(path) if isinstance(step, str)))
            return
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
                PackageIssue(code="err.not_playable", file=site.file, line=site.line,
                             message=f"the function {func} cannot be played yet.")
                for func in sorted(called - PURE - PLAYED)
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
                decl = self.decls.variables.get(target)
                if decl is not None and not is_literal_value(decl, value):
                    self.assignment(doc, (*here, "set", target), target, value, place, rolls)
            for target, amount in (effect.add or {}).items():
                if isinstance(amount, str):
                    self.assignment(doc, (*here, "add", target), target, amount, place, rolls)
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
                roll = effect.roll
                try:
                    parse_dice(roll.dice)
                except ExprError as exc:
                    self.report(doc, (*here, "roll", "dice"), roll.dice, exc, "dice")
                if isinstance(roll.plus, str):
                    self.expression(doc, (*here, "roll", "plus"), roll.plus, place, INT,
                                    Sink.BRANCH, rolls)
                try:
                    self.scope(place, (*rolls, roll.name))
                except ExprError as exc:
                    self.report(doc, (*here, "roll", "name"), roll.name, exc, "name")
                else:
                    rolls = (*rolls, roll.name)
            if effect.for_each is not None:
                self.for_each(doc, (*here, "for_each"), effect.for_each, place, rolls)
            if effect.check is not None:
                for tier, listed in effect.check.outcomes.items():
                    self.effects(doc, listed, (*here, "check", "outcomes", tier), OUTCOME, rolls)
            if effect.keep_line is not None:
                self.keep_line(doc, (*here, "keep_line"), effect.keep_line, place)

    def for_each(self, doc: SourceDoc, path: DataPath, args: ForEachArgs, place: str,
                 rolls: tuple[Local, ...]) -> None:
        """A ``for_each``: its list checks, and ``do`` sees the item under ``as``."""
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

    Returns:
        Every checked expression with its place, one issue per expression
        that does not check, and one per function in it that cannot be
        played yet.
    """
    decls = declarations(state, party, cast, list(scenes), reads, ruleset)
    walker = _Walker(decls, words)
    empty = SourceDoc(file="state.yaml", data=None)
    walker.game(docs["game.yaml"], game)
    walker.state(docs.get("state.yaml", empty), state)
    walker.cast(docs["cast.yaml"], cast)
    for _, (rel, scene) in sorted(scenes.items()):
        walker.scene(docs[rel], scene)
    return walker.found()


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
