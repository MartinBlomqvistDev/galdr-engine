"""The package compiler: the skeleton compiles, references resolve, the hash is stable."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from galdr.pkg.compiler import (
    ATTRIBUTION,
    compile_package,
    compiled_json,
    load_compiled,
    load_package,
    validate_lang_pack,
    write_compiled,
)
from galdr.pkg.loader import PackageError, PackageIssue

from tests.small_game import package

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

STATE = """\
schema: galdr/state@2
counters:
  forsok: {start: 0, min: 0, max: 3}
flags:
  ines_varnade: {type: bool, default: false}
  strom: {type: enum, values: [pa, av], default: pa}
"""

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
ines:
  name: Ines Varg
  voice: ines
  never_reveal: ["Ines stängde själv av spärrarna."]
  cover: Ines undviker frågan om varför maskinerna gick över styr.
"""

VOICES = """\
schema: galdr/voices@2
voices:
  narrator: {bind: {mock: {voice: narrator}}}
  ines: {tempo: 1.1, pitch: 0.1, bind: {mock: {voice: ines}}}
"""

KAJEN = """\
schema: galdr/scene@2
id: kajen
title: Kajen
present: [narrator, ines]
opening:
  - narrator: Fyren står mörk.
  - ines: Tärna, det här är Ines.
actions:
  - id: ga_till_luckan
    label: Gå till luckan
    examples: [vi går in]
    by: party
    do:
      - {set: {flag.ines_varnade: true}}
      - {goto: luckan}
"""

LUCKAN = """\
schema: galdr/scene@2
id: luckan
title: Luckan
actions:
  - id: tvinga_luckan
    label: Bryt upp luckan
    check: {use: skill_check, ability: strength, dc: 13}
    outcomes:
      success:
        - {set: {flag.strom: av}}
        - {goto: kvall1/slutet}
      failure:
        - {add: {counter.forsok: 1}}
        - if: "counter.forsok >= 2"
          then: [{line: {cast: ines, text: "Vänta, jag hjälper er."}}, {goto: slutet}]
"""

SLUTET = """\
schema: galdr/scene@2
id: slutet
title: Slutet
end: true
"""


def _package(tmp_path: Path, files: dict[str, str] | None = None, name: str = "pkg") -> Path:
    target = tmp_path / name
    shutil.copytree(SKELETON, target)
    for rel, text in (files or {}).items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return target


def _small_game(tmp_path: Path) -> Path:
    files = {
        "state.yaml": STATE,
        "cast.yaml": CAST,
        "voices.yaml": VOICES,
        "scenes/kvall1/kajen.yaml": KAJEN,
        "scenes/kvall1/luckan.yaml": LUCKAN,
        "scenes/kvall1/slutet.yaml": SLUTET,
    }
    return _package(tmp_path, files)


def _issues(package_dir: Path) -> list[PackageIssue]:
    with pytest.raises(PackageError) as excinfo:
        compile_package(package_dir)
    return excinfo.value.issues


def test_the_empty_skeleton_validates_and_compiles(tmp_path):
    package_dir = _package(tmp_path)
    compiled = compile_package(package_dir)
    path = write_compiled(compiled, package_dir)
    assert path == package_dir / "build" / "compiled.json"
    assert compiled.game.id == "skeleton"
    assert list(compiled.scenes) == ["kvall1/start"]
    assert load_compiled(path).content_hash == compiled.content_hash
    assert compiled.content_hash.startswith("sha256:")


def test_same_source_gives_the_same_hash_twice(tmp_path):
    first = compile_package(_small_game(tmp_path)).content_hash
    second = compile_package(tmp_path / "pkg").content_hash
    elsewhere = _package(tmp_path, name="copy")
    shutil.rmtree(elsewhere)
    shutil.copytree(tmp_path / "pkg", elsewhere)
    assert first == second == compile_package(elsewhere).content_hash


def test_comments_and_key_order_do_not_change_the_hash(tmp_path):
    package_dir = _small_game(tmp_path)
    before = compile_package(package_dir).content_hash
    path = package_dir / "scenes" / "kvall1" / "slutet.yaml"
    reordered = "# The end.\nschema: galdr/scene@2\nend: true\ntitle: Slutet\nid: slutet\n"
    path.write_text(reordered, encoding="utf-8")
    assert compile_package(package_dir).content_hash == before
    path.write_text(SLUTET.replace("Slutet", "Slut"), encoding="utf-8")
    assert compile_package(package_dir).content_hash != before


