"""Every game package in the repository compiles and is proved.

A new game is checked by being there: it needs no test file of its own, only
its ``proofs.yaml`` and ``tests/``. Evening 1 of a game kept outside the
repository is migrated and proved too when ``GALDR_EXTRA_PACKAGES`` names its
folder.
"""

import os
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.pkg.compiler import ATTRIBUTION, compile_package
from galdr.pkg.migrate_v1 import migrate, write_package

from tests.golden.capture import KVALL1_FILE

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = [
    *sorted(path.parent for path in (ROOT / "packages" / "games").glob("*/game.yaml")),
    ROOT / "app" / "tests" / "fixtures" / "packages" / "lighthouse_en",
    ROOT / "app" / "tests" / "fixtures" / "packages" / "engine_room",
]
# The packages that need more random evenings than the others before everything has been taken.
RUNS = {
    # Random choices win its fight in one or two evenings of a hundred, and a run is four evenings.
    "engine_room": "40",
    # Telling the village comes last, and only the one who has told Lo nothing and carries nothing rolls for it.
    "calloused": "60",
}


def _prove(path, capsys):
    """Prove a package with a few random evenings and fights; every scene and end must be reached."""
    runs = RUNS.get(path.name, "20")
    code = main(["prove", str(path), "--runs", runs, "--fights", "40"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Shortest way to each end" in out
    assert "no way leads to this scene" not in out, out


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_package_compiles(path):
    assert compile_package(path).content_hash.startswith("sha256:")


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_package_is_proved_and_every_scene_reached(path, capsys):
    _prove(path, capsys)


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_packages_own_tests_hold(path, capsys):
    assert main(["test", str(path)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_a_game_with_something_from_the_srd_says_so(path):
    statement = "This work includes material from the System Reference Document 5.2.1"
    if any("SRD" in file.read_text(encoding="utf-8") for file in path.glob("content/*.yaml")):
        assert statement in (path / ATTRIBUTION).read_text(encoding="utf-8")


def test_migrated_kvall1_is_proved_and_every_scene_reached(tmp_path, capsys):
    folders = [Path(p) for p in os.environ.get("GALDR_EXTRA_PACKAGES", "").split(os.pathsep) if p]
    source = next((f / KVALL1_FILE for f in folders if (f / KVALL1_FILE).is_file()), None)
    if source is None:
        pytest.skip("GALDR_EXTRA_PACKAGES is not set")
    write_package(migrate(source, evening="kvall1"), tmp_path / "kvall1")
    _prove(tmp_path / "kvall1", capsys)
