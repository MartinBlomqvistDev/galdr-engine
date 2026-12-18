"""The bridge from a compiled game package to the format 1 scenario model.

Until declared state and the effect interpreter come (step 5 of the engine
plan), the engine plays a game package through the state code that plays
format 1 scenarios: ``Scenario``, ``NarrativeNode``, ``Condition`` and
``Consequence``. ``bridge`` translates a compiled package into those models
and refuses every part of the package that code cannot play exactly, naming
the file and, inside an action, the action. The engine never reads YAML: it
gets the compiled package, and with it the bridged scenario for the turn's
mechanics.

What the bridge plays:

- a scene is a node with the same id; its ``direction`` is the node's
  ``system_prompt``, its ``legacy`` block the node's ``context_hint`` and
  biome, and the first member in ``present`` speaks its generated narration,
  in the scene's voice for that member or the member's own;
- the written opening is the node's opening text, its segments joined, and
  the engine reads it segment by segment, each in the name and the voice of
  the member who speaks it (``PackageGame.openings``);
- ``route`` is ``auto_next`` with the pause as its delay, ``enter_when`` the
  entry conditions, and a ``save`` effect in ``on_enter`` makes the node a
  checkpoint whose ``line`` is the scenario's ``checkpoint_line``;
- an action's ``available_when`` and a scene's ``enter_when`` are
  conditions joined by ``and``: ``flag.x``, ``not flag.x``,
  ``flag.x == 'value'`` and ``counter.c >= n`` or ``<= n`` for the counters
  today's state keeps (``pressure`` and ``lo_trust``);
- a check is ``use: skill_check`` with an ability and a ``dc``, with the
  outcome groups ``success`` and ``failure``;
- the effects ``set`` (a flag, or ``flag.time_of_day``, which is the world's
  time), ``add`` (``counter.pressure`` and ``counter.lo_trust``; the
  ability weights ``counter.vikt_<ability>``, in tenths, which count whatever
  the outcome; ``counter.besok_<location>``, a visit to the place its
  ``label`` names), ``grant`` with an
  item's ``name`` and ``description``, ``damage`` and ``heal`` with an
  ``amount``, ``crystallize`` and ``goto``.

Flags start unset, as in format 1: ``flag.x`` holds once it is set true and
``not flag.x`` once it is set false. Declared defaults are applied with
declared state. A flag is true or false or an enum, and ``set`` gives it a
literal value: text and actor flags, a value that is an expression and
``reads`` wait for the effect interpreter and declared state, and a ``{{ }}``
hole anywhere a model or a listener would meet it waits for the template
engine (plan, step 5.2).

The rules are today's skill check, which is ``galdr-classic@1.0.0`` without
options; a package that names another ruleset or sets options is refused.
Dice are played as today's stream, whatever ``dice`` says, until the
random number port of step 6 plays ``keyed``.

``load_game`` loads whatever a player names: a package folder (compiled in
memory, exactly as ``build/compiled.json`` holds it), a ``compiled.json`` or
a format 1 scenario file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from galdr.core.nodes import (
    BiomeContext,
    Condition,
    Consequence,
    NarrativeNode,
    NodeAction,
    Scenario,
    VoiceParams,
)
from galdr.core.state import Ability
from galdr.pkg.compiler import (
    COMPILED_FORMAT,
    CompiledPackage,
    compile_package,
    compiled_json,
    load_compiled,
)
from galdr.pkg.loader import PackageError, PackageIssue
from galdr.pkg.schemas import Action, Effect, SceneFile, Voice

# The counters today's character keeps, with the bounds its state code has:
# start, lowest and highest value. A package that declares other bounds for
# them would be played with these, so the bridge refuses it.
STATE_COUNTERS: dict[str, tuple[int, int, int]] = {
    "pressure": (0, 0, 10),
    "lo_trust": (3, 0, 5),
}
# Counter prefixes the bridge plays: ability weights in tenths, and visits.
WEIGHT_PREFIX = "vikt_"
VISIT_PREFIX = "besok_"
# The flag that holds the world's time of day, which today's state keeps as text.
TIME_FLAG = "time_of_day"
# The time of day a session starts with in today's state.
START_TIME = "morning"
# The weights are written in tenths: 3 is today's 0.3.
WEIGHT_SCALE = 10
# The ruleset today's skill check is.
RULESET = "galdr-classic@1.0.0"

_FLAG = r"flag\.([a-z][a-z0-9_]*)"
_CLAUSES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"^{_FLAG}$"), "flag_true"),
    (re.compile(rf"^not {_FLAG}$"), "flag_false"),
    (re.compile(rf"^{_FLAG} == '([a-z][a-z0-9_]*)'$"), "flag_value"),
    (re.compile(r"^counter\.([a-z][a-z0-9_]*) (>=|<=) (-?\d+)$"), "counter"),
)

_UNMATCHED = {"respond_in_direction": "generate", "listen": "listen", "silence": "silence"}
_NARRATE_FIRST = {"narrate_then_opening": True, "opening_only": False}


class OpeningLine(BaseModel):
    """One written segment of a scene's opening, said by the member who speaks it.

    Attributes:
        voice: The member's voice in the scene; ``character_name`` is the
            member's name.
        text: The words, read verbatim.
    """

    model_config = ConfigDict(extra="forbid")

    voice: VoiceParams
    text: str


class PackageGame(BaseModel):
    """A compiled package as the engine plays it.

    Attributes:
        compiled: The compiled package; the composer and the guards read it.
        scene_refs: The scene, as ``evening/scene``, of every node id.
        openings: The written opening of every node that has one, segment by
            segment, each with its speaker's voice.
    """

    model_config = ConfigDict(extra="forbid")

    compiled: CompiledPackage
    scene_refs: dict[str, str]
    openings: dict[str, list[OpeningLine]] = {}


class Game(BaseModel):
    """What the engine plays: a scenario, and the package it was bridged from.

    Attributes:
        scenario: The scenario the turn's mechanics run on.
        package: The package, or None for a format 1 scenario file.
    """

    model_config = ConfigDict(extra="forbid")

    scenario: Scenario
    package: PackageGame | None = None


class _Refusal(Exception):
    """A part of the package the bridge cannot play; becomes a ``PackageIssue``."""

    def __init__(self, file: str, message: str) -> None:
        super().__init__(message)
        self.file = file
        self.message = message


class _Effects(BaseModel):
    """A list of package effects as today's consequences.

    Attributes:
        consequences: The state changes, in order.
        goto: The scene the effects move to, or None.
        weights: Ability weights in tenths, in order.
        save: The save effect's line, or None without a save; an empty
            string is a save without a line.
    """

    consequences: list[Consequence] = []
    goto: str | None = None
    weights: list[tuple[Ability, int]] = []
    save: str | None = None


class _Bridge:
    """Translates one compiled package; every refusal is collected."""

    def __init__(self, compiled: CompiledPackage) -> None:
        self.compiled = compiled
        self.game = compiled.game
        self.issues: list[PackageIssue] = []
        self.node_ids = {ref: ref.rpartition("/")[2] for ref in compiled.scenes}

    def refuse(self, file: str, message: str) -> None:
        self.issues.append(PackageIssue(code="err.not_playable", file=file, message=message))

    def run(self) -> Game:
        self._check_state()
        nodes: dict[str, NarrativeNode] = {}
        refs: dict[str, str] = {}
        openings: dict[str, list[OpeningLine]] = {}
        checkpoint_lines: set[str] = set()
        for ref, scene in self.compiled.scenes.items():
            file = f"scenes/{ref}.yaml"
            node_id = self.node_ids[ref]
            if node_id in refs:
                self.refuse(file, f"the scene id '{node_id}' is also scenes/{refs[node_id]}.yaml; "
                            "a package is played with one scene per id until evenings are played")
                continue
            try:
                node, line = self._node(scene, file)
            except _Refusal as exc:
                self.refuse(exc.file, exc.message)
                continue
            if line is not None:
                checkpoint_lines.add(line)
            nodes[node_id] = node
            refs[node_id] = ref
            if scene.opening:
                openings[node_id] = [self._opening_line(scene, segment) for segment in scene.opening]
        if len(checkpoint_lines - {""}) > 1:
            self.refuse("scenes/", "every save says the same line or none: a scenario has one "
                        "checkpoint line")
        if self.issues:
            raise PackageError(self.issues)
        game = self.game
        policy = game.turn_policy
        override = self.compiled.lang.get(game.language)
        narrator = self.compiled.cast.members["narrator"]
        scenario = Scenario(
            id=game.id,
            title=game.title,
            description="",
            version=game.version,
            nodes=nodes,
            start_node=self.node_ids[game.start],
            end_nodes=[self.node_ids[ref] for ref, s in self.compiled.scenes.items() if s.end],
            global_system_prompt=_identity(game.direction.identity, game.direction.rules),
            language=game.language,
            lang_override=dict(override.override) if override else {},
            checkpoint_line=max(checkpoint_lines, default=""),
            unmatched_input=_UNMATCHED[policy.unmatched_input],
            narrate_outcome_on_entry=_NARRATE_FIRST[policy.outcome_on_scripted_entry],
            narrator_input=game.narrator_input,
            default_voice=self._voice(narrator.name, narrator.voice),
            sources=game.sources,
        )
        package = PackageGame(compiled=self.compiled, scene_refs=refs, openings=openings)
        return Game(scenario=scenario, package=package)

    def _check_state(self) -> None:
        """Refuse a ruleset, counters and flags that today's code cannot play as declared."""
        ruleset = self.game.ruleset
        if ruleset.use != RULESET:
            self.refuse("game.yaml", f"the ruleset {ruleset.use} cannot be played; today's "
                        f"skill check is {RULESET}")
        if ruleset.options:
            self.refuse("game.yaml", "ruleset options cannot be played before the ruleset "
                        "package is read")
        state = self.compiled.state
        for name, counter in state.counters.items():
            if name in STATE_COUNTERS:
                start, low, high = STATE_COUNTERS[name]
                if (counter.start, counter.min, counter.max) != (start, low, high):
                    self.refuse("state.yaml", f"counter.{name} is kept by today's state with "
                                f"start {start}, min {low} and max {high}")
            elif name.startswith(WEIGHT_PREFIX):
                if _ability(name.removeprefix(WEIGHT_PREFIX)) is None:
                    self.refuse("state.yaml", f"counter.{name} names no ability")
                elif (counter.start, counter.min) != (0, 0):
                    self.refuse("state.yaml", f"counter.{name} starts at 0 with min 0")
            elif name.startswith(VISIT_PREFIX):
                if (counter.start, counter.min) != (0, 0):
                    self.refuse("state.yaml", f"counter.{name} starts at 0 with min 0")
            else:
                self.refuse("state.yaml", f"counter.{name} cannot be played before declared "
                            "state; today's state keeps pressure, lo_trust, ability weights "
                            f"({WEIGHT_PREFIX}<ability>) and visits ({VISIT_PREFIX}<location>)")
        time_flag = state.flags.get(TIME_FLAG)
        if time_flag is not None and (time_flag.type != "enum" or time_flag.default != START_TIME):
            self.refuse("state.yaml", f"flag.{TIME_FLAG} is the world's time of day, an enum "
                        f"that starts as '{START_TIME}'")
        if state.hooks.on_session_start or state.hooks.on_scene_enter or state.hooks.after_turn:
            self.refuse("state.yaml", "hooks cannot be played before declared state")
        for name, flag in state.flags.items():
            if flag.type in ("text", "actor"):
                self.refuse("state.yaml", f"flag.{name} is a {flag.type} flag, which cannot be "
                            "played before declared state")
        if self.game.reads:
            self.refuse("game.yaml", "reads cannot be played before declared state")
        if _templated(self.game.direction.identity, *self.game.direction.rules):
            self.refuse("game.yaml", "a direction with a template cannot be played before "
                        "templates")
        for member_id, member in self.compiled.cast.members.items():
            if _templated(member.direction, member.cover):
                self.refuse("cast.yaml", f"{member_id}: a direction or cover with a template "
                            "cannot be played before templates")

    def _voice(self, name: str, voice_id: str) -> VoiceParams:
        voice: Voice = self.compiled.voices.voices[voice_id]
        return VoiceParams(
            character_name=name,
            pitch_shift=voice.pitch,
            tempo=voice.tempo,
            emotion=voice.emotion,
            reverb=voice.reverb,
            style=voice.style,
        )

    def _opening_line(self, scene: SceneFile, segment: dict[str, str]) -> OpeningLine:
        """One opening segment in its speaker's name and voice in the scene."""
        speaker, text = next(iter(segment.items()))
        member = self.compiled.cast.members[speaker]
        return OpeningLine(
            voice=self._voice(member.name, scene.voices.get(speaker, member.voice)), text=text,
        )

    def _node(self, scene: SceneFile, file: str) -> tuple[NarrativeNode, str | None]:
        """The node of one scene, and its checkpoint line when it saves."""
        if scene.triggers:
            raise _Refusal(file, "triggers cannot be played before declared state")
        speaker = scene.present[0]
        member = self.compiled.cast.members[speaker]
        opening = [text for segment in scene.opening for text in segment.values()]
        if any("{{" in text for text in opening):
            raise _Refusal(file, "an opening with a template cannot be played before templates")
        if _templated(scene.direction):
            raise _Refusal(file, "a direction with a template cannot be played before templates")
        entered = self._effects(scene.on_enter, file, "on_enter")
        if entered.goto is not None or entered.weights:
            raise _Refusal(file, "on_enter cannot move or add ability weights; use route")
        legacy = scene.legacy
        biome = legacy.biome if legacy else None
        node = NarrativeNode(
            id=scene.id,
            title=scene.title,
            description="",
            system_prompt=scene.direction,
            opening_text=" ".join(opening),
            context_hint=legacy.tone if legacy else "",
            biome=BiomeContext(
                name=biome.name,
                description=biome.description,
                pressure_base=biome.pressure_base,
                ambient_tags=list(biome.ambient_tags),
                encounter_hints=list(biome.encounter_hints),
            ) if biome else None,
            voice=self._voice(member.name, scene.voices.get(speaker, member.voice)),
            actions=[self._action(action, file) for action in scene.actions],
            auto_next=self.node_ids[scene.route.goto] if scene.route else None,
            auto_delay_seconds=scene.route.pause if scene.route else 0.0,
            entry_conditions=_conditions(scene.enter_when, file, "enter_when"),
            on_enter=entered.consequences,
            is_checkpoint=entered.save is not None,
            unmatched_input=_UNMATCHED[scene.unmatched_input] if scene.unmatched_input else None,
            narrate_outcome_on_entry=(
                _NARRATE_FIRST[scene.outcome_on_scripted_entry]
                if scene.outcome_on_scripted_entry else None
            ),
            forbidden_topics=list(scene.forbidden_topics),
            max_response_length=scene.max_words or self.game.limits.max_words,
        )
        return node, entered.save

    def _action(self, action: Action, file: str) -> NodeAction:
        where = f"action '{action.id}'"
        if action.confirm:
            raise _Refusal(file, f"{where}: confirm cannot be played before confirmation")
        if "{{" in action.narration:
            raise _Refusal(file, f"{where}: a narration with a template cannot be played yet")
        if _templated(action.label, *action.examples):
            raise _Refusal(file, f"{where}: a label or example with a template cannot be played "
                           "before templates")
        fields: dict[str, Any] = {
            "id": action.id,
            "label": action.label,
            "description": action.narration,
            "examples": list(action.examples),
            "conditions": _conditions(action.available_when, file, f"{where}, available_when"),
        }
        if action.check is None:
            done = self._effects(action.do, file, where)
            weights = done.weights
            fields.update(consequences=done.consequences, target_node=done.goto or "")
        else:
            check = action.check
            ability = _ability(check.ability or "")
            if check.use != "skill_check" or ability is None or check.dc is None:
                raise _Refusal(file, f"{where}: a check is skill_check with an ability and a dc")
            if check.skill or check.advantage_when or check.disadvantage_when:
                raise _Refusal(file, f"{where}: skills and advantage come with the ruleset")
            groups = set(action.outcomes) - {"success", "failure"}
            if groups:
                raise _Refusal(file, f"{where}: the outcome groups are success and failure, "
                               f"not {', '.join(sorted(groups))}")
            won = self._effects(action.outcomes.get("success", []), file, f"{where}, success")
            lost = self._effects(action.outcomes.get("failure", []), file, f"{where}, failure")
            if won.weights != lost.weights:
                raise _Refusal(file, f"{where}: ability weights count whatever the outcome, so "
                               "success and failure add the same")
            weights = won.weights
            fields.update(
                skill_check=ability, dc=check.dc,
                consequences=won.consequences, target_node=won.goto or "",
                failure_consequences=lost.consequences, failure_node=lost.goto or "",
            )
        abilities = [ability for ability, _ in weights]
        if len(set(abilities)) != len(abilities):
            raise _Refusal(file, f"{where}: each ability weight is added once")
        fields["stat_weights"] = {ability: tenths / WEIGHT_SCALE for ability, tenths in weights}
        return NodeAction(**fields)

    def _effects(self, effects: list[Effect], file: str, where: str) -> _Effects:
        """Translate a list of effects; refuse every effect today's state cannot run."""
        out = _Effects()
        for effect in effects:
            dumped = effect.model_dump(by_alias=True, exclude_none=True)
            name = next(iter(dumped))
            args = dumped[name]
            match name:
                case "set":
                    for key, value in args.items():
                        out.consequences.append(self._set(key, value, file, where))
                case "add":
                    for key, amount in args.items():
                        self._add(key, amount, out, file, where)
                case "grant" if set(args) <= {"name", "description"} and "name" in args:
                    out.consequences.append(Consequence(
                        type="add_item", item_name=args["name"],
                        item_description=args.get("description", ""),
                    ))
                case "damage" | "heal" if _amount(args):
                    sign = -1 if name == "damage" else 1
                    amount = sign * args["amount"]
                    out.consequences.append(Consequence(type="modify_hp", amount=amount))
                case "crystallize" if args == {}:
                    out.consequences.append(Consequence(type="crystallize_stats"))
                case "goto":
                    if out.goto is not None:
                        raise _Refusal(file, f"{where}: one goto per list of effects")
                    out.goto = self.node_ids[args]
                case "save" if where == "on_enter" and not _templated(args.get("line")):
                    out.save = args.get("line", "")
                case _:
                    raise _Refusal(file, f"{where}: the effect {name} with {json.dumps(args)} "
                                   "cannot be played before the effect interpreter")
        return out

    def _set(self, key: str, value: Any, file: str, where: str) -> Consequence:
        """Today's consequence for setting a flag to a literal value."""
        namespace, _, name = key.partition(".")
        if namespace != "flag":
            raise _Refusal(file, f"{where}: set {key} cannot be played before declared state")
        # The compiler has checked that the flag is declared.
        flag = self.compiled.state.flags[name]
        literal = isinstance(value, bool) if flag.type == "bool" else value in flag.values
        if not literal:
            raise _Refusal(file, f"{where}: set {key}: {json.dumps(value)} is an expression, "
                           "which cannot be played before the effect interpreter")
        if name == TIME_FLAG:
            return Consequence(type="set_time", value=value)
        return Consequence(type="set_flag", key=name, value=value)

    def _add(self, key: str, amount: Any, out: _Effects, file: str, where: str) -> None:
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise _Refusal(file, f"{where}: add {key} takes a whole number before expressions")
        name = key.removeprefix("counter.")
        if name == "pressure":
            out.consequences.append(Consequence(type="modify_pressure", amount=amount))
        elif name == "lo_trust":
            out.consequences.append(Consequence(type="modify_lo_trust", amount=amount))
        elif name.startswith(WEIGHT_PREFIX):
            ability = _ability(name.removeprefix(WEIGHT_PREFIX))
            if ability is None:
                raise _Refusal(file, f"{where}: {key} names no ability")
            out.weights.append((ability, amount))
        elif name.startswith(VISIT_PREFIX) and amount == 1:
            # The compiler has checked that every counter an add names is declared.
            label = self.compiled.state.counters[name].label
            out.consequences.append(Consequence(
                type="visit_location", location=name.removeprefix(VISIT_PREFIX),
                location_name=label or "",
            ))
        else:
            raise _Refusal(file, f"{where}: add {key}: {amount} cannot be played before "
                           "declared state")


