"""``galdr migrate``: a format 1 scenario JSON becomes a game package folder.

The migration takes the format 1 types the two format 1 games use: the
conditions ``flag`` and ``lo_trust``, and the consequences ``set_flag``,
``set_time``, ``visit_location``, ``modify_pressure``, ``modify_lo_trust``,
``add_item``, ``crystallize_stats`` and ``modify_hp``. Every other type, and
every field the package format has no place for, stops the migration with a
message that names the node, the action and the type. Nothing is dropped
without a word.

Where each format 1 field goes:

- ``id``, ``title``, ``version``, ``language``, ``sources`` and
  ``narrator_input`` go to ``game.yaml``; ``global_system_prompt`` is
  ``direction.identity``, word for word; ``description`` and ``author``
  become comments; every node lies in one evening folder;
- ``lang_override``, ``listen_line`` and ``fallback_line`` are overrides in
  ``lang/<locale>.yaml``; ``checkpoint_line`` is the ``line`` of each
  checkpoint's ``save``;
- each distinct node voice is a voice in ``voices.yaml`` and each speaking
  character a cast member, ``narrator`` for ``default_voice``; a scene's
  ``voices`` gives the member the node's own voice;
- a node's ``title``, ``max_response_length`` (``max_words``, written when it
  is not the format 1 default 300, which is the game's ``limits.max_words``),
  ``forbidden_topics``, ``opening_text`` (one segment), ``unmatched_input``,
  ``narrate_outcome_on_entry``, ``entry_conditions`` (``enter_when``),
  ``on_enter``, ``auto_next`` with ``auto_delay_seconds`` (``route``) and
  ``is_checkpoint`` (a ``save`` in ``on_enter``) go to its scene, and its
  ``description`` becomes a comment;
- ``system_prompt`` is the scene's ``direction``. In a game with
  ``narrator_input: outcome`` the direction also holds ``context_hint`` and
  the biome as text: its name and description, the ambient tags, the
  threats and the lore and loot hints, so the hints reach the prompt. A
  biome's ``pressure_base`` was printed as baked into the state and never
  was, so it stops the migration there. In a game with
  ``narrator_input: legacy`` the frozen prompt renders ``context_hint`` and
  the biome apart from the direction, so they go to the scene's ``legacy``
  block, ``pressure_base`` included. That prompt never rendered the lore
  and loot hints, so they stop the migration unless the dramatist chooses
  to keep them as comments in the scene file;
- an action's ``label`` and ``examples`` stay, ``description`` is its
  ``narration``; ``conditions`` are ``available_when``;
  ``skill_check`` and ``dc`` are a ``check`` under ``galdr-classic``;
  ``target_node``, ``failure_node``, ``consequences`` and
  ``failure_consequences`` are the outcome groups ``success`` and
  ``failure``, or ``do`` without a check;
- ``stat_weights`` become ``add`` on the declared counters
  ``counter.vikt_<ability>``, in tenths (0.3 is 3), in both outcome groups,
  since a weight counts whatever the roll;
- ``geo_lat``, ``geo_lon`` and ``geo_radius_meters``, and a non-empty
  ``wait_line``, stop the migration: neither game uses them.

The declared state holds what the consequences and conditions use: the
flags, with ``bool`` for true and false and ``enum`` for text (whose first
value ``unset`` is the default, since a format 1 flag starts without a
value), ``flag.time_of_day`` for ``set_time``, the counters ``pressure`` and
``lo_trust`` with today's bounds, the ability weights and a counter
``counter.besok_<location>`` per visited location, whose ``label`` is the
format 1 ``location_name``. A location given two names stops the migration.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml

from galdr.core.nodes import (
    FORMAT1_COUNTERS,
    Condition,
    Consequence,
    NarrativeNode,
    NodeAction,
    Scenario,
    VoiceParams,
)
from galdr.pkg.game import RULESET, START_TIME
from galdr.pkg.loader import PackageError, PackageIssue
from galdr.pkg.schemas import ID_PATTERN
from galdr.rules.store import (
    TIME_FLAG,
    VISIT_PREFIX,
    WEIGHT_PREFIX,
    WEIGHT_SCALE,
)

# The format 1 types this migration takes; the two format 1 games use exactly these.
CONDITION_TYPES: tuple[str, ...] = ("flag", "lo_trust")
CONSEQUENCE_TYPES: tuple[str, ...] = (
    "set_flag", "set_time", "visit_location", "modify_pressure", "modify_lo_trust",
    "add_item", "crystallize_stats", "modify_hp",
)
# The word cap a format 1 node has when it writes none.
V1_MAX_WORDS = 300
# The value of a migrated enum flag before anything sets it.
UNSET = "unset"
CHECKPOINT_SLOT = "checkpoint"
# The highest value of a counter that only grows: ability weights and visits.
COUNTER_MAX = 100000

_UNMATCHED = {"generate": "respond_in_direction", "listen": "listen", "silence": "silence"}
_NARRATE_FIRST = {True: "narrate_then_opening", False: "opening_only"}


class _Dumper(yaml.SafeDumper):
    """Safe YAML without anchors, with multi-line text as a literal block."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value.strip("\n") else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


