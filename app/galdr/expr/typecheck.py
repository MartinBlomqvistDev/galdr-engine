"""GEL's type checker: a syntax tree and the package's declarations to a typed tree.

The checker resolves every name against what the package and the engine
declare, gives every node its type and returns a typed tree in which no
name is left to look up: the evaluator reads only that tree.

Types (plan, section 4.5): whole numbers (``int``), ``bool``, ``text``, an
enum with its declared values, an id of a declared kind (scene, cast
member, actor, item, zone, ...), a list of one type and a record (a named
roll's result). There are no floats. Text in quotes is plain text, or an
enum value or an id where the other side of a comparison, a branch or an
argument is an enum or an id; then it must be one of the declared values or
ids. ``none`` is the id that names nothing, as an actor flag nobody holds.
In an id position, a bare name that is a declared id of that kind is that
id, as the ability in ``mod(actor, <ability>)``.

Names (plan, section 4.5, gap 12):

- Namespaces are read through a member: ``flag.``, ``counter.``,
  ``scene.``, ``mode.``, ``encounter.``, ``check.``, ``ruleset.``,
  ``slot.`` and ``memory.<package>.``. Which members exist is declared;
  which namespaces can be read depends on the place (``Scope.readable``):
  ``check.`` only in the outcomes of an action with a check (decision 33).
- ``party``, ``enemies`` and ``combatants`` are collections.
- ``actor``, ``speaker``, ``target``, ``addressee`` (decision 32),
  ``current`` and ``self`` are context names: a place binds the ones it has.
- Rule parameters, an action's slot fields, quantifier variables, ``self``
  and named roll results are bare names that hold inside their rule only.
  None of them may take the name of a namespace or a collection, and none
  may take a name already bound; there is no ``local.``.

Derived values (gap 2): a kind of id may declare named, typed, acyclic
expressions over ``self``, such as an actor's ``bloodied``. The checker
folds each one in where it is read, as a ``TDerived`` node that binds
``self`` and holds the checked expression, so the evaluator never looks a
definition up.

Secrets and player text (decisions 16 and 34): a variable marked
``secret`` and a text variable marked as player text carry their mark into
every expression that reads them, also through ``memory.`` (decision 39).
Where an expression's value goes decides what it may carry
(``Sink``): what a model reads may carry neither; a written line spoken
aloud may carry player text, since the dialog history gets the language
package's marker in its place, but no secret; a condition that only picks
a branch may carry both, because ``galdr prove`` checks that the prompt
does not depend on a secret. A value is set only in a variable with the
same marks (``check_assignment``).
"""

from __future__ import annotations

import difflib
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from galdr.expr.lexer import ExprError
from galdr.expr.parser import (
    QUANTIFIERS,
    Attr,
    Binary,
    Bool,
    Call,
    IfElse,
    Int,
    Name,
    Node,
    NoneLit,
    Quant,
    Text,
    Unary,
    parse,
)

__all__ = [
    "BOOL",
    "COLLECTIONS",
    "CONTEXT_NAMES",
    "FUNCTIONS",
    "INT",
    "NAMESPACES",
    "TEXT",
    "Checked",
    "Decl",
    "Declarations",
    "Derived",
    "GelType",
    "Scope",
    "Sink",
    "TExpr",
    "check_assignment",
    "check_derived",
    "check_expression",
    "enum_of",
    "id_of",
    "list_of",
    "nodes_of",
    "parts_of",
    "record_of",
]

NAMESPACES: tuple[str, ...] = (
    "flag", "counter", "scene", "mode", "encounter", "check", "ruleset", "slot", "memory",
)
COLLECTIONS: tuple[str, ...] = ("party", "enemies", "combatants", "zones")
CONTEXT_NAMES: tuple[str, ...] = ("actor", "speaker", "target", "addressee", "current", "self")


