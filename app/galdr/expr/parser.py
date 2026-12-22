"""GEL's parser: tokens to a syntax tree, by precedence climbing (a Pratt parser).

The grammar, from the loosest binding to the tightest:

=====================  =========================================  ===============
Form                   Example                                    Associativity
=====================  =========================================  ===============
``if c then a else b`` ``if flag.x then 1 else 2``                the ``else``
                                                                  branch reaches
                                                                  to the end
``or``                 ``flag.a or flag.b``                       left
``and``                ``flag.a and flag.b``                      left
``not``                ``not flag.a``                             prefix
comparison, ``in``     ``counter.c >= 2``, ``'x' in e.tags``,     none: write
                       ``'x' not in e.tags``                      ``a < b and
                                                                  b < c``
``+ -``                ``counter.c + 1``                          left
``* // %``             ``counter.c * 2``                          left
unary ``-``            ``-3``                                     prefix
field, call            ``e.hp``, ``min(1, 2)``                    left
quantifier             ``any(c in party: c.hp > 0)``,
                       ``all(...)``, ``count(...)``
=====================  =========================================  ===============

``not`` binds looser than a comparison, so ``not counter.c == 2`` is
``not (counter.c == 2)``. Only a bare name can be called, and the type
checker allows only the whitelisted functions. A quantifier's variable is a
bare name that holds in its body only.

Limits (plan, section 4.5): a tree is at most 32 deep and has at most 256
nodes. The parser stops a deeper nesting before Python's own recursion
limit can be reached, so every failure is an ``ExprError``.

``template_expressions`` finds the ``{{ expression }}`` holes in a written
text, so that the expressions inside can be type-checked where the text
goes.
"""

from __future__ import annotations

from dataclasses import dataclass

from galdr.expr.lexer import ExprError, Kind, Token, tokenize

__all__ = [
    "MAX_DEPTH",
    "MAX_NODES",
    "QUANTIFIERS",
    "Attr",
    "Binary",
    "Bool",
    "Call",
    "IfElse",
    "Int",
    "Name",
    "Node",
    "NoneLit",
    "Quant",
    "Text",
    "Unary",
    "free_names",
    "parse",
    "read_paths",
    "template_expressions",
]

MAX_DEPTH = 32
MAX_NODES = 256
QUANTIFIERS = ("all", "any", "count")

COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">=", "in", "not in"})

# Left binding powers of the infix operators.
_BP_OR = 10
_BP_AND = 20
_BP_NOT = 25
_BP_COMPARE = 30
_BP_ADD = 40
_BP_MUL = 50
_BP_NEG = 60
_BP_FIELD = 70


@dataclass(frozen=True, slots=True)
class Node:
    """A node of the syntax tree; ``offset`` is where it starts in the source."""

    offset: int


@dataclass(frozen=True, slots=True)
class Int(Node):
    """A whole number."""

    value: int


@dataclass(frozen=True, slots=True)
class Text(Node):
    """Text in quotes: plain text, an enum value or an id, by where it stands."""

    value: str


@dataclass(frozen=True, slots=True)
class Bool(Node):
    """``true`` or ``false``."""

    value: bool


@dataclass(frozen=True, slots=True)
class NoneLit(Node):
    """``none``: an id that names nothing, such as an actor flag nobody holds."""


@dataclass(frozen=True, slots=True)
class Name(Node):
    """A bare name: a namespace, a collection, a context name or a local name."""

    name: str


@dataclass(frozen=True, slots=True)
class Attr(Node):
    """``obj.name``: a member of a namespace or a field of a value."""

    obj: Node
    name: str
    name_offset: int


@dataclass(frozen=True, slots=True)
class Call(Node):
    """``func(args)``: a call of a whitelisted function."""

    func: str
    args: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Unary(Node):
    """``not x`` or ``-x``."""

    op: str
    operand: Node


@dataclass(frozen=True, slots=True)
class Binary(Node):
    """An infix operation; ``offset`` is the operator's."""

    op: str
    left: Node
    right: Node


@dataclass(frozen=True, slots=True)
class IfElse(Node):
    """``if cond then then_ else else_``."""

    cond: Node
    then_: Node
    else_: Node


@dataclass(frozen=True, slots=True)
class Quant(Node):
    """``kind(var in coll: body)``, where ``kind`` is ``all``, ``any`` or ``count``."""

    kind: str
    var: str
    var_offset: int
    coll: Node
    body: Node


