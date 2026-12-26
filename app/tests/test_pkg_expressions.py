"""Tests for the expressions of a game package: type-checked at compile time with GEL."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from galdr.expr import MappingWorld, Value, evaluate
from galdr.pkg.compiler import compile_package, expression_sites
from galdr.pkg.loader import PackageError, PackageIssue

ROOT = Path(__file__).resolve().parents[2]
SKELETON = ROOT / "app" / "tests" / "fixtures" / "packages" / "skeleton"
PACKAGES = sorted(
    path.parent
    for base in (ROOT / "packages" / "games", ROOT / "app" / "tests" / "fixtures" / "packages")
    for path in base.glob("*/game.yaml")
)

PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada}
  bo: {name: Bo}
"""

STATE = """\
schema: galdr/state@2
counters:
  tillit:
    start: 2
    min: 0
    max: 5
    narrator:
      bands:
        - {when: "counter.tillit >= 3", text: "Märta litar på er."}
        - {when: "counter.tillit < 3", text: "Märta tvekar, {{ counter.tillit }}."}
  skuld: {start: 0, min: 0, max: 99, secret: true}
flags:
  tand: {type: bool, default: false, narrator: {"true": "Lampan lyser.", "false": "Mörkt."}}
  dorr: {type: enum, values: [oppen, stangd], default: stangd, export: true}
  ed: {type: text, default: "", player_text: true, max_words: 12, export: true}
  guide: {type: actor, default: none}
  anteckning: {type: text, default: ""}
hooks:
  after_turn:
    - {if: "counter.skuld > 5", then: [{set: {flag.tand: false}}]}
"""

SCENE = """\
schema: galdr/scene@2
id: start
title: Kajen
direction: "Märta ser på {{ flag.guide }}."
opening:
  - narrator: "Välkommen. {{ flag.anteckning }}"
enter_when: "scene.player_turns >= 0"
on_enter:
  - set: {flag.guide: "none"}
actions:
  - id: oppna
    label: "Öppna dörren"
    examples: ["öppna"]
    narration: "Dörren öppnas."
    available_when: "flag.dorr == 'stangd' and speaker in party"
    check:
      use: ability_check
      ability: strength
      dc: 10
      advantage_when: "flag.tand"
      disadvantage_when: "counter.tillit < 1"
    outcomes:
      success:
        - set: {flag.dorr: oppen}
        - set: {flag.guide: speaker}
        - set: {flag.anteckning: "'öppnad'"}
        - add: {counter.tillit: "if check.odds_permille < 500 then 2 else 1"}
        - line: {cast: narrator, text: "Bra, {{ speaker.name }}."}
        - line: {cast: narrator, text: "Ni lovade: {{ flag.ed }}.", fallback: "Ni lovade något."}
      failure:
        - roll: {name: skada, dice: "1d4", plus: "counter.tillit"}
        - add: {counter.skuld: "skada.total"}
        - direct: {text: "Beskriv hur {{ actor.name }} misslyckas."}
triggers:
  - id: larm
    when: "counter.skuld >= 3 and not flag.tand"
    do: [{set: {flag.tand: true}}]
"""


def _package(root: Path, name: str, files: dict[str, str], game: str = "") -> Path:
    target = root / name
    shutil.copytree(SKELETON, target)
    game_file = target / "game.yaml"
    text = game_file.read_text(encoding="utf-8").replace("id: skeleton", f"id: {name}")
    game_file.write_text(text + game, encoding="utf-8")
    for rel, content in files.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return target


def _issues(package: Path) -> list[PackageIssue]:
    with pytest.raises(PackageError) as excinfo:
        compile_package(package)
    return excinfo.value.issues


