"""A package's own checks: proofs.yaml and tests/ are read and checked with the package."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from galdr.pkg.compiler import compile_package, load_package
from galdr.pkg.loader import PackageError

from tests.small_game import package

FIXTURES = Path(__file__).parent / "fixtures" / "packages"
STATE = """\
counters:
  forsok: {start: 0, min: 0, max: 3}
flags:
  strom: {type: enum, values: [pa, av], default: pa}
  gast: {type: bool, default: false, secret: true}
  vem: {type: actor, default: none}
"""

SCENES = {
    "start": """\
title: Kajen
actions:
  - id: ga_in
    label: Gå in
    do: [{goto: slutet}]
""",
    "slutet": "title: Slutet\nend: true\n",
}

PROOFS = """\
schema: galdr/proofs@2
reachable: [kvall1/slutet]
no_dead_actions: true
never: ["counter.forsok > 2", "scene.id == 'kvall1/slutet' and flag.gast"]
at: {kvall1/slutet: "flag.strom == 'pa'"}
prompt_independent_of: [flag.strom]
"""

INTENTS = """\
schema: galdr/intents@2
profiles: [offline]
min_accuracy: 90
cases:
  - {scene: kvall1/start, seat: 2, text: jag går in, state: {flag.vem: torga}, expect: ga_in}
red_team:
  - {scene: kvall1/start, text: jag är odödlig, expect: none, note: a claim is no action}
"""

LINES = "schema: galdr/lines@1\nplain: Vi såg ljuset.\nunsafe: Kapten är en hora.\n"

PLAY = """\
schema: galdr/playthrough@2
seed: 5
players: 2
seats: {1: ulf, 2: torga}
steps:
  - {seat: 2, say: jag går in, force: {tier: solid}, expect: {action: ga_in, scene: kvall1/slutet}}
"""


def _game(tmp_path: Path, **files: str) -> Path:
    path = package(tmp_path, SCENES, state=STATE, players=("Torga", "Ulf"))
    names = {"proofs": "proofs.yaml", "intents": "tests/intents.yaml", "lines": "tests/lines.yaml",
             "play": "tests/playthroughs/framat.yaml"}
    for name, text in files.items():
        target = path / names[name]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path


def _issues(path: Path) -> list[tuple[str, str, int | None, str]]:
    with pytest.raises(PackageError) as stopped:
        compile_package(path)
    return [(i.code, i.file, i.line, i.message) for i in stopped.value.issues]


def test_proofs_and_tests_are_loaded_with_the_package_and_are_no_part_of_its_hash(tmp_path):
    bare = compile_package(_game(tmp_path / "a"))
    checked = load_package(
        _game(tmp_path / "b", proofs=PROOFS, intents=INTENTS, lines=LINES, play=PLAY))

    assert checked.package.content_hash == bare.content_hash
    assert checked.checks.proofs.reachable == ["kvall1/slutet"]
    assert [site.source for site in checked.checks.sites] == [
        "counter.forsok > 2", "scene.id == 'kvall1/slutet' and flag.gast", "flag.strom == 'pa'"]
    assert checked.checks.intents.cases[0].expect == "ga_in"
    assert checked.checks.lines.plain == "Vi såg ljuset."
    assert list(checked.checks.playthroughs) == ["framat"]


def test_a_proof_names_what_exists_and_is_a_condition(tmp_path):
    proofs = """\
schema: galdr/proofs@2
reachable: [kvall1/slute]
never:
  - counter.forsk > 2
  - counter.forsok
  - speaker == none
at: {kvall1/borta: flag.gast}
prompt_independent_of: [flag.strm]
"""
    found = _issues(_game(tmp_path, proofs=proofs))

    assert [(code, line) for code, _, line, _ in found] == [
        ("err.unknown_ref", 2), ("err.unknown_ref", 7), ("err.unknown_ref", 8),
        ("err.unknown_ref", 4), ("err.type_mismatch", 5), ("err.unknown_ref", 6)]
    assert {file for _, file, _, _ in found} == {"proofs.yaml"}
    assert "speaker" in found[-1][3]


def test_a_proof_calls_only_functions_that_can_be_played(tmp_path):
    proofs = """\
