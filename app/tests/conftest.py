"""Keep the tests off the machine's own settings: no app/.env and no keys from the environment.

``house`` gives a test the shipped ruleset with a line of it changed. ``--part K/N``
runs one of N equal parts of the tests, so that several machines can share them.
"""

from __future__ import annotations

import argparse
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from galdr import config
from galdr.rules import rulesets
from galdr.rules.rulesets import RULESET_ROOT, load_ruleset

# Every test reads the environment alone unless it names a file, so the
# results never depend on, and never read, the keys in a private app/.env.
config.ENV_FILE = None


def _part(text: str) -> tuple[int, int]:
    """Read ``2/8`` as the second part of eight."""
    which, _, parts = text.partition("/")
    if not (which.isdecimal() and parts.isdecimal() and 1 <= int(which) <= int(parts)):
        raise argparse.ArgumentTypeError(f"'{text}' is no part; the second of eight is 2/8")
    return int(which), int(parts)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--part``."""
    parser.addoption("--part", type=_part, metavar="K/N", help="run part K of N of the tests")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep every N-th test by name, which also spreads the slow ones that stand together."""
    if (part := config.getoption("part")) is None:
        return
    which, parts = part
    mine = {item.nodeid for item in sorted(items, key=lambda one: one.nodeid)[which - 1::parts]}
    config.hook.pytest_deselected(items=[item for item in items if item.nodeid not in mine])
    items[:] = [item for item in items if item.nodeid in mine]


@pytest.fixture(autouse=True)
def _no_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every setting and retired key from the environment for one test."""
    for name in (*(field.upper() for field in config.Settings.model_fields), *config.RETIRED_KEYS):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def house(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[..., rulesets.Ruleset]]:
    """Load srd521 with one file changed, each old text found exactly once."""

    def load(file: str, *changes: tuple[str, str]) -> rulesets.Ruleset:
        root = tmp_path / "rulesets"
        shutil.copytree(RULESET_ROOT / "srd521", root / "srd521")
        path = root / "srd521" / file
        text = path.read_text(encoding="utf-8")
        for old, new in changes:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(rulesets, "RULESET_ROOT", root)
        load_ruleset.cache_clear()
        return load_ruleset("srd521@1.0.0")

    yield load
    load_ruleset.cache_clear()