def _start_world(package: Path) -> MappingWorld:
    """Every variable at its start value, as a session would begin."""
    compiled = compile_package(package)
    values: dict[str, Value] = {
        f"flag.{name}": None if flag.default == "none" and flag.type == "actor" else flag.default
        for name, flag in compiled.state.flags.items()
    }
    values.update(
        {f"counter.{name}": counter.start for name, counter in compiled.state.counters.items()}
    )
    pcs = tuple(compiled.party.pcs) if compiled.party else ()
    values.update({
        "scene.id": compiled.game.start,
        "scene.player_turns": 0,
        "check.odds_permille": 500,
        "party": pcs,
        "speaker": pcs[0] if pcs else None,
        "actor": pcs[0] if pcs else None,
        "addressee": "narrator",
    })
    fields: dict[tuple[str, str], dict[str, Value]] = {
        ("cast", member_id): {"name": member.name}
        for member_id, member in compiled.cast.members.items()
    }
    if compiled.party:
        fields.update(
            {("actor", pc_id): {"name": pc.name} for pc_id, pc in compiled.party.pcs.items()}
        )
    # As a session begins, nobody has a condition.
    return MappingWorld(values=values, fields=fields, functions={"has": lambda who, name: False})


def _evaluate_all(package: Path) -> list[tuple[str, Value]]:
    """What each expression gives at the start, but for those read in a fight alone."""
    world = _start_world(package)
    rolls = {name: {"total": 2} for path in (package / "scenes").rglob("*.yaml")
             for name in re.findall(r"\broll: {name: (\w+)", path.read_text(encoding="utf-8"))}
    return [(site.source, evaluate(site.checked.tree, world, rolls))
            for site in expression_sites(package)
            if site.file not in ("content/items.yaml", "content/tactics.yaml")
            and site.path[0] not in ("clock", "extra_actions")]


@pytest.mark.parametrize("package", PACKAGES, ids=[package.name for package in PACKAGES])
def test_every_expression_in_every_repo_package_checks_and_evaluates(package):
    for _, value in _evaluate_all(package):
        assert value is None or isinstance(value, bool | int | str)


def test_the_repo_packages_hold_the_expressions_they_are_known_to_hold():
    counts = {package.name: len(expression_sites(package)) for package in PACKAGES}
    assert counts["fixture_ship"] == 29
    for package in PACKAGES:
        written = sum(
            len(re.findall(r"\b(?:available_when|when|if): ", path.read_text(encoding="utf-8")))
            for path in (package / "scenes").rglob("*.yaml"))
        assert counts[package.name] >= written, package.name


def _srd(package: Path) -> Path:
    """The package under srd521, whose checks have advantage."""
    game = package / "game.yaml"
    text = game.read_text(encoding="utf-8")
    game.write_text(text.replace("use: galdr-classic@1.0.0", "use: srd521@1.0.0"), encoding="utf-8")
    return package


def test_an_expression_in_every_place_checks_and_evaluates(tmp_path):
    package = _srd(_package(tmp_path, "hamnen", {
        "party.yaml": PARTY,
        "state.yaml": STATE,
        "scenes/kvall1/start.yaml": SCENE,
    }))
    results = dict(_evaluate_all(package))
    assert len(expression_sites(package)) == 20
    assert results["counter.tillit >= 3"] is False
    assert results[" counter.tillit "] == 2
    assert results[" flag.guide "] is None
    assert results[" flag.anteckning "] == ""
    assert results[" flag.ed "] == ""
    assert results["flag.dorr == 'stangd' and speaker in party"] is True
    assert results["speaker"] == "ada"
    assert results["'öppnad'"] == "öppnad"
    assert results["if check.odds_permille < 500 then 2 else 1"] == 1
    assert results["skada.total"] == 2
    assert results["none"] is None


def _with_state(tmp_path: Path, state: str, scene: str = "", name: str = "hamnen") -> Path:
    head = "schema: galdr/scene@2\nid: start\ntitle: Kajen\n"
    return _package(tmp_path, name, {
        "party.yaml": PARTY,
        "state.yaml": state,
        "scenes/kvall1/start.yaml": head + scene,
    })


SECRET = """\
schema: galdr/state@2
counters:
  tillit:
    start: 2
    min: 0
    max: 5
    narrator: {bands: [{when: "flag.hemlig", text: "Något är fel."}, {when: "true", text: "Lugnt."}]}
  skuld: {start: 0, min: 0, max: 9, secret: true}
flags:
  hemlig: {type: bool, default: false, secret: true}
  tand: {type: bool, default: false, narrator: {"true": "Skulden är {{ counter.skuld }}."}}
"""