def test_a_game_with_every_reference_compiles_and_gotos_are_full_ids(tmp_path):
    compiled = compile_package(_small_game(tmp_path))
    kajen = compiled.scenes["kvall1/kajen"]
    assert kajen.actions[0].do[1].goto == "kvall1/luckan"
    failure = compiled.scenes["kvall1/luckan"].actions[0].outcomes["failure"]
    assert failure[1].then[1].goto == "kvall1/slutet"
    assert compiled.cast.members["ines"].cover is not None


def test_a_dangling_goto_stops_with_file_line_and_suggestion(tmp_path):
    package_dir = _small_game(tmp_path)
    kajen = KAJEN.replace("{goto: luckan}", "{goto: lucka}")
    (package_dir / "scenes/kvall1/kajen.yaml").write_text(kajen, encoding="utf-8")
    [issue] = _issues(package_dir)
    assert issue.code == "err.unknown_ref"
    assert (issue.file, issue.line) == ("scenes/kvall1/kajen.yaml", 15)
    assert "kvall1/lucka" in issue.message
    assert issue.suggestion == "kvall1/luckan"


def test_every_broken_reference_is_listed(tmp_path):
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes/kvall1/kajen.yaml").write_text(
        KAJEN.replace("present: [narrator, ines]", "present: [narrator, inez]")
        .replace("flag.ines_varnade: true", "flag.ines_varnad: true"),
        encoding="utf-8",
    )
    cast = CAST.replace("voice: ines", "voice: ine")
    (package_dir / "cast.yaml").write_text(cast, encoding="utf-8")
    luckan = LUCKAN.replace("strom: av", "strom: avv")
    (package_dir / "scenes/kvall1/luckan.yaml").write_text(luckan, encoding="utf-8")
    issues = _issues(package_dir)
    found = {(issue.file, issue.line, issue.suggestion) for issue in issues}
    assert ("scenes/kvall1/kajen.yaml", 4, "ines") in found
    assert ("scenes/kvall1/kajen.yaml", 14, "flag.ines_varnade") in found
    assert ("cast.yaml", 5, "ines") in found
    assert ("scenes/kvall1/luckan.yaml", 10, "av") in found
    assert len(issues) == 4


def test_a_games_set_writes_only_flags_and_counters(tmp_path):
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes/kvall1/kajen.yaml").write_text(
        KAJEN.replace("flag.ines_varnade: true", "speaker.initiative: 5"), encoding="utf-8")
    [issue] = _issues(package_dir)
    assert (issue.code, issue.line) == ("err.unknown_ref", 14)
    assert issue.message == "set writes a flag or a counter, not 'speaker.initiative'."


def test_the_start_scene_and_evening_must_exist(tmp_path):
    package_dir = _package(tmp_path)
    game = (package_dir / "game.yaml").read_text(encoding="utf-8")
    (package_dir / "game.yaml").write_text(
        game.replace("start: kvall1/start\nevenings", "start: kvall1/strat\nevenings")
        .replace("{id: kvall1, start: kvall1/start}", "{id: kvall2, start: kvall1/start}"),
        encoding="utf-8",
    )
    issues = _issues(package_dir)
    assert [issue.line for issue in issues] == [11, 13]
    assert issues[0].suggestion == "kvall1/start"
    assert "outside its folder" in issues[1].message


def test_a_start_names_an_encounter_that_exists(tmp_path):
    scene = SLUTET + "on_enter:\n  - {start: {encounter: strid}}\n"
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes/kvall1/slutet.yaml").write_text(scene, encoding="utf-8")
    [issue] = _issues(package_dir)
    assert (issue.code, issue.line) == ("err.unknown_ref", 6)
    assert "the encounter 'strid' does not exist" in issue.message


ENCOUNTER = """\
schema: galdr/encounter@2
id: strid
mode: combat
combatants:
  - {ref: vera}
  - {ref: vakt, id: vakt_1}
  - {ref: vakt, id: vakt_2}
max_rounds: 3
exits:
  victory: {goto: kvall1/slutet}
  defeat: {goto: kvall1/slutet}
  timeout: {goto: kvall1/slutet, do: [{set: {flag.ines_varnade: true}}]}
"""
STATBLOCKS = """\
schema: galdr/statblocks@2
kapten: {name: En kapten, side: party, hp: {fixed: 20}, initiative: {fixed: 10}}
vakt: {name: En vakt, hp: {fixed: 7}, initiative: {fixed: 12}, abilities: {dexterity: 12}}
"""
PARTY = "schema: galdr/party@2\ncreation: standard_array\npcs: {ada: {name: Ada, hp_max: 10}}\n"