# ---------------------------------------------------------------------------
# Types and declarations
# ---------------------------------------------------------------------------


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class GelType(_Frozen):
    """A GEL type.

    Attributes:
        kind: ``int``, ``bool``, ``text``, ``enum``, ``id``, ``list`` or
            ``record``.
        name: The kind of id (``actor``, ``scene``, ...), the record's kind
            (``roll``, ``check``) or where an enum is declared (``flag.x``).
        values: An enum's values, in declared order.
        of: A list's element type.
    """

    kind: Literal["int", "bool", "text", "enum", "id", "list", "record"]
    name: str = ""
    values: tuple[str, ...] = ()
    of: GelType | None = None

    def same(self, other: GelType) -> bool:
        """Whether a value of one type can stand where the other is wanted.

        Two enums are the same type when they have the same values, two ids
        when they are of the same kind.
        """
        if self.kind != other.kind:
            return False
        if self.kind == "enum":
            return self.values == other.values
        if self.kind in ("id", "record"):
            return self.name == other.name
        if self.kind == "list":
            assert self.of is not None and other.of is not None
            return self.of.same(other.of)
        return True

    def describe(self) -> str:
        """The type in words, for error messages."""
        if self.kind == "enum":
            return f"an enum of {', '.join(self.values) or 'no values'}"
        if self.kind == "id":
            return f"{_article(self.name)} {self.name} id"
        if self.kind == "list":
            assert self.of is not None
            return f"a list of {self.of.describe()}"
        if self.kind == "record":
            return f"{_article(self.name)} {self.name} result"
        return {"int": "a whole number", "bool": "true or false", "text": "text"}[self.kind]


INT = GelType(kind="int")
BOOL = GelType(kind="bool")
TEXT = GelType(kind="text")


def enum_of(values: list[str] | tuple[str, ...], name: str = "") -> GelType:
    """An enum type with these values, declared at ``name``."""
    return GelType(kind="enum", name=name, values=tuple(values))


def id_of(kind: str) -> GelType:
    """The type of an id of one kind, such as ``actor`` or ``scene``."""
    return GelType(kind="id", name=kind)


def list_of(of: GelType) -> GelType:
    """The type of a list of ``of``."""
    return GelType(kind="list", of=of)


def record_of(kind: str) -> GelType:
    """The type of a record of one kind, such as a named roll's ``roll``."""
    return GelType(kind="record", name=kind)


class Decl(_Frozen):
    """A declared variable, field or bound name.

    Attributes:
        type: Its type.
        secret: It never reaches a model (decision 16).
        player_text: It holds a player's words (decision 34); text only.
        max_words: A player-text variable's cap in words.
        low: The lowest whole number it holds, when declared.
        high: The highest whole number it holds, when declared.
    """

    type: GelType
    secret: bool = False
    player_text: bool = False
    max_words: int | None = None
    low: int | None = None
    high: int | None = None


class Derived(_Frozen):
    """A derived value over ``self``: a named, typed expression (gap 2).

    Attributes:
        type: The type the expression must have.
        expr: The expression, which reads ``self`` and ``ruleset.`` only.
    """

    type: GelType
    expr: str


class Declarations(_Frozen):
    """Everything an expression can read, as the package and the engine declare it.

    Attributes:
        variables: Declared variables by path: ``flag.x``, ``counter.c``,
            ``scene.player_turns``, ``check.band``, ``memory.p.x``, and the
            collections ``party``, ``enemies`` and ``combatants``.
        ids: The declared ids of each kind of id, such as the scenes
            (``kvall1/kajen``) or the cast (``narrator``).
        fields: The fields of each kind of id and record, such as an actor's
            ``name`` or a roll's ``total``.
        derived: The derived values of each kind of id.
        unexported: Paths under ``memory.`` that the other package declares
            without ``export``, so that reading one names the reason.
    """

    variables: dict[str, Decl] = Field(default_factory=dict)
    ids: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    fields: dict[str, dict[str, Decl]] = Field(default_factory=dict)
    derived: dict[str, dict[str, Derived]] = Field(default_factory=dict)
    unexported: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# The typed tree
# ---------------------------------------------------------------------------


class _TNode(_Frozen):
    type: GelType


class TConst(_TNode):
    """A constant: a number, true or false, text, an enum value, an id or none."""

    node: Literal["const"] = "const"
    value: bool | int | str | None


class TVar(_TNode):
    """A declared variable or a bound context name, read from the session."""

    node: Literal["var"] = "var"
    path: str


class TLocal(_TNode):
    """A name bound inside a rule: a parameter, a quantifier variable, ``self``."""

    node: Literal["local"] = "local"
    name: str


class TField(_TNode):
    """A field of an id's entity or of a record."""

    node: Literal["field"] = "field"
    obj: TExpr
    name: str


class TDerived(_TNode):
    """A derived value folded in: ``body`` evaluated with ``self`` bound to ``obj``."""

    node: Literal["derived"] = "derived"
    name: str
    obj: TExpr
    body: TExpr


class TUnary(_TNode):
    """``not`` or ``-``."""

    node: Literal["unary"] = "unary"
    op: Literal["not", "-"]
    operand: TExpr


class TBinary(_TNode):
    """An infix operation."""

    node: Literal["binary"] = "binary"
    op: str
    left: TExpr
    right: TExpr


class TIf(_TNode):
    """``if cond then then_ else else_``."""

    node: Literal["if"] = "if"
    cond: TExpr
    then_: TExpr
    else_: TExpr


