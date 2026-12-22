"""A compiled game package as the engine plays it: the scenes as nodes, the rules from the package.

The engine walks nodes: it narrates a node, offers its actions, follows
``route`` and ends on an end node. ``scene_view`` gives each scene of a
compiled package a node with the same id that carries what the narration
and the matcher read: the scene's ``direction`` as the node's
``system_prompt``, its ``legacy`` block as the node's ``context_hint`` and
biome, the first member in ``present`` speaking its generated narration (in
the scene's voice for that member or the member's own), the written opening
segment by segment (``PackageGame.openings``), the actions with their
labels, narration and examples, and ``route`` as ``auto_next`` with the
pause as its delay.

The nodes carry no conditions and no consequences. What a package's
conditions and effects do is decided by ``galdr.rules.play.PackageRules``
through the state store, GEL and the effect interpreter.

``scene_view`` refuses, naming the file and inside an action the action,
only what this engine version cannot play yet:

- a time of day that is not an enum, or, under ``flag_start:
  legacy_unset``, that does not start as today's world does
  (``galdr.rules.store``);
- a hook that moves the scene on, and ``reads`` (the save files of step 7.2);
- an encounter begun anywhere but in an action or a trigger, where a player
  has just acted, and an encounter's exit that moves the scene on or begins
  another encounter by an effect;
- an effect on the player character who spoke where nobody has: in
  ``on_session_start``, ``on_scene_enter`` and the ``on_enter`` of the first
  scene and those its ``route`` leads to, in a game with several player characters;
- a contest and a group check, which roll with or against actors (step
  7); the compiler has typed every check against the ruleset;
- an effect the interpreter has no handler for, among them ``direct``
  (step 7), and a ``goto`` in ``on_enter`` (a scene moves on by ``route``);
- a ``{{ }}`` hole where the narration, the opening or the matcher would
  meet it, until the composer renders them (step 7);
- saves that say different lines: a scenario has one checkpoint line.

``load_game`` loads whatever a player names: a package folder (compiled in
memory, exactly as ``build/compiled.json`` holds it), a ``compiled.json`` or
a format 1 scenario file.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from galdr.core.nodes import BiomeContext, NarrativeNode, NodeAction, Scenario, VoiceParams
from galdr.pkg.compiler import (
    COMPILED_FORMAT,
    CompiledPackage,
    compile_package,
    compiled_json,
    load_compiled,
)
from galdr.pkg.loader import PackageError, PackageIssue
from galdr.pkg.schemas import Action, Effect, RestoreArgs, SceneFile, Voice, nested
from galdr.rules.actors import SPEAKER
from galdr.rules.rulesets import CLASSIC, game_ruleset
from galdr.rules.store import WEIGHT_PREFIX

__all__ = ["RULESET", "START_TIME", "Game", "OpeningLine", "PackageGame", "load_game",
           "scene_view"]

# The ruleset format 1 plays under, which galdr migrate writes.
RULESET = CLASSIC
# The time of day a session starts with in today's state.
START_TIME = "morning"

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
        compiled: The compiled package; the rules, the composer and the
            guards read it.
        scene_refs: The scene, as ``evening/scene``, of every node id.
        openings: The written opening of every node that has one, segment by
            segment, each with its speaker's voice.
    """

    model_config = ConfigDict(extra="forbid")

    compiled: CompiledPackage
    scene_refs: dict[str, str]
    openings: dict[str, list[OpeningLine]] = {}

    def voice(self, node_id: str, member_id: str) -> VoiceParams:
        """A cast member's voice in a node's scene, in the member's name."""
        member = self.compiled.cast.members[member_id]
        scene = self.compiled.scenes[self.scene_refs[node_id]]
        return _voice(self.compiled, member.name, scene.voices.get(member_id, member.voice))

    def announcer(self, node_id: str, name: str) -> VoiceParams:
        """The announcer's voice: ``system.announcer``, or the one a node's scene is told in."""
        system = self.compiled.voices.system
        if system is None or system.announcer is None:
            narrator = self.compiled.scenes[self.scene_refs[node_id]].present[0]
            return self.voice(node_id, narrator).model_copy(update={"character_name": name})
        return _params(system.announcer, name)


