"""All game state in a single Pydantic model.

Every change in the game world — consequences, flags, inventory — goes
through here. Nothing is mutated directly in raw dicts.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

if TYPE_CHECKING:
    from galdr.rules.rulesets import Ruleset

# The actor id of the one player character of a game without ``party.yaml``,
# format 1 included.
PARTY_OF_ONE = "pc"


class InventoryItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    description: str = ""
    quantity: int = 1
    properties: dict[str, Any] = Field(default_factory=dict)


class Character(BaseModel):
    """Player character: name, ability scores, hit points and inventory.

    The abilities, their scores' bounds and how weights crystallize into
    scores come from the ruleset (``galdr.rules.rulesets``); ``stats`` holds
    the scores by ability, and an ability without one has the ruleset's
    default.

    A game's own counters are not kept here: they are the session's
    ``variables``, as the game declares them (``galdr.core.nodes`` names the
    two that format 1 knows).
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str = "Traveler"
    stats: dict[str, int] = Field(default_factory=dict)
    hp: int = Field(default=20, ge=0)
    max_hp: int = 20
    inventory: list[InventoryItem] = Field(default_factory=list)
    # Diegetic stat accumulator: weighted by player actions during the prologue.
    # Crystallized into ``stats`` at the designated crystallization node.
    stat_accumulator: dict[str, float] = Field(default_factory=dict)
    # Set by crystallize_stats; a crystallized character keeps its scores.
    stats_crystallized: bool = False
    # The ruleset's conditions that outlast an encounter, and the charges left
    # in each device that has been used, by item id.
    conditions: list[str] = Field(default_factory=list)
    charges: dict[str, int] = Field(default_factory=dict)
    # Of the game's own numbers those that outlast an encounter and have changed.
    numbers: dict[str, int] = Field(default_factory=dict)
    # Of the ruleset's yes or no fields those a rule has set.
    marks: dict[str, bool] = Field(default_factory=dict)
    # None in a save from before levels, and for the party of one: party.yaml's level then.
    level: int | None = None

    def crystallize_stats(self, ruleset: Ruleset | None = None) -> bool:
        """Fix the ability scores from the accumulated weights, once.

        The ruleset ranks the abilities by weight and gives them its creation
        array (``Ruleset.crystallize``); format 1 plays under ``galdr-classic``.
        Clears the accumulator. Does nothing when the scores are already
        crystallized, so a second crystallization cannot overwrite them from
        an empty accumulator.

        Args:
            ruleset: The game's ruleset; ``galdr-classic`` when None.

        Returns:
            True if the scores were crystallized now, False if they already were.
        """
        if self.stats_crystallized:
            return False
        import logging

        from galdr.rules.rulesets import CLASSIC, load_ruleset
        ruleset = ruleset or load_ruleset(CLASSIC)
        result = ruleset.crystallize(self.stat_accumulator)
        logging.getLogger(__name__).info(
            "[CRYSTALLIZE] accumulator=%s -> stats=%s", self.stat_accumulator, result,
        )
        self.stats = result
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
    # The visits as the game counts them: a package's ``besok_`` counter
    # writes here too, so one entry may count twice.
    visit_count: int = 0
    # How many times the scene has been told: entered, and not left at once by a
    # trigger. A package's scene reads its written opening the first time.
    entries: int = 0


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
    seat: str = ""  # who said a player's line, for a table with several players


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
# An encounter being played
# ---------------------------------------------------------------------------

class HeldCondition(BaseModel):
    """A condition someone has been given (``galdr.rules.conditions``)."""
    id: str
    levels: int = Field(default=1, ge=0)
    # It ends by itself at the start or the end of a turn of the actor in
    # ``of``; ``skip`` lets the turn it was given in pass first.
    until: Literal["turn_start", "turn_end"] | None = None
    of: str = ""
    skip: bool = False
    # The actor it comes from, when the ruleset asks who that is.
    source: str = ""


class StandingOrder(BaseModel):
    """What a player has said that their character does at a moment to come."""
    moment: str
    # Who sets it off; empty for whoever does.
    who: str = ""
    action: str
    # What the action's other slots hold.
    slots: dict[str, str] = Field(default_factory=dict)


class CombatantState(BaseModel):
    """Someone in an encounter, as long as it lasts.

    The hit points of a player character and of a cast member are kept with
    them, since they last; only a creature that stands in the encounter alone
    has its own here, and its stat block. So it is with the conditions that
    outlast an encounter; every other one is here.
    """
    side: str
    initiative: int | None = None
    block: str | None = None
    hp: int | None = Field(default=None, ge=0)
    conditions: list[HeldCondition] = Field(default_factory=list)
    # Death saves made and failed.
    death_s: int = Field(default=0, ge=0)
    death_f: int = Field(default=0, ge=0)
    # What is left to spend this turn, by the names of the ruleset's budget.
    budget: dict[str, int] = Field(default_factory=dict)
    # The game's own numbers that have changed; the others are as they began.
    numbers: dict[str, int] = Field(default_factory=dict)
    # Where it stands; None in an encounter without zones.
    zone: str | None = None
    order: StandingOrder | None = None


