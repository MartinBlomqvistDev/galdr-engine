"""GEL, the closed expression language of a game package (plan, section 4.5).

Every condition, every computed value and every ``{{ }}`` hole in a written
text is a GEL expression. ``lexer.py`` splits the text into tokens,
``parser.py`` builds the syntax tree, ``typecheck.py`` resolves every name
against the package's declarations, types the tree and keeps secrets and
players' words away from what a model reads, and ``evaluator.py``
evaluates the typed tree against the session. Every failure in any of them
is an ``ExprError`` with a column, never another Python exception.
"""

from galdr.expr.evaluator import MappingWorld, Value, World, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.parser import parse, template_expressions
from galdr.expr.typecheck import (
    Checked,
    Decl,
    Declarations,
    Derived,
    GelType,
    Scope,
    Sink,
    check_assignment,
    check_derived,
    check_expression,
)

__all__ = [
    "Checked",
    "Decl",
    "Declarations",
    "Derived",
    "ExprError",
    "GelType",
    "MappingWorld",
    "Scope",
    "Sink",
    "Value",
    "World",
    "check_assignment",
    "check_derived",
    "check_expression",
    "evaluate",
    "parse",
    "template_expressions",
]