def _identity(identity: str, rules: list[str]) -> str:
    """The format 1 ``global_system_prompt``: the identity, then each rule on a line."""
    if not rules:
        return identity
    return "\n".join([identity.rstrip("\n"), *rules])


def _ability(name: str) -> Ability | None:
    try:
        return Ability(name)
    except ValueError:
        return None


def _amount(args: dict[str, Any]) -> bool:
    amount = args.get("amount")
    return set(args) == {"amount"} and isinstance(amount, int) and not isinstance(amount, bool) \
        and amount > 0


def _templated(*texts: str | None) -> bool:
    """Whether any of the texts holds a ``{{ }}`` hole."""
    return any(text is not None and "{{" in text for text in texts)


def _conditions(expression: str | None, file: str, where: str) -> list[Condition]:
    """Today's conditions for an expression of clauses joined by ``and``.

    Args:
        expression: The expression, or None.
        file: The scene file, for a refusal.
        where: The field, for a refusal.

    Returns:
        One condition per clause; none for no expression.

    Raises:
        _Refusal: A clause is not one the bridge plays.
    """
    if expression is None:
        return []
    conditions: list[Condition] = []
    for clause in expression.split(" and "):
        condition = _clause(clause.strip())
        if condition is None:
            raise _Refusal(file, f"{where}: '{clause.strip()}' cannot be played before expressions")
        conditions.append(condition)
    return conditions


