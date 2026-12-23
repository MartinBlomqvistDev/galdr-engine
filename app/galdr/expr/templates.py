"""Templates: written text with ``{{ expression }}`` holes, filled through GEL.

A template is text with holes. Each hole holds one GEL expression, and the
template is checked and rendered through GEL's type checker and evaluator
(plan, section 4.5 and gap 3):

- in a game package, a hole reads the names its place reads, such as
  ``flag.``, ``counter.`` or ``speaker``, and the compiler checks it with
  ``check_template``;
- in a language package, a hole reads the values the engine gives the text
  under ``slot.``, such as ``{{ slot.name }}``; ``render_slots`` types each
  value from what the engine passes.

How a value is said (gap 3):

- text as written, and a whole number in digits;
- an actor or a cast member as its ``name``, and ``none`` as nothing;
- an enum through the language package's ``enum_words``, looked up by the
  enum's name and then by its last part, so ``actor.hp_band`` finds
  ``enum_words.hp_band``;
- a list joined with the language package's ``list_join``: ``a``, ``a and
  b``, ``a, b and c``, or with its ``or`` word for a ``Choice``.

True or false and a roll's result cannot be said; an id is said only when
its kind has a ``name``. ``check_template`` refuses each with its position.

A line with nothing to say gives no segment: ``render_line`` returns no
text when the rendered line is empty or blank.

A template that inserts player text is tried against the safety floor and
the game's ``forbidden_topics`` when it renders (decision 34). Player text
is the only text in a written line that nobody wrote, so the guards that
otherwise run on generated text only run here too. When the rendered line
breaks them, the template's written fallback variant is said instead, and
the line that broke them is kept for the turn's journal as a guard event.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

from galdr.expr.evaluator import MappingWorld, Value, World, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.parser import (
    Attr,
    Binary,
    Call,
    IfElse,
    Name,
    Node,
    Quant,
    Unary,
    parse,
    template_expressions,
)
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
    check_expression,
    enum_of,
    id_of,
    list_of,
)

if TYPE_CHECKING:
    from galdr.core.turn import GuardEvent

__all__ = [
    "Actor",
    "CheckedHole",
    "CheckedTemplate",
    "Choice",
    "Guard",
    "Hole",
    "RenderedLine",
    "TemplateWords",
    "Word",
    "check_template",
    "parse_template",
    "render",
    "render_line",
    "render_slots",
    "template_slots",
    "written",
]

# A list type with this name is said with the language's ``or`` word.
_OR = "or"


@dataclass(frozen=True)
class TemplateWords:
    """The language package's words for saying values.

    Attributes:
        sep: Between the items of a list but the last two, such as ``", "``.
        and_: Before the last item of a list, such as ``and`` or ``och``.
        or_: Before the last item of a ``Choice``, such as ``or``.
        enum_words: A word per value, by enum name.
        announcer: What the announcer says, by key; the check of an
            ``announce`` reads it.
    """

    sep: str = ", "
    and_: str = "and"
    or_: str = "or"
    enum_words: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    announcer: Mapping[str, str] = field(default_factory=dict)

    def join(self, items: Sequence[str], word: str) -> str:
        """Join items as a list is said: ``a``, ``a and b``, ``a, b and c``."""
        said = [item for item in items if item]
        if len(said) <= 1:
            return said[0] if said else ""
        return f"{self.sep.join(said[:-1])} {word} {said[-1]}"

    def enum_word(self, enum: GelType, value: str) -> str | None:
        """The word for an enum value, by the enum's full name, then its last part."""
        for key in dict.fromkeys((enum.name, enum.name.rpartition(".")[2])):
            word = self.enum_words.get(key, {}).get(value)
            if word is not None:
                return word
        return None


@dataclass(frozen=True)
class Actor:
    """A slot value that is an actor: said as its name."""

    id: str
    name: str


@dataclass(frozen=True)
class Word:
    """A slot value that is an enum value: said through ``enum_words``."""

    enum: str
    value: str


@dataclass(frozen=True)
class Choice:
    """A slot value that is a list of options: joined with ``list_join.or``."""

    items: tuple[object, ...]


@dataclass(frozen=True)
class Hole:
    """One ``{{ expression }}`` in a template.

    Attributes:
        start: Where its ``{{`` starts in the template.
        end: Where the template goes on after its ``}}``.
        source: The expression between the braces.
    """

    start: int
    end: int
    source: str

    @property
    def offset(self) -> int:
        """Where the expression starts in the template."""
        return self.start + 2


