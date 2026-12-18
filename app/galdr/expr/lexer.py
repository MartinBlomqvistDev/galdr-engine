"""GEL's lexer: source text to tokens, each with its offset in the source.

GEL is the closed expression language of a game package (plan, section
4.5). Its tokens are:

- whole numbers in decimal, such as ``0`` and ``1000``;
- text in single or double quotes, such as ``'pa'``; text has no escapes,
  so it cannot hold its own quote mark, and it does not span lines;
- names: ASCII letters, digits and ``_``, starting with a letter or ``_``;
- the keywords ``if``, ``then``, ``else``, ``and``, ``or``, ``not``, ``in``,
  ``true``, ``false`` and ``none``;
- the operators ``+ - * // % == != < <= > >=``, the brackets ``( )`` and
  the punctuation ``. , :``.

Anything else, including a single ``/`` or ``=``, stops with an
``ExprError`` that names the column. ``ExprError`` is the only exception the
lexer, the parser, the type checker and the evaluator raise.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["KEYWORDS", "MAX_SOURCE", "ExprError", "Kind", "Token", "tokenize"]

# Longer than any condition a dramatist writes; it keeps a pasted paragraph
# from reaching the parser.
MAX_SOURCE = 2000

KEYWORDS: frozenset[str] = frozenset(
    {"if", "then", "else", "and", "or", "not", "in", "true", "false", "none"}
)


class ExprError(Exception):
    """A GEL expression that cannot be read, typed or evaluated.

    Attributes:
        code: A stable code, such as ``expr.syntax`` or ``expr.type``.
        message: What is wrong, in English.
        offset: Where in the source, counted from 0; None when the error is
            not tied to a place, such as a value missing at evaluation.
        suggestion: The closest valid name, for an unknown name.
    """

    def __init__(
        self, code: str, message: str, offset: int | None = None, suggestion: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.offset = offset
        self.suggestion = suggestion

    @property
    def column(self) -> int | None:
        """The column of the error, counted from 1, or None."""
        return None if self.offset is None else self.offset + 1

    def render(self) -> str:
        """Return the error as one line: column, message and suggestion."""
        text = self.message if self.column is None else f"column {self.column}: {self.message}"
        if self.suggestion:
            text += f" Did you mean '{self.suggestion}'?"
        return text

    def __str__(self) -> str:
        return self.render()


class Kind(StrEnum):
    """The kind of a token."""

    INT = "int"
    TEXT = "text"
    NAME = "name"
    KEYWORD = "keyword"
    OP = "op"
    END = "end"


@dataclass(frozen=True, slots=True)
class Token:
    """One token.

    Attributes:
        kind: The token's kind.
        text: The token as written; for text, without its quote marks.
        offset: Where the token starts in the source, counted from 0.
    """

    kind: Kind
    text: str
    offset: int


# Two-character operators first, so that `<=` is never read as `<` and `=`.
_OPERATORS = ("//", "==", "!=", "<=", ">=", "+", "-", "*", "%", "<", ">", "(", ")", ".", ",", ":")
_NAME_START = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_NAME_REST = _NAME_START | frozenset("0123456789")
_DIGITS = frozenset("0123456789")
_SPACE = frozenset(" \t\r\n")


def tokenize(source: str) -> list[Token]:
    """Split a GEL source into tokens, ending with one ``END`` token.

    Args:
        source: The expression as written.

    Returns:
        The tokens in order.

    Raises:
        ExprError: The source is empty, too long or holds a character or a
            text that GEL does not have.
    """
    if not isinstance(source, str):
        raise ExprError("expr.syntax", "an expression is text.")
    if len(source) > MAX_SOURCE:
        raise ExprError("expr.limit", f"an expression has at most {MAX_SOURCE} characters.")
    tokens: list[Token] = []
    index = 0
    size = len(source)
    while index < size:
        char = source[index]
        if char in _SPACE:
            index += 1
            continue
        start = index
        if char in _DIGITS:
            while index < size and source[index] in _DIGITS:
                index += 1
            if index < size and source[index] in _NAME_START:
                raise ExprError("expr.syntax", "a number runs into a name.", index)
            tokens.append(Token(Kind.INT, source[start:index], start))
            continue
        if char in _NAME_START:
            while index < size and source[index] in _NAME_REST:
                index += 1
            word = source[start:index]
            kind = Kind.KEYWORD if word in KEYWORDS else Kind.NAME
            tokens.append(Token(kind, word, start))
            continue
        if char in "'\"":
            end = source.find(char, index + 1)
            newline = source.find("\n", index + 1)
            if end < 0 or (0 <= newline < end):
                raise ExprError("expr.syntax", "the text has no closing quote mark.", start)
            tokens.append(Token(Kind.TEXT, source[index + 1:end], start))
            index = end + 1
            continue
        for op in _OPERATORS:
            if source.startswith(op, index):
                tokens.append(Token(Kind.OP, op, start))
                index += len(op)
                break
        else:
            raise ExprError("expr.syntax", _stray(source, index), start)
    tokens.append(Token(Kind.END, "", size))
    if len(tokens) == 1:
        raise ExprError("expr.syntax", "the expression is empty.", 0)
    return tokens


def _stray(source: str, index: int) -> str:
    """The message for a character GEL does not have."""
    char = source[index]
    if char == "/":
        return "GEL has whole numbers only: divide with '//'."
    if char == "=":
        return "compare with '=='; GEL has no assignment."
    if char == "!":
        return "write 'not' for negation, or '!=' for not equal."
    if char in "&|":
        return "write 'and' and 'or'."
    return f"GEL has no character {char!r}."