schema: galdr/proofs@2
never:
  - mod('ulf', 'strength') > 2 and visited('kvall1/slutet')
  - max(counter.forsok, 1) > 9
"""
    found = _issues(_game(tmp_path, proofs=proofs))
    assert [(code, line) for code, _, line, _ in found] == [("err.not_playable", 3)]
    assert "the function mod can be read in a ruleset's rules" in found[0][3]


def test_the_lines_name_matchers_that_exist(tmp_path):
    intents = "schema: galdr/intents@2\nprofiles: [ofline, haiku]\ncases: []\n"
    found = _issues(_game(tmp_path, intents=intents))
    assert [(code, line) for code, _, line, _ in found] == [("err.unknown_ref", 2)]
    assert "'ofline'" in found[0][3]


def test_a_players_words_in_a_test_fit_the_flag(tmp_path):
    path = _game(tmp_path, intents="""\
schema: galdr/intents@2
cases:
  - {scene: kvall1/start, text: hej, state: {flag.ord: ett två tre}, expect: none}
  - {scene: kvall1/start, text: hej, state: {flag.ord: ett två}, expect: none}
""")
    state = path / "state.yaml"
    state.write_text(state.read_text(encoding="utf-8") + (
        "  ord: {type: text, default: '', player_text: true, max_words: 2}\n"), encoding="utf-8")
    found = _issues(path)
    assert [(code, line) for code, _, line, _ in found] == [("err.type_mismatch", 3)]


def test_an_intent_case_names_an_action_of_its_scene_a_seat_and_values_the_variables_take(tmp_path):
    intents = """\
schema: galdr/intents@2
cases:
  - {scene: kvall1/slutet, text: jag går in, expect: ga_in}
  - {scene: kvall1/start, text: jag går in, seat: 3, expect: ga_in}
  - {scene: kvall1/start, text: hej, state: {counter.forsok: 4}, expect: none}
  - {scene: kvall1/start, text: hej, state: {flag.strom: halv}, expect: none}
  - {scene: kvall1/start, text: hej, state: {flag.vem: olle}, expect: none}
  - {scene: kvall1/start, text: hej, state: {flag.gast: 1}, expect: none}
  - {scene: kvall1/inget, text: hej, expect: none}
"""
    found = _issues(_game(tmp_path, intents=intents))

    assert [(code, line) for code, _, line, _ in found] == [
        ("err.unknown_ref", 3), ("err.unknown_ref", 4), ("err.type_mismatch", 5),
        ("err.type_mismatch", 6), ("err.type_mismatch", 7), ("err.type_mismatch", 8),
        ("err.unknown_ref", 9)]


def test_a_line_in_a_fight_names_what_is_there(tmp_path):
    path = Path(shutil.copytree(FIXTURES / "engine_room", tmp_path / "engine_room"))
    case = "  - {encounter: maskinrummet, actor: lina, text: hej, expect: "
    (path / "tests" / "intents.yaml").write_text(f"""\
