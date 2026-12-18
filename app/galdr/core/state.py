"""All game state in a single Pydantic model.

Every change in the game world — consequences, flags, inventory — goes
through here. Nothing is mutated directly in raw dicts.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, ConfigDict, PrivateAttr, model_validator


# ---------------------------------------------------------------------------
# Ability scores (D&D 5e-inspired)
# ---------------------------------------------------------------------------

class Ability(str, Enum):
    STRENGTH = "strength"
    DEXTERITY = "dexterity"
    CONSTITUTION = "constitution"
    INTELLIGENCE = "intelligence"
    WISDOM = "wisdom"
    CHARISMA = "charisma"


class CharacterStats(BaseModel):
    """D&D 5e ability scores, capped at 1–20."""
    strength: int = Field(default=10, ge=1, le=20)
    dexterity: int = Field(default=10, ge=1, le=20)
    constitution: int = Field(default=10, ge=1, le=20)
    intelligence: int = Field(default=10, ge=1, le=20)
    wisdom: int = Field(default=10, ge=1, le=20)
    charisma: int = Field(default=10, ge=1, le=20)

    def modifier(self, ability: Ability) -> int:
        """Standard D&D modifier formula: (score - 10) // 2."""
        value = getattr(self, ability.value)
        return (value - 10) // 2


class InventoryItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    description: str = ""
    quantity: int = 1
    properties: dict[str, Any] = Field(default_factory=dict)