class Game(BaseModel):
    """What the engine plays: a scenario, and the package it was made from.

    Attributes:
        scenario: The nodes the engine walks; for a format 1 file also the
            conditions and consequences it plays.
        package: The package, or None for a format 1 scenario file.
    """

    model_config = ConfigDict(extra="forbid")

    scenario: Scenario
    package: PackageGame | None = None


def _voice(compiled: CompiledPackage, name: str, voice_id: str) -> VoiceParams:
    return _params(compiled.voices.voices[voice_id], name)


def _params(voice: Voice, name: str) -> VoiceParams:
    return VoiceParams(
        character_name=name,
        pitch_shift=voice.pitch,
        tempo=voice.tempo,
        emotion=voice.emotion,
        reverb=voice.reverb,
        style=voice.style,
    )


def _templated(*texts: str | None) -> bool:
    """Whether any of the texts holds a ``{{ }}`` hole."""
    return any(text is not None and "{{" in text for text in texts)


def _identity(identity: str, rules: list[str]) -> str:
    """The format 1 ``global_system_prompt``: the identity, then each rule on a line."""
    if not rules:
        return identity
    return "\n".join([identity.rstrip("\n"), *rules])


class _View:
    """Builds the nodes of one compiled package; every refusal is collected."""

    def __init__(self, compiled: CompiledPackage) -> None:
        self.compiled = compiled
        self.game = compiled.game
        # The compiler has loaded the ruleset and typed every check against it.
        self.ruleset = game_ruleset(compiled)
        self.issues: list[PackageIssue] = []
        self.node_ids = {ref: ref.rpartition("/")[2] for ref in compiled.scenes}
        self.save_lines: set[str] = set()

    def refuse(self, file: str, message: str) -> None:
        self.issues.append(PackageIssue(code="err.not_playable", file=file, message=message))

    def run(self) -> Game:
        self._check_game()
        nodes: dict[str, NarrativeNode] = {}
        refs: dict[str, str] = {}
        openings: dict[str, list[OpeningLine]] = {}
        for ref, scene in self.compiled.scenes.items():
            file = f"scenes/{ref}.yaml"
            node_id = self.node_ids[ref]
            if node_id in refs:
                self.refuse(file, f"the scene id '{node_id}' is also scenes/{refs[node_id]}.yaml; "
                            "a package is played with one scene per id until evenings are played")
                continue
            nodes[node_id] = self._node(scene, file)
            refs[node_id] = ref
            if scene.opening:
                openings[node_id] = [self._opening_line(scene, segment) for segment in scene.opening]
        if len(self.save_lines - {""}) > 1:
            self.refuse("scenes/", "every save says the same line or none: a scenario has one "
                        "checkpoint line")
        if self.issues:
            raise PackageError(self.issues)
        game = self.game
        policy = game.turn_policy
        override = self.compiled.lang.get(game.language)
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
            checkpoint_line=max(self.save_lines, default=""),
            unmatched_input=_UNMATCHED[policy.unmatched_input],
            narrate_outcome_on_entry=_NARRATE_FIRST[policy.outcome_on_scripted_entry],
            narrator_input=game.narrator_input,
            sources=game.sources,
        )
        package = PackageGame(compiled=self.compiled, scene_refs=refs, openings=openings)
        return Game(scenario=scenario, package=package)

    def _check_game(self) -> None:
        """Refuse what of game.yaml, state.yaml and cast.yaml this version cannot play."""
        from galdr.rules.effects import unplayable_check
        from galdr.rules.store import TIME_FLAG, StateStore, StoreError

        if self.game.reads:
            self.refuse("game.yaml", "reads are played with the save files of step 7.2")
        if _templated(self.game.direction.identity, *self.game.direction.rules):
            self.refuse("game.yaml", "a direction with a template cannot be played before "
                        "the composer renders it")
        state = self.compiled.state
        try:
            StateStore(state, self.compiled.party, self.ruleset.abilities)
        except StoreError as exc:
            self.refuse("state.yaml", str(exc))
        time_flag = state.flags.get(TIME_FLAG)
        if time_flag is not None and time_flag.type != "enum":
            self.refuse("state.yaml", f"flag.{TIME_FLAG} is the world's time of day, an enum")
        elif (time_flag is not None and state.flag_start == "legacy_unset"
              and time_flag.default != START_TIME):
            self.refuse("state.yaml", f"flag.{TIME_FLAG} is the world's time of day, which "
                        f"starts as '{START_TIME}' under flag_start: legacy_unset; give the "
                        "flag that default")
        for name in ("on_session_start", "on_scene_enter", "after_turn"):
            hook = getattr(state.hooks, name)
            self._effects(hook, "state.yaml", name)
            if any(effect.goto is not None for effect in nested(hook)):
                self.refuse("state.yaml", f"{name} cannot move the scene on")
            self._no_start(hook, "state.yaml", name)
            if name != "after_turn":
                self._needs_speaker(hook, "state.yaml", name)
        for ref in self._first_scenes():
            self._needs_speaker(self.compiled.scenes[ref].on_enter, f"scenes/{ref}.yaml",
                                "on_enter")
        for encounter_id, encounter in (self.compiled.encounters or {}).items():
            file = f"encounters/{encounter_id}.yaml"
            for action in encounter.extra_actions or ():
                for reason in unplayable_check(self.ruleset, action.check.use) \
                        if action.check is not None else ():
                    self.refuse(file, f"action '{action.id}': {reason}")
            for name, way in encounter.exits.items():
                where = f"exit '{name}'"
                self._effects(way.do, file, where)
                if any(effect.goto is not None for effect in nested(way.do)):
                    self.refuse(file, f"{where}: its effects cannot move the scene on; "
                                "the exit's own goto does")
                self._no_start(way.do, file, where)
        for member_id, member in self.compiled.cast.members.items():
            if _templated(member.direction, member.cover):
                self.refuse("cast.yaml", f"{member_id}: a direction or cover with a template "
                            "cannot be played before the composer renders it")

    def _first_scenes(self) -> list[str]:
        """The scenes the start signal enters: the first and those its ``route`` leads to."""
        refs: list[str] = []
        ref: str | None = self.game.start
        while ref is not None and ref not in refs:
            refs.append(ref)
            scene = self.compiled.scenes[ref]
            ref = scene.route.goto if scene.route is not None else None
        return refs

    def _needs_speaker(self, effects: list[Effect], file: str, where: str) -> None:
        """Refuse effects on the player character who spoke, where nobody has spoken yet."""
        party = self.compiled.party
        if party is None or len(party.pcs) < 2:
            return
        for effect in nested(effects):
            for name in ("damage", "heal", "grant", "crystallize", "restore"):
                args = getattr(effect, name)
                if args is not None and SPEAKER == (
                        args.target if isinstance(args, RestoreArgs)
                        else args.get("target") or SPEAKER):
                    self.refuse(file, f"{where}: {name} needs a target here; nobody has spoken "
                                "yet, and the party has several player characters")
            if effect.check is not None:
                self.refuse(file, f"{where}: a check rolls for the player character who spoke, "
                            "and nobody has spoken yet")
            if f"counter.{WEIGHT_PREFIX}" in effect.model_dump_json(
                    exclude_none=True, exclude={"then", "else_", "for_each", "check"}):
                self.refuse(file, f"{where}: an ability weight belongs to the player character "
                            "who spoke, and nobody has spoken yet")

    def _no_start(self, effects: list[Effect], file: str, where: str) -> None:
        """Refuse an encounter begun where no player has just acted, or none can act any more."""
        if any(effect.start is not None for effect in nested(effects)):
            self.refuse(file, f"{where} cannot begin an encounter; an action or a trigger can")

    def _effects(self, effects: list[Effect], file: str, where: str) -> None:
        """Refuse what of a list of effects the interpreter cannot run, and note save lines."""
        from galdr.rules.effects import unplayable

        pcs = self.compiled.party.pcs if self.compiled.party is not None else {}
        creatures = [ident for ident, member in self.compiled.cast.members.items()
                     if member.statblock is not None]
        for reason in dict.fromkeys(unplayable(effects, self.ruleset, pcs, creatures)):
            self.refuse(file, f"{where}: {reason}")
        for effect in nested(effects):
            if effect.save is not None:
                if _templated(effect.save.line):
                    self.refuse(file, f"{where}: a save line with a template cannot be the "
                                "scenario's checkpoint line")
                else:
                    self.save_lines.add(effect.save.line or "")

    def _opening_line(self, scene: SceneFile, segment: dict[str, str]) -> OpeningLine:
        """One opening segment in its speaker's name and voice in the scene."""
        speaker, text = next(iter(segment.items()))
        member = self.compiled.cast.members[speaker]
        return OpeningLine(
            voice=_voice(self.compiled, member.name, scene.voices.get(speaker, member.voice)),
            text=text,
        )

    def _node(self, scene: SceneFile, file: str) -> NarrativeNode:
        """The node of one scene."""
        for trigger in scene.triggers:
            self._effects(trigger.do, file, f"trigger '{trigger.id}'")
            if scene.end:
                self._no_start(trigger.do, file, f"trigger '{trigger.id}' of an end scene")
        speaker = scene.present[0]
        member = self.compiled.cast.members[speaker]
        opening = [text for segment in scene.opening for text in segment.values()]
        if any("{{" in text for text in opening):
            self.refuse(file, "an opening with a template cannot be played before the composer "
                        "renders it")
        if _templated(scene.direction):
            self.refuse(file, "a direction with a template cannot be played before the composer "
                        "renders it")
        self._effects(scene.on_enter, file, "on_enter")
        if any(effect.goto is not None for effect in nested(scene.on_enter)):
            self.refuse(file, "on_enter cannot move the scene on; use route")
        self._no_start(scene.on_enter, file, "on_enter")
        legacy = scene.legacy
        biome = legacy.biome if legacy else None
        return NarrativeNode(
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
            voice=_voice(self.compiled, member.name, scene.voices.get(speaker, member.voice)),
            actions=[self._action(action, file) for action in scene.actions],
            auto_next=self.node_ids[scene.route.goto] if scene.route else None,
            auto_delay_seconds=scene.route.pause if scene.route else 0.0,
            unmatched_input=_UNMATCHED[scene.unmatched_input] if scene.unmatched_input else None,
            narrate_outcome_on_entry=(
                _NARRATE_FIRST[scene.outcome_on_scripted_entry]
                if scene.outcome_on_scripted_entry else None
            ),
            forbidden_topics=list(scene.forbidden_topics),
            max_response_length=scene.max_words or self.game.limits.max_words,
        )

    def _action(self, action: Action, file: str) -> NodeAction:
        """The node action of one scene action: what the narration and the matcher read."""
        from galdr.rules.effects import unplayable_check

        where = f"action '{action.id}'"
        if _templated(action.narration, action.label, *action.examples):
            self.refuse(file, f"{where}: a label, narration or example with a template cannot "
                        "be played before the composer renders it")
        check = action.check
        if check is not None:
            for reason in unplayable_check(self.ruleset, check.use):
                self.refuse(file, f"{where}: {reason}")
        self._effects(action.do, file, where)
        for tier, listed in action.outcomes.items():
            self._effects(listed, file, f"{where}, {tier}")
        return NodeAction(
            id=action.id,
            label=action.label,
            description=action.narration,
            examples=list(action.examples),
        )


def scene_view(compiled: CompiledPackage) -> Game:
    """The nodes the engine walks for a compiled package.

    Args:
        compiled: The compiled package.

    Returns:
        The scenario of nodes, with the package.

    Raises:
        PackageError: With every part of the package this engine version
            cannot play yet, each with its file.
    """
    return _View(compiled).run()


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
        PackageError: The package has issues or holds what this version
            cannot play.
        ValueError: A scenario file does not validate.
    """
    if path.is_dir():
        compiled = compile_package(path)
        return scene_view(CompiledPackage.model_validate(json.loads(compiled_json(compiled))))
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("format") == COMPILED_FORMAT:
        return scene_view(load_compiled(path))
    return Game(scenario=Scenario.model_validate(data))
