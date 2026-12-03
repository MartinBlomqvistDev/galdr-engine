"""Checkpoint files: atomic writes and loud failures on damaged or outdated saves."""

from __future__ import annotations

import json
import os

import pytest

from galdr.core import saves
from galdr.core.saves import CheckpointError, load_checkpoint, save_checkpoint
from galdr.core.state import GameState


@pytest.fixture
def saves_dir(monkeypatch, tmp_path):
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _state(node: str = "the_dark") -> GameState:
    state = GameState(rng_seed=7)
    state.current_node_id = node
    return state


def test_save_and_load_round_trip(saves_dir):
    save_checkpoint(_state(), "s")
    loaded = load_checkpoint("s", node_ids={"the_dark"})
    assert loaded is not None
    assert loaded.current_node_id == "the_dark"
    assert loaded.rng_seed == 7
    assert [p.name for p in saves_dir.iterdir()] == ["s.json"]


def test_failed_write_keeps_the_previous_save(saves_dir, monkeypatch):
    save_checkpoint(_state("first"), "s")
    before = (saves_dir / "s.json").read_bytes()

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(saves.os, "replace", broken_replace)
    with pytest.raises(OSError):
        save_checkpoint(_state("second"), "s")
    assert (saves_dir / "s.json").read_bytes() == before
    assert [p.name for p in saves_dir.iterdir()] == ["s.json"]


def test_save_goes_through_os_replace(saves_dir, monkeypatch):
    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy(src, dst):
        calls.append((os.fspath(src), os.fspath(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(saves.os, "replace", spy)
    save_checkpoint(_state(), "s")
    assert len(calls) == 1
    assert calls[0][1].endswith("s.json")
    assert calls[0][0].endswith("s.json.tmp")


def test_missing_save_is_none(saves_dir):
    assert load_checkpoint("nothing") is None


def test_damaged_save_raises(saves_dir):
    saves_dir.mkdir()
    (saves_dir / "s.json").write_text('{"session_id": "x", "charac', encoding="utf-8")
    with pytest.raises(CheckpointError, match="cannot be loaded"):
        load_checkpoint("s")


def test_save_with_fields_the_model_no_longer_has_raises(saves_dir):
    saves_dir.mkdir()
    data = json.loads(_state().model_dump_json())
    data["calibration_answers"] = ["yes"]
    (saves_dir / "s.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CheckpointError, match="cannot be loaded"):
        load_checkpoint("s")


def test_save_on_a_node_the_scenario_lacks_raises(saves_dir):
    save_checkpoint(_state("old_node"), "s")
    with pytest.raises(CheckpointError, match="old_node"):
        load_checkpoint("s", node_ids={"the_dark"})