class Character(BaseModel):
    """Player character: name, ability scores, hit points and inventory.

    A game's own counters are not kept here: they are the session's
    ``variables``, as the game declares them (``galdr.core.nodes`` names the
    two that format 1 knows).
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str = "Traveler"
    stats: CharacterStats = Field(default_factory=CharacterStats)
    hp: int = Field(default=20, ge=0)
    max_hp: int = 20
    inventory: list[InventoryItem] = Field(default_factory=list)
    # Diegetic stat accumulator: weighted by player actions during the prologue.
    # Crystallized into CharacterStats at the designated crystallization node.
    stat_accumulator: dict[str, float] = Field(default_factory=dict)
    # Set by crystallize_stats; a crystallized character keeps its scores.
    stats_crystallized: bool = False

    def crystallize_stats(self) -> bool:
        """Map accumulated action weights to final CharacterStats via standard array.

        Ranks all six abilities by accumulated weight, then assigns the D&D 5e
        standard array (15, 14, 13, 12, 10, 8) in rank order. Equal weights
        rank by first letter, earlier first, then by the order of ``all_stats``, so
        constitution ranks before charisma. Clears the accumulator.

        Does nothing when the scores are already crystallized, so a second
        crystallization cannot overwrite them from an empty accumulator.

        Returns:
            True if the scores were crystallized now, False if they already were.
        """
        if self.stats_crystallized:
            return False
        import logging
        _log = logging.getLogger(__name__)
        standard = [15, 14, 13, 12, 10, 8]
        all_stats = ["strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"]
        ranked = sorted(all_stats, key=lambda s: (self.stat_accumulator.get(s, 0.0), -ord(s[0])), reverse=True)
        result = {stat: standard[i] for i, stat in enumerate(ranked)}
        _log.info("[CRYSTALLIZE] accumulator=%s -> stats=%s", self.stat_accumulator, result)
        self.stats = CharacterStats(**result)
        self.stat_accumulator = {}
        self.stats_crystallized = True
        return True


# ---------------------------------------------------------------------------
# World state
# ---------------------------------------------------------------------------

class LocationState(BaseModel):
    id: str
    name: str
    visited: bool = False
    visit_count: int = 0


class WorldState(BaseModel):
    locations: dict[str, LocationState] = Field(default_factory=dict)
    time_of_day: str = "morning"
    weather: str = "clear"


# ---------------------------------------------------------------------------
# Dialog history
# ---------------------------------------------------------------------------

class DialogEntry(BaseModel):
    timestamp: datetime = Field(default_factory=datetime.now)
    speaker: str  # "player" | NPC name
    text: str
    node_id: str = ""
    emotion: str = "neutral"


# ---------------------------------------------------------------------------
# Narrative flags — branching logic lives here
# ---------------------------------------------------------------------------

class NarrativeFlags(BaseModel):
    flags: dict[str, Any] = Field(default_factory=dict)

    def set_flag(self, key: str, value: Any) -> None:
        self.flags[key] = value

    def get_flag(self, key: str, default: Any = None) -> Any:
        return self.flags.get(key, default)

    def check(self, key: str, expected: Any) -> bool:
        return self.flags.get(key) == expected


# ---------------------------------------------------------------------------
# Full session state
# ---------------------------------------------------------------------------

class GameState(BaseModel):
    """Complete session state, validated by Pydantic on every mutation.

    Nothing happens in the game without passing through this model —
    that's the point. Invalid state is caught at write time, not read time,
    and the whole thing serialises to JSON at any moment.
    """
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)

    character: Character = Field(default_factory=Character)
    world: WorldState = Field(default_factory=WorldState)

    current_node_id: str = "start"
    # Set when the start signal has entered the first node, so a second start
    # signal only reads the scene instead of running on_enter again.
    started: bool = False
    narrative_flags: NarrativeFlags = Field(default_factory=NarrativeFlags)
    # A game's counters and the flags today's state has no field for, by name
    # such as ``counter.heat``: a package's as the state store writes them,
    # and format 1's two counters.
    variables: dict[str, Any] = Field(default_factory=dict)
    dialog_history: list[DialogEntry] = Field(default_factory=list)

    # GPS — only set when the player is physically on location
    player_lat: float | None = None
    player_lon: float | None = None

    # Player turns the engine has resolved in this session, and in the
    # current node since the player entered it. Dialog lines do not count.
    player_turns: int = Field(default=0, ge=0)
    turns_in_node: int = Field(default=0, ge=0)

    # Dice seed. None means an unseeded RNG (fresh entropy each session).
    rng_seed: int | None = None
    _rng: random.Random | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _counters_off_the_character(cls, data: Any) -> Any:
        """Move the counters an older save keeps on the character into ``variables``.

        Saves written before the counters left the character hold
        ``pressure`` and ``lo_trust`` there; a value already in ``variables``
        wins.
        """
        if not isinstance(data, dict) or not isinstance(data.get("character"), dict):
            return data
        character = dict(data["character"])
        variables = dict(data.get("variables") or {})
        for name in ("pressure", "lo_trust"):
            if name in character:
                variables.setdefault(f"counter.{name}", character.pop(name))
        return {**data, "character": character, "variables": variables}

    @property
    def rng(self) -> random.Random:
        """The session's dice RNG, created from ``rng_seed`` on first use.

        The RNG itself is not serialised. A session reloaded from JSON
        restarts the sequence from ``rng_seed``, so a seeded session is
        reproducible by replaying it from the start.

        Returns:
            The ``random.Random`` instance all rolls for this session use.
        """
        if self._rng is None:
            self._rng = random.Random(self.rng_seed)
        return self._rng

    def record_dialog(self, speaker: str, text: str, node_id: str = "", emotion: str = "neutral"):
        """Append one line to the dialog history. It does not count as a turn."""
        self.dialog_history.append(
            DialogEntry(speaker=speaker, text=text, node_id=node_id, emotion=emotion)
        )
        self.updated_at = datetime.now()

    def visit_location(self, location_id: str, location_name: str = ""):
        if location_id not in self.world.locations:
            self.world.locations[location_id] = LocationState(
                id=location_id, name=location_name or location_id
            )
        loc = self.world.locations[location_id]
        loc.visited = True
        loc.visit_count += 1

    def get_recent_context(self, n: int = 10) -> list[DialogEntry]:
        """Last N dialog entries — fed into LLM context window."""
        return self.dialog_history[-n:]