class EncounterState(BaseModel):
    """Where an encounter stands (``galdr.story.runner``)."""
    id: str
    # The state of the mode that waits, and the player character it waits for.
    at: str = ""
    seat: str = ""
    round: int = Field(default=1, ge=1)
    # The combatants in the order they act, and whose turn it is.
    order: list[str] = Field(default_factory=list)
    turn: int = Field(default=0, ge=0)
    # By actor id, in listing order: the player characters, then the encounter's.
    combatants: dict[str, CombatantState] = Field(default_factory=dict)
    # The sides that were taken by surprise as it began.
    surprised: list[str] = Field(default_factory=list)
    # Who is in melee with whom (``galdr.rules.spatial``), each pair once, by id.
    engaged: list[tuple[str, str]] = Field(default_factory=list)
    # The triggers of the turn that began it, when a trigger did; None after an
    # action. The encounter is a part of that turn, so they do not fire again.
    fired: list[str] | None = None
    # How many times a stat block's written lines for an outcome have been
    # used, by ``<stat block>.<outcome>``: which of several comes next.
    lines_said: dict[str, int] = Field(default_factory=dict)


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
    # The version of the game package the session was started in; empty in format 1
    # and in a save from before a package's version was kept.
    game_version: str = ""

    # The player characters by actor id: a package's from ``party.yaml``,
    # else one, ``PARTY_OF_ONE``; ``galdr.rules.actors`` builds them.
    party: dict[str, Character] = Field(default_factory=lambda: {PARTY_OF_ONE: Character()})
    # Those of them whose player is away for the evening: they come along, and a
    # tactics table plays them in an encounter (decision 29).
    away: list[str] = Field(default_factory=list)
    world: WorldState = Field(default_factory=WorldState)

    # The evening a package's group is on, and the one that waits for the next time it plays,
    # once this one is over, by id from ``game.yaml: evenings``. Empty in a game without
    # evenings, and in a save from before they were kept.
    evening: str = ""
    next_evening: str = ""

    current_node_id: str = "start"
    # Set when the start signal has entered the first node, so a second start
    # signal only reads the scene instead of running on_enter again. A new evening has none yet.
    started: bool = False
    # The keys of the triggers with ``once`` that have fired, for the whole
    # save (``galdr.story.triggers.trigger_key``).
    fired_triggers: list[str] = Field(default_factory=list)
    # The room a package's group is in, and the one it came from: where
    # "gå tillbaka" leads (decision 38).
    room: str | None = None
    previous_room: str | None = None
    narrative_flags: NarrativeFlags = Field(default_factory=NarrativeFlags)
    # A game's counters and the flags today's state has no field for, by name
    # such as ``counter.heat``: a package's as the state store writes them,
    # and format 1's two counters.
    variables: dict[str, Any] = Field(default_factory=dict)
    # The encounter being played, and the hit points of each cast member whose
    # hit points anything has changed (decisions 40 and 41).
    mode: EncounterState | None = None
    cast_hp: dict[str, int] = Field(default_factory=dict)
    cast_conditions: dict[str, list[str]] = Field(default_factory=dict)
    dialog_history: list[DialogEntry] = Field(default_factory=list)

    # GPS — only set when the player is physically on location
    player_lat: float | None = None
    player_lon: float | None = None

    # Player turns the engine has resolved in this session, and in the
    # current node since the player entered it. Dialog lines do not count.
    player_turns: int = Field(default=0, ge=0)
    turns_in_node: int = Field(default=0, ge=0)

    # Dice seed. None means an unseeded RNG (fresh entropy each session); a
    # keyed session gets a seed at its first draw.
    rng_seed: int | None = None
    # The key index of the next draw (``galdr.rules.rng``): the dice drawn so far.
    draw_index: int = Field(default=0, ge=0)
    # The stream generator's state when the session was saved, so a resumed
    # stream session goes on instead of rolling its first dice again.
    rng_state: list[int] | None = None
    _rng: random.Random | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _counters_off_the_character(cls, data: Any) -> Any:
        """Read an older save, which kept one character.

        Saves written before the party held the character as ``character``;
        it becomes the party's one player character. Saves written before
        the counters left the character hold ``pressure`` and ``lo_trust``
        there; a value already in ``variables`` wins.
        """
        if not isinstance(data, dict) or not isinstance(data.get("character"), dict):
            return data
        data = dict(data)
        character = dict(data.pop("character"))
        variables = dict(data.get("variables") or {})
        for name in ("pressure", "lo_trust"):
            if name in character:
                variables.setdefault(f"counter.{name}", character.pop(name))
        data.setdefault("party", {PARTY_OF_ONE: character})
        return {**data, "variables": variables}

    @property
    def seated(self) -> list[str]:
        """The player characters who have a player this evening, by id."""
        return [actor for actor in self.party if actor not in self.away]

    def pc(self, actor: str | None = None) -> Character:
        """A player character: the one an actor id names, else the party's only one.

        Args:
            actor: The actor id; None for a party of one.

        Returns:
            The character.

        Raises:
            KeyError: No player character has that id, or no id was given
                and the party has more than one.
        """
        if actor is not None:
            return self.party[actor]
        if len(self.party) != 1:
            raise KeyError(f"a party of {len(self.party)} needs an actor id")
        return next(iter(self.party.values()))

    @property
    def rng(self) -> random.Random:
        """The session's stream generator, created on first use.

        It starts from ``rng_state`` when a save holds one, else from
        ``rng_seed``. ``capture_rng`` writes the state before a save.

        Returns:
            The ``random.Random`` instance a stream session draws from.
        """
        if self._rng is None:
            self._rng = random.Random(self.rng_seed)
            if self.rng_state is not None:
                version, *internal = self.rng_state
                self._rng.setstate((version, tuple(internal), None))
        return self._rng

    def capture_rng(self) -> None:
        """Keep the stream generator's state in ``rng_state``, for a save."""
        if self._rng is not None:
            version, internal, _ = self._rng.getstate()
            self.rng_state = [version, *internal]

    def record_dialog(self, speaker: str, text: str, node_id: str = "", emotion: str = "neutral",
                      seat: str = ""):
        """Append one line to the dialog history. It does not count as a turn."""
        self.dialog_history.append(
            DialogEntry(speaker=speaker, text=text, node_id=node_id, emotion=emotion, seat=seat)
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