def _clause(clause: str) -> Condition | None:
    """Today's condition for one clause, or None when the bridge does not play it."""
    for pattern, kind in _CLAUSES:
        match = pattern.match(clause)
        if match is None:
            continue
        if kind == "flag_true":
            return Condition(type="flag", key=match[1], value=True)
        if kind == "flag_false":
            return Condition(type="flag", key=match[1], value=False)
        if kind == "flag_value":
            return Condition(type="flag", key=match[1], value=match[2])
        if match[1] in STATE_COUNTERS:
            bound = "min" if match[2] == ">=" else "max"
            return Condition(type=match[1], **{bound: int(match[3])})
        return None
    return None


def bridge(compiled: CompiledPackage) -> Game:
    """Translate a compiled package into the scenario the engine plays.

    Args:
        compiled: The compiled package.

    Returns:
        The bridged scenario with the package.

    Raises:
        PackageError: With every part of the package the bridge cannot play,
            each with its file.
    """
    return _Bridge(compiled).run()


def load_game(path: Path) -> Game:
    """Load a game to play from a package folder, a compiled package or a scenario file.

    A package folder is compiled in memory, and its compiled content is read
    back as ``build/compiled.json`` would hold it, so the engine plays the
    same thing either way.

    Args:
        path: A package folder, a ``compiled.json`` or a format 1 scenario JSON.

    Returns:
        The game.

    Raises:
        PackageError: The package has issues or holds what the bridge cannot play.
        ValueError: A scenario file does not validate.
    """
    if path.is_dir():
        compiled = compile_package(path)
        return bridge(CompiledPackage.model_validate(json.loads(compiled_json(compiled))))
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("format") == COMPILED_FORMAT:
        return bridge(load_compiled(path))
    return Game(scenario=Scenario.model_validate(data))