class TQuant(_TNode):
    """``all``, ``any`` or ``count`` over a list."""

    node: Literal["quant"] = "quant"
    kind: Literal["all", "any", "count"]
    var: str
    coll: TExpr
    body: TExpr


class TCall(_TNode):
    """A call of a whitelisted function."""

    node: Literal["call"] = "call"
    func: str
    args: tuple[TExpr, ...]


TExpr = Annotated[
    TConst | TVar | TLocal | TField | TDerived | TUnary | TBinary | TIf | TQuant | TCall,
    Field(discriminator="node"),
]

for _model in (TField, TDerived, TUnary, TBinary, TIf, TQuant, TCall):
    _model.model_rebuild()


def parts_of(tree: TExpr) -> Iterator[TExpr]:
    """The typed trees a tree is put together from."""
    for name in type(tree).model_fields:
        value = getattr(tree, name)
        yield from (part for part in (value if isinstance(value, tuple) else (value,))
                    if isinstance(part, _TNode))


def nodes_of(tree: TExpr) -> Iterator[TExpr]:
    """Every node of a typed tree, the tree itself first."""
    yield tree
    for part in parts_of(tree):
        yield from nodes_of(part)


class Checked(_Frozen):
    """A checked expression.

    Attributes:
        tree: The typed tree the evaluator reads.
        type: The expression's type.
        secret: It reads a secret variable.
        player_text: It reads a player-text variable.
    """

    tree: TExpr
    type: GelType
    secret: bool
    player_text: bool


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------

_ACTOR = id_of("actor")
_PLACE = (_ACTOR, id_of("zone"))

# The whitelist (plan, section 4.5). A parameter is a type, several types of
# which it takes any, or one of the markers "ints" (two or more whole numbers)
# and "sized" (a list or text).
# `mod` is an ability modifier, as in `mod(actor, <ability>)`; the remainder of
# a division is `%`; `after` is the others in a list, from the one after someone
# and round to the one before. The functions after it read the session through
# the evaluator's world.
FUNCTIONS: dict[str, tuple[tuple[GelType | tuple[GelType, ...], ...] | str, GelType]] = {
    "min": ("ints", INT),
    "max": ("ints", INT),
    "clamp": ((INT, INT, INT), INT),
    "abs": ((INT,), INT),
    "len": ("sized", INT),
    "after": ((list_of(_ACTOR), _ACTOR), list_of(_ACTOR)),
    "mod": ((_ACTOR, id_of("ability")), INT),
    "prof": ((_ACTOR,), INT),
    "proficient": ((_ACTOR, id_of("skill")), BOOL),
    "has": ((_ACTOR, id_of("condition")), BOOL),
    "has_item": ((_ACTOR, id_of("item")), BOOL),
    "visited": ((id_of("scene"),), BOOL),
    "distance": ((_PLACE, _PLACE), INT),
    "engaged_with": ((_ACTOR, _ACTOR), BOOL),
    "zone": ((_ACTOR,), id_of("zone")),
    "cover": ((_ACTOR, _ACTOR), INT),
}


# ---------------------------------------------------------------------------
# Scopes
# ---------------------------------------------------------------------------


class Sink(StrEnum):
    """Where an expression's value goes, which decides the marks it may carry."""

    BRANCH = "branch"
    SPOKEN = "spoken"
    MODEL = "model"


@dataclass(frozen=True)
class _Binding:
    decl: Decl
    context: bool