def test_a_secret_in_a_rendering_stops_validation(tmp_path):
    issues = _issues(_with_state(tmp_path, SECRET))
    assert sorted((i.code, i.file, i.line) for i in issues) == [
        ("err.secret", "state.yaml", 7),
        ("err.secret", "state.yaml", 11),
    ]
    assert all("decision 16" in i.message for i in issues)


@pytest.mark.parametrize(
    ("addition", "message"),
    [
        ("  vault: {type: bool, default: false, secret: true, narrator: {\"true\": Öppet.}}\n",
         "a secret flag"),
        (
            (
                "  hidden: {start: 0, min: 0, max: 3, secret: true, narrator: {bands: "
                "[{when: 'true', text: Hm.}]}}\n"
            ),
            "a secret counter",
        ),
    ],
)
def test_a_secret_with_a_rendering_of_its_own_stops_validation(tmp_path, addition, message):
    key = "flags:\n" if "vault" in addition else "counters:\n"
    state = "schema: galdr/state@2\n" + key + addition
    issues = _issues(_with_state(tmp_path, state))
    assert len(issues) == 1 and issues[0].file == "state.yaml"
    assert message in issues[0].message


PLAYER_TEXT = """\
schema: galdr/state@2
counters:
  tillit:
    start: 2
    min: 0
    max: 5
    narrator: {bands: [{when: "true", text: "De lovade {{ flag.ed }}."}]}
flags:
  ed: {type: text, default: "", player_text: true, max_words: 12}
"""


@pytest.mark.parametrize(
    ("scene", "line"),
    [
        ("direction: 'Påminn om {{ flag.ed }}.'\n", 4),
        ("actions: [{id: a, label: 'Svär {{ flag.ed }}'}]\n", 4),
        ("actions: [{id: a, label: A, do: [{direct: {text: 'Citera {{ flag.ed }}.'}}]}]\n", 4),
        ("enter_when: \"len(flag.ed) > 0\"\ndirection: '{{ len(flag.ed) }}'\n", 5),
    ],
)
def test_player_text_in_a_rendering_or_in_direction_stops_validation(tmp_path, scene, line):
    issues = _issues(_with_state(tmp_path, PLAYER_TEXT, scene))
    found = sorted((i.code, i.file, i.line) for i in issues)
    assert found == [
        ("err.player_text", "scenes/kvall1/start.yaml", line),
        ("err.player_text", "state.yaml", 7),
    ]
    assert all("decision 34" in i.message for i in issues)


def _line(text: str, fallback: str | None = None) -> str:
    extra = "" if fallback is None else f", fallback: '{fallback}'"
    return f"actions: [{{id: a, label: A, do: [{{line: {{cast: narrator, text: '{text}'{extra}}}}}]}}]\n"


def test_player_text_is_said_only_in_a_line_with_a_fallback(tmp_path):
    state = PLAYER_TEXT.replace("De lovade {{ flag.ed }}.", "Lugnt.")
    scene = _line("Ni lovade {{ flag.ed }}.", "Ni lovade något.")
    sites = expression_sites(_with_state(tmp_path, state, scene))
    assert [(site.source, site.checked.player_text) for site in sites] == [
        ("true", False), (" flag.ed ", True),
    ]


