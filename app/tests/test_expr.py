"""Tests for GEL, the expression language: lexer, parser, type checker and evaluator."""

from __future__ import annotations

import random

import pytest
from galdr.expr import (
    Decl,
    Declarations,
    Derived,
    ExprError,
    MappingWorld,
    Scope,
    Sink,
    check_assignment,
    check_derived,
    check_expression,
    evaluate,
    parse,
    template_expressions,
)
from galdr.expr.typecheck import BOOL, INT, TEXT, enum_of, id_of, list_of, record_of

ACTOR = id_of("actor")
STATE_NAMES = frozenset({"flag", "counter", "scene", "memory"})

DECLS = Declarations(
    variables={
        "flag.lit": Decl(type=BOOL),
        "flag.door": Decl(type=enum_of(("open", "shut", "locked"), "flag.door")),
        "flag.vault": Decl(type=BOOL, secret=True),
        "flag.guide": Decl(type=ACTOR),
        "flag.oath": Decl(type=TEXT, player_text=True, max_words=12),
        "flag.note": Decl(type=TEXT),
        "counter.trust": Decl(type=INT, low=0, high=5),
        "counter.debt": Decl(type=INT, secret=True),
        "scene.id": Decl(type=id_of("scene")),
        "scene.player_turns": Decl(type=INT, low=0),
        "check.odds_permille": Decl(type=INT, low=0, high=1000),
        "check.band": Decl(type=enum_of(("likely", "even", "unlikely"), "check.band")),
        "party": Decl(type=list_of(ACTOR)),
        "memory.prologue.played": Decl(type=BOOL),
        "memory.prologue.oath": Decl(type=TEXT, player_text=True, max_words=12),
        "memory.prologue.betrayed": Decl(type=BOOL, secret=True),
    },
    ids={
        "actor": ("ada", "bo"),
        "cast": ("narrator", "marta"),
        "scene": ("evening1/quay", "evening1/hold"),
        "ability": ("strength", "wisdom"),
        "skill": ("stealth",),
    },
    fields={
        "actor": {"name": Decl(type=TEXT), "hp": Decl(type=INT), "max_hp": Decl(type=INT)},
        "cast": {"name": Decl(type=TEXT)},
        "roll": {"total": Decl(type=INT)},
    },
    derived={
        "actor": {
            "bloodied": Derived(type=BOOL, expr="self.hp * 2 <= self.max_hp"),
            "hp_band": Derived(
                type=enum_of(("fine", "hurt", "down"), "actor.hp_band"),
                expr="if self.hp <= 0 then 'down' else if self.bloodied then 'hurt' else 'fine'",
            ),
        },
    },
    unexported=("memory.prologue.grudge",),
)


def _state() -> Scope:
    return Scope(DECLS, STATE_NAMES)


def _action() -> Scope:
    scope = _state()
    for name, kind in (("speaker", "actor"), ("actor", "actor"), ("addressee", "cast")):
        scope = scope.bind_context(name, Decl(type=id_of(kind)))
    return scope


def _outcome() -> Scope:
    scope = Scope(DECLS, STATE_NAMES | {"check"})
    for name, kind in (("speaker", "actor"), ("actor", "actor"), ("addressee", "cast")):
        scope = scope.bind_context(name, Decl(type=id_of(kind)))
    return scope


WORLD = MappingWorld(
    values={
        "flag.lit": False,
        "flag.door": "shut",
        "flag.vault": True,
        "flag.guide": "bo",
        "flag.oath": "I will come back",
        "flag.note": "",
        "counter.trust": 3,
        "counter.debt": 7,
        "scene.id": "evening1/quay",
        "scene.player_turns": 2,
        "check.odds_permille": 650,
        "check.band": "likely",
        "party": ("ada", "bo"),
        "speaker": "ada",
        "actor": "ada",
        "addressee": "marta",
        "memory.prologue.played": True,
        "memory.prologue.oath": "never again",
        "memory.prologue.betrayed": False,
    },
    fields={
        ("actor", "ada"): {"name": "Ada", "hp": 4, "max_hp": 10},
        ("actor", "bo"): {"name": "Bo", "hp": 9, "max_hp": 9},
        ("cast", "marta"): {"name": "Märta"},
    },
    functions={
        "mod": lambda actor, ability: {"strength": 2, "wisdom": -1}[ability],
        "visited": lambda scene: scene == "evening1/quay",
        "proficient": lambda actor, skill: actor == "ada",
        "distance": lambda a, b: 0 if a == b else 3,
    },
)


