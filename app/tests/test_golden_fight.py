"""Seeded fights in fixture_ship, line for line as they were (``tests.golden.fight``)."""

from __future__ import annotations

import pytest

from tests.golden.fight import FIGHTS, GOLDEN, play, render


@pytest.mark.parametrize("name", FIGHTS)
def test_a_seeded_fight_goes_as_it_did(name):
    golden = (GOLDEN / f"{name}.txt").read_text(encoding="utf-8")
    assert render(name) == golden, "run python -m tests.golden.fight and read the difference"


@pytest.mark.parametrize("name", FIGHTS)
def test_the_seeds_show_the_ways_a_fight_can_end(name):
    fight = FIGHTS[name]
    assert {seed: play(fight, seed)[1] for seed in fight.seeds} == fight.seeds
    assert {"victory", "timeout"} <= set(fight.seeds.values())