_INFIX: dict[str, int] = {
    "or": _BP_OR,
    "and": _BP_AND,
    "==": _BP_COMPARE,
    "!=": _BP_COMPARE,
    "<": _BP_COMPARE,
    "<=": _BP_COMPARE,
    ">": _BP_COMPARE,
    ">=": _BP_COMPARE,
    "in": _BP_COMPARE,
    "+": _BP_ADD,
    "-": _BP_ADD,
    "*": _BP_MUL,
    "//": _BP_MUL,
    "%": _BP_MUL,
    ".": _BP_FIELD,
}


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.depth = 0

    @property
    def token(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, ahead: int = 1) -> Token:
        return self.tokens[min(self.pos + ahead, len(self.tokens) - 1)]

    def advance(self) -> Token:
        token = self.token
        if token.kind is not Kind.END:
            self.pos += 1
        return token

    def is_word(self, word: str) -> bool:
        return self.token.kind is Kind.KEYWORD and self.token.text == word

    def is_op(self, op: str) -> bool:
        return self.token.kind is Kind.OP and self.token.text == op

    def expect_op(self, op: str, what: str) -> Token:
        if not self.is_op(op):
            raise ExprError("expr.syntax", f"expected '{op}' {what}, found {_shown(self.token)}.",
                            self.token.offset)
        return self.advance()

    def expect_word(self, word: str, what: str) -> Token:
        if not self.is_word(word):
            raise ExprError("expr.syntax", f"expected '{word}' {what}, found {_shown(self.token)}.",
                            self.token.offset)
        return self.advance()

    def infix_op(self) -> str | None:
        """The infix operator at the current token, or None."""
        token = self.token
        if token.kind is Kind.OP and token.text in _INFIX:
            return token.text
        if token.kind is Kind.KEYWORD:
            if token.text in ("and", "or", "in"):
                return token.text
            if token.text == "not" and self.peek().kind is Kind.KEYWORD and self.peek().text == "in":
                return "not in"
        return None

    def expression(self, min_bp: int = 0) -> Node:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError("expr.limit", f"an expression nests at most {MAX_DEPTH} deep.",
                            self.token.offset)
        left = self.prefix()
        while True:
            op = self.infix_op()
            if op is None:
                break
            bp = _BP_COMPARE if op == "not in" else _INFIX[op]
            if bp <= min_bp:
                break
            left = self.infix(left, op, bp)
        self.depth -= 1
        return left

    def prefix(self) -> Node:
        token = self.advance()
        if token.kind is Kind.INT:
            return Int(token.offset, int(token.text))
        if token.kind is Kind.TEXT:
            return Text(token.offset, token.text)
        if token.kind is Kind.KEYWORD:
            if token.text in ("true", "false"):
                return Bool(token.offset, token.text == "true")
            if token.text == "none":
                return NoneLit(token.offset)
            if token.text == "not":
                return Unary(token.offset, "not", self.expression(_BP_NOT))
            if token.text == "if":
                cond = self.expression()
                self.expect_word("then", "after the condition of 'if'")
                then_ = self.expression()
                self.expect_word("else", "after 'then'; every 'if' has an 'else'")
                else_ = self.expression()
                return IfElse(token.offset, cond, then_, else_)
        if token.kind is Kind.OP:
            if token.text == "-":
                return Unary(token.offset, "-", self.expression(_BP_NEG))
            if token.text == "(":
                inner = self.expression()
                self.expect_op(")", "to close '('")
                return inner
        if token.kind is Kind.NAME:
            if self.is_op("("):
                return self.call(token)
            return Name(token.offset, token.text)
        raise ExprError("expr.syntax", f"expected a value, found {_shown(token)}.", token.offset)

    def call(self, name: Token) -> Node:
        self.advance()  # (
        if name.text in QUANTIFIERS:
            return self.quantifier(name)
        args: list[Node] = []
        if not self.is_op(")"):
            args.append(self.expression())
            while self.is_op(","):
                self.advance()
                args.append(self.expression())
        self.expect_op(")", f"to close the call of '{name.text}'")
        return Call(name.offset, name.text, tuple(args))

    def quantifier(self, name: Token) -> Node:
        var = self.advance()
        if var.kind is not Kind.NAME:
            raise ExprError(
                "expr.syntax",
                f"'{name.text}' takes a variable first, as in {name.text}(c in party: ...).",
                var.offset,
            )
        self.expect_word("in", f"after the variable of '{name.text}'")
        coll = self.expression()
        self.expect_op(":", f"after the collection of '{name.text}'")
        body = self.expression()
        self.expect_op(")", f"to close '{name.text}'")
        return Quant(name.offset, name.text, var.text, var.offset, coll, body)

    def infix(self, left: Node, op: str, bp: int) -> Node:
        token = self.advance()
        if op == ".":
            member = self.advance()
            if member.kind not in (Kind.NAME, Kind.KEYWORD):
                raise ExprError("expr.syntax", f"expected a name after '.', found {_shown(member)}.",
                                member.offset)
            if self.is_op("("):
                raise ExprError(
                    "expr.syntax", "only a bare function name can be called.", member.offset
                )
            return Attr(left.offset, left, member.text, member.offset)
        if op == "not in":
            self.advance()  # in
        right = self.expression(bp)
        node = Binary(token.offset, op, left, right)
        if op in COMPARISONS:
            follow = self.infix_op()
            if follow in COMPARISONS:
                raise ExprError(
                    "expr.syntax",
                    "comparisons do not chain; join them with 'and'.",
                    self.token.offset,
                )
        return node


