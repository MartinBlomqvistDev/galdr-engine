"""The galdr command: validate compiles a package or lists its issues; schema exports."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from galdr.cli import SCHEMA_KINDS, main
from galdr.pkg.compiler import load_compiled
from galdr.pkg.schemas import field_reference
from tests.test_pkg_compiler import LANG_PACK

APP = Path(__file__).parent.parent
SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"


def _skeleton(tmp_path: Path) -> Path:
    target = tmp_path / "skeleton"
    shutil.copytree(SKELETON, target)
    return target


def test_validate_compiles_the_skeleton_and_prints_its_hash(tmp_path, capsys):
    package_dir = _skeleton(tmp_path)
    assert main(["validate", str(package_dir)]) == 0
    out = capsys.readouterr().out
    compiled = load_compiled(package_dir / "build" / "compiled.json")
    assert f"OK: skeleton 0.1.0 {compiled.content_hash}" in out


def test_validate_lists_every_issue_and_compiles_nothing(tmp_path, capsys):
    package_dir = _skeleton(tmp_path)
    scene = package_dir / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(
        "schema: galdr/scene@2\nid: start\ntitle: Början\nend: yes\nopenning: []\n",
        encoding="utf-8",
    )
    assert main(["validate", str(package_dir)]) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0].startswith("scenes/kvall1/start.yaml:4: end: a scene's end is true, false or ")
    assert err[1] == (
        "scenes/kvall1/start.yaml:5: unknown field 'openning' at openning. Did you mean 'opening'?"
    )
    assert err[2] == "2 issues; nothing was compiled."
    assert not (package_dir / "build").exists()


def test_validate_checks_a_language_package(tmp_path, capsys):
    pack_dir = tmp_path / "sv-SE"
    pack_dir.mkdir()
    (pack_dir / "lang.yaml").write_text(LANG_PACK, encoding="utf-8")
    assert main(["validate", str(pack_dir)]) == 0
    assert "OK: language package sv-SE" in capsys.readouterr().out


def test_schema_prints_json_schema_for_a_kind(capsys):
    assert main(["schema", "scene"]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert schema["title"] == "SceneFile"
    assert schema["additionalProperties"] is False


def test_schema_writes_every_kind(tmp_path, capsys):
    assert main(["schema", "--all", str(tmp_path / "out")]) == 0
    written = sorted(path.name for path in (tmp_path / "out").iterdir())
    assert written == sorted(f"{kind}.schema.json" for kind in SCHEMA_KINDS)


def test_schema_prints_the_field_reference(capsys):
    assert main(["schema", "--reference"]) == 0
    assert capsys.readouterr().out == field_reference()


def test_the_module_runs_from_app(tmp_path):
    package_dir = _skeleton(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "galdr.cli", "validate", str(package_dir)],
        cwd=APP,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("OK: skeleton")


FIXTURE_SHIP = APP.parent / "packages" / "games" / "fixture_ship"


def test_validate_stops_what_this_engine_version_cannot_play(tmp_path, capsys):
    package_dir = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, package_dir, ignore=shutil.ignore_patterns("build"))
    scene = package_dir / "scenes" / "kvall1" / "kajen.yaml"
    text = scene.read_text(encoding="utf-8")
    scene.write_text(text + "on_enter: [{start: {encounter: dodlage}}]\n", encoding="utf-8")
    assert main(["validate", str(package_dir)]) == 1
    captured = capsys.readouterr()
    assert "on_enter cannot begin an encounter" in captured.err + captured.out
    assert not (package_dir / "build").exists()


def test_validate_warns_of_an_encounter_nobody_fights(tmp_path, capsys):
    package_dir = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, package_dir, ignore=shutil.ignore_patterns("build"))
    path = package_dir / "encounters" / "dodlage.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("{ref: tullare,", "{side: party, ref: tullare,"), encoding="utf-8")
    assert main(["validate", str(package_dir)]) == 0
    assert "warning: encounter dodlage: nobody is on the hostile side" in capsys.readouterr().err


def test_validate_warns_of_an_action_without_examples_and_still_compiles(tmp_path, capsys):
    package_dir = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, package_dir, ignore=shutil.ignore_patterns("build"))
    assert main(["validate", str(package_dir)]) == 0
    assert "warning" not in capsys.readouterr().err
    scene = package_dir / "scenes" / "kvall1" / "kajen.yaml"
    text = scene.read_text(encoding="utf-8")
    scene.write_text(
        text.replace("    examples: [jag bänder upp luckan, vi öppnar lastluckan]\n", ""),
        encoding="utf-8",
    )
    assert main(["validate", str(package_dir)]) == 0
    captured = capsys.readouterr()
    assert captured.err == (
        "warning: scene kvall1/kajen, action oppna_luckan: no examples; "
        "add a few lines a player might say for it\n"
    )
    assert captured.out.startswith("OK: fixture_ship")
