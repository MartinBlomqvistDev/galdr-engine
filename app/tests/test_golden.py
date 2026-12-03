"""Golden baseline: today's prompts and seeded journals, compared byte for byte.

The goldens are captured with ``python -m tests.golden.capture`` (see that
module). Each test recomputes the files in memory and compares them with the
stored bytes, and checks that the stored set has no stale files.

The CALLOUSED goldens live in ``tests/golden/calloused``. Fröväktarna evening 1
lives outside the repository: ``GALDR_EXTRA_PACKAGES`` names the folder (or an
``os.pathsep``-separated list of folders) holding ``frovaktarna_kvall1.json``,
and its goldens are read from ``golden_kvall1`` in the same folder. The
evening 1 test is skipped when the variable is unset.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.golden.capture import (
    CALLOUSED_GOLDEN,
    CALLOUSED_SCENARIO,
    CALLOUSED_SEEDS,
    KVALL1_FILE,
    KVALL1_GOLDEN_DIRNAME,
    KVALL1_SEEDS,
    render_goldens,
)

EXTRA_ENV = "GALDR_EXTRA_PACKAGES"


def _stored_files(golden_dir: Path) -> set[str]:
    """Relative POSIX paths of every stored golden file under a directory."""
    return {
        p.relative_to(golden_dir).as_posix()
        for p in golden_dir.rglob("*")
        if p.is_file()
    }


def _assert_matches(expected: dict[str, str], golden_dir: Path) -> None:
    """Compare a rendered golden set with the stored files byte for byte.

    Args:
        expected: Relative path to freshly rendered content.
        golden_dir: Directory holding the stored goldens.
    """
    assert golden_dir.is_dir(), f"golden directory missing: {golden_dir}"
    stored = _stored_files(golden_dir)
    assert stored == set(expected), (
        f"golden file set differs; missing: {sorted(set(expected) - stored)}, "
        f"stale: {sorted(stored - set(expected))}"
    )
    mismatched = [
        rel for rel, content in expected.items()
        if (golden_dir / rel).read_bytes() != content.encode("utf-8")
    ]
    assert not mismatched, f"golden files differ from today's output: {mismatched}"


def _extra_package_dir() -> Path | None:
    """The folder holding the evening 1 scenario, or None when the variable is unset."""
    raw = os.environ.get(EXTRA_ENV, "").strip()
    if not raw:
        return None
    candidates = [Path(p) for p in raw.split(os.pathsep) if p.strip()]
    for folder in candidates:
        if (folder / KVALL1_FILE).is_file():
            return folder
    pytest.fail(f"{EXTRA_ENV} is set but no listed folder holds {KVALL1_FILE}: {raw}")


def test_calloused_goldens_match():
    _assert_matches(render_goldens(CALLOUSED_SCENARIO, CALLOUSED_SEEDS), CALLOUSED_GOLDEN)


def test_calloused_goldens_render_identically_twice():
    first = render_goldens(CALLOUSED_SCENARIO, CALLOUSED_SEEDS)
    second = render_goldens(CALLOUSED_SCENARIO, CALLOUSED_SEEDS)
    assert first == second


def test_calloused_prompts_cover_every_node():
    rendered = render_goldens(CALLOUSED_SCENARIO, ())
    assert len(rendered) == 19


def test_kvall1_goldens_match():
    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    _assert_matches(
        render_goldens(folder / KVALL1_FILE, KVALL1_SEEDS),
        folder / KVALL1_GOLDEN_DIRNAME,
    )