def _small(values: list[Any]) -> bool:
    """True when a collection fits on one line: a few short scalars."""
    if any(isinstance(v, (dict, list)) for v in values):
        return False
    return sum(len(str(v)) + 2 for v in values) <= 60


def _mapping(dumper: yaml.SafeDumper, value: dict[str, Any]) -> yaml.MappingNode:
    flow = _small([*value.keys(), *value.values()])
    return dumper.represent_mapping("tag:yaml.org,2002:map", value, flow_style=flow)


def _sequence(dumper: yaml.SafeDumper, value: list[Any]) -> yaml.SequenceNode:
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=_small(value))


_Dumper.add_representer(str, _text)
_Dumper.add_representer(dict, _mapping)
_Dumper.add_representer(list, _sequence)


def _yaml(data: dict[str, Any], comments: list[str] | None = None) -> str:
    """One package file: comment lines, then the data, short collections on one line."""
    body = yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=100)
    head = "".join(f"# {line}".rstrip() + "\n" for line in comments or [])
    return head + body


def _comment_lines(label: str, text: str) -> list[str]:
    """A text as comment lines under a label, wrapped at about 90 characters."""
    lines = [label]
    for paragraph in text.splitlines() or [""]:
        words, line = paragraph.split(), ""
        for word in words:
            if line and len(line) + 1 + len(word) > 88:
                lines.append(f"  {line}")
                line = word
            else:
                line = f"{line} {word}" if line else word
        lines.append(f"  {line}")
    return lines


def _slug(name: str) -> str:
    """An id for a character's name: ASCII, lower case, ``_`` between words."""
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_.lower()).strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"c_{slug}" if slug else "c"
    return slug


def _join(*parts: str) -> str:
    """The non-empty parts, one per line, without leading or trailing newlines."""
    return "\n".join(part.strip("\n") for part in parts if part.strip())


def _voice_key(voice: VoiceParams) -> tuple[float, float, float, str, str]:
    return (voice.tempo, voice.pitch_shift, voice.reverb, voice.emotion, voice.style)


def _voice_data(voice: VoiceParams) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if voice.tempo != 1.0:
        data["tempo"] = voice.tempo
    if voice.pitch_shift != 0.0:
        data["pitch"] = voice.pitch_shift
    if voice.reverb != 0.0:
        data["reverb"] = voice.reverb
    if voice.emotion != "neutral":
        data["emotion"] = voice.emotion
    if voice.style != "narrator":
        data["style"] = voice.style
    return data