def _encounter_game(tmp_path: Path, file: str = "", old: str = "", new: str = "") -> Path:
    """The small game under srd521 with an encounter, and one text changed in one file."""
    target = _small_game(tmp_path)
    game = (target / "game.yaml").read_text(encoding="utf-8")
    cast = (target / "cast.yaml").read_text(encoding="utf-8")
    luckan = LUCKAN.replace("{use: skill_check, ability: strength, dc: 13}",
                            "{use: ability_check, ability: strength, dc: 13}") \
        .replace("success:", "pass:").replace("failure:", "fail:")
    files = {
        "scenes/kvall1/luckan.yaml": luckan,
        "game.yaml": game.replace("galdr-classic@1.0.0", "srd521@1.0.0"),
        "cast.yaml": cast + "vera: {name: Vera, voice: narrator, statblock: kapten}\n",
        "party.yaml": PARTY,
        "content/statblocks.yaml": STATBLOCKS,
        "encounters/strid.yaml": ENCOUNTER,
    }
    for name, text in files.items():
        if name == file:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        (target / name).parent.mkdir(exist_ok=True)
        (target / name).write_text(text, encoding="utf-8")
    return target


def test_an_encounter_and_its_stat_blocks_are_compiled(tmp_path):
    compiled = compile_package(_encounter_game(tmp_path))
    assert compiled.encounters is not None and compiled.statblocks is not None
    assert compiled.encounters["strid"].exits["timeout"].goto == "kvall1/slutet"
    assert compiled.statblocks["kapten"].hp.fixed == 20
    # A game without them compiles to what it did before there were any.
    bare = compile_package(_small_game(tmp_path / "bare"))
    assert '"encounters"' not in compiled_json(bare)
    assert '"statblocks"' not in compiled_json(bare)


@pytest.mark.parametrize(("file", "old", "new", "code", "message"), [
    ("encounters/strid.yaml", "mode: combat", "mode: kombat", "err.unknown_ref",
     "the mode of srd521@1.0.0 'kombat' does not exist"),
    ("encounters/strid.yaml", "id: strid", "id: striden", "err.invalid_ref",
     "must be the file name 'strid'"),
    ("encounters/strid.yaml", "{ref: vera}", "{ref: viktor}", "err.unknown_ref", "'viktor'"),
    ("encounters/strid.yaml", "{ref: vera}", "{ref: vera, id: vera_2}", "err.invalid_ref",
     "keeps its own id"),
    ("encounters/strid.yaml", "{ref: vera}", "{ref: vera}\n  - {ref: vera}", "err.duplicate_id",
     "in the encounter twice"),
    ("encounters/strid.yaml", "{ref: vera}", "{ref: narrator}", "err.invalid_ref",
     "has no statblock"),
    ("encounters/strid.yaml", "id: vakt_2", "id: vakt_1", "err.duplicate_id", "is also a combatant"),
    ("encounters/strid.yaml", "id: vakt_2", "id: ada", "err.duplicate_id",
     "is also a player character"),
    ("encounters/strid.yaml", "  victory: {goto: kvall1/slutet}\n", "", "err.missing_field",
     "can end in 'victory'"),
    ("encounters/strid.yaml", "  victory:", "  flykt: {goto: kvall1/slutet}\n  victory:",
     "err.unknown_ref", "'flykt'"),
    ("encounters/strid.yaml", "  victory: {goto: kvall1/slutet}", "  victory: {goto: kvall1/slut}",
     "err.unknown_ref", "'kvall1/slut'"),
    ("encounters/strid.yaml", "flag.ines_varnade: true", "flag.ines_varnad: true",
     "err.unknown_ref", "ines_varnad"),
    # The combatants are gone when the scenes go on, so an exit cannot read them.
    ("encounters/strid.yaml", "[{set: {flag.ines_varnade: true}}]",
     "[{if: 'all(e in enemies: e.is_pc)', then: []}]", "err.unknown_ref", "enemies"),
    ("cast.yaml", "statblock: kapten", "statblock: kaptenen", "err.unknown_ref", "'kaptenen'"),
    # Effects name player characters and creatures in the same way.
    ("cast.yaml", "vera: {", "ada: {name: Ada, voice: narrator, statblock: vakt}\nvera: {",
     "err.duplicate_id", "cannot also be a player character's"),
    ("cast.yaml", "vera: {", "speaker: {name: Ada, voice: narrator, statblock: vakt}\nvera: {",
     "err.duplicate_id", "cannot also be the name of who speaks"),
    ("game.yaml", "schema: galdr/game@2\n",
     "schema: galdr/game@2\nlimits: {steps_per_turn: 4}\n", "err.invalid",
     "passes up to 7 states in one turn"),
    ("content/statblocks.yaml", "dexterity: 12", "smidighet: 12", "err.unknown_ref", "smidighet"),
    ("party.yaml", "pcs: {ada: {name: Ada, hp_max: 10}}", "pcs: {}", "err.invalid_ref",
     "needs the player characters"),
])
def test_an_encounter_that_could_not_be_played_does_not_compile(
    tmp_path, file, old, new, code, message,
):
    issues = _issues(_encounter_game(tmp_path, file, old, new))
    assert [(issue.file, issue.code) for issue in issues] == [
        ("encounters/strid.yaml" if file == "party.yaml" else file, code)], issues
    assert message in issues[0].message


