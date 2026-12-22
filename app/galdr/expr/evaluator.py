"""GEL's evaluator: a typed tree and the session's values to one value.

The evaluator reads only the typed tree the checker made. Every name in it
is resolved already: a ``TVar`` is read from the world by its path, a
``TLocal`` from the names a rule bound, a ``TField`` from the world by the
id's kind, the id and the field, and a derived value is evaluated with
``self`` bound to its owner. Nothing is looked up as a Python attribute.

Values are Python values of the GEL types: ``int``, ``bool``, ``str`` for
text, an enum value and an id, ``None`` for ``none``, a tuple for a list
and a mapping of field names for a record. ``//`` and ``%`` divide whole
numbers as Python does, rounding toward minus infinity; dividing by zero
stops with an ``ExprError``. ``and``, ``or`` and ``if`` evaluate only the
side they need.

The session is behind the ``World`` protocol: the state store, the
prover's walker and the replay each give one (plan, section 4.3).
``MappingWorld`` is a world over plain mappings, for tests and for any
caller that has its values at hand. A value of the wrong type from a world
stops with an ``ExprError``, so a broken world fails loudly instead of
giving a wrong answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from galdr.expr.lexer import ExprError
from galdr.expr.typecheck import (
    GelType,
    TBinary,
    TCall,
    TConst,
    TDerived,
    TExpr,
    TField,
    TIf,
    TLocal,
    TQuant,
    TUnary,
    TVar,
)

__all__ = ["PURE", "MappingWorld", "Value", "World", "evaluate"]

Value = int | bool | str | None | tuple["Value", ...] | Mapping[str, "Value"]

# The functions GEL computes itself; the others ask the world.
PURE = frozenset({"min", "max", "clamp", "abs", "len", "after"})


class World(Protocol):
    """The session as an expression reads it."""

    def value(self, path: str) -> Value:
        """The value of a declared variable or a context name, such as ``flag.x``."""
        ...

    def field(self, kind: str, ident: str, name: str) -> Value:
        """A field of the entity an id names, such as an actor's ``name``."""
        ...

    def call(self, func: str, args: tuple[Value, ...]) -> Value:
        """A function that reads the session, such as ``has`` or ``distance``."""
        ...


@dataclass
class MappingWorld:
    """A world over plain mappings.

    Attributes:
        values: Values by path: ``flag.x``, ``counter.c``, ``speaker``,
            ``party``, ``memory.p.x``.
        fields: Field values by ``(kind, id)``.
        functions: The session's functions by name.
    """

    values: Mapping[str, Value] = field(default_factory=dict)
    fields: Mapping[tuple[str, str], Mapping[str, Value]] = field(default_factory=dict)
    functions: Mapping[str, Callable[..., Value]] = field(default_factory=dict)

    def value(self, path: str) -> Value:
        """The value at ``path``."""
        if path not in self.values:
            raise ExprError("expr.value", f"no value for {path}.")
        return self.values[path]

    def field(self, kind: str, ident: str, name: str) -> Value:
        """The field ``name`` of the ``kind`` that ``ident`` names."""
        entity = self.fields.get((kind, ident))
        if entity is None or name not in entity:
            raise ExprError("expr.value", f"no value for the field {name} of the {kind} {ident}.")
        return entity[name]

    def call(self, func: str, args: tuple[Value, ...]) -> Value:
        """Call the session function ``func``."""
        function = self.functions.get(func)
        if function is None:
            raise ExprError("expr.value", f"the function {func} is not available here.")
        return function(*args)


def _checked(value: object, wanted: GelType, what: str) -> Value:
    """``value`` when it is a value of ``wanted``; an ``ExprError`` otherwise."""
    kind = wanted.kind
    if kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "bool":
        ok = isinstance(value, bool)
    elif kind == "text":
        ok = isinstance(value, str)
    elif kind == "enum":
        ok = isinstance(value, str) and value in wanted.values
    elif kind == "id":
        ok = value is None or isinstance(value, str)
    elif kind == "list":
        assert wanted.of is not None
        ok = isinstance(value, tuple)
        if ok:
            assert isinstance(value, tuple)
            return tuple(_checked(item, wanted.of, what) for item in value)
    else:
        ok = isinstance(value, Mapping)
    if not ok:
        raise ExprError("expr.value", f"{what} gave {value!r}, not {wanted.describe()}.")
    return value  # type: ignore[return-value]