@dataclass(frozen=True)
class Scope:
    """The names an expression can read at one place.

    Attributes:
        decls: What the package and the engine declare.
        readable: The namespaces that can be read here.
        names: The bare names bound here.
    """

    decls: Declarations
    readable: frozenset[str] = frozenset(NAMESPACES)
    names: dict[str, _Binding] = field(default_factory=dict)

    def bind_context(self, name: str, decl: Decl) -> Scope:
        """Bind a context name that this place has, such as ``speaker``.

        Raises:
            ExprError: The name is not a context name, or is bound already.
        """
        if name not in CONTEXT_NAMES:
            raise ExprError("expr.shadow", f"'{name}' is not a context name.")
        return self._bind(name, decl, context=True, offset=None)

    def bind_param(self, name: str, decl: Decl, offset: int | None = None) -> Scope:
        """Bind a rule parameter or an action's slot field.

        A parameter may take a context name, which is how a rule binds its
        ``target``, but never a namespace's or a collection's.

        Raises:
            ExprError: The name shadows a namespace, or is bound already.
        """
        if name in QUANTIFIERS or name in FUNCTIONS:
            raise ExprError("expr.shadow", f"'{name}' is a function's name.", offset)
        return self._bind(name, decl, context=False, offset=offset)

    def bind_local(self, name: str, decl: Decl, offset: int | None = None) -> Scope:
        """Bind a quantifier variable or a named roll result.

        Raises:
            ExprError: The name shadows a namespace, a collection or a context
                name, or is bound already.
        """
        if name in CONTEXT_NAMES and name != "self":
            raise ExprError(
                "expr.shadow", f"'{name}' is a context name and cannot be a variable.", offset
            )
        return self.bind_param(name, decl, offset)

    def _bind(self, name: str, decl: Decl, context: bool, offset: int | None) -> Scope:
        if name in NAMESPACES:
            raise ExprError(
                "expr.shadow", f"'{name}' is a namespace and cannot be a name in a rule.", offset
            )
        if name in COLLECTIONS:
            raise ExprError(
                "expr.shadow", f"'{name}' is a collection and cannot be a name in a rule.", offset
            )
        if name in self.names:
            raise ExprError("expr.shadow", f"'{name}' is bound already here.", offset)
        return Scope(self.decls, self.readable, {**self.names, name: _Binding(decl, context)})


# ---------------------------------------------------------------------------
# Marks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Marks:
    """Where an expression first reads a secret and player text: offset and path."""

    secret: tuple[int, str] | None = None
    player_text: tuple[int, str] | None = None

    def join(self, other: _Marks) -> _Marks:
        return _Marks(self.secret or other.secret, self.player_text or other.player_text)


_NONE = _Marks()


def _marks_of(decl: Decl, offset: int, path: str) -> _Marks:
    return _Marks(
        (offset, path) if decl.secret else None,
        (offset, path) if decl.player_text else None,
    )


def _join(*marks: _Marks) -> _Marks:
    result = _NONE
    for mark in marks:
        result = result.join(mark)
    return result


# ---------------------------------------------------------------------------
# The checker
# ---------------------------------------------------------------------------


def _article(word: str) -> str:
    return "an" if word[:1] in "aeiou" else "a"


def _close(name: str, candidates: list[str] | set[str] | tuple[str, ...]) -> str | None:
    matches = difflib.get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    return matches[0] if matches else None


def _chain(node: Node) -> list[tuple[str, int]] | None:
    """``a.b.c`` as ``[(a, offset), (b, offset), (c, offset)]``, or None."""
    parts: list[tuple[str, int]] = []
    while isinstance(node, Attr):
        parts.append((node.name, node.name_offset))
        node = node.obj
    if not isinstance(node, Name):
        return None
    parts.append((node.name, node.offset))
    return parts[::-1]


def _is_literal(node: Node, scope: Scope) -> bool:
    """A node whose type comes from the other side: quoted text, ``none`` or a bare symbol."""
    if isinstance(node, Text | NoneLit):
        return True
    return isinstance(node, Name) and _symbol(node.name, scope)


def _symbol(name: str, scope: Scope) -> bool:
    """A bare name that can only be an id written without quotes."""
    return (
        name not in scope.names
        and name not in scope.decls.variables
        and name not in NAMESPACES
        and name not in COLLECTIONS
        and name not in CONTEXT_NAMES
        and any(name in ids for ids in scope.decls.ids.values())
    )


Typed = tuple[TExpr, _Marks]