@pytest.mark.parametrize(
    ("scene", "code", "message"),
    [
        ("opening:\n  - narrator: 'Ni lovade {{ flag.ed }}.'\n", "err.player_text",
         "only in a line effect with a fallback"),
        ("on_enter: [{save: {slot: a, line: 'Sparat: {{ flag.ed }}.'}}]\n", "err.player_text",
         "only in a line effect with a fallback"),
        (_line("{{ flag.ed }}"), "err.player_text", "needs a fallback"),
        (_line("{{ flag.ed }}", "Ni sa {{ flag.ed }}"), "err.player_text",
         "inserts no player text"),
        (_line("Hej.", "Hej igen."), "err.invalid", "belongs to a line that inserts player text"),
    ],
)
def test_a_written_line_with_player_text_needs_a_fallback_without_it(tmp_path, scene, code,
                                                                     message):
    state = PLAYER_TEXT.replace("De lovade {{ flag.ed }}.", "Lugnt.")
    issues = _issues(_with_state(tmp_path, state, scene))
    assert [(i.code, i.file) for i in issues] == [(code, "scenes/kvall1/start.yaml")]
    assert message in issues[0].message


def test_player_text_needs_a_word_cap_and_a_text_flag(tmp_path):
    state = "schema: galdr/state@2\nflags:\n  ed: {type: text, default: '', player_text: true}\n"
    issues = _issues(_with_state(tmp_path, state))
    assert len(issues) == 1 and "max_words" in issues[0].message
    state = "schema: galdr/state@2\nflags:\n  ed: {type: bool, default: false, player_text: true}\n"
    issues = _issues(_with_state(tmp_path / "b", state))
    assert len(issues) == 1 and "text" in issues[0].message


EARLIER = """\
schema: galdr/state@2
counters:
  ryktet: {start: 0, min: 0, max: 5, export: true}
  skuld: {start: 0, min: 0, max: 5, secret: true, export: true}
flags:
  ed: {type: text, default: "", player_text: true, max_words: 12, export: true}
  agg: {type: bool, default: false}
"""

LATER = """\
schema: galdr/state@2
flags:
  anteckning: {type: text, default: ""}
  citat: {type: text, default: "", player_text: true, max_words: 12}
"""


def _later(tmp_path: Path, scene: str) -> Path:
    _with_state(tmp_path, EARLIER, name="prologen")
    return _package(tmp_path, "kvall2", {
        "party.yaml": PARTY,
        "state.yaml": LATER,
        "scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitle: Kajen\n" + scene,
    }, game="reads: [prologen]\n")


def test_a_later_package_reads_what_an_earlier_one_exports(tmp_path):
    scene = (
        "enter_when: \"memory.prologen.played and memory.prologen.ryktet >= 2\"\n"
        "on_enter: [{set: {flag.citat: \"memory.prologen.ed\"}}]\n"
    )
    sites = expression_sites(_later(tmp_path, scene))
    assert [(site.source, site.checked.player_text) for site in sites] == [
        ("memory.prologen.played and memory.prologen.ryktet >= 2", False),
        ("memory.prologen.ed", True),
    ]


def test_a_read_name_that_is_not_exported_stops_validation(tmp_path):
    issues = _issues(_later(tmp_path, "enter_when: \"memory.prologen.agg\"\n"))
    assert [(i.code, i.file, i.line) for i in issues] == [
        ("err.unknown_ref", "scenes/kvall1/start.yaml", 4),
    ]
    assert "export: true" in issues[0].message and "decision 39" in issues[0].message


def test_player_text_from_memory_in_an_ordinary_text_variable_stops_validation(tmp_path):
    scene = "on_enter: [{set: {flag.anteckning: \"memory.prologen.ed\"}}]\n"
    issues = _issues(_later(tmp_path, scene))
    assert [(i.code, i.line) for i in issues] == [("err.player_text", 4)]
    assert "flag.anteckning" in issues[0].message


def test_a_secret_from_memory_stays_secret(tmp_path):
    scene = "direction: 'Skulden: {{ memory.prologen.skuld }}'\n"
    issues = _issues(_later(tmp_path, scene))
    assert [i.code for i in issues] == ["err.secret"]


def test_memory_is_read_only_from_packages_named_under_reads(tmp_path):
    package = _with_state(tmp_path, LATER, "enter_when: \"memory.prologen.played\"\n")
    issues = _issues(package)
    assert [i.code for i in issues] == ["err.unknown_ref"]
    assert "reads" in issues[0].message