def _value(source: str, scope: Scope | None = None) -> object:
    checked = check_expression(source, scope or _outcome())
    return evaluate(checked.tree, WORLD)


def _error(source: str, scope: Scope | None = None, sink: Sink = Sink.BRANCH) -> ExprError:
    with pytest.raises(ExprError) as excinfo:
        check_expression(source, scope or _outcome(), sink=sink)
    return excinfo.value


# ---------------------------------------------------------------------------
# Grammar
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("10 - 4 - 3", 3),
        ("-2 * 3", -6),
        ("- -2", 2),
        ("7 // 2", 3),
        ("-7 // 2", -4),
        ("-7 % 3", 2),
        ("not counter.trust == 3", False),
        ("not flag.lit and counter.trust >= 3", True),
        ("true or false and false", True),
        ("(true or false) and false", False),
        ("flag.lit or counter.trust == 3", True),
        ("flag.door == 'shut'", True),
        ('flag.door != "open"', True),
        ("'ada' in party", True),
        ("speaker not in party", False),
        ("flag.guide == none", False),
        ("if counter.trust > 2 then 'many' else 'few'", "many"),
        ("if flag.lit then 1 else 2 + 3", 5),
        ("if flag.lit then 1 else if counter.trust == 3 then 2 else 3", 2),
        ("all(p in party: p.hp > 0)", True),
        ("any(p in party: p.bloodied)", True),
        ("count(p in party: p.hp > 5) + 1", 2),
        ("any(p in party: all(q in party: p.hp >= q.hp))", True),
        ("min(4, counter.trust, 9)", 3),
        ("max(1, 2)", 2),
        ("clamp(12, 0, 5)", 5),
        ("abs(-4)", 4),
        ("len(party)", 2),
        ("len('abc')", 3),
        ("mod(actor, wisdom) + mod(speaker, strength)", 1),
        ("proficient(speaker, stealth)", True),
        ("visited('evening1/quay') and not visited('evening1/hold')", True),
        ("distance(speaker, flag.guide)", 3),
        ("speaker.name", "Ada"),
        ("flag.guide.name", "Bo"),
        ("actor.hp_band", "hurt"),
        ("flag.guide.hp_band == 'fine'", True),
        ("check.odds_permille >= 500 and check.band == 'likely'", True),
        ("addressee == 'marta' and addressee.name == 'Märta'", True),
        ("scene.id == 'evening1/quay' and scene.player_turns < 3", True),
        ("memory.prologue.played", True),
    ],
)
def test_the_grammar_table(source, value):
    assert _value(source) == value


def test_the_grammar_table_checks_its_types():
    assert check_expression("if flag.lit then 'a' else 'b'", _state()).type == TEXT
    door = check_expression("if flag.lit then 'open' else flag.door", _state())
    assert door.type.kind == "enum" and door.type.values == ("open", "shut", "locked")
    assert check_expression("party", _state()).type == list_of(ACTOR)
    assert check_expression("count(p in party: true)", _state()).type == INT


