"""Graph: the narrative node structure.

A Scenario is a directed graph of NarrativeNode objects. Each node is a
scene — a place, a moment, a confrontation. The player can't leave the
graph; the AI can't invent new locations. Dramatic structure is guaranteed
by topology, not by prompt engineering.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from galdr.core.state import GameState
from galdr.pkg.lang import LANG_ROOT
from galdr.pkg.schemas import Sources
from galdr.rules.rulesets import CLASSIC, load_ruleset


def _classic_ability(name: str | None) -> str | None:
    """An ability name format 1 uses: one ``galdr-classic`` declares."""
    if name is not None and name not in load_ruleset(CLASSIC).abilities:
        raise ValueError(f"{name!r} is not an ability of {CLASSIC}")
    return name


# A key of format 1's stat weights, checked where it stands.
ClassicAbility = Annotated[str, AfterValidator(_classic_ability)]


# ---------------------------------------------------------------------------
# Format 1 counters
# ---------------------------------------------------------------------------

# The two counters format 1 knows by name, with their start, lowest and
# highest values: physiological pressure and the companion's trust. They live
# in the session's ``variables`` as ``counter.<name>``, where a game package
# keeps its declared counters, so the legacy composer reads them the same way
# whether the game was loaded from a scenario file or from a package.
#
# The engine enforces neither the collapse at pressure 10 nor the companion's
# departure at trust 0. The legacy prompt asks the narrator to play the
# collapse (MODELL-09); triggers in a package enforce both from step 7.4.
FORMAT1_COUNTERS: dict[str, tuple[int, int, int]] = {
    "pressure": (0, 0, 10),
    "lo_trust": (3, 0, 5),
}


def format1_counter(state: GameState, name: str) -> int:
    """A format 1 counter's value: the last one written, else its start.

    Args:
        state: The session state.
        name: ``pressure`` or ``lo_trust``.

    Returns:
        The value.
    """
    return state.variables.get(f"counter.{name}", FORMAT1_COUNTERS[name][0])


def _add_to_format1_counter(state: GameState, name: str, amount: int) -> int:
    """Add to a format 1 counter, kept within its bounds, and return the new value."""
    _, low, high = FORMAT1_COUNTERS[name]
    value = max(low, min(high, format1_counter(state, name) + amount))
    state.variables[f"counter.{name}"] = value
    return value


# ---------------------------------------------------------------------------
# Conditions — determine if a transition or action is available
# ---------------------------------------------------------------------------

ConditionType = Literal[
    "flag", "stat", "item", "visited", "turn", "lo_trust", "pressure", "always",
]

class Condition(BaseModel):
    """A condition evaluated against GameState before exposing an action.

    Types (set via the "type" field in JSON):
    - flag:      check a narrative flag    {"type": "flag", "key": "met_elder", "value": true}
    - stat:      check an ability score    {"type": "stat", "ability": "<ability>", "min": 14}
    - item:      check inventory           {"type": "item", "item_name": "nyckel"}
    - visited:   check location history   {"type": "visited", "location": "torget"}
    - turn:      player turns in this node {"type": "turn", "min": 5, "max": 8}
    - lo_trust:  check companion trust     {"type": "lo_trust", "min": 2}
    - pressure:  check current pressure    {"type": "pressure", "max": 6}
    - always:    unconditionally true

    An unknown type fails validation, so a typo in a scenario file raises
    at load time instead of silently making the action available. The same
    holds for ``ability``, which must name an ability of ``galdr-classic``,
    and a ``stat`` condition without one.
    """
    model_config = ConfigDict(extra="forbid")

    type: ConditionType
    key: str = ""
    value: Any = True
    ability: str | None = None
    min: int | None = None
    max: int | None = None
    item_name: str = ""
    location: str = ""

    _ability_is_classic = field_validator("ability")(_classic_ability)

    @model_validator(mode="after")
    def _stat_needs_ability(self) -> Condition:
        if self.type == "stat" and self.ability is None:
            raise ValueError("a condition of type 'stat' needs an ability")
        return self

    def evaluate(self, state: GameState) -> bool:
        match self.type:
            case "flag":
                return state.narrative_flags.check(self.key, self.value)
            case "stat":
                assert self.ability is not None
                stat_val = load_ruleset(CLASSIC).score(state.pc().stats, self.ability)
                if self.min is not None and stat_val < self.min:
                    return False
                if self.max is not None and stat_val > self.max:
                    return False
                return True
            case "item":
                return any(i.name == self.item_name for i in state.pc().inventory)
            case "visited":
                loc = state.world.locations.get(self.location)
                return loc is not None and loc.visited
            case "turn":
                turns = state.turns_in_node
                if self.min is not None and turns < self.min:
                    return False
                if self.max is not None and turns > self.max:
                    return False
                return True
            case "lo_trust":
                trust = format1_counter(state, "lo_trust")
                if self.min is not None and trust < self.min:
                    return False
                if self.max is not None and trust > self.max:
                    return False
                return True
            case "pressure":
                p = format1_counter(state, "pressure")
                if self.min is not None and p < self.min:
                    return False
                if self.max is not None and p > self.max:
                    return False
                return True
            case "always":
                return True
            case _:
                raise ValueError(f"Unhandled condition type: {self.type!r}")


# ---------------------------------------------------------------------------
# Consequences — atomic state mutations triggered by actions
# ---------------------------------------------------------------------------

# What the engine does with input that matched no action (decision 17).
UnmatchedInput = Literal["generate", "listen", "silence"]
# What the narrator's user message holds: today's dice narrative with totals
# and the player's line twice ("legacy"), or the resolved outcome in words.
NarratorInput = Literal["legacy", "outcome"]
# The one language the legacy composer's prompt is written for: it demands
# English and names its game, so no scenario in another language may use it.
LEGACY_LANGUAGE = "en-GB"

ConsequenceType = Literal[
    "set_flag", "add_item", "remove_item", "modify_hp", "modify_pressure",
    "modify_lo_trust", "set_weather", "set_time", "visit_location",
    "crystallize_stats",
]

# What a consequence reports, one kind per template ``effects.<kind>`` in the
# language package.
EffectKind = Literal[
    "flag_set", "item_gained", "item_lost", "hp_gained", "hp_lost",
    "counter_raised", "counter_lowered", "weather_changed", "time_changed",
    "location_visited", "stats_crystallized", "stats_already_crystallized",
    "line_kept", "line_kept_no_speaker", "creature_hp_gained", "creature_hp_lost",
    "attack_hit", "attack_missed", "attack_crit", "condition_gained", "condition_lost",
    "death_save_made", "death_save_failed", "charge_spent", "unharmed", "moved",
    "number_changed", "inspiration_gained", "inspiration_spent",
]


class EffectEvent(BaseModel):
    """A state change as data, rendered into words by the language package.

    Attributes:
        kind: What changed; the template is ``effects.<kind>``.
        slots: The template's values, such as the flag's key and value.
    """
    kind: EffectKind
    slots: dict[str, Any] = Field(default_factory=dict)


class Consequence(BaseModel):
    """A state mutation applied after an action succeeds or fails.

    Types:
    - set_flag:          write a narrative flag
    - add_item:          add to inventory
    - remove_item:       remove from inventory
    - modify_hp:         change HP by amount (positive or negative)
    - modify_pressure:   change physiological pressure 0-10
    - modify_lo_trust:   change companion trust 0-5
    - set_weather:       update world weather string
    - set_time:          update time_of_day string
    - visit_location:    mark a location as visited
    - crystallize_stats: fix ability scores from accumulated stat weights

    An unknown type fails validation, so a typo in a scenario file raises
    at load time instead of silently doing nothing. A ``set_flag`` without a
    ``value`` sets the flag true, as a ``flag`` condition without one checks
    for true.
    """
    model_config = ConfigDict(extra="forbid")

    type: ConsequenceType
    key: str = ""
    value: Any = None
    amount: int = 0
    item_name: str = ""
    item_description: str = ""
    location: str = ""
    location_name: str = ""

    @model_validator(mode="after")
    def _flag_true_by_default(self) -> Consequence:
        if self.type == "set_flag" and "value" not in self.model_fields_set:
            self.value = True
        return self

    def apply(self, state: GameState) -> EffectEvent | None:
        """Apply the consequence and report what changed as a structured event.

        Returns:
            The change as data. The engine renders it with the language
            package's ``effects.<kind>`` template. None for a flag, which has
            no words of its own in format 1.
        """
        match self.type:
            case "set_flag":
                state.narrative_flags.set_flag(self.key, self.value)
                return None
            case "add_item":
                from galdr.core.state import InventoryItem
                state.pc().inventory.append(
                    InventoryItem(name=self.item_name, description=self.item_description)
                )
                return EffectEvent(kind="item_gained", slots={"item": self.item_name})
            case "remove_item":
                state.pc().inventory = [
                    i for i in state.pc().inventory if i.name != self.item_name
                ]
                return EffectEvent(kind="item_lost", slots={"item": self.item_name})
            case "modify_hp":
                state.pc().hp = max(0, min(
                    state.pc().max_hp,
                    state.pc().hp + self.amount,
                ))
                return EffectEvent(
                    kind="hp_gained" if self.amount > 0 else "hp_lost",
                    slots={"amount": abs(self.amount), "now": state.pc().hp},
                )
            case "modify_pressure" | "modify_lo_trust":
                name = self.type.removeprefix("modify_")
                return EffectEvent(
                    kind="counter_raised" if self.amount > 0 else "counter_lowered",
                    slots={"name": name, "now": _add_to_format1_counter(state, name, self.amount)},
                )
            case "set_weather":
                state.world.weather = str(self.value)
                return EffectEvent(kind="weather_changed", slots={"value": str(self.value)})
            case "set_time":
                state.world.time_of_day = str(self.value)
                return EffectEvent(kind="time_changed", slots={"value": str(self.value)})
            case "visit_location":
                state.visit_location(self.location, self.location_name)
                return EffectEvent(
                    kind="location_visited",
                    slots={"location": self.location_name or self.location},
                )
            case "crystallize_stats":
                if state.pc().crystallize_stats():
                    return EffectEvent(kind="stats_crystallized")
                return EffectEvent(kind="stats_already_crystallized")
            case _:
                raise ValueError(f"Unhandled consequence type: {self.type!r}")


# ---------------------------------------------------------------------------
# Actions — what the player can do in a node
# ---------------------------------------------------------------------------

class NodeAction(BaseModel):
    """One player action available in a node."""
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str        # short display text: "Öppna dörren", "Tala med älvan"
    description: str = ""  # longer description fed to the AI as stage direction
    # Lines that name the action exactly, for the matcher only: a line equal
    # to one skips the intent model, and the intent prompt lists them.
    examples: list[str] = Field(default_factory=list)

    # All conditions must pass for this action to appear
    conditions: list[Condition] = Field(default_factory=list)

    # Optional skill check
    skill_check: str | None = None
    dc: int = 10

    # Where does this lead?
    target_node: str = ""   # on success (or when no skill check)
    failure_node: str = ""  # on failure (skill check only)

    consequences: list[Consequence] = Field(default_factory=list)
    failure_consequences: list[Consequence] = Field(default_factory=list)

    # Diegetic character building: accumulated regardless of skill check outcome.
    # The choice reveals the tendency; the dice determine the result.
    stat_weights: dict[ClassicAbility, float] = Field(default_factory=dict)

    _check_is_classic = field_validator("skill_check")(_classic_ability)

    def is_available(self, state: GameState) -> bool:
        return all(c.evaluate(state) for c in self.conditions)


# ---------------------------------------------------------------------------
# Biome context — ambient layer injected into the Director
# ---------------------------------------------------------------------------

class BiomeContext(BaseModel):
    """Environmental atmosphere for a node's location.

    Injected between scenario context and node-specific direction in the
    system prompt. Gives the LLM a sense of place and possible threats
    without prescribing specific events.

    Fields:
    - name:            display name ("Glass Crater Basin")
    - description:     one or two sentences injected verbatim into the prompt
    - pressure_base:   ambient pressure contribution from this environment
    - ambient_tags:    flavor words the narrator can draw from ("dust", "UV")
    - encounter_hints: possible threats/events the narrator can reference
    - lore_hints:      system truths the Director can reveal through narration
    - loot_hints:      functional item categories available in this zone
    """
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    pressure_base: int = 0
    ambient_tags: list[str] = Field(default_factory=list)
    encounter_hints: list[str] = Field(default_factory=list)
    lore_hints: list[str] = Field(default_factory=list)
    loot_hints: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Voice parameters — per-node voice morphing
# ---------------------------------------------------------------------------

class VoiceParams(BaseModel):
    """Voice character and acoustic settings for a node."""
    model_config = ConfigDict(extra="forbid")

    character_name: str = "Narrator"
    pitch_shift: float = 0.0   # -1.0 (deep) to 1.0 (high)
    tempo: float = 1.0          # 0.5 (slow) to 2.0 (fast)
    emotion: str = "neutral"    # neutral, whisper, authoritative, warm, threatening, mysterious
    reverb: float = 0.0         # 0.0 (dry) to 1.0 (heavy echo)
    style: str = "narrator"     # narrator, character, whisper, dramatic


# ---------------------------------------------------------------------------
# Narrative node — the core of node direction
# ---------------------------------------------------------------------------

class NarrativeNode(BaseModel):
    """A single node in the narrative graph.

    Combines the Graph (structure, mechanics, branching) with the Director
    (prompt layers). The author controls what can happen; the AI controls
    how it sounds.
    """
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    description: str  # internal note, never shown to the player

    # Director: instructions to the LLM for this scene
    system_prompt: str = ""    # how the AI should behave here
    opening_text: str = ""     # fixed text shown on node entry
    context_hint: str = ""     # extra context (genre, tone, mood)
    biome: BiomeContext | None = None  # ambient environment layer

    voice: VoiceParams = Field(default_factory=VoiceParams)
    actions: list[NodeAction] = Field(default_factory=list)

    # Auto-transition: skip directly to next node without player input
    auto_next: str | None = None
    auto_delay_seconds: float = 0.0

    # Geofencing (Ekokammaren GPS walk)
    geo_lat: float | None = None
    geo_lon: float | None = None
    # A radius of 0 or less stops the load: the signal would divide by zero.
    geo_radius_meters: float = Field(default=50.0, gt=0)

    entry_conditions: list[Condition] = Field(default_factory=list)
    on_enter: list[Consequence] = Field(default_factory=list)  # run once on every entry

    # Checkpoint — saves GameState to disk on entry (Neural Sync)
    is_checkpoint: bool = False

    # Turn policy overrides; None takes the scenario's setting.
    unmatched_input: UnmatchedInput | None = None
    narrate_outcome_on_entry: bool | None = None

    # Guardrails
    forbidden_topics: list[str] = Field(default_factory=list)
    max_response_length: int = 300  # max words in AI response

    def get_available_actions(self, state: GameState) -> list[NodeAction]:
        return [a for a in self.actions if a.is_available(state)]

    def can_enter(self, state: GameState) -> bool:
        return all(c.evaluate(state) for c in self.entry_conditions)


# ---------------------------------------------------------------------------
# Scenario — a complete story
# ---------------------------------------------------------------------------

class Scenario(BaseModel):
    """A complete scenario: all nodes, start point, end points, global prompt."""
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    description: str
    author: str = ""
    version: str = "1.0"

    nodes: dict[str, NarrativeNode] = Field(default_factory=dict)
    start_node: str = "start"
    end_nodes: list[str] = Field(default_factory=list)

    global_system_prompt: str = ""  # applied to every node as the base layer
    # The engine language package the scenario is played with: every line,
    # prompt text and matcher word the engine itself uses.
    language: str = Field(default="en-GB", pattern=r"^[a-z]{2,3}-[A-Z]{2}$")
    # Texts of the language package this scenario replaces, by dotted key,
    # such as {"engine_lines.resume": "..."}; the engine checks them on start.
    lang_override: dict[str, str] = Field(default_factory=dict)
    # Said for input that matched no action where the policy is "listen".
    # None takes the language package's engine_lines.listen.
    listen_line: str | None = None
    # Said by the voice loop after it saves at a checkpoint. Empty says nothing.
    checkpoint_line: str = ""
    # Turn policy (decision 17): input that matched no action gets a generated
    # reply, the listen line or silence; a roll that leads into a node with
    # opening text is narrated briefly before the opening. Nodes can override.
    unmatched_input: UnmatchedInput = "generate"
    narrate_outcome_on_entry: bool = True
    narrator_input: NarratorInput = "legacy"
    # Spoken in place of a generated sentence a guard stopped, and when the
    # narrator model fails. None takes the language package's
    # engine_lines.fallback; an empty line means the engine says nothing.
    fallback_line: str | None = None
    # Spoken once in a turn when the narrator's first sentence is late, while
    # the player listens live. Empty means the engine waits in silence.
    wait_line: str = ""
    default_voice: VoiceParams = Field(default_factory=VoiceParams)
    # Outside sources the narrator hears about: daylight, weather and the
    # players' position. All are off unless the scenario turns them on.
    sources: Sources = Field(default_factory=Sources)

    @field_validator("language")
    @classmethod
    def _check_language(cls, language: str) -> str:
        """Stop the load when the engine has no language package for the language.

        Args:
            language: The locale, such as ``sv-SE``.

        Returns:
            The locale unchanged.

        Raises:
            ValueError: ``packages/lang/<language>/lang.yaml`` does not exist.
        """
        if not (LANG_ROOT / language / "lang.yaml").is_file():
            raise ValueError(f"there is no engine language package for {language}")
        return language

    @model_validator(mode="after")
    def _check_legacy_language(self) -> Scenario:
        """Stop the load when a scenario outside English would get the legacy prompt.

        The legacy composer is the engine's original prompt, which demands
        English and names its game, so it is only for ``LEGACY_LANGUAGE``.

        Returns:
            The scenario unchanged.

        Raises:
            ValueError: ``narrator_input`` is ``legacy`` and ``language`` is
                another language.
        """
        if self.narrator_input == "legacy" and self.language != LEGACY_LANGUAGE:
            raise ValueError(
                "narrator_input legacy is the engine's original English prompt; "
                f"a {self.language} scenario needs narrator_input: outcome"
            )
        return self

    @model_validator(mode="after")
    def _check_references(self) -> Scenario:
        """Stop the load when the graph points at a node that does not exist.

        Checks ``start_node``, ``end_nodes``, every ``target_node``,
        ``failure_node`` and ``auto_next``, that each node's key is its id, and
        that no node has both actions and ``auto_next``. Every broken reference
        is listed with its node and field.

        Raises:
            ValueError: If any reference is broken.
        """
        errors: list[str] = []
        known = self.nodes
        if self.start_node not in known:
            errors.append(f"start_node: unknown node {self.start_node!r}")
        for end in self.end_nodes:
            if end not in known:
                errors.append(f"end_nodes: unknown node {end!r}")
        for key, node in self.nodes.items():
            where = f"node {key!r}"
            if node.id != key:
                errors.append(f"{where}, field id: {node.id!r} does not match its key")
            if node.auto_next and node.auto_next not in known:
                errors.append(f"{where}, field auto_next: unknown node {node.auto_next!r}")
            if node.actions and node.auto_next:
                errors.append(f"{where}: has both actions and auto_next")
            for action in node.actions:
                for field in ("target_node", "failure_node"):
                    target = getattr(action, field)
                    if target and target not in known:
                        errors.append(
                            f"{where}, action {action.id!r}, field {field}: unknown node {target!r}"
                        )
        if errors:
            raise ValueError("broken references in scenario:\n" + "\n".join(errors))
        return self

    def get_node(self, node_id: str) -> NarrativeNode | None:
        return self.nodes.get(node_id)

    @classmethod
    def load_from_file(cls, path: str | Path) -> "Scenario":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.model_validate(data)

    def save_to_file(self, path: str | Path) -> None:
        path = Path(path)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")