def test_reads_names_a_package_next_to_this_one(tmp_path):
    package = _package(tmp_path, "kvall2", {}, game="reads: [saknas]\n")
    issues = _issues(package)
    assert [(i.code, i.file) for i in issues] == [("err.unknown_ref", "game.yaml")]
    assert "saknas" in issues[0].message


def test_a_package_never_reads_itself_or_exports_played(tmp_path):
    issues = _issues(_package(tmp_path, "kvall2", {}, game="reads: [kvall2]\n"))
    assert len(issues) == 1 and issues[0].file == "game.yaml"
    state = "schema: galdr/state@2\nflags:\n  played: {type: bool, default: false, export: true}\n"
    issues = _issues(_with_state(tmp_path / "b", state))
    assert len(issues) == 1 and "played" in issues[0].message


@pytest.mark.parametrize(
    ("scene", "code"),
    [
        ("on_enter: [{roll: {name: flag, dice: 1d4}}]\n", "err.shadow"),
        ("on_enter: [{roll: {name: party, dice: 1d4}}]\n", "err.shadow"),
        (
            (
                "on_enter: [{set: {counter.tillit: \"skada.total\"}}, "
                "{roll: {name: skada, dice: 1d4}}]\n"
            ),
            "err.unknown_ref",
        ),
        ("on_enter: [{set: {flag.tand: \"counter.tillit\"}}]\n", "err.type_mismatch"),
        ("on_enter: [{set: {flag.ed: true}}]\n", "err.type_mismatch"),
        ("on_enter: [{set: {flag.ed: \"ed\"}}]\n", "err.unknown_ref"),
        ("enter_when: \"check.band == 'x'\"\n", "err.unknown_ref"),
        ("actions: [{id: a, label: A, available_when: \"speaker == 'cleo'\"}]\n",
         "err.unknown_ref"),
        ("enter_when: \"counter.tillit >\"\n", "err.expression"),
    ],
)
def test_effects_and_conditions_are_type_checked(tmp_path, scene, code):
    state = (
        "schema: galdr/state@2\n"
        "counters:\n  tillit: {start: 2, min: 0, max: 5}\n"
        "flags:\n  tand: {type: bool, default: false}\n"
        "  ed: {type: text, default: ''}\n"
    )
    issues = _issues(_with_state(tmp_path, state, scene))
    assert [i.code for i in issues] == [code]
    assert issues[0].file == "scenes/kvall1/start.yaml" and issues[0].line == 4


@pytest.mark.parametrize(
    ("file", "old", "new", "func"),
    [
        ("state.yaml", '"counter.tillit < 3"', '"count(x in party: prof(x) > 2) > 0"', "prof"),
        ("state.yaml", '{if: "counter.skuld > 5"', "{if: \"mod('bo', 'wisdom') > 0\"", "mod"),
        ("scenes/kvall1/start.yaml", '"scene.player_turns >= 0"',
         "\"mod('ada', 'strength') > 0\"", "mod"),
        ("scenes/kvall1/start.yaml", '"Märta ser på {{ flag.guide }}."',
         "\"Märta, {{ mod('ada', 'strength') }}.\"", "mod"),
        ("scenes/kvall1/start.yaml", "available_when: \"flag.dorr == 'stangd' and speaker in party\"",
         "available_when: \"visited('kvall1/start') and proficient(speaker, 'athletics')\"",
         "proficient"),
    ],
    ids=["band", "hook", "enter_when", "direction", "available_when"],
)
def test_a_function_the_engine_cannot_play_yet_stops_the_validation(
    tmp_path, file, old, new, func,
):
    package = _srd(_package(tmp_path, "alla", {
        "state.yaml": STATE, "party.yaml": PARTY, "scenes/kvall1/start.yaml": SCENE,
    }))
    path = package / file
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")
    line = next(n for n, row in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                if f"{func}(" in row)
    issues = _issues(package)
    assert [(i.code, i.file, i.line) for i in issues] == [("err.not_playable", file, line)]
    assert issues[0].message == (
        "the function mod can be read in a ruleset's rules and in a device's actions, not here."
        if func == "mod" else f"the function {func} cannot be played yet.")