class _Migration:
    """One format 1 scenario on its way to a package; every problem is collected."""

    def __init__(self, scenario: Scenario, file: str, evening: str, keep_hints: bool) -> None:
        self.scenario = scenario
        self.file = file
        self.evening = evening
        self.keep_hints = keep_hints
        self.issues: list[PackageIssue] = []
        self.flags: dict[str, list[Any]] = {}
        self.times: list[str] = []
        self.counters: dict[str, str] = {}
        self.weights: list[str] = []
        self.visits: dict[str, str] = {}
        self.cast: dict[str, dict[str, Any]] = {}
        self.cast_names: dict[str, str] = {}
        self.voices: dict[str, dict[str, Any]] = {}
        self.voice_ids: dict[tuple[float, float, float, str, str], str] = {}
        self.own_voice: dict[str, str] = {}

    def stop(self, where: str, message: str) -> None:
        self.issues.append(
            PackageIssue(code="err.migrate", file=self.file, message=f"{where}: {message}")
        )

    def _id(self, where: str, value: str) -> str:
        if re.fullmatch(ID_PATTERN, value) is None:
            self.stop(where, f"'{value}' is not an id (a-z, 0-9 and _, starting with a letter)")
        return value

    # ----- cast and voices -----

    def _voice_id(self, member: str, voice: VoiceParams) -> str:
        key = _voice_key(voice)
        if key in self.voice_ids:
            return self.voice_ids[key]
        voice_id, n = member, 1
        while voice_id in self.voices:
            n += 1
            voice_id = f"{member}_{n}"
        self.voices[voice_id] = {**_voice_data(voice), "bind": {"mock": {"voice": voice_id}}}
        self.voice_ids[key] = voice_id
        return voice_id

    def _member(self, voice: VoiceParams) -> str:
        """The cast member who speaks with a voice; created on first sight."""
        name = voice.character_name
        if name in self.cast_names:
            return self.cast_names[name]
        member, n = _slug(name), 1
        while f"{member}{'' if n == 1 else f'_{n}'}" in self.cast:
            n += 1
        member = member if n == 1 else f"{member}_{n}"
        self.cast_names[name] = member
        self.own_voice[member] = self._voice_id(member, voice)
        self.cast[member] = {"name": name, "voice": self.own_voice[member]}
        return member

    # ----- conditions and effects -----

    def _flag_value(self, where: str, key: str, value: Any) -> None:
        if isinstance(value, bool) or (isinstance(value, str) and re.fullmatch(ID_PATTERN, value)):
            self.flags.setdefault(key, []).append(value)
        else:
            self.stop(where, f"the flag {key} takes true, false or an id, not {value!r}")

    def _clause(self, where: str, condition: Condition) -> list[str]:
        if condition.type not in CONDITION_TYPES:
            self.stop(where, f"the condition type {condition.type} is not migrated; "
                      f"galdr migrate takes {', '.join(CONDITION_TYPES)}")
            return []
        if condition.type == "flag":
            key = self._id(where, condition.key)
            self._flag_value(where, key, condition.value)
            if condition.value is True:
                return [f"flag.{key}"]
            if condition.value is False:
                return [f"not flag.{key}"]
            return [f"flag.{key} == '{condition.value}'"]
        self.counters["lo_trust"] = "lo_trust"
        clauses = []
        if condition.min is not None:
            clauses.append(f"counter.lo_trust >= {condition.min}")
        if condition.max is not None:
            clauses.append(f"counter.lo_trust <= {condition.max}")
        return clauses

    def _expression(self, where: str, conditions: list[Condition]) -> str | None:
        clauses = [clause for c in conditions for clause in self._clause(where, c)]
        return " and ".join(clauses) or None

    def _effect(self, where: str, consequence: Consequence) -> dict[str, Any] | None:
        kind = consequence.type
        if kind not in CONSEQUENCE_TYPES:
            self.stop(where, f"the consequence type {kind} is not migrated; "
                      f"galdr migrate takes {', '.join(CONSEQUENCE_TYPES)}")
            return None
        match kind:
            case "set_flag":
                key = self._id(where, consequence.key)
                if key == TIME_FLAG:
                    self.stop(where, f"the flag {TIME_FLAG} is the world's time in a package")
                self._flag_value(where, key, consequence.value)
                return {"set": {f"flag.{key}": consequence.value}}
            case "set_time":
                value = str(consequence.value)
                self._id(where, value)
                if value not in self.times:
                    self.times.append(value)
                return {"set": {f"flag.{TIME_FLAG}": value}}
            case "visit_location":
                location = self._id(where, consequence.location)
                name = self.visits.setdefault(location, consequence.location_name)
                if name != consequence.location_name:
                    self.stop(where, f"the location {location} is named both '{name}' and "
                              f"'{consequence.location_name}'; a package gives a place one label")
                return {"add": {f"counter.{VISIT_PREFIX}{location}": 1}}
            case "modify_pressure" | "modify_lo_trust":
                name = kind.removeprefix("modify_")
                self.counters[name] = name
                return {"add": {f"counter.{name}": consequence.amount}}
            case "add_item":
                item: dict[str, Any] = {"name": consequence.item_name}
                if consequence.item_description:
                    item["description"] = consequence.item_description
                return {"grant": item}
            case "crystallize_stats":
                return {"crystallize": {}}
            case _:
                if consequence.amount == 0:
                    self.stop(where, "modify_hp with amount 0 changes nothing")
                    return None
                name = "heal" if consequence.amount > 0 else "damage"
                return {name: {"amount": abs(consequence.amount)}}

    def _effects(self, where: str, consequences: list[Consequence]) -> list[dict[str, Any]]:
        return [e for c in consequences if (e := self._effect(where, c)) is not None]

    def _weights(self, where: str, action: NodeAction) -> list[dict[str, Any]]:
        effects = []
        for ability, weight in action.stat_weights.items():
            tenths = round(weight * WEIGHT_SCALE)
            if abs(weight * WEIGHT_SCALE - tenths) > 1e-9:
                self.stop(where, f"the weight {weight} for {ability.value} is not whole tenths")
                continue
            name = f"{WEIGHT_PREFIX}{ability.value}"
            if name not in self.weights:
                self.weights.append(name)
            effects.append({"add": {f"counter.{name}": tenths}})
        return effects

    def _goto(self, node: NarrativeNode, target: str) -> list[dict[str, Any]]:
        """A move to ``target``; none for no target or the node itself, which stays."""
        if not target or target == node.id:
            return []
        return [{"goto": target}]

    def _action(self, node: NarrativeNode, action: NodeAction) -> dict[str, Any]:
        where = f"node '{node.id}', action '{action.id}'"
        data: dict[str, Any] = {"id": self._id(where, action.id), "label": action.label}
        if action.examples:
            data["examples"] = list(action.examples)
        if action.description:
            data["narration"] = action.description
        available = self._expression(where, action.conditions)
        if available is not None:
            data["available_when"] = available
        weights = self._weights(where, action)
        success = self._effects(where, action.consequences) + weights
        if action.skill_check is None:
            data["do"] = success + self._goto(node, action.target_node)
            return data
        failure = self._effects(where, action.failure_consequences) + weights
        data["check"] = {"use": "skill_check", "ability": action.skill_check.value, "dc": action.dc}
        data["outcomes"] = {
            "success": success + self._goto(node, action.target_node),
            "failure": failure + self._goto(node, action.failure_node),
        }
        return data

    # ----- scenes -----

    def _direction(self, node: NarrativeNode, where: str) -> tuple[str, dict[str, Any] | None]:
        """The scene's direction, and its legacy block in a game with the legacy composer."""
        biome = node.biome
        hints = [*biome.lore_hints, *biome.loot_hints] if biome else []
        if self.scenario.narrator_input == "legacy":
            if hints and not self.keep_hints:
                self.stop(where, "the biome's lore_hints and loot_hints never reached the legacy "
                          "prompt and cannot reach it now without changing it; keep them as "
                          "comments in the scene file, or move them into system_prompt first")
            legacy: dict[str, Any] = {}
            if node.context_hint:
                legacy["tone"] = node.context_hint
            if biome is not None:
                legacy["biome"] = {
                    "name": biome.name,
                    "description": biome.description,
                    **({"ambient_tags": list(biome.ambient_tags)} if biome.ambient_tags else {}),
                    **(
                        {"encounter_hints": list(biome.encounter_hints)}
                        if biome.encounter_hints else {}
                    ),
                    **({"pressure_base": biome.pressure_base} if biome.pressure_base else {}),
                }
            return node.system_prompt, legacy or None
        if biome is None:
            return _join(node.system_prompt, node.context_hint), None
        if biome.pressure_base:
            self.stop(where, f"the biome's pressure_base {biome.pressure_base} was printed as "
                      "baked into the state and never was; remove it, or add the pressure "
                      "in on_enter with modify_pressure")
        return _join(
            node.system_prompt,
            node.context_hint,
            biome.name,
            biome.description,
            ", ".join(biome.ambient_tags),
            ", ".join(biome.encounter_hints),
            *hints,
        ), None

    def _scene(self, node: NarrativeNode) -> str:
        where = f"node '{node.id}'"
        scenario = self.scenario
        fields = node.model_fields_set
        if {"geo_lat", "geo_lon", "geo_radius_meters"} & fields:
            self.stop(where, "geo_lat, geo_lon and geo_radius_meters are not migrated; "
                      "neither format 1 game uses them")
        member = self._member(node.voice)
        voice_id = self._voice_id(member, node.voice)
        direction, legacy = self._direction(node, where)
        data: dict[str, Any] = {
            "schema": "galdr/scene@2",
            "id": self._id(where, node.id),
            "title": node.title,
        }
        if node.id in scenario.end_nodes:
            data["end"] = True
        data["present"] = [member]
        if voice_id != self.own_voice[member]:
            data["voices"] = {member: voice_id}
        if node.max_response_length != V1_MAX_WORDS:
            data["max_words"] = node.max_response_length
        if direction:
            data["direction"] = direction
        if legacy is not None:
            data["legacy"] = legacy
        if node.opening_text:
            data["opening"] = [{member: node.opening_text}]
        if node.forbidden_topics:
            data["forbidden_topics"] = list(node.forbidden_topics)
        enter_when = self._expression(f"{where}, entry_conditions", node.entry_conditions)
        if enter_when is not None:
            data["enter_when"] = enter_when
        if node.unmatched_input is not None:
            data["unmatched_input"] = _UNMATCHED[node.unmatched_input]
        if node.narrate_outcome_on_entry is not None:
            data["outcome_on_scripted_entry"] = _NARRATE_FIRST[node.narrate_outcome_on_entry]
        if node.actions:
            data["actions"] = [self._action(node, action) for action in node.actions]
        if node.auto_next:
            route: dict[str, Any] = {"goto": node.auto_next}
            if node.auto_delay_seconds:
                route["pause"] = node.auto_delay_seconds
            data["route"] = route
        on_enter = self._effects(f"{where}, on_enter", node.on_enter)
        if node.is_checkpoint:
            save: dict[str, Any] = {"slot": CHECKPOINT_SLOT}
            if scenario.checkpoint_line:
                save["line"] = scenario.checkpoint_line
            on_enter.append({"save": save})
        if on_enter:
            data["on_enter"] = on_enter
        comments = _comment_lines("Format 1 description, not read by the engine:", node.description)
        if node.biome is not None and self.keep_hints and self.scenario.narrator_input == "legacy":
            for label, hints in (("lore_hints", node.biome.lore_hints),
                                 ("loot_hints", node.biome.loot_hints)):
                for hint in hints:
                    comments += _comment_lines(f"{label}, kept as a comment and never read:", hint)
        return _yaml(data, comments)

    # ----- the package -----

    def _state(self) -> str:
        lines = ["schema: galdr/state@2"]
        counters: list[str] = []
        for name in ("pressure", "lo_trust"):
            if name in self.counters:
                start, low, high = FORMAT1_COUNTERS[name]
                counters.append(f"  {name}: {{start: {start}, min: {low}, max: {high}}}")
        for name in self.weights:
            counters.append(f"  {name}: {{start: 0, min: 0, max: {COUNTER_MAX}}}")
        for location, title in self.visits.items():
            label = f", label: {json.dumps(title, ensure_ascii=False)}" if title else ""
            counters.append(
                f"  {VISIT_PREFIX}{location}: {{start: 0, min: 0, max: {COUNTER_MAX}{label}}}"
            )
        if counters:
            lines += ["counters:", *counters]
        flags: list[str] = []
        for key, values in self.flags.items():
            if all(isinstance(v, bool) for v in values):
                flags.append(f"  {key}: {{type: bool, default: false}}")
            elif all(isinstance(v, str) for v in values):
                seen = [UNSET, *dict.fromkeys(values)]
                if values.count(UNSET):
                    self.stop(f"flag '{key}'", f"the value {UNSET} is the start of a migrated flag")
                flags.append(
                    f"  {key}: {{type: enum, values: [{', '.join(seen)}], default: {UNSET}}}"
                )
            else:
                self.stop(f"flag '{key}'", "is set to both true or false and text")
        if self.times:
            values = [START_TIME, *(t for t in self.times if t != START_TIME)]
            times = ", ".join(values)
            flags.append(f"  {TIME_FLAG}: {{type: enum, values: [{times}], default: {START_TIME}}}")
        if flags:
            lines += ["flags:", *flags]
        lines += [
            "# The flags start unset, as in format 1, until the dramatist approves their",
            "# defaults (decision 18).",
            "flag_start: legacy_unset",
        ]
        return "\n".join(lines) + "\n"

    def _game(self) -> str:
        scenario = self.scenario
        data: dict[str, Any] = {
            "schema": "galdr/game@2",
            "engine_api": 1,
            "id": self._id("id", scenario.id),
            "version": self._version(scenario.version),
            "title": scenario.title,
            "ruleset": {"use": RULESET},
            "language": scenario.language,
            "players": {"min": 1, "max": 1},
            "start": f"{self.evening}/{scenario.start_node}",
            "evenings": [{"id": self.evening, "start": f"{self.evening}/{scenario.start_node}"}],
            "dice": "stream",
            "direction": {"identity": scenario.global_system_prompt},
            "narrator_input": scenario.narrator_input,
            "turn_policy": {
                "unmatched_input": _UNMATCHED[scenario.unmatched_input],
                "outcome_on_scripted_entry": _NARRATE_FIRST[scenario.narrate_outcome_on_entry],
            },
        }
        if not scenario.global_system_prompt:
            self.stop("global_system_prompt", "is empty; game.yaml needs direction.identity")
        sources = scenario.sources.model_dump(exclude_defaults=True)
        if sources:
            data["sources"] = sources
        data["limits"] = {"max_words": V1_MAX_WORDS}
        comments = ["Migrated from format 1 with galdr migrate."]
        if scenario.description:
            comments += _comment_lines("Format 1 description:", scenario.description)
        if scenario.author:
            comments.append(f"Format 1 author: {scenario.author}")
        return _yaml(data, comments)

    def _version(self, version: str) -> str:
        parts = version.split(".")
        if all(part.isdigit() for part in parts) and 1 <= len(parts) <= 3:
            return ".".join(parts + ["0"] * (3 - len(parts)))
        self.stop("version", f"'{version}' is not a version of up to three numbers")
        return version

    def _lang(self) -> str | None:
        scenario = self.scenario
        override = dict(scenario.lang_override)
        for field, key in (("listen_line", "engine_lines.listen"),
                           ("fallback_line", "engine_lines.fallback")):
            value = getattr(scenario, field)
            if value == "":
                self.stop(field, "is empty, which is silence; a package always has this line")
            elif value is not None:
                override[key] = value
        if not override:
            return None
        return _yaml({
            "schema": "galdr/lang@1", "locale": scenario.language, "override": override,
        })

    def run(self) -> dict[str, str]:
        scenario = self.scenario
        self._id("evening", self.evening)
        if scenario.wait_line:
            self.stop("wait_line", "is not migrated; a package has no wait line yet")
        default = scenario.default_voice
        self.cast_names[default.character_name] = "narrator"
        self.own_voice["narrator"] = self._voice_id("narrator", default)
        self.cast["narrator"] = {"name": default.character_name, "voice": "narrator"}
        files: dict[str, str] = {}
        for node in scenario.nodes.values():
            files[f"scenes/{self.evening}/{node.id}.yaml"] = self._scene(node)
        files["game.yaml"] = self._game()
        files["state.yaml"] = self._state()
        files["cast.yaml"] = _yaml({"schema": "galdr/cast@2", **self.cast})
        files["voices.yaml"] = _yaml({"schema": "galdr/voices@2", "voices": self.voices})
        lang = self._lang()
        if lang is not None:
            files[f"lang/{scenario.language}.yaml"] = lang
        if self.issues:
            raise PackageError(self.issues)
        return dict(sorted(files.items()))