def _shown(token: Token) -> str:
    if token.kind is Kind.END:
        return "the end"
    if token.kind is Kind.TEXT:
        return f"the text '{token.text}'"
    return f"'{token.text}'"


def _children(node: Node) -> tuple[Node, ...]:
    if isinstance(node, Attr):
        return (node.obj,)
    if isinstance(node, Call):
        return node.args
    if isinstance(node, Unary):
        return (node.operand,)
    if isinstance(node, Binary):
        return (node.left, node.right)
    if isinstance(node, IfElse):
        return (node.cond, node.then_, node.else_)
    if isinstance(node, Quant):
        return (node.coll, node.body)
    return ()


def _measure(node: Node) -> tuple[int, int]:
    """The depth and the node count of a tree, without recursion."""
    deepest = 0
    count = 0
    stack: list[tuple[Node, int]] = [(node, 1)]
    while stack:
        current, depth = stack.pop()
        count += 1
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in _children(current))
    return deepest, count


def free_names(node: Node) -> set[str]:
    """The names an expression reads from outside itself: all but its quantifiers' variables."""
    if isinstance(node, Name):
        return {node.name}
    if isinstance(node, Quant):
        return free_names(node.coll) | (free_names(node.body) - {node.var})
    return set().union(*map(free_names, _children(node)))


def read_paths(node: Node) -> set[str]:
    """The names with a dot an expression reads, such as ``flag.open``."""
    if isinstance(node, Attr) and isinstance(node.obj, Name):
        return {f"{node.obj.name}.{node.name}"}
    return set().union(*map(read_paths, _children(node)))


def parse(source: str) -> Node:
    """Parse a GEL expression into its syntax tree.

    Args:
        source: The expression as written.

    Returns:
        The root of the tree.

    Raises:
        ExprError: The expression is not GEL, or exceeds the limits.
    """
    parser = _Parser(tokenize(source))
    tree = parser.expression()
    if parser.token.kind is not Kind.END:
        raise ExprError(
            "expr.syntax", f"unexpected {_shown(parser.token)} after the expression.",
            parser.token.offset,
        )
    depth, count = _measure(tree)
    if depth > MAX_DEPTH:
        raise ExprError("expr.limit", f"an expression nests at most {MAX_DEPTH} deep.", 0)
    if count > MAX_NODES:
        raise ExprError("expr.limit", f"an expression has at most {MAX_NODES} parts.", 0)
    return tree


def template_expressions(text: str) -> list[tuple[int, str]]:
    """Find the ``{{ expression }}`` holes in a written text.

    Args:
        text: A text that may hold templates.

    Returns:
        Each hole's expression and where it starts in the text, in order.

    Raises:
        ExprError: A ``{{`` without its ``}}``, or a ``}}`` without its
            ``{{``; the offset is in the text.
    """
    holes: list[tuple[int, str]] = []
    index = 0
    while True:
        start = text.find("{{", index)
        stray = text.find("}}", index)
        if start < 0:
            if stray >= 0:
                raise ExprError("expr.template", "'}}' without '{{'.", stray)
            return holes
        if 0 <= stray < start:
            raise ExprError("expr.template", "'}}' without '{{'.", stray)
        end = text.find("}}", start + 2)
        if end < 0:
            raise ExprError("expr.template", "'{{' without '}}'.", start)
        holes.append((start + 2, text[start + 2:end]))
        index = end + 2