# ---------------------------------------------------------------------------
# Errors with their positions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "code", "column"),
    [
        ("counter.trust + true", "expr.type", 17),
        ("not 3", "expr.type", 5),
        ("flag.lit + 1", "expr.type", 1),
        ("if flag.lit then 1 else 'x'", "expr.type", 25),
        ("counter.trust", "expr.type", 1),
        ("flag.door == 'opne'", "expr.value_unknown", 14),
        ("flag.dorr", "expr.name", 6),
        ("flag", "expr.name", 1),
        ("local.x", "expr.name", 1),
        ("self.hp", "expr.name", 1),
        ("1 < 2 < 3", "expr.syntax", 7),
        ("a = 1", "expr.syntax", 3),
        ("1 / 2", "expr.syntax", 3),
        ("'open", "expr.syntax", 1),
        ("", "expr.syntax", 1),
        ("3x", "expr.syntax", 2),
        ("min(1)", "expr.type", 1),
        ("frobnicate(1)", "expr.name", 1),
        ("len(1)", "expr.type", 5),
        ("mod(actor, charisma)", "expr.name", 12),
    ],
)
def test_errors_name_their_code_and_column(source, code, column):
    with pytest.raises(ExprError) as excinfo:
        check_expression(source, _outcome(), BOOL if source == "counter.trust" else None)
    assert (excinfo.value.code, excinfo.value.column) == (code, column)


def test_an_unknown_name_suggests_the_closest_and_renders_with_its_column():
    error = _error("flag.dorr == 'open'")
    assert error.suggestion == "flag.door"
    assert error.render().startswith("column 6: ")
    assert error.render().endswith("Did you mean 'flag.door'?")
    assert _error("flag.door == 'opne'").suggestion == "open"


def test_expressions_have_limits():
    assert _error("(" * 33 + "1" + ")" * 33).code == "expr.limit"
    assert _error(" + ".join(["1"] * 200)).code == "expr.limit"
    assert _error("1" + " " * 2000).code == "expr.limit"


def test_ten_thousand_random_strings_only_ever_raise_expr_error():
    pieces = [
        "flag.lit", "flag.door", "flag.guide", "flag.oath", "counter.trust", "check.band",
        "memory.prologue.oath", "party", "speaker", "addressee", "p", "self", "local.x",
        "(", ")", "+", "-", "*", "//", "%", "/", "==", "!=", "<", "<=", ">=", "=", ",", ":",
        ".", "and", "or", "not", "in", "if", "then", "else", "true", "false", "none",
        "'shut'", "'ada'", '"x', "0", "1", "7", "2147483648", "all(p in party:", "any(",
        "count(", "min(", "max(", "clamp(", "abs(", "len(", "mod(", "hp", "name",
        "hp_band", "wisdom", "{{", "}}",
    ]
    alphabet = "abcxyz019 _.'\"()+-*/%<>=!,:{}\n\tåé€\\"
    rng = random.Random(51)
    succeeded = 0
    for _ in range(10_000):
        if rng.random() < 0.8:
            source = " ".join(rng.choice(pieces) for _ in range(rng.randint(1, 9)))
        else:
            source = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        try:
            checked = check_expression(source, _outcome())
            evaluate(checked.tree, WORLD)
        except ExprError:
            continue
        succeeded += 1
    assert succeeded > 100


# ---------------------------------------------------------------------------
# Names inside a rule (gap 12)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["flag", "counter", "memory", "check", "party", "enemies"])
def test_a_parameter_may_not_shadow_a_namespace_or_a_collection(name):
    with pytest.raises(ExprError) as excinfo:
        _state().bind_param(name, Decl(type=INT))
    assert excinfo.value.code == "expr.shadow"


def test_a_name_is_bound_once_and_a_local_never_takes_a_context_name():
    scope = _state().bind_param("dc", Decl(type=INT))
    with pytest.raises(ExprError, match="bound already"):
        scope.bind_param("dc", Decl(type=INT))
    with pytest.raises(ExprError, match="context name"):
        _state().bind_local("speaker", Decl(type=ACTOR))
    with pytest.raises(ExprError, match="function"):
        _state().bind_param("min", Decl(type=INT))
    assert "target" in _state().bind_param("target", Decl(type=ACTOR)).names


@pytest.mark.parametrize(
    "source",
    [
        "any(p in party: any(p in party: true))",
        "any(flag in party: true)",
        "all(speaker in party: true)",
        "count(party in party: true) > 0",
    ],
)
def test_a_quantifier_variable_may_not_shadow(source):
    assert _error(source).code == "expr.shadow"