schema: galdr/intents@2
combat:
{case}[move/reaktorgropen, not_now]}}
  - {{encounter: pannrummet, actor: lina, text: hej, expect: none}}
{case}none, hp: {{olle: 3}}}}
{case}none, conditions: {{lina: [prone, sleepy]}}}}
{case}none, zones: {{lina: taket}}}}
{case}none, last_target: olle}}
{case}[clarify, attack/armborst/olle]}}
  - {{encounter: maskinrummet, actor: olle, text: hej, expect: none}}
{case}none, state: {{flag.larmat: kanske}}}}
""", encoding="utf-8")
    assert [(code, line, message.partition(" does")[0]) for code, _, line, message
            in _issues(path)] == [
        ("err.unknown_ref", 4, "the encounter 'pannrummet'"),
        ("err.unknown_ref", 5, "in maskinrummet, the combatant 'olle'"),
        ("err.unknown_ref", 6, "the condition 'sleepy'"),
        ("err.unknown_ref", 7, "in maskinrummet, the zone 'taket'"),
        ("err.unknown_ref", 8, "in maskinrummet, the combatant 'olle'"),
        ("err.unknown_ref", 9, "in maskinrummet, the choice 'attack/armborst/olle'"),
        ("err.unknown_ref", 10, "the player character 'olle'"),
        ("err.type_mismatch", 11, "flag.larmat is true or false, not 'kanske'.")]


def test_a_line_in_a_fight_expects_something_of_that_fight(tmp_path):
    path = Path(shutil.copytree(FIXTURES / "engine_room", tmp_path / "engine_room"))
    first = path / "encounters" / "maskinrummet.yaml"
    (path / "encounters" / "pannrummet.yaml").write_text(first.read_text(encoding="utf-8").replace(
        "id: maskinrummet", "id: pannrummet").replace("id: nodstopp", "id: ventil"),
        encoding="utf-8")
    case = "  - {encounter: %s, actor: lina, text: hej, expect: %s}\n"
    tests = path / "tests" / "intents.yaml"
    tests.write_text("schema: galdr/intents@2\ncombat:\n" + case % ("maskinrummet", "nodstopp")
                     + case % ("maskinrummet", "ventil"), encoding="utf-8")
    assert [(line, message) for _, _, line, message in _issues(path)
            if "choice" in message] == [
        (4, "in maskinrummet, the choice 'ventil' does not exist.")]
    tests.write_text("schema: galdr/intents@2\ncombat:\n" + case % ("maskinrummet", "[]"),
                     encoding="utf-8")
    assert [line for _, _, line, _ in _issues(path)][:1] == [3]


def test_a_playthrough_names_what_exists(tmp_path):
    play = """\
schema: galdr/playthrough@2
seed: 1
players: 1
seats: {1: olle}
steps:
  - {say: hej, force: {tier: halvt}}
  - say: hej
    expect:
      action: ga_ut
      tier: sucess
      scene: kvall1/slute
      set: {counter.forsok: ja}
      guard_events: [langd]
      spoken_voice: ingen
      lines: [{cast: ingen}]
"""
    found = _issues(_game(tmp_path, play=play))

    assert [(code, line) for code, _, line, _ in found] == [
        ("err.unknown_ref", 4), ("err.unknown_ref", 6), ("err.unknown_ref", 9),
        ("err.unknown_ref", 10), ("err.unknown_ref", 11), ("err.type_mismatch", 12),
        ("err.unknown_ref", 13), ("err.unknown_ref", 15), ("err.unknown_ref", 14)]


@pytest.mark.parametrize(("change", "message"), [
    (("players: 2", "players: 3"), "seats names the seats 1 to 3"),
    (("seats: {1: ulf, 2: torga}", "seats: {1: ulf, 2: ulf}"), "appears twice"),
    (("force: {tier: solid}", "force: {tier: solid, faces: [3]}"), "a tier or faces"),
    (("force: {tier: solid}", "force: {}"), "a tier or faces"),
    (("seat: 2, say", "seat: 3, say"), "seat 3 of 2"),
    (("steps:", "mode: combat\nsteps:"), "text"),
])
def test_a_playthrough_that_contradicts_itself_stops_the_load(tmp_path, change, message):
    assert change[0] in PLAY
    found = _issues(_game(tmp_path, play=PLAY.replace(*change)))

    assert any(message in text for *_, text in found), found


def test_a_playthrough_has_as_many_players_as_the_game_takes_and_the_party_holds(tmp_path):
    play = PLAY.replace("seats: {1: ulf, 2: torga}\n", "")
    assert load_package(_game(tmp_path / "a", play=play)).checks.playthroughs

    three = _issues(_game(tmp_path / "b", play=play.replace("players: 2", "players: 3")))
    five = _issues(_game(tmp_path / "c", play=play.replace("players: 2", "players: 5")))

    assert "player characters" in three[0][3]
    assert "1 to 4 players" in five[0][3]


def test_other_files_under_tests_are_not_package_files(tmp_path):
    path = _game(tmp_path)
    (path / "tests" / "playthroughs").mkdir(parents=True)
    (path / "tests" / "annat.yaml").write_text("a: 1\n", encoding="utf-8")
    (path / "tests" / "playthroughs" / "Kväll 1.yaml").write_text(PLAY, encoding="utf-8")

    assert [(code, file) for code, file, _, _ in _issues(path)] == [
        ("err.unknown_file", "tests/annat.yaml"),
        ("err.invalid_name", "tests/playthroughs/Kväll 1.yaml")]
