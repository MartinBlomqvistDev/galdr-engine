"""The migrated games crystallize the same ability scores as the format 1 code.

For each seed, the format 1 scenario and the migrated package are played
side by side with ``choose`` inputs picked by a walker with its own seeded
RNG, through ``GaldrEngine.process_turn``. Both must offer the same actions,
roll the same dice, pass the same nodes, report the same effects in words and
end with the same state, the names of the visited places and the
crystallized ability scores included.

The package writes the ability weights in tenths, as whole numbers. The
state store adds them to today's character as the format 1 floats (0.3 is
3 / 10), so the engine plays the same numbers. Each walk
also ranks the whole-number sums the package declares, the way
``galdr-classic`` ranks them, so that any sequence where whole numbers and
floats give other scores shows up here before declared state adds whole
numbers (ten times 0.3 is 2.9999999999999996 in floats, not 3.0).

Narration is switched off: it runs after the mechanics and changes no state.
"""

from __future__ import annotations

import asyncio
import os
import random
from pathlib import Path
from typing import Any

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent
from galdr.pkg.game import Game, load_game
from galdr.pkg.migrate_v1 import migrate, write_package
from galdr.rules.store import WEIGHT_PREFIX
from galdr.services.mock_service import MockAIService

from tests.golden.capture import FORMAT1_SCENARIO, KVALL1_FILE, _snapshot

SEQUENCES = 1000
MAX_TURNS = 60
STANDARD_ARRAY = (15, 14, 13, 12, 10, 8)
ABILITIES = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")


def _rank(weights: dict[str, Any]) -> dict[str, int]:
    """The standard array by weight, then first letter, then declaration order."""
    ranked = sorted(ABILITIES, key=lambda a: (weights.get(a, 0), -ord(a[0])), reverse=True)
    return dict(zip(ranked, STANDARD_ARRAY, strict=True))


def _tenths(game: Game) -> dict[tuple[str, str], dict[str, int]]:
    """Each action's ability weights in the package, in tenths, by node and action."""
    assert game.package is not None
    weights: dict[tuple[str, str], dict[str, int]] = {}
    for node_id, ref in game.package.scene_refs.items():
        for action in game.package.compiled.scenes[ref].actions:
            effects = action.do or action.outcomes.get("success", [])
            weights[(node_id, action.id)] = {
                name.removeprefix(f"counter.{WEIGHT_PREFIX}"): amount
                for effect in effects if effect.add
                for name, amount in effect.add.items()
                if name.startswith(f"counter.{WEIGHT_PREFIX}")
            }
    return weights


async def _walk(
    game: Game, seed: int
) -> tuple[list[Any], dict[str, Any], list[tuple[str, str]], bool]:
    """One seeded walk.

    Returns:
        The trace (offered actions, the choice, the dice faces, the nodes
        entered and the effects per turn), the final state with the names of
        the visited places, the actions taken up to the turn that
        crystallized, and whether the scores were crystallized.
    """
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=seed)
    walker = random.Random(f"crystallize:{seed}")
    result = await engine.process_turn(state.session_id, InputEvent.start())
    trace: list[Any] = [(result.path, tuple(result.effects))]
    taken: list[tuple[str, str]] = []
    for _ in range(MAX_TURNS):
        if result.ended or not result.available_actions:
            break
        available = [a["id"] for a in result.available_actions]
        node = state.current_node_id
        action = walker.choice(available)
        crystallized = state.pc().stats_crystallized
        result = await engine.process_turn(state.session_id, InputEvent.choose(action))
        if not crystallized:
            taken.append((node, action))
        dice = result.dice
        trace.append((
            available, action, dice.faces if dice else None, result.path,
            tuple(result.effects),
        ))
    final = _snapshot(state)
    final["places"] = {key: place.name for key, place in state.world.locations.items()}
    return trace, final, taken, state.pc().stats_crystallized


def _compare(v1: Game, package: Game, monkeypatch: pytest.MonkeyPatch) -> tuple[int, list[int]]:
    """Play every seed on both; return how many crystallized and where tenths differ."""

    async def quiet(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(GaldrEngine, "_narrate_beat", quiet)
    tenths = _tenths(package)
    crystallized = 0
    differs: list[int] = []

    async def run() -> None:
        nonlocal crystallized
        for seed in range(SEQUENCES):
            trace, final, _, done = await _walk(v1, seed)
            other_trace, other_final, taken, other_done = await _walk(package, seed)
            assert (other_trace, other_final, other_done) == (trace, final, done), seed
            if not done:
                continue
            crystallized += 1
            sums: dict[str, int] = {}
            for key in taken:
                for ability, amount in tenths[key].items():
                    sums[ability] = sums.get(ability, 0) + amount
            scores = {a: final[f"stats.{a}"] for a in ABILITIES}
            if _rank(sums) != scores:
                differs.append(seed)

    asyncio.run(run())
    return crystallized, differs


def test_migrated_calloused_crystallizes_like_the_format_1_code(monkeypatch, tmp_path):
    files = migrate(FORMAT1_SCENARIO, evening="prologue", keep_hints_as_comments=True)
    write_package(files, tmp_path / "calloused")
    crystallized, differs = _compare(
        load_game(FORMAT1_SCENARIO), load_game(tmp_path / "calloused"), monkeypatch
    )
    assert crystallized > SEQUENCES // 2
    assert differs == []


def test_migrated_kvall1_crystallizes_like_the_format_1_code(monkeypatch, tmp_path):
    raw = os.environ.get("GALDR_EXTRA_PACKAGES", "").strip()
    folders = [Path(p) for p in raw.split(os.pathsep) if p.strip()]
    source = next((f / KVALL1_FILE for f in folders if (f / KVALL1_FILE).is_file()), None)
    if source is None:
        pytest.skip("GALDR_EXTRA_PACKAGES is not set")
    write_package(migrate(source, evening="kvall1"), tmp_path / "kvall1")
    crystallized, differs = _compare(load_game(source), load_game(tmp_path / "kvall1"), monkeypatch)
    assert crystallized > SEQUENCES // 2
    assert differs == []