class _Checker:
    def __init__(self, decls: Declarations) -> None:
        self.decls = decls
        self.folding: list[str] = []
        self.folded: dict[str, tuple[TExpr, _Marks]] = {}

    # -- entry -------------------------------------------------------------

    def check(self, node: Node, scope: Scope, expected: GelType | None = None) -> Typed:
        if isinstance(node, Int):
            return TConst(type=INT, value=node.value), _NONE
        if isinstance(node, Bool):
            return TConst(type=BOOL, value=node.value), _NONE
        if isinstance(node, Text):
            return self.text(node, expected), _NONE
        if isinstance(node, NoneLit):
            if expected is None or expected.kind != "id":
                raise ExprError(
                    "expr.type", "none is the id that names nothing; compare it with an id.",
                    node.offset,
                )
            return TConst(type=expected, value=None), _NONE
        if isinstance(node, Name | Attr):
            return self.reference(node, scope, expected)
        if isinstance(node, Unary):
            return self.unary(node, scope)
        if isinstance(node, Binary):
            return self.binary(node, scope)
        if isinstance(node, IfElse):
            return self.if_else(node, scope, expected)
        if isinstance(node, Quant):
            return self.quantifier(node, scope)
        if isinstance(node, Call):
            return self.call(node, scope)
        raise ExprError("expr.syntax", "not an expression.", node.offset)

    def want(self, typed: Typed, wanted: GelType, offset: int, what: str) -> Typed:
        tree = typed[0]
        if not tree.type.same(wanted):
            raise ExprError(
                "expr.type", f"{what} is {wanted.describe()}, not {tree.type.describe()}.", offset
            )
        return typed

    # -- constants ---------------------------------------------------------

    def text(self, node: Text, expected: GelType | None) -> TConst:
        if expected is None or expected.kind not in ("enum", "id"):
            return TConst(type=TEXT, value=node.value)
        return self.member(node.value, expected, node.offset)

    def member(self, value: str, expected: GelType, offset: int) -> TConst:
        """An enum value or a declared id, checked against its type."""
        if expected.kind == "enum":
            known: tuple[str, ...] = expected.values
            where = expected.name or "the enum"
            if value not in known:
                values = ", ".join(known) if known else "no values yet"
                raise ExprError(
                    "expr.value_unknown",
                    f"'{value}' is not a value of {where}, which has {values}.",
                    offset,
                    _close(value, known),
                )
        else:
            known = self.decls.ids.get(expected.name, ())
            if value not in known:
                message = (
                    f"the {expected.name} '{value}' is not declared."
                    if known
                    else f"no {expected.name} is declared, so '{value}' cannot be one."
                )
                raise ExprError("expr.value_unknown", message, offset, _close(value, known))
        return TConst(type=expected, value=value)

    # -- names -------------------------------------------------------------

    def reference(self, node: Name | Attr, scope: Scope, expected: GelType | None) -> Typed:
        parts = _chain(node)
        if parts is None:
            assert isinstance(node, Attr)
            obj = self.check(node.obj, scope)
            return self.field(obj, node.name, node.name_offset)
        root, root_offset = parts[0]
        if root in NAMESPACES and root not in scope.names:
            return self.namespace(parts, scope)
        typed = self.bare(root, root_offset, scope, expected if len(parts) == 1 else None)
        for name, offset in parts[1:]:
            typed = self.field(typed, name, offset)
        return typed

    def namespace(self, parts: list[tuple[str, int]], scope: Scope) -> Typed:
        root, root_offset = parts[0]
        names = [name for name, _ in parts]
        if len(parts) == 1:
            raise ExprError(
                "expr.name", f"'{root}' is a namespace; read a member, as in {root}.<name>.",
                root_offset,
            )
        if root not in scope.readable:
            raise ExprError("expr.name", _unreadable(root), root_offset)
        for size in range(len(parts), 1, -1):
            path = ".".join(names[:size])
            decl = self.decls.variables.get(path)
            if decl is not None:
                typed: Typed = (TVar(type=decl.type, path=path), _marks_of(decl, root_offset, path))
                for name, offset in parts[size:]:
                    typed = self.field(typed, name, offset)
                return typed
        width = 2
        if root == "memory":
            package = f"memory.{names[1]}."
            if not any(path.startswith(package) for path in self.decls.variables):
                raise ExprError(
                    "expr.name",
                    f"the package '{names[1]}' is not read; name it under reads in game.yaml.",
                    parts[1][1],
                )
            if len(parts) == 2:
                raise ExprError(
                    "expr.name",
                    f"memory.{names[1]} is a package; read a member, as in "
                    f"memory.{names[1]}.<name>.",
                    parts[1][1],
                )
            width = 3
        path = ".".join(names[:width])
        known = [p for p in self.decls.variables if p.startswith(f"{root}.")]
        message = f"{path} is not declared."
        if path in self.decls.unexported:
            message = (
                f"{path} is declared in its package but not exported; the package marks it "
                "export: true in its state.yaml to let other packages read it (decision 39)."
            )
        elif root == "memory":
            message = f"{path} is not declared in its package."
        raise ExprError("expr.name", message, parts[width - 1][1], _close(path, known))

    def bare(self, name: str, offset: int, scope: Scope, expected: GelType | None) -> Typed:
        binding = scope.names.get(name)
        if binding is not None:
            decl = binding.decl
            tree: TExpr = (
                TVar(type=decl.type, path=name) if binding.context
                else TLocal(type=decl.type, name=name)
            )
            return tree, _marks_of(decl, offset, name)
        decl = self.decls.variables.get(name)
        if decl is not None:
            return TVar(type=decl.type, path=name), _marks_of(decl, offset, name)
        if name in COLLECTIONS:
            raise ExprError("expr.name", f"'{name}' cannot be read here.", offset)
        if name in CONTEXT_NAMES:
            raise ExprError("expr.name", f"'{name}' is not bound here.", offset)
        if name in FUNCTIONS or name in QUANTIFIERS:
            raise ExprError("expr.name", f"'{name}' is a function; call it, as in {name}(...).",
                            offset)
        if expected is not None and expected.kind == "id" and name in self.decls.ids.get(
            expected.name, ()
        ):
            return TConst(type=expected, value=name), _NONE
        known = [*scope.names, *self.decls.variables, *NAMESPACES]
        raise ExprError("expr.name", f"'{name}' is not a name here.", offset, _close(name, known))

    def field(self, typed: Typed, name: str, offset: int) -> Typed:
        tree, marks = typed
        kind = tree.type.kind
        if kind not in ("id", "record"):
            raise ExprError("expr.type", f"{tree.type.describe()} has no fields.", offset)
        owner = tree.type.name
        fields = self.decls.fields.get(owner, {})
        decl = fields.get(name)
        if decl is not None:
            if isinstance(tree, TConst) and tree.value is None:
                raise ExprError("expr.type", "none has no fields.", offset)
            return (
                TField(type=decl.type, obj=tree, name=name),
                marks.join(_marks_of(decl, offset, f"{owner}.{name}")),
            )
        derived = self.decls.derived.get(owner, {}) if kind == "id" else {}
        if name in derived:
            body, body_marks = self.fold(owner, name, offset)
            return (
                TDerived(type=derived[name].type, name=f"{owner}.{name}", obj=tree, body=body),
                marks.join(body_marks),
            )
        raise ExprError(
            "expr.name", f"{tree.type.describe()} has no field '{name}'.", offset,
            _close(name, [*fields, *derived]),
        )

    def fold(self, owner: str, name: str, offset: int) -> tuple[TExpr, _Marks]:
        """The checked body of a derived value, checked once per checker."""
        key = f"{owner}.{name}"
        if key in self.folded:
            return self.folded[key]
        if key in self.folding:
            cycle = " -> ".join([*self.folding[self.folding.index(key):], key])
            raise ExprError("expr.cycle", f"the derived values read each other: {cycle}.", offset)
        derived = self.decls.derived[owner][name]
        self.folding.append(key)
        try:
            scope = Scope(self.decls, frozenset({"ruleset"})).bind_param("self", Decl(
                type=id_of(owner)))
            body = self.want(
                self.check(parse(derived.expr), scope, derived.type), derived.type, 0,
                f"the derived value {key}",
            )
        except ExprError as exc:
            if exc.code == "expr.cycle":
                raise
            raise ExprError(
                exc.code, f"in the derived value {key}: {exc.render()}", offset, exc.suggestion
            ) from None
        finally:
            self.folding.pop()
        self.folded[key] = (body[0], _Marks(
            None if body[1].secret is None else (offset, body[1].secret[1]),
            None if body[1].player_text is None else (offset, body[1].player_text[1]),
        ))
        return self.folded[key]

    # -- operators ---------------------------------------------------------

    def unary(self, node: Unary, scope: Scope) -> Typed:
        if node.op == "not":
            operand = self.want(self.check(node.operand, scope), BOOL, node.operand.offset,
                                "the operand of 'not'")
            return TUnary(type=BOOL, op="not", operand=operand[0]), operand[1]
        operand = self.want(self.check(node.operand, scope), INT, node.operand.offset,
                            "the operand of '-'")
        return TUnary(type=INT, op="-", operand=operand[0]), operand[1]

    def pair(self, left: Node, right: Node, scope: Scope) -> tuple[Typed, Typed]:
        """Check two sides that must have one type; a literal takes the other side's."""
        if _is_literal(left, scope) and not _is_literal(right, scope):
            right_typed = self.check(right, scope)
            return self.check(left, scope, right_typed[0].type), right_typed
        left_typed = self.check(left, scope)
        return left_typed, self.check(right, scope, left_typed[0].type)

    def binary(self, node: Binary, scope: Scope) -> Typed:
        op = node.op
        if op in ("and", "or"):
            left = self.want(self.check(node.left, scope), BOOL, node.left.offset,
                             f"each side of '{op}'")
            right = self.want(self.check(node.right, scope), BOOL, node.right.offset,
                              f"each side of '{op}'")
            return TBinary(type=BOOL, op=op, left=left[0], right=right[0]), left[1].join(right[1])
        if op in ("+", "-", "*", "//", "%"):
            left = self.want(self.check(node.left, scope), INT, node.left.offset,
                             f"each side of '{op}'")
            right = self.want(self.check(node.right, scope), INT, node.right.offset,
                              f"each side of '{op}'")
            return TBinary(type=INT, op=op, left=left[0], right=right[0]), left[1].join(right[1])
        if op in ("<", "<=", ">", ">="):
            left = self.want(self.check(node.left, scope), INT, node.left.offset,
                             f"each side of '{op}'")
            right = self.want(self.check(node.right, scope), INT, node.right.offset,
                              f"each side of '{op}'")
            return TBinary(type=BOOL, op=op, left=left[0], right=right[0]), left[1].join(right[1])
        if op in ("in", "not in"):
            right = self.check(node.right, scope)
            if right[0].type.kind != "list":
                raise ExprError(
                    "expr.type", f"'{op}' needs a list on its right, not "
                    f"{right[0].type.describe()}.", node.right.offset,
                )
            element = right[0].type.of
            assert element is not None
            left = self.want(self.check(node.left, scope, element), element, node.left.offset,
                             f"the value before '{op}'")
            return TBinary(type=BOOL, op=op, left=left[0], right=right[0]), left[1].join(right[1])
        left, right = self.pair(node.left, node.right, scope)
        if not left[0].type.same(right[0].type):
            raise ExprError(
                "expr.type",
                f"cannot compare {left[0].type.describe()} with {right[0].type.describe()}.",
                node.offset,
            )
        return TBinary(type=BOOL, op=op, left=left[0], right=right[0]), left[1].join(right[1])

    def if_else(self, node: IfElse, scope: Scope, expected: GelType | None) -> Typed:
        cond = self.want(self.check(node.cond, scope), BOOL, node.cond.offset,
                         "the condition of 'if'")
        if expected is None and _is_literal(node.then_, scope) and not _is_literal(
            node.else_, scope
        ):
            else_ = self.check(node.else_, scope)
            then_ = self.check(node.then_, scope, else_[0].type)
        else:
            then_ = self.check(node.then_, scope, expected)
            else_ = self.check(node.else_, scope, expected or then_[0].type)
        if not then_[0].type.same(else_[0].type):
            raise ExprError(
                "expr.type",
                f"'then' gives {then_[0].type.describe()} and 'else' gives "
                f"{else_[0].type.describe()}; both give one type.",
                node.else_.offset,
            )
        tree = TIf(type=then_[0].type, cond=cond[0], then_=then_[0], else_=else_[0])
        return tree, _join(cond[1], then_[1], else_[1])

    def quantifier(self, node: Quant, scope: Scope) -> Typed:
        coll = self.check(node.coll, scope)
        if coll[0].type.kind != "list":
            raise ExprError(
                "expr.type", f"'{node.kind}' goes over a list, not {coll[0].type.describe()}.",
                node.coll.offset,
            )
        element = coll[0].type.of
        assert element is not None
        inner = scope.bind_local(node.var, Decl(type=element), node.var_offset)
        body = self.want(self.check(node.body, inner), BOOL, node.body.offset,
                         f"the body of '{node.kind}'")
        result = INT if node.kind == "count" else BOOL
        kind: Literal["all", "any", "count"] = node.kind  # type: ignore[assignment]
        tree = TQuant(type=result, kind=kind, var=node.var, coll=coll[0], body=body[0])
        return tree, coll[1].join(body[1])

    def call(self, node: Call, scope: Scope) -> Typed:
        signature = FUNCTIONS.get(node.func)
        if signature is None:
            raise ExprError(
                "expr.name", f"'{node.func}' is not a function GEL has.", node.offset,
                _close(node.func, list(FUNCTIONS)),
            )
        params, result = signature
        typed: list[Typed] = []
        if params == "ints":
            if len(node.args) < 2:
                raise ExprError("expr.type", f"'{node.func}' takes two or more whole numbers.",
                                node.offset)
            typed = [self.want(self.check(arg, scope, INT), INT, arg.offset,
                               f"each argument of '{node.func}'") for arg in node.args]
        elif params == "sized":
            if len(node.args) != 1:
                raise ExprError("expr.type", "'len' takes one list or text.", node.offset)
            arg = self.check(node.args[0], scope)
            if arg[0].type.kind not in ("list", "text"):
                raise ExprError(
                    "expr.type", f"'len' takes a list or text, not {arg[0].type.describe()}.",
                    node.args[0].offset,
                )
            typed = [arg]
        else:
            assert isinstance(params, tuple)
            if len(node.args) != len(params):
                raise ExprError(
                    "expr.type", f"'{node.func}' takes {len(params)} argument"
                    f"{'' if len(params) == 1 else 's'}, not {len(node.args)}.", node.offset,
                )
            typed = [
                self.argument(arg, scope, param, f"argument {index} of '{node.func}'")
                for index, (arg, param) in enumerate(zip(node.args, params, strict=True), 1)
            ]
        tree = TCall(type=result, func=node.func, args=tuple(t[0] for t in typed))
        return tree, _join(*(t[1] for t in typed))

    def argument(self, node: Node, scope: Scope, param: GelType | tuple[GelType, ...],
                 what: str) -> Typed:
        """An argument of the type its parameter has, or of any one of several."""
        if isinstance(param, GelType):
            return self.want(self.check(node, scope, param), param, node.offset, what)
        name = node.value if isinstance(node, Text) else node.name if isinstance(node, Name) else ""
        meant = next((one for one in param if name in self.decls.ids.get(one.name, ())), param[0])
        typed = self.check(node, scope, meant)
        if not any(typed[0].type.same(one) for one in param):
            either = " or ".join(one.describe() for one in param)
            raise ExprError("expr.type", f"{what} is {either}, not {typed[0].type.describe()}.",
                            node.offset)
        return typed