def migrate(
    scenario_path: Path, evening: str = "evening1", keep_hints_as_comments: bool = False
) -> dict[str, str]:
    """Migrate a format 1 scenario to the files of a game package.

    Args:
        scenario_path: The format 1 scenario JSON.
        evening: The evening folder under ``scenes/`` every node goes to.
        keep_hints_as_comments: In a game with ``narrator_input: legacy``,
            keep the biomes' lore and loot hints as comments in the scene
            files instead of stopping. They never reached that prompt.

    Returns:
        The package's files, path relative to the package folder to text.

    Raises:
        PackageError: With every part of the scenario the migration does not
            take, or a scenario that does not load.
    """
    file = scenario_path.name
    try:
        scenario = Scenario.model_validate(json.loads(scenario_path.read_text(encoding="utf-8")))
    except ValueError as exc:
        raise PackageError(
            [PackageIssue(code="err.migrate", file=file, message=f"not a format 1 scenario: {exc}")]
        ) from None
    return _Migration(scenario, file, evening, keep_hints_as_comments).run()


def write_package(files: dict[str, str], package_dir: Path) -> list[Path]:
    """Write a migrated package's files as UTF-8 with LF line endings.

    Args:
        files: Path relative to the package folder to text.
        package_dir: The package folder.

    Returns:
        The paths written.
    """
    written = []
    for rel, text in files.items():
        path = package_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        written.append(path)
    return written
