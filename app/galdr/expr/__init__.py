"""GEL, the closed expression language of a game package (plan, section 4.5).

Every condition, every computed value and every ``{{ }}`` hole in a written
text is a GEL expression. ``lexer.py`` splits the text into tokens,
``parser.py`` builds the syntax tree, ``typecheck.py`` resolves every name
against the package's declarations, types the tree and keeps secrets and
players' words away from what a model reads, and ``evaluator.py``
evaluates the typed tree against the session. ``templates.py`` fills the
``{{ }}`` holes of a written text and says each value, and
``dice_grammar.py`` reads dice strings such as ``2d20kh1``. Every failure in
any of them is an ``ExprError`` with a column, never another Python
exception.
"""

from galdr.expr.dice_grammar import Dice, parse_dice
from galdr.expr.evaluator import MappingWorld, Value, World, evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.parser import parse, template_expressions
from galdr.expr.templates import (
    Actor,
    CheckedTemplate,
    Choice,
    RenderedLine,
    TemplateWords,
    Word,
    check_template,
    parse_template,
    render,
    render_line,
    render_slots,
)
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
    "Actor",
    "Checked",
    "CheckedTemplate",
    "Choice",
    "Decl",
    "Declarations",
    "Derived",
    "Dice",
    "ExprError",
    "GelType",
    "MappingWorld",
    "RenderedLine",
    "Scope",
    "Sink",
    "TemplateWords",
    "Value",
    "Word",
    "World",
    "check_assignment",
    "check_derived",
    "check_expression",
    "check_template",
    "evaluate",
    "parse",
    "parse_dice",
    "parse_template",
    "render",
    "render_line",
    "render_slots",
    "template_expressions",
]