@dataclass(frozen=True)
class CheckedHole:
    """A hole with its checked expression."""

    hole: Hole
    checked: Checked


@dataclass(frozen=True)
class CheckedTemplate:
    """A checked template: its written parts and its checked holes, in order.

    Attributes:
        text: The template as written.
        parts: The written text between the holes, and the holes.
    """

    text: str
    parts: tuple[str | CheckedHole, ...]

    @property
    def player_text(self) -> bool:
        """Whether a hole inserts player text."""
        return any(isinstance(p, CheckedHole) and p.checked.player_text for p in self.parts)

    @property
    def secret(self) -> bool:
        """Whether a hole reads a secret."""
        return any(isinstance(p, CheckedHole) and p.checked.secret for p in self.parts)


class _Verdict(Protocol):
    passed: bool
    reason: str


class Guard(Protocol):
    """What tries a rendered line: the content filter's ``check``."""

    def check(self, text: str) -> _Verdict:
        """Whether the line may be said, and why not."""
        ...


@dataclass(frozen=True)
class RenderedLine:
    """What a written line says once its template is rendered.

    Attributes:
        text: What is said; None when the line has nothing to say, which
            gives no segment.
        breach: The guard the rendered line broke, ``safety_floor`` or
            ``forbidden_topic``, when the fallback variant was said instead.
        breached: The rendered line that broke it, for the journal.
        history: What is said, with the marker in place of a player's words.
    """

    text: str | None
    breach: str | None = None
    breached: str = ""
    history: str = ""

    def guard_event(self, node_id: str) -> GuardEvent | None:
        """The guard event the turn journals for a breach, or None without one."""
        if self.breach is None:
            return None
        from galdr.core.turn import GuardEvent

        return GuardEvent(kind=self.breach, node_id=node_id, sentence=self.breached)


def parse_template(text: str) -> tuple[str | Hole, ...]:
    """Split a template into its written parts and its holes.

    Args:
        text: The template.

    Returns:
        The non-empty written parts and the holes, in order.

    Raises:
        ExprError: A ``{{`` without its ``}}`` or the reverse; the offset is
            in the template.
    """
    parts: list[str | Hole] = []
    at = 0
    for offset, source in template_expressions(text):
        start = offset - 2
        if start > at:
            parts.append(text[at:start])
        at = offset + len(source) + 2
        parts.append(Hole(start=start, end=at, source=source))
    if at < len(text):
        parts.append(text[at:])
    return tuple(parts)


def written(text: str) -> str:
    """The words of a template that stand outside its holes."""
    return " ".join(part for part in _parsed(text) if isinstance(part, str))


def _in_template(exc: ExprError, hole: Hole) -> ExprError:
    """The same error with its offset moved from the expression into the template."""
    offset = None if exc.offset is None else hole.offset + exc.offset
    return ExprError(exc.code, exc.message, offset, exc.suggestion)


def _renderable(kind: GelType, decls: Declarations, words: TemplateWords | None) -> str | None:
    """Why a value of this type cannot be said, or None when it can."""
    if kind.kind in ("int", "text"):
        return None
    if kind.kind == "bool":
        return "true or false cannot be said; write if ... then '...' else '...'."
    if kind.kind == "record":
        return f"{kind.describe()} cannot be said; say one of its fields."
    if kind.kind == "id":
        if "name" in decls.fields.get(kind.name, {}):
            return None
        return f"{kind.describe()} cannot be said: a {kind.name} has no name."
    if kind.kind == "list":
        assert kind.of is not None
        return _renderable(kind.of, decls, words)
    if words is not None:
        missing = [value for value in kind.values if words.enum_word(kind, value) is None]
        if missing:
            return (
                f"{kind.name or 'the enum'} has no word for {', '.join(missing)} in the "
                "language package's enum_words; write if ... then '...' else '...'."
            )
    return None


def check_template(
    text: str,
    scope: Scope,
    sink: Sink = Sink.MODEL,
    words: TemplateWords | None = None,
) -> CheckedTemplate:
    """Parse and type-check every hole of a template.

    Args:
        text: The template.
        scope: The names its holes can read.
        sink: Where the rendered text goes, which decides the marks a hole
            may carry (``Sink``).
        words: The language package's words; when given, an enum hole needs
            a word for each of its values.

    Returns:
        The checked template.

    Raises:
        ExprError: A hole does not check or cannot be said; the offset is in
            the template.
    """
    parts: list[str | CheckedHole] = []
    for part in parse_template(text):
        if isinstance(part, str):
            parts.append(part)
            continue
        try:
            checked = check_expression(part.source, scope, sink=sink)
        except ExprError as exc:
            raise _in_template(exc, part) from None
        problem = _renderable(checked.type, scope.decls, words)
        if problem is not None:
            first = len(part.source) - len(part.source.lstrip())
            raise ExprError("expr.type", problem, part.offset + first)
        parts.append(CheckedHole(hole=part, checked=checked))
    return CheckedTemplate(text=text, parts=tuple(parts))


