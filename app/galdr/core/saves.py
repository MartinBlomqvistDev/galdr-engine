"""Checkpoint persistence — Neural Sync save/load."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import unicodedata
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any

from galdr.core.state import Character, GameState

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


# Group saves (decision 34 and 39): the player characters bound to a group,
# not to a scenario, with a common part for the characters and a part per
# package, which names the characters that play in it.
# A group save holds no dialogue history; format 1's scenario save above keeps
# writing its own, as it always has.


def names_a_group(group: str) -> bool:
    """Whether a group can have the name, which names its file: letters, digits, - and _."""
    return re.fullmatch(r"[\w-]+", group_name(group)) is not None


def group_name(group: str) -> str:
    """The one form of a group's name: "Fredag" and "fredag" are the same group.

    Windows and macOS would otherwise give two groups one file.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", group).casefold())


def _group_path(group: str) -> Path:
    if not names_a_group(group):
        raise ValueError(f"a group's name is letters, digits, - and _ only, not {group!r}")
    return _SAVES_DIR / "groups" / f"{group_name(group)}.json"


def _read_group(group: str) -> dict[str, Any]:
    path = _group_path(group)
    if not path.exists():
        return {"party": {}, "packages": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CheckpointError(f"the group save {path.name} cannot be read: {exc}") from exc
    parts = {name: data.get(name) or {} for name in ("party", "packages")} \
        if isinstance(data, dict) else {}
    if not parts or not all(isinstance(part, dict) for part in parts.values()):
        raise CheckpointError(f"the group save {path.name} is not a group's save")
    return parts


def save_group(state: GameState, group: str, package: str,
               waits: dict[str, Any] | None = None) -> None:
    """Write a session into its group's save, atomically.

    The session's characters go into the common part, which every package of
    the group shares; a character of the group who does not play in this
    package stays there as it was. The rest of the session goes into the
    package's part under its id, with the ids of its characters and, from the
    first save there on, the characters as they came to it. The dialogue
    history is left out and stays in memory untouched.

    A package begun anew puts the characters back in the common part as they
    first came to it. Every other package's part then keeps them as they
    were, so that a fight that was broken off there goes on with the same
    wounds.

    Args:
        state: The session.
        group: The group's id.
        package: The package's id.
        waits: A turn whose roll waits (``GaldrEngine.waiting_turn``).

    Raises:
        CheckpointError: The save that is there cannot be read.
        OSError: The save cannot be written.
    """
    data = _read_group(group)
    state.capture_rng()
    session = state.model_dump(mode="json", exclude={"party", "dialog_history"})
    before = data["packages"].get(package, {})
    if before and before.get("session_id") != state.session_id:
        for name, part in data["packages"].items():
            if name != package:
                part.setdefault("party", {actor: data["party"][actor]
                                          for actor in part.get("actors", data["party"])
                                          if actor in data["party"]})
    came = before.get("came")
    if came is None:
        came = {actor: data["party"][actor] for actor in state.party if actor in data["party"]}
    data["party"].update(
        {actor: pc.model_dump(mode="json") for actor, pc in state.party.items()})
    data["packages"][package] = {**session, "actors": list(state.party), "came": came,
                                 **({"waits": waits} if waits is not None else {})}
    path = _group_path(group)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    logger.info("[CHECKPOINT] Saved group %s, package %s", group, package)


def _beside(group: str, why: str) -> Path:
    path = _group_path(group)
    return path.with_name(f"{path.stem}.{why}-{datetime.now():%Y%m%d-%H%M%S}.json")


def keep_group_copy(group: str) -> None:
    """Copy a group save as it stands, before a package it has played is begun anew.

    Args:
        group: The group's id.
    """
    shutil.copy2(_group_path(group), _beside(group, "before"))


def set_group_aside(group: str, package: str) -> None:
    """Give a group save that cannot be read another name, so that a new one can be written.

    A save whose characters can be read, both as they are and as they came
    to the package, is left as it is.

    Args:
        group: The group's id.
        package: The package that is begun anew.
    """
    try:
        group_party(group)
        group_party(group, package)
    except CheckpointError:
        path, aside = _group_path(group), _beside(group, "unread")
        os.replace(path, aside)
        logger.warning("[CHECKPOINT] Kept the unreadable %s as %s", path.name, aside.name)


def group_party(group: str, package: str | None = None) -> dict[str, Character]:
    """A group's player characters, for a new session in a package.

    Args:
        group: The group's id.
        package: The package's id. In one the group has saved in before, the
            characters are as they first came to it.

    Returns:
        Each character by actor id as last saved; none when the group has no save.

    Raises:
        CheckpointError: The save cannot be read or is out of date.
    """
    try:
        data = _read_group(group)
        came = data["packages"].get(package, {}).get("came")
        return {actor: Character.model_validate(pc)
                for actor, pc in (data["party"] if came is None else came).items()}
    except ValueError as exc:
        raise CheckpointError(f"the group save of {group} cannot be read: {exc}") from exc


def load_group(group: str, package: str) -> GameState | None:
    """A group's session in one package, with its shared characters and an empty history.

    The session holds the characters that play in the package, as the group
    last saved them; a part saved before it named them gets the whole group.

    Args:
        group: The group's id.
        package: The package's id.

    Returns:
        The session, or None when the group has not saved in the package.

    Raises:
        CheckpointError: The save cannot be read or is out of date.
    """
    data = _read_group(group)
    part = data["packages"].get(package)
    if part is None:
        return None
    part = dict(part)
    actors = part.pop("actors", list(data["party"]))
    part.pop("came", None)
    part.pop("waits", None)
    shared = {**data["party"], **part.pop("party", {})}
    try:
        party = {actor: shared[actor] for actor in actors}
        state = GameState.model_validate({**part, "party": party})
    except (KeyError, ValueError) as exc:
        raise CheckpointError(f"the group save of {group} cannot be resumed: {exc}") from exc
    state.dialog_history = []
    return state


def saved_part(group: str, package: str) -> dict[str, Any] | None:
    """A package's last saved part of a group's save, for another package that reads it."""
    return _read_group(group)["packages"].get(package)