def test_parameters_and_named_rolls_are_bare_names():
    scope = _outcome().bind_param("dc", Decl(type=INT)).bind_local(
        "attack", Decl(type=record_of("roll"))
    )
    checked = check_expression("attack.total >= dc + mod(actor, strength)", scope)
    assert checked.type == BOOL
    assert evaluate(checked.tree, WORLD, {"dc": 12, "attack": {"total": 14}}) is True
    assert evaluate(checked.tree, WORLD, {"dc": 13, "attack": {"total": 14}}) is False
    assert _error("attack.natural", scope).code == "expr.name"


# ---------------------------------------------------------------------------
# Derived values (gap 2)
# ---------------------------------------------------------------------------


def test_derived_values_are_folded_in_and_checked_once():
    bodies = check_derived(DECLS)
    assert set(bodies) == {"actor.bloodied", "actor.hp_band"}
    tree = check_expression("speaker.hp_band", _action()).tree
    assert tree.node == "derived" and tree.name == "actor.hp_band"
    world = MappingWorld(values={"speaker": "ada"}, fields={
        ("actor", "ada"): {"hp": 0, "max_hp": 10},
    })
    assert evaluate(tree, world) == "down"


def test_derived_values_that_read_each_other_are_a_cycle():
    decls = DECLS.model_copy(update={"derived": {"actor": {
        "a": Derived(type=BOOL, expr="self.b"),
        "b": Derived(type=BOOL, expr="not self.a"),
    }}})
    with pytest.raises(ExprError) as excinfo:
        check_derived(decls)
    assert excinfo.value.code == "expr.cycle"
    assert "actor.a -> actor.b -> actor.a" in excinfo.value.message


def test_a_derived_value_reads_only_self_and_the_ruleset():
    decls = DECLS.model_copy(update={"derived": {"actor": {
        "lucky": Derived(type=BOOL, expr="flag.lit"),
    }}})
    with pytest.raises(ExprError) as excinfo:
        check_derived(decls)
    assert "actor.lucky" in excinfo.value.message
    assert "cannot be read here" in excinfo.value.message


# ---------------------------------------------------------------------------
# check. and addressee. (decisions 32 and 33)
# ---------------------------------------------------------------------------


def test_check_is_read_only_in_outcomes():
    error = _error("check.band == 'likely'", _action())
    assert "decision 33" in error.message
    assert _value("check.odds_permille", _outcome()) == 650
    assert _error("check.band == 'lucky'").code == "expr.value_unknown"


def test_addressee_is_bound_in_an_action_and_nowhere_in_state():
    assert _value("addressee.name", _action()) == "Märta"
    assert _error("addressee", _state()).code == "expr.name"
    assert _error("addressee == 'ada'", _action()).code == "expr.value_unknown"


# ---------------------------------------------------------------------------
# Secrets and player text (decisions 16, 34 and 39)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "sink", "code"),
    [
        ("flag.vault", Sink.MODEL, "expr.secret"),
        ("flag.vault", Sink.SPOKEN, "expr.secret"),
        ("counter.debt > 3", Sink.MODEL, "expr.secret"),
        ("if flag.vault then 'a' else 'b'", Sink.MODEL, "expr.secret"),
        ("flag.oath", Sink.MODEL, "expr.player_text"),
        ("len(flag.oath) > 3", Sink.MODEL, "expr.player_text"),
        ("memory.prologue.oath", Sink.MODEL, "expr.player_text"),
        ("memory.prologue.betrayed", Sink.MODEL, "expr.secret"),
        ("memory.prologue.betrayed", Sink.SPOKEN, "expr.secret"),
    ],
)
def test_a_secret_or_player_text_is_locked_out_of_what_a_model_reads(source, sink, code):
    assert _error(source, _state(), sink).code == code