def _say(value: Value, kind: GelType, world: World, words: TemplateWords) -> str:
    """A value as it is said."""
    if kind.kind == "int":
        return str(value)
    if kind.kind == "text":
        assert isinstance(value, str)
        return value
    if kind.kind == "enum":
        assert isinstance(value, str)
        word = words.enum_word(kind, value)
        if word is None:
            raise ExprError("expr.value", f"no word for {value} of {kind.name or 'the enum'}.")
        return word
    if kind.kind == "id":
        if value is None:
            return ""
        assert isinstance(value, str)
        name = world.field(kind.name, value, "name")
        if not isinstance(name, str):
            raise ExprError("expr.value", f"the {kind.name} {value} has no name to say.")
        return name
    if kind.kind == "list":
        assert kind.of is not None and isinstance(value, tuple)
        said = [_say(item, kind.of, world, words) for item in value]
        return words.join(said, words.or_ if kind.name == _OR else words.and_)
    raise ExprError("expr.type", f"{kind.describe()} cannot be said.")


def render(
    template: CheckedTemplate,
    world: World,
    words: TemplateWords,
    names: Mapping[str, Value] | None = None,
    marker: str | None = None,
) -> str:
    """Fill a checked template's holes.

    Args:
        template: From ``check_template``.
        world: The session's values.
        words: The language package's words.
        names: The values of names a rule bound, such as a roll's result.
        marker: Written in place of each hole that says a player's words;
            None says the words.

    Returns:
        The text with every hole said.

    Raises:
        ExprError: A hole cannot be evaluated or said.
    """
    out: list[str] = []
    for part in template.parts:
        if isinstance(part, str):
            out.append(part)
            continue
        value = evaluate(part.checked.tree, world, names)
        said = _say(value, part.checked.type, world, words)
        out.append(marker if marker is not None and part.checked.player_text and said else said)
    return "".join(out)


def render_line(
    template: CheckedTemplate,
    world: World,
    words: TemplateWords,
    *,
    guard: Guard | None = None,
    fallback: CheckedTemplate | None = None,
    names: Mapping[str, Value] | None = None,
    marker: str = "",
) -> RenderedLine:
    """Render a written line, trying it against the guard when it inserts player text.

    Args:
        template: The line's checked template.
        world: The session's values.
        words: The language package's words.
        guard: The safety floor and the scene's forbidden topics, such as
            a ``ContentFilter``; needed when the template inserts player
            text.
        fallback: The written fallback variant, said when the rendered line
            breaks the guard; needed when the template inserts player text.
        names: The values of names a rule bound.
        marker: Written in place of a player's words in ``history``.

    Returns:
        What is said, with the breach when the fallback was said.

    Raises:
        ValueError: The template inserts player text without a guard or a
            fallback.
        ExprError: A hole cannot be evaluated or said.
    """
    text = render(template, world, words, names)
    if template.player_text:
        if guard is None or fallback is None:
            raise ValueError("a line that inserts player text needs a guard and a fallback")
        verdict = guard.check(text)
        if not verdict.passed:
            said = render(fallback, world, words, names)
            return RenderedLine(
                text=said if said.strip() else None, breach=verdict.reason, breached=text,
                history=said,
            )
    history = render(template, world, words, names, marker) if template.player_text else text
    return RenderedLine(text=text if text.strip() else None, history=history)


# Language package templates


def _slot_names(node: Node, bound: frozenset[str], found: set[str]) -> None:
    """Collect the ``slot.<name>`` a hole reads; refuse any other name."""
    if isinstance(node, Attr):
        if isinstance(node.obj, Name) and node.obj.name == "slot":
            found.add(node.name)
            return
        _slot_names(node.obj, bound, found)
    elif isinstance(node, Name):
        if node.name not in bound:
            raise ExprError(
                "expr.name",
                f"these words read slot.<name>, not '{node.name}'.",
                node.offset,
            )
    elif isinstance(node, Call):
        for arg in node.args:
            _slot_names(arg, bound, found)
    elif isinstance(node, Unary):
        _slot_names(node.operand, bound, found)
    elif isinstance(node, Binary):
        _slot_names(node.left, bound, found)
        _slot_names(node.right, bound, found)
    elif isinstance(node, IfElse):
        for child in (node.cond, node.then_, node.else_):
            _slot_names(child, bound, found)
    elif isinstance(node, Quant):
        _slot_names(node.coll, bound, found)
        _slot_names(node.body, bound | {node.var}, found)