def test_an_unknown_field_stops_the_compile_with_file_line_and_suggestion(tmp_path):
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes/kvall1/kajen.yaml").write_text(
        KAJEN.replace("    by: party", "    by: party\n    avaliable_when: flag.ines_varnade"),
        encoding="utf-8",
    )
    [issue] = _issues(package_dir)
    assert issue.render() == (
        "scenes/kvall1/kajen.yaml:13: unknown field 'avaliable_when' at "
        "actions.0.avaliable_when. Did you mean 'available_when'?"
    )


def test_the_scene_id_is_its_file_name(tmp_path):
    scene = "schema: galdr/scene@2\nid: borjan\ntitle: B\n"
    package_dir = _package(tmp_path, {"scenes/kvall1/start.yaml": scene})
    [issue] = _issues(package_dir)
    assert (issue.file, issue.line) == ("scenes/kvall1/start.yaml", 2)


def test_unknown_and_later_files_and_missing_files_stop_the_load(tmp_path):
    package_dir = _package(tmp_path, {"README.md": "x", "content/clocks.yaml": "schema: x\n"})
    (package_dir / "voices.yaml").unlink()
    (package_dir / "build").mkdir()
    (package_dir / "build" / "compiled.json").write_text("{}", encoding="utf-8")
    codes = {(issue.file, issue.code) for issue in _issues(package_dir)}
    assert codes == {
        ("README.md", "err.unknown_file"),
        ("content/clocks.yaml", "err.unsupported_file"),
        ("voices.yaml", "err.missing_file"),
    }


def test_a_package_can_say_what_it_has_from_other_works(tmp_path):
    package_dir = _package(tmp_path, {})
    before = compile_package(package_dir).content_hash
    (package_dir / ATTRIBUTION).write_text("# Attribution\n", encoding="utf-8")
    assert compile_package(package_dir).content_hash == before


def test_issues_in_several_files_are_listed_together(tmp_path):
    package_dir = _package(
        tmp_path,
        {
            "cast.yaml": "schema: galdr/cast@2\nnarrator: {name: B, voice: narrator, tone: x}\n",
            "scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitel: B\n",
        },
    )
    files = sorted(issue.file for issue in _issues(package_dir))
    assert files == ["cast.yaml", "scenes/kvall1/start.yaml", "scenes/kvall1/start.yaml"]


def test_a_language_override_is_the_game_language(tmp_path):
    override = (
        "schema: galdr/lang@1\nlocale: sv-SE\n"
        "override:\n  engine_lines.listen: Radion är öppen.\n"
    )
    compiled = compile_package(_package(tmp_path, {"lang/sv-SE.yaml": override}))
    assert compiled.lang["sv-SE"].override["engine_lines.listen"] == "Radion är öppen."
    wrong = _package(tmp_path, {"lang/en-GB.yaml": override.replace("sv-SE", "en-GB")}, name="b")
    [issue] = _issues(wrong)
    assert "sv-SE" in issue.message
    misnamed = _package(tmp_path, {"lang/sv.yaml": override}, name="c")
    [issue] = _issues(misnamed)
    assert issue.file == "lang/sv.yaml"