def _unreadable(namespace: str) -> str:
    if namespace == "check":
        return ("check. can be read only in the outcomes of a scene's action with a check, "
                "after the roll (decision 33). An encounter's own actions cannot read it.")
    return f"{namespace}. cannot be read here."


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------


def _locked(marks: _Marks, sink: Sink) -> None:
    if sink is Sink.MODEL and marks.player_text is not None:
        offset, path = marks.player_text
        raise ExprError(
            "expr.player_text",
            f"{path} holds a player's words, which never reach a model (decision 34).",
            offset,
        )
    if sink in (Sink.MODEL, Sink.SPOKEN) and marks.secret is not None:
        offset, path = marks.secret
        raise ExprError(
            "expr.secret", f"{path} is secret and never reaches a model (decision 16).", offset
        )


def check_expression(
    source: str,
    scope: Scope,
    expected: GelType | None = None,
    sink: Sink = Sink.BRANCH,
) -> Checked:
    """Parse and type-check one expression.

    Args:
        source: The expression as written.
        scope: The names that can be read where it stands.
        expected: The type it must have, or None for any type. Quoted text
            and ``none`` take this type.
        sink: Where its value goes.

    Returns:
        The typed tree with its type and marks.

    Raises:
        ExprError: It cannot be parsed, a name is unknown, a type is wrong, or
            it carries a mark its sink does not take.
    """
    checker = _Checker(scope.decls)
    node = parse(source)
    tree, marks = checker.check(node, scope, expected)
    if expected is not None:
        checker.want((tree, marks), expected, node.offset, "the expression")
    _locked(marks, sink)
    return Checked(
        tree=tree, type=tree.type, secret=marks.secret is not None,
        player_text=marks.player_text is not None,
    )


