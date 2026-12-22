"""Every game package in the repository compiles and is proved.

A new game is checked by being there: it needs no test file of its own, only
its ``proofs.yaml`` and ``tests/``.
"""

from pathlib import Path

import pytest
from galdr.cli import main
from galdr.pkg.compiler import compile_package

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = [
    *sorted(path.parent for path in (ROOT / "packages" / "games").glob("*/game.yaml")),
    ROOT / "app" / "tests" / "fixtures" / "packages" / "lighthouse_en",
]


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_package_compiles(path):
    assert compile_package(path).content_hash.startswith("sha256:")


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_package_is_proved(path, capsys):
    assert main(["prove", str(path), "--runs", "10"]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("path", PACKAGES, ids=lambda path: path.name)
def test_the_packages_own_tests_hold(path, capsys):
    assert main(["test", str(path)]) == 0, capsys.readouterr().out