def test_what_the_lock_lets_through():
    spoken = check_expression("flag.oath", _state(), sink=Sink.SPOKEN)
    assert spoken.player_text and not spoken.secret
    branch = check_expression("flag.vault and memory.prologue.oath == ''", _state())
    assert branch.secret and branch.player_text
    plain = check_expression("counter.trust", _state(), sink=Sink.MODEL)
    assert not plain.secret and not plain.player_text


def test_a_value_carries_its_marks_only_into_a_variable_that_has_them():
    note, oath = DECLS.variables["flag.note"], DECLS.variables["flag.oath"]
    with pytest.raises(ExprError) as excinfo:
        check_assignment("flag.note", note, "memory.prologue.oath", _state())
    assert excinfo.value.code == "expr.player_text"
    assert check_assignment("flag.oath", oath, "memory.prologue.oath", _state()).player_text
    with pytest.raises(ExprError) as excinfo:
        check_assignment("counter.trust", DECLS.variables["counter.trust"], "counter.debt",
                         _state())
    assert excinfo.value.code == "expr.secret"
    guide = DECLS.variables["flag.guide"]
    assert check_assignment("flag.guide", guide, "speaker", _action()).type == ACTOR
    with pytest.raises(ExprError) as excinfo:
        check_assignment("flag.guide", guide, "'zed'", _action())
    assert excinfo.value.code == "expr.value_unknown"
    with pytest.raises(ExprError) as excinfo:
        check_assignment("counter.trust", DECLS.variables["counter.trust"], "'three'", _state())
    assert excinfo.value.code == "expr.type"


def test_memory_names_what_cannot_be_read():
    assert "export" in _error("memory.prologue.grudge", _state()).message
    assert "reads" in _error("memory.epilogue.x", _state()).message
    assert "package" in _error("memory.prologue", _state()).message


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def test_evaluation_errors_are_expr_errors():
    def run(source: str, world: MappingWorld) -> ExprError:
        tree = check_expression(source, _outcome()).tree
        with pytest.raises(ExprError) as excinfo:
            evaluate(tree, world)
        return excinfo.value

    assert run("counter.trust // (counter.trust - 3)", WORLD).code == "expr.division"
    assert run("counter.trust % 0", WORLD).code == "expr.division"
    assert run("flag.lit", MappingWorld()).code == "expr.value"
    assert run("counter.trust", MappingWorld(values={"counter.trust": "three"})).code == (
        "expr.value"
    )
    assert run("flag.door", MappingWorld(values={"flag.door": "ajar"})).code == "expr.value"
    assert run("clamp(1, 5, 0)", WORLD).code == "expr.value"
    assert run("prof(speaker) > 0", WORLD).code == "expr.value"
    assert run("flag.guide.name", MappingWorld(values={"flag.guide": None})).code == (
        "expr.value"
    )


def test_and_or_and_if_evaluate_only_the_side_they_need():
    world = MappingWorld(values={"flag.lit": False, "counter.trust": 0})
    assert _value("flag.lit and 1 // counter.trust > 0", _state()) is False
    tree = check_expression("flag.lit and 1 // counter.trust > 0", _state()).tree
    assert evaluate(tree, world) is False
    tree = check_expression("if flag.lit then 1 // counter.trust else 0", _state()).tree
    assert evaluate(tree, world) == 0


# ---------------------------------------------------------------------------
# Lexer, parser and templates
# ---------------------------------------------------------------------------


def test_keywords_may_be_member_names_and_only_names_are_called():
    assert parse("flag.in").offset == 0
    assert _error("(min)(1, 2)").code == "expr.syntax"


def test_template_holes_are_found_with_their_offsets():
    text = "Hej {{ speaker.name }}, dörren är {{flag.door}}."
    holes = template_expressions(text)
    assert [source.strip() for _, source in holes] == ["speaker.name", "flag.door"]
    assert all(text[offset:].startswith(source) for offset, source in holes)
    assert template_expressions("Inga hål här.") == []
    for broken in ("{{ flag.door", "flag.door }}", "{{ a {{ b }} }}"):
        with pytest.raises(ExprError) as excinfo:
            template_expressions(broken)
        assert excinfo.value.code == "expr.template"