def check_assignment(target: str, decl: Decl, source: str, scope: Scope) -> Checked:
    """Type-check a value to be set in a declared variable.

    The value has the variable's type. Player text is set only in a
    player-text variable and a secret only in a secret variable, so that a
    mark is never lost on the way (decisions 34 and 39).

    Args:
        target: The variable's path, for messages.
        decl: The variable's declaration.
        source: The value's expression.
        scope: The names that can be read where it stands.

    Returns:
        The checked value.

    Raises:
        ExprError: The value has another type or carries a mark the
            variable does not have.
    """
    checker = _Checker(scope.decls)
    node = parse(source)
    tree, marks = checker.want(
        checker.check(node, scope, decl.type), decl.type, node.offset, f"a value for {target}"
    )
    if marks.player_text is not None and not decl.player_text:
        offset, path = marks.player_text
        raise ExprError(
            "expr.player_text",
            f"{path} holds a player's words and can be set only in a player-text variable, "
            f"which {target} is not (decision 34).",
            offset,
        )
    if marks.secret is not None and not decl.secret:
        offset, path = marks.secret
        raise ExprError(
            "expr.secret",
            f"{path} is secret and can be set only in a secret variable, which {target} is not.",
            offset,
        )
    return Checked(
        tree=tree, type=tree.type, secret=marks.secret is not None,
        player_text=marks.player_text is not None,
    )


def check_derived(decls: Declarations) -> dict[str, TExpr]:
    """Check every derived value: its type, its names and that none reads itself.

    Args:
        decls: The declarations, with their derived values.

    Returns:
        The checked body of each derived value, by ``kind.name``.

    Raises:
        ExprError: A derived value does not check, or derived values read
            each other in a cycle.
    """
    checker = _Checker(decls)
    bodies: dict[str, TExpr] = {}
    for owner, values in decls.derived.items():
        for name in values:
            bodies[f"{owner}.{name}"] = checker.fold(owner, name, 0)[0]
    return bodies
