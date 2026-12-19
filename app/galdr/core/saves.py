"""Checkpoint persistence — Neural Sync save/load."""

from __future__ import annotations

import logging
import os
from collections.abc import Collection
from pathlib import Path

from galdr.core.state import GameState

logger = logging.getLogger(__name__)

_SAVES_DIR = Path(__file__).parent.parent.parent / "saves"


class CheckpointError(Exception):
    """A save file exists but cannot be resumed: it is damaged or out of date."""


def _save_path(scenario_id: str) -> Path:
    return _SAVES_DIR / f"{scenario_id}.json"


def save_checkpoint(state: GameState, scenario_id: str) -> None:
    """Write the session to its save file atomically.

    The state is written to a temporary file next to the save file and then
    moved over it with ``os.replace``, so a crash mid-write leaves the
    previous save intact.

    Args:
        state: The session to save.
        scenario_id: The scenario the save belongs to.
    """
    _SAVES_DIR.mkdir(parents=True, exist_ok=True)
    path = _save_path(scenario_id)
    tmp = path.with_name(path.name + ".tmp")
    try:
        state.capture_rng()
        tmp.write_text(state.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    logger.info("[CHECKPOINT] Saved to %s (node=%s)", path.name, state.current_node_id)


def load_checkpoint(
    scenario_id: str, node_ids: Collection[str] | None = None
) -> GameState | None:
    """Read the session saved for a scenario.

    Args:
        scenario_id: The scenario the save belongs to.
        node_ids: The scenario's node ids. When given, a save standing on a
            node the scenario no longer has is rejected as out of date.

    Returns:
        The saved state, or None when there is no save file.

    Raises:
        CheckpointError: If the file cannot be read, does not match the
            current state model, or stands on an unknown node.
    """
    path = _save_path(scenario_id)
    if not path.exists():
        return None
    try:
        state = GameState.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise CheckpointError(f"save file {path.name} cannot be loaded: {e}") from e
    if node_ids is not None and state.current_node_id not in node_ids:
        raise CheckpointError(
            f"save file {path.name} stands on node {state.current_node_id!r}, "
            "which the scenario does not have"
        )
    logger.info("[CHECKPOINT] Loaded from %s (node=%s)", path.name, state.current_node_id)
    return state


def delete_checkpoint(scenario_id: str) -> None:
    path = _save_path(scenario_id)
    if path.exists():
        path.unlink()
        logger.info("[CHECKPOINT] Deleted %s", path.name)


def checkpoint_exists(scenario_id: str) -> bool:
    return _save_path(scenario_id).exists()
