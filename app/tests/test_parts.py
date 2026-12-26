"""The parts that share the tests between machines: each test is in one part and only one."""

from __future__ import annotations

import argparse
import types

import pytest

from tests import conftest

NAMES = [f"tests/test_{module}.py::test_{number}" for module in "ba" for number in range(12)]


def _kept(names: list[str], part: tuple[int, int] | None) -> list[str]:
    left_out: list[types.SimpleNamespace] = []
    items = [types.SimpleNamespace(nodeid=name) for name in names]
    config = types.SimpleNamespace(
        getoption=lambda _: part,
        hook=types.SimpleNamespace(pytest_deselected=lambda items: left_out.extend(items)))
    conftest.pytest_collection_modifyitems(config, items)
    assert len(items) + len(left_out) == len(names)
    return [item.nodeid for item in items]


@pytest.mark.parametrize("parts", [1, 5, 8, 30])
def test_every_test_is_in_one_part(parts):
    shares = [_kept(NAMES, (which, parts)) for which in range(1, parts + 1)]
    assert sorted(name for share in shares for name in share) == sorted(NAMES)
    assert max(map(len, shares)) - min(map(len, shares)) <= 1


def test_the_order_the_tests_are_found_in_decides_nothing():
    assert set(_kept(NAMES, (2, 5))) == set(_kept(NAMES[::-1], (2, 5)))


def test_without_a_part_every_test_is_run():
    assert _kept(NAMES, None) == NAMES


@pytest.mark.parametrize("text", ["", "3", "0/8", "9/8", "a/8", "1/0", "-1/8"])
def test_what_is_no_part_is_refused(text):
    with pytest.raises(argparse.ArgumentTypeError, match="no part"):
        conftest._part(text)