class _Evaluator:
    def __init__(self, world: World) -> None:
        self.world = world

    def run(self, tree: TExpr, names: Mapping[str, Value]) -> Value:
        if isinstance(tree, TConst):
            return tree.value
        if isinstance(tree, TVar):
            return _checked(self.world.value(tree.path), tree.type, tree.path)
        if isinstance(tree, TLocal):
            if tree.name not in names:
                raise ExprError("expr.value", f"no value for {tree.name}.")
            return _checked(names[tree.name], tree.type, tree.name)
        if isinstance(tree, TField):
            return self.field(tree, names)
        if isinstance(tree, TDerived):
            owner = self.run(tree.obj, names)
            if owner is None:
                raise ExprError("expr.unset", f"none has no {tree.name}.")
            return _checked(self.run(tree.body, {"self": owner}), tree.type, tree.name)
        if isinstance(tree, TUnary):
            operand = self.run(tree.operand, names)
            return (not operand) if tree.op == "not" else -_int(operand)
        if isinstance(tree, TBinary):
            return self.binary(tree, names)
        if isinstance(tree, TIf):
            branch = tree.then_ if self.run(tree.cond, names) else tree.else_
            return self.run(branch, names)
        if isinstance(tree, TQuant):
            return self.quantifier(tree, names)
        if isinstance(tree, TCall):
            return self.call(tree, names)
        raise ExprError("expr.value", "not a typed expression.")

    def field(self, tree: TField, names: Mapping[str, Value]) -> Value:
        owner = self.run(tree.obj, names)
        what = f"the field {tree.name}"
        if tree.obj.type.kind == "record":
            assert isinstance(owner, Mapping)
            if tree.name not in owner:
                raise ExprError("expr.value", f"no value for {what}.")
            return _checked(owner[tree.name], tree.type, what)
        if owner is None:
            raise ExprError("expr.unset", f"none has no field {tree.name}.")
        assert isinstance(owner, str)
        value = self.world.field(tree.obj.type.name, owner, tree.name)
        return _checked(value, tree.type, what)

    def binary(self, tree: TBinary, names: Mapping[str, Value]) -> Value:
        op = tree.op
        if op == "and":
            return bool(self.run(tree.left, names)) and bool(self.run(tree.right, names))
        if op == "or":
            return bool(self.run(tree.left, names)) or bool(self.run(tree.right, names))
        left = self.run(tree.left, names)
        right = self.run(tree.right, names)
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op in ("in", "not in"):
            assert isinstance(right, tuple)
            found = left in right
            return found if op == "in" else not found
        a, b = _int(left), _int(right)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op in ("//", "%"):
            if b == 0:
                raise ExprError("expr.division", f"'{op}' by zero.")
            return a // b if op == "//" else a % b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        raise ExprError("expr.value", f"GEL has no operator {op}.")

    def quantifier(self, tree: TQuant, names: Mapping[str, Value]) -> Value:
        items = self.run(tree.coll, names)
        assert isinstance(items, tuple)
        hits = 0
        for item in items:
            holds = bool(self.run(tree.body, {**names, tree.var: item}))
            if tree.kind == "any" and holds:
                return True
            if tree.kind == "all" and not holds:
                return False
            hits += holds
        if tree.kind == "count":
            return hits
        return tree.kind == "all"

    def call(self, tree: TCall, names: Mapping[str, Value]) -> Value:
        args = tuple(self.run(arg, names) for arg in tree.args)
        func = tree.func
        if func not in PURE:
            return _checked(self.world.call(func, args), tree.type, f"{func}()")
        if func == "len":
            value = args[0]
            assert isinstance(value, str | tuple)
            return len(value)
        if func == "after":
            listed, one = args
            assert isinstance(listed, tuple)
            at = listed.index(one) if one in listed else -1
            return tuple(other for other in (*listed[at + 1:], *listed[:at + 1]) if other != one)
        numbers = [_int(arg) for arg in args]
        if func == "min":
            return min(numbers)
        if func == "max":
            return max(numbers)
        if func == "abs":
            return abs(numbers[0])
        low, high = numbers[1], numbers[2]
        if low > high:
            raise ExprError("expr.value", f"clamp between {low} and {high}: the lower is higher.")
        return min(max(numbers[0], low), high)


def _int(value: Value) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ExprError("expr.value", f"{value!r} is not a whole number.")
    return value


def evaluate(tree: TExpr, world: World, names: Mapping[str, Value] | None = None) -> Value:
    """Evaluate a typed expression.

    Args:
        tree: A tree from ``check_expression``.
        world: The session's values.
        names: The values of names a rule bound, such as its parameters.

    Returns:
        The expression's value.

    Raises:
        ExprError: A value is missing or of the wrong type, a division is by
            zero, or the world cannot answer.
    """
    try:
        return _Evaluator(world).run(tree, names or {})
    except LookupError as exc:
        raise ExprError("expr.value", f"no value: {exc}.") from None