def template_slots(text: str) -> set[str]:
    """The slot names a language package template reads.

    Args:
        text: The template, such as ``"Welcome back, {{ slot.name }}."``.

    Returns:
        The names after ``slot.``.

    Raises:
        ExprError: The template does not parse, or a hole reads a name
            that is not a slot; the offset is in the template.
    """
    return set(_slots_read(text))


@lru_cache(maxsize=1024)
def _slots_read(text: str) -> tuple[str, ...]:
    found: set[str] = set()
    for part in _parsed(text):
        if isinstance(part, Hole):
            try:
                _slot_names(parse(part.source), frozenset(), found)
            except ExprError as exc:
                raise _in_template(exc, part) from None
    return tuple(sorted(found))


@lru_cache(maxsize=1024)
def _parsed(text: str) -> tuple[str | Hole, ...]:
    return parse_template(text)


def _slot_type(value: object, words: TemplateWords) -> tuple[GelType, object]:
    """The GEL type of a value the engine passes, and the value as GEL holds it."""
    if isinstance(value, bool):
        return BOOL, value
    if isinstance(value, int):
        return INT, value
    if isinstance(value, str):
        return TEXT, value
    if isinstance(value, Actor):
        return id_of("actor"), value
    if isinstance(value, Word):
        values = {*words.enum_words.get(value.enum, {}), value.value}
        return enum_of(tuple(sorted(values)), value.enum), value.value
    if isinstance(value, Choice | list | tuple):
        items = value.items if isinstance(value, Choice) else tuple(value)
        typed = [_slot_type(item, words) for item in items]
        of = typed[0][0] if typed else TEXT
        if any(not item_type.same(of) for item_type, _ in typed):
            raise ExprError("expr.type", "a list slot holds values of one type.")
        kind = list_of(of)
        if isinstance(value, Choice):
            kind = kind.model_copy(update={"name": _OR})
        return kind, tuple(plain for _, plain in typed)
    return TEXT, str(value)


@lru_cache(maxsize=1024)
def _checked_slots(text: str, types: tuple[tuple[str, GelType], ...]) -> CheckedTemplate:
    decls = Declarations(
        variables={f"slot.{name}": Decl(type=kind) for name, kind in types},
        fields={"actor": {"name": Decl(type=TEXT)}},
    )
    return check_template(text, Scope(decls, frozenset({"slot"})), Sink.BRANCH)


def render_slots(text: str, slots: Mapping[str, object], words: TemplateWords) -> str:
    """Render a language package template with the values the engine passes.

    A ``str`` is text, an ``int`` a whole number, an ``Actor`` an actor, a
    ``Word`` an enum value, a list or tuple a list and a ``Choice`` a list
    of options. Any other value is text as ``str`` writes it.

    Args:
        text: The template.
        slots: A value per slot name.
        words: The language package's words.

    Returns:
        The rendered text.

    Raises:
        KeyError: A slot the template reads has no value.
        ExprError: A hole does not check against the values or cannot be
            said.
    """
    parts = _parsed(text)
    if all(isinstance(part, str) for part in parts):
        return text
    for name in _slots_read(text):
        if name not in slots:
            raise KeyError(name)
    typed = {name: _slot_type(value, words) for name, value in slots.items()}
    values: dict[str, Value] = {}
    fields: dict[tuple[str, str], dict[str, Value]] = {}
    for name, (_, plain) in typed.items():
        found = [plain] if isinstance(plain, Actor) else (
            [item for item in plain if isinstance(item, Actor)] if isinstance(plain, tuple) else []
        )
        for actor in found:
            fields[("actor", actor.id)] = {"name": actor.name}
        values[f"slot.{name}"] = _plain(plain)
    template = _checked_slots(text, tuple(sorted((n, kind) for n, (kind, _) in typed.items())))
    return render(template, MappingWorld(values=values, fields=fields), words)


def _plain(value: object) -> Value:
    if isinstance(value, Actor):
        return value.id
    if isinstance(value, tuple):
        return tuple(_plain(item) for item in value)
    assert isinstance(value, bool | int | str)
    return value