def test_a_changed_compiled_file_fails_its_hash(tmp_path):
    package_dir = _package(tmp_path)
    path = write_compiled(compile_package(package_dir), package_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["game"]["title"] = "Ändrad"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PackageError) as excinfo:
        load_compiled(path)
    assert excinfo.value.issues[0].code == "err.hash_mismatch"


# The engine's shipped Swedish language package, which every language test starts from.
LANG_PACK = (
    Path(__file__).resolve().parents[2] / "packages" / "lang" / "sv-SE" / "lang.yaml"
).read_text(encoding="utf-8")


def test_the_player_characters_keep_their_seats_in_the_compiled_file(tmp_path):
    names = ("Vera", "Ada", "Bo")
    package_dir = package(tmp_path / "a", {}, players=names)
    path = write_compiled(compile_package(package_dir), package_dir)
    for compiled in (load_package(package_dir).package, load_compiled(path)):
        assert compiled.party is not None
        assert list(compiled.party.pcs) == ["vera", "ada", "bo"]
    # The seats are written only where they are not the order of the ids.
    assert compiled.seats == ["vera", "ada", "bo"]
    in_order = load_package(package(tmp_path / "b", {}, players=("Ada", "Bo", "Vera"))).package
    assert in_order.seats is None and in_order.content_hash != compiled.content_hash


@pytest.mark.parametrize("seats", [["ada"], ["ada", "bo", "bo"], ["ada", "cia"]])
def test_seats_that_are_not_the_player_characters_are_refused(tmp_path, seats):
    compiled = load_package(package(tmp_path, {}, players=("Ada", "Bo"))).package
    data = compiled.model_dump(mode="json", by_alias=True, exclude_none=True)
    with pytest.raises(ValidationError, match="seats names the player characters"):
        type(compiled).model_validate({**data, "seats": seats})


def test_a_language_package_validates_in_a_folder_named_after_its_locale(tmp_path):
    pack_dir = tmp_path / "sv-SE"
    pack_dir.mkdir()
    (pack_dir / "lang.yaml").write_text(LANG_PACK, encoding="utf-8")
    pack = validate_lang_pack(pack_dir)
    assert pack.locale == "sv-SE"
    assert "ja" in pack.yes_words
    other = tmp_path / "en-GB"
    shutil.copytree(pack_dir, other)
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(other)
    assert excinfo.value.issues[0].line == LANG_PACK.splitlines().index("locale: sv-SE") + 1


def test_a_scene_file_must_be_named_like_an_id(tmp_path):
    package_dir = _package(tmp_path, {"scenes/kvall1/Slut.yaml": SLUTET})
    [issue] = _issues(package_dir)
    assert (issue.file, issue.code) == ("scenes/kvall1/Slut.yaml", "err.invalid_name")


@pytest.mark.parametrize("rel", ["scenes/start.yaml", "scenes/kvall1/extra/start.yaml"])
def test_a_scene_outside_an_evening_folder_stops(tmp_path, rel):
    package_dir = _package(tmp_path, {rel: SLUTET.replace("slutet", "start")})
    [issue] = _issues(package_dir)
    assert (issue.file, issue.code) == (rel, "err.invalid_name")
    assert "evening folder" in issue.message


def test_a_route_and_scene_voices_resolve(tmp_path):
    moved = """\
schema: galdr/scene@2
id: kajen
title: Kajen
present: [narrator, ines]
voices: {ines: narrator}
route: {goto: luckan, pause: 2.5}
"""
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes" / "kvall1" / "kajen.yaml").write_text(moved, encoding="utf-8")
    kajen = compile_package(package_dir).scenes["kvall1/kajen"]
    assert kajen.route is not None and kajen.route.goto == "kvall1/luckan"
    assert kajen.route.pause == 2.5 and kajen.voices == {"ines": "narrator"}


def test_a_dangling_route_or_scene_voice_is_listed(tmp_path):
    moved = """\
schema: galdr/scene@2
id: kajen
title: Kajen
present: [narrator]
voices: {narrator: viskning}
route: {goto: lucan}
"""
    package_dir = _small_game(tmp_path)
    (package_dir / "scenes" / "kvall1" / "kajen.yaml").write_text(moved, encoding="utf-8")
    found = {(i.code, i.line, i.suggestion) for i in _issues(package_dir)}
    assert found == {
        ("err.unknown_ref", 5, None),
        ("err.unknown_ref", 6, "kvall1/luckan"),
    }
