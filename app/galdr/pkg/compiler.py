"""The package compiler: load every file, resolve references, write compiled JSON.

``compile_package`` reads a game package folder, validates each file
against its schema, resolves the references between files and returns a
``CompiledPackage``. Every issue in every file is collected before the
compiler stops, so one run lists all of them, each with its file and line.

Every scene lies in an evening folder, ``scenes/<evening>/<scene>.yaml``;
a scene directly under ``scenes/`` or deeper down stops the load.

References resolved here:

- ``game.start`` and each evening's ``start`` name a scene, and an evening's
  start lies in that evening's folder; with several evenings the game starts
  in the first one's, and a scene with ``end: evening`` has an evening after
  it (``galdr.pkg.evenings``);
- a scene's ``id`` is its file name;
- ``present`` and the speakers of ``opening`` name cast members, and so does
  every ``line`` effect;
- every ``goto``, in an effect or in a scene's ``route``, names a scene, as
  ``evening/scene`` or, from a scene, as ``scene`` in the same folder; the
  compiled package holds only the full form;
- a scene's ``voices`` name voices in ``voices.yaml``;
- ``set`` and ``add`` name declared flags and counters; a ``set`` literal
  gives a bool flag true or false and an enum flag one of its values, and
  any other value is an expression;
- every expression and every ``{{ }}`` hole type-checks, with the names its
  place reads, and no secret or player text reaches a model
  (``galdr.pkg.expressions``);
- every package named under ``reads`` lies in a folder of that name next to
  this one; its exported flags and counters are read as
  ``memory.<package>.<name>``, and only its ``game.yaml`` and
  ``state.yaml`` are loaded.
- every cast member's ``voice`` is in ``voices.yaml``, and every player
  character's ``role`` is in ``party.yaml``;
- a language override is named after its locale, which is the game's
  language; the engine has a language package for that language, and every
  overridden key is one the engine reads, with only the template slots that
  key allows (``galdr.pkg.lang``).

The ruleset (``game.yaml: ruleset``) is a package in ``packages/rulesets``
(``galdr.rules.rulesets``): it must load, every option the game sets must
be one it declares, with one of its values, and every check, an action's
or an effect's, is typed against it (MODELL-16): its kind, ability and
skill are the ruleset's, a check against a difficulty has a ``dc``,
advantage needs a ruleset with advantage, and each outcome key is a tier of
the kind or ``success`` or ``failure``. The game's language must have a
word for each of the ruleset's abilities, tiers and odds bands, in the
engine's package or the game's override (``galdr.pkg.lang``).

``proofs.yaml`` and the files under ``tests/`` are the package's own checks:
every scene, action, variable, tier and expression in them is checked with
the rest (``galdr.pkg.proofs``), and none of it is part of the compiled
package. ``load_package`` returns both.

An encounter (``encounters/<id>.yaml``) names a mode of the ruleset, and has
an exit for every way that mode ends. Each combatant is a cast member with a
stat block or a stat block of ``content/statblocks.yaml``, with an id no one
else in the game has. A ``start`` effect names an encounter. A package without
encounters compiles to the same content as before they existed, and so keeps
its hash.

A weapon in ``content/items.yaml`` names the ruleset's category, ability and
damage type, and its dice are read. What a device can be used for is checked
as the ruleset's own actions are. The items someone carries are in the file,
and so are the damage types and proficiencies of a stat block in the ruleset.
A stat block's ``tactics`` is a table of ``content/tactics.yaml`` or of the
ruleset, and what a table's rows do is on the ruleset's menu for those no
player plays, with weapons that someone who acts by it carries.

``rules.yaml`` changes how the game's encounters are played. The ruleset with
those changes is checked as a ruleset is when it loads, and everything else in
the package against it. A name the file adds that nothing in the package uses
stops the load: it is most often a misspelt name of what was to be replaced.

The other files under ``content/`` come with later steps and stop the load
until then. ``expression_sites`` lists every checked expression of a package
with where it stands; the compiled package does not hold the typed trees yet.

``write_compiled`` writes ``build/compiled.json`` atomically. Its
``content_hash`` is the SHA-256 of the compiled content in canonical JSON
(sorted keys, no spaces, UTF-8), so the same source gives the same hash on
every machine, and a comment or a reordering of keys does not change it.
``load_compiled`` checks the hash before it returns the package.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator

from galdr.expr.dice_grammar import parse_dice
from galdr.expr.lexer import ExprError
from galdr.expr.parser import parse, template_expressions
from galdr.expr.templates import TemplateWords
from galdr.pkg.evenings import evening_issues
from galdr.pkg.expressions import (
    Site,
    TableUse,
    check_expressions,
    declarations,
    flag_decl,
    is_literal_value,
    mode_declarations,
    with_combatants,
)
from galdr.pkg.lang import (
    dice_issues,
    fact_slots,
    load_lang,
    normalize_phrase,
    override_issues,
    reason_issues,
    ruleset_word_issues,
    slot_issues,
    validate_lang_pack,
    with_rule_words,
)
from galdr.pkg.loader import (
    DataPath,
    JsonData,
    PackageError,
    PackageIssue,
    SourceDoc,
    load_yaml_file,
    suggest,
    validate_doc,
)
from galdr.pkg.proofs import CheckFiles, check_files
from galdr.pkg.schemas import (
    ENGINE_API,
    ID_PATTERN,
    SCENE_REF_PATTERN,
    CastFile,
    Effect,
    EncounterAction,
    EncounterFile,
    GameFile,
    GameRuleAction,
    GameRulesFile,
    IntentsFile,
    Item,
    ItemAction,
    ItemsFile,
    LangOverrideFile,
    LangPackFile,
    LinesFile,
    Locale,
    PartyFile,
    PlaythroughFile,
    Proficiencies,
    ProofsFile,
    SceneFile,
    SceneRef,
    StatBlock,
    StatBlocksFile,
    StateFile,
    StrictModel,
    TacticsFile,
    TacticTable,
    VoicesFile,
    nested,
)
from galdr.pkg.sounds import SOUNDS_DIR, fault_in, sound_files
from galdr.rules.rulesets import GAME_RULES, Ruleset, load_ruleset
from galdr.rules.spatial import reached

__all__ = [
    "ATTRIBUTION",
    "CheckedPackage",
    "CompiledPackage",
    "compile_package",
    "compiled_json",
    "content_hash",
    "expression_sites",
    "load_compiled",
    "load_package",
    "validate_lang_pack",
    "write_compiled",
]

COMPILED_FORMAT = "galdr/compiled@1"
BUILD_DIR = "build"
# Where a package says what in it comes from another work; nothing reads it.
ATTRIBUTION = "ATTRIBUTION.md"
COMPILED_NAME = "compiled.json"

_ROOT_FILES: dict[str, type[StrictModel]] = {
    "game.yaml": GameFile,
    "state.yaml": StateFile,
    "party.yaml": PartyFile,
    "cast.yaml": CastFile,
    "voices.yaml": VoicesFile,
    "content/statblocks.yaml": StatBlocksFile,
    "content/items.yaml": ItemsFile,
    "content/tactics.yaml": TacticsFile,
    GAME_RULES: GameRulesFile,
}
# The package's own checks, by path, each with where ``CheckFiles`` holds it.
_CHECK_FILES: dict[str, tuple[str, type[StrictModel]]] = {
    "proofs.yaml": ("proofs", ProofsFile),
    "tests/lines.yaml": ("lines", LinesFile),
    "tests/intents.yaml": ("intents", IntentsFile),
}
_PLAYTHROUGHS = "tests/playthroughs/"
_REQUIRED = ("game.yaml", "cast.yaml", "voices.yaml")
# Package parts that later steps read. Until then they stop the load, so that
# nobody believes a file is in play when the engine does not read it.
_LATER = ("content/",)


class CompiledPackage(StrictModel):
    """The compiled game: every file validated, references resolved, one hash."""

    format: Literal["galdr/compiled@1"] = Field(description="Always `galdr/compiled@1`.")
    engine_api: Literal[1] = Field(description="The engine API the package targets.")
    content_hash: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$", description="SHA-256 of the content in canonical JSON."
    )
    game: GameFile
    state: StateFile
    party: PartyFile | None = None
    seats: list[str] | None = Field(default=None, description=(
        "The player characters in `party.yaml`'s order, seat 1 first, which canonical JSON does "
        "not keep; None when they stand there in the order of their ids."
    ))
    cast: CastFile
    voices: VoicesFile
    scenes: dict[SceneRef, SceneFile]
    encounters: dict[str, EncounterFile] | None = Field(
        default=None, description="The encounters by id; None for a game without any.",
    )
    statblocks: dict[str, StatBlock] | None = Field(
        default=None, description="The stat blocks by id; None for a game without any.",
    )
    items: dict[str, Item] | None = Field(
        default=None, description="The items by id; None for a game without any.",
    )
    tactics: dict[str, TacticTable] | None = Field(
        default=None, description="The tactics tables by id; None for a game without any.",
    )
    rules: GameRulesFile | None = Field(default=None, description=(
        "What the game changes in how its encounters are played; None for one that plays them as "
        "the ruleset has them."
    ))
    lang: dict[Locale, LangOverrideFile] = Field(default_factory=dict)

    @property
    def can_be_away(self) -> list[str]:
        """The player characters who can come along for an evening without their player.

        None when the game takes no fewer players than it has characters. In
        a game with encounters somebody has to have said how the character
        fights on its own.
        """
        pcs = self.party.pcs if self.party is not None else {}
        if self.game.players.min >= len(pcs):
            return []
        return [actor for actor, pc in pcs.items() if not self.encounters or pc.tactics is not None]

    @model_validator(mode="after")
    def _seated(self) -> CompiledPackage:
        """Put the player characters in the order of their seats."""
        if self.seats is not None:
            pcs = self.party.pcs if self.party is not None else {}
            if sorted(self.seats) != sorted(pcs):
                raise ValueError("seats names the player characters, one time each")
            for actor in self.seats:
                pcs[actor] = pcs.pop(actor)
        return self


def _raised(content: JsonData) -> Iterator[str]:
    """The moment of every effect ``moment`` anywhere in some content."""
    for name, part in content.items() if isinstance(content, dict) else enumerate(content):
        # Something else can be called moment too, such as a counter.
        if name == "moment" and isinstance(part, dict) and part.keys() == {"id", "who"}:
            yield part["id"]
        elif isinstance(part, (dict, list)):
            yield from _raised(part)


def _cues_in(data: JsonData, path: DataPath = ()) -> Iterator[tuple[DataPath, str]]:
    """Every sound the effects in a file ask for, with where each stands."""
    if isinstance(data, list):
        for index, one in enumerate(data):
            yield from _cues_in(one, (*path, index))
    elif isinstance(data, dict):
        for key, one in data.items():
            if key == "cue" and isinstance(one, dict) and isinstance(one.get("id"), str):
                yield (*path, "cue", "id"), one["id"]
            else:
                yield from _cues_in(one, (*path, key))


def all_effects(package: CompiledPackage) -> Iterator[tuple[str, Effect]]:
    """Every effect of a package with where it stands, nested ones included.

    Yields:
        The scene, as ``evening/scene``, ``encounters/<id>`` for an
        encounter's exits, clock and actions, or empty for the hooks of ``state.yaml``, and the
        effect.
    """
    hooks = package.state.hooks
    for listed in (hooks.on_session_start, hooks.on_scene_enter, hooks.after_turn):
        for effect in nested(listed):
            yield "", effect
    for ref, scene in package.scenes.items():
        actions = [listed for action in scene.actions
                   for listed in (action.do, *action.outcomes.values())]
        for listed in (scene.on_enter, *actions, *(trigger.do for trigger in scene.triggers)):
            for effect in nested(listed):
                yield ref, effect
    for ident, encounter in (package.encounters or {}).items():
        clock = encounter.clock.on_round_start if encounter.clock is not None else []
        for listed in (*(way.do for way in encounter.exits.values()), clock,
                       *(action.effects for action in encounter.extra_actions or ())):
            for effect in nested(listed):
                yield f"encounters/{ident}", effect


def canonical_json(data: Any) -> bytes:
    """Return ``data`` as canonical JSON: sorted keys, no spaces, UTF-8.

    Args:
        data: A JSON value.

    Returns:
        The bytes the content hash is computed over.
    """
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def content_hash(content: dict[str, Any]) -> str:
    """Return the content hash of compiled content without its ``content_hash`` key.

    Args:
        content: The compiled content as JSON data.

    Returns:
        ``sha256:`` followed by the hex digest.
    """
    body = {key: value for key, value in content.items() if key != "content_hash"}
    return "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()


def _dump(model: StrictModel) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


# Fields that hold words for people, where a name is no use of it.
_PROSE = frozenset({"direction", "examples", "label", "name", "narration", "spoken_aliases", "text",
                    "title", "verbs", "when_said", "word"})


def _names(value: Any, key: str = "") -> Iterator[str]:
    """Every name some JSON data uses: the ids and the names in its expressions, costs and sets.

    What an entry is called where it is given is no use of it, and neither is
    a word in a written text; a ``{{ hole }}`` in one is.
    """
    if isinstance(value, dict):
        for name, held in value.items():
            if key in ("cost", "set"):
                yield from re.findall(r"\w+", name)
            yield from _names(held, name)
    elif isinstance(value, list):
        for held in value:
            yield from _names(held, key)
    elif isinstance(value, str):
        sources = [source for _, source in template_expressions(value)] if "{{" in value \
            else [] if key in _PROSE else [value]
        for source in sources:
            try:
                parse(source)
            except ExprError:
                continue
            yield from re.findall(r"\w+", source)


def _yaml(value: Any) -> str:
    """A value as a package's file writes it."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def _issue(doc: SourceDoc, path: DataPath, code: str, message: str, **extra: Any) -> PackageIssue:
    return PackageIssue(code=code, file=doc.file, line=doc.line_of(path), message=message, **extra)


def _file_issue(code: str, file: str, message: str) -> PackageIssue:
    return PackageIssue(code=code, file=file, message=message)


def _classify(rel: str) -> str | None:
    """Return the file kind of a package-relative path, or None if it is not a package file."""
    if rel in _ROOT_FILES:
        return rel
    if rel.startswith("scenes/") and rel.endswith(".yaml"):
        return "scene"
    parts = rel.split("/")
    if len(parts) == 2 and parts[0] == "encounters" and rel.endswith(".yaml"):
        return "encounter"
    if len(parts) == 2 and parts[0] == "lang" and rel.endswith(".yaml"):
        return "lang"
    if rel in _CHECK_FILES:
        return "check"
    if len(parts) == 3 and rel.startswith(_PLAYTHROUGHS) and rel.endswith(".yaml"):
        return "playthrough"
    return None


def _collect(package_dir: Path) -> tuple[dict[str, Path], list[PackageIssue]]:
    files: dict[str, Path] = {}
    issues: list[PackageIssue] = []
    for path in sorted(package_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(package_dir).as_posix()
        if any(part.startswith(".") for part in rel.split("/")) or rel.startswith(f"{BUILD_DIR}/") \
                or rel == ATTRIBUTION or rel.startswith(f"{SOUNDS_DIR}/") and rel.endswith(".wav"):
            continue
        if _classify(rel) is not None:
            files[rel] = path
        elif rel.startswith(_LATER):
            issues.append(
                PackageIssue(
                    code="err.unsupported_file",
                    file=rel,
                    message="this engine version does not read this part of a package yet.",
                )
            )
        else:
            issues.append(
                PackageIssue(
                    code="err.unknown_file",
                    file=rel,
                    message="not a package file; a package holds only the files of the format.",
                )
            )
    for name in _REQUIRED:
        if name not in files:
            issues.append(_file_issue("err.missing_file", name, "the package needs this file."))
    return files, issues


class _Loaded:
    """The validated files of a package with their sources, for resolution."""

    def __init__(self) -> None:
        self.reads: dict[str, StateFile] = {}
        self.docs: dict[str, SourceDoc] = {}
        self.game: GameFile | None = None
        self.state: StateFile | None = None
        self.party: PartyFile | None = None
        self.cast: CastFile | None = None
        self.voices: VoicesFile | None = None
        self.statblocks: StatBlocksFile | None = None
        self.items: ItemsFile | None = None
        self.tactics: TacticsFile | None = None
        self.rules: GameRulesFile | None = None
        self.scenes: dict[str, tuple[str, SceneFile]] = {}
        self.encounters: dict[str, tuple[str, EncounterFile]] = {}
        self.lang: dict[str, tuple[str, LangOverrideFile]] = {}
        self.checks = CheckFiles()


def _load(package_dir: Path) -> _Loaded:
    if not package_dir.is_dir():
        raise PackageError([_file_issue("err.not_a_package", str(package_dir), "no such folder.")])
    files, issues = _collect(package_dir)
    loaded = _Loaded()
    for rel, path in files.items():
        kind = _classify(rel)
        try:
            doc = load_yaml_file(path, rel)
            loaded.docs[rel] = doc
            if kind == "scene":
                scene = validate_doc(doc, SceneFile)
                qualified = rel.removeprefix("scenes/").removesuffix(".yaml")
                if re.fullmatch(SCENE_REF_PATTERN, qualified) is None:
                    message = "scene folders and files are named like ids: a-z, 0-9 and _."
                    issues.append(_file_issue("err.invalid_name", rel, message))
                    continue
                if qualified.count("/") != 1:
                    message = "a scene lies in an evening folder: scenes/<evening>/<scene>.yaml."
                    issues.append(_file_issue("err.invalid_name", rel, message))
                    continue
                loaded.scenes[qualified] = (rel, scene)
            elif kind == "encounter":
                encounter = validate_doc(doc, EncounterFile)
                stem = rel.removeprefix("encounters/").removesuffix(".yaml")
                if encounter.id != stem:
                    message = f"the encounter id '{encounter.id}' must be the file name '{stem}'."
                    issues.append(_issue(doc, ("id",), "err.invalid_ref", message))
                loaded.encounters[encounter.id] = (rel, encounter)
            elif kind == "lang":
                loaded.lang[rel] = (rel, validate_doc(doc, LangOverrideFile))
            elif kind == "check":
                name, model = _CHECK_FILES[rel]
                setattr(loaded.checks, name, validate_doc(doc, model))
            elif kind == "playthrough":
                name = rel.removeprefix(_PLAYTHROUGHS).removesuffix(".yaml")
                if re.fullmatch(ID_PATTERN, name) is None:
                    message = "a playthrough's file is named like an id: a-z, 0-9 and _."
                    issues.append(_file_issue("err.invalid_name", rel, message))
                loaded.checks.playthroughs[name] = validate_doc(doc, PlaythroughFile)
            else:
                name = rel.rpartition("/")[2].removesuffix(".yaml")
                setattr(loaded, name, validate_doc(doc, _ROOT_FILES[rel]))
        except PackageError as exc:
            issues.extend(exc.issues)
    if loaded.game is not None:
        issues.extend(_load_reads(package_dir, loaded))
    if loaded.voices is not None:
        issues.extend(_sound_issues(package_dir, loaded.voices))
    if issues:
        raise PackageError(issues)
    return loaded


def _sound_issues(package_dir: Path, voices: VoicesFile) -> list[PackageIssue]:
    """Every sound file that belongs to no sound of the game, or that cannot be played."""
    names = set((voices.system.cues if voices.system is not None else None) or ())
    issues: list[PackageIssue] = []
    for name, path in sound_files(package_dir).items():
        rel = f"{SOUNDS_DIR}/{path.name}"
        if name not in names:
            issues.append(PackageIssue(
                code="err.unknown_ref", file=rel, suggestion=suggest(name, names),
                message=f"voices.yaml has no sound '{name}' under system.cues."))
        elif fault := fault_in(path):
            issues.append(_file_issue("err.invalid_sound", rel, fault))
    return issues


def _load_reads(package_dir: Path, loaded: _Loaded) -> list[PackageIssue]:
    """Load the state of every package the game reads, from the folders next to it.

    Only ``game.yaml`` and ``state.yaml`` of a read package are loaded: its
    exported flags and counters are what this package may read (decision
    39). Its scenes and cast never come along.

    Args:
        package_dir: This package's folder.
        loaded: This package, with its ``game.yaml`` loaded; the read
            states are stored in ``loaded.reads``.

    Returns:
        One issue per package that cannot be found or loaded.
    """
    assert loaded.game is not None
    game_doc = loaded.docs["game.yaml"]
    issues: list[PackageIssue] = []
    for index, package in enumerate(loaded.game.reads):
        folder = package_dir.parent / package
        here = ("reads", index)
        if not (folder / "game.yaml").is_file():
            issues.append(_issue(
                game_doc, here, "err.unknown_ref",
                f"the package '{package}' is not in a folder next to this one ({folder.parent}).",
            ))
            continue
        try:
            other = validate_doc(load_yaml_file(folder / "game.yaml", f"../{package}/game.yaml"),
                                 GameFile)
            if other.id != package:
                issues.append(_issue(
                    game_doc, here, "err.invalid_ref",
                    f"the folder {package}/ holds the package '{other.id}'.",
                ))
                continue
            state_path = folder / "state.yaml"
            state = (
                validate_doc(load_yaml_file(state_path, f"../{package}/state.yaml"), StateFile)
                if state_path.is_file()
                else StateFile.model_validate({"schema": "galdr/state@2"})
            )
        except PackageError as exc:
            issues.extend(exc.issues)
            continue
        loaded.reads[package] = state
    return issues


def _qualify(ref: str, folder: str) -> str:
    """Return the full scene id for ``ref`` seen from a scene in ``folder``."""
    if "/" in ref or not folder:
        return ref
    return f"{folder}/{ref}"


class _Resolver:
    """Checks every reference and rewrites scene references to full ids."""

    def __init__(self, loaded: _Loaded) -> None:
        self.loaded = loaded
        self.issues: list[PackageIssue] = []
        assert loaded.game is not None and loaded.cast is not None and loaded.voices is not None
        self.game = loaded.game
        self.cast_ids = set(loaded.cast.members)
        self.state = loaded.state or StateFile.model_validate({"schema": "galdr/state@2"})
        self.scene_ids = set(loaded.scenes)
        self.sites: list[Site] = []
        self.ruleset: Ruleset | None = None

    def resolve_ruleset(self, doc: SourceDoc) -> None:
        """Load the game's ruleset and check the options the game sets."""
        use = self.game.ruleset
        try:
            self.ruleset = load_ruleset(use.use)
        except PackageError as exc:
            for issue in exc.issues:
                if issue.line is None:
                    self.issues.append(_issue(doc, ("ruleset", "use"), issue.code,
                                              f"the ruleset {use.use}: {issue.message}."))
                else:
                    self.issues.append(issue)
            return
        own = self.loaded.rules
        if own is not None:
            self.ruleset = self.ruleset.changed_by(
                own, self.loaded.docs[GAME_RULES],
                self.loaded.tactics.tables if self.loaded.tactics is not None else ())
        declared = self.ruleset.info.options
        for name, value in use.options.items():
            option = declared.get(name)
            if option is None:
                self._unknown(doc, ("ruleset", "options", name), f"the option of {use.use}",
                              name, set(declared))
            elif not any(value is one or (isinstance(value, str) and value == one)
                         for one in option.values):
                self.issues.append(_issue(
                    doc, ("ruleset", "options", name), "err.invalid_ref",
                    f"the option {name} is one of {', '.join(map(_yaml, option.values))}, "
                    f"not {_yaml(value)}.",
                ))

    def narration(self, doc: SourceDoc) -> None:
        """Check that somebody says what the rules decide where the narrator is not asked to."""
        told = self.game.narration
        if told is not None and told.others == "written" and self.game.announcer is None:
            where = "combat" if told.combat == "written" else "npc_narration"
            self.issues.append(_issue(doc, ("narration", where), "err.invalid", (
                "a fight told in written lines needs an announcer, or nobody says what the rules "
                "decide; add announcer to this file.")))

    def physical_dice(self, doc: SourceDoc) -> None:
        """Check the kinds of check whose die the players roll themselves."""
        announcer = self.game.announcer
        if self.ruleset is None or announcer is None:
            return
        kinds = self.ruleset.checks.kinds
        for index, kind in enumerate(announcer.physical_dice or ()):
            here = ("announcer", "physical_dice", index)
            if kind not in kinds:
                self._unknown(doc, here, f"the check kind of {self.game.ruleset.use}", kind,
                              {name for name, one in kinds.items() if one.versus in ("dc", "ac")})
            elif kinds[kind].versus not in ("dc", "ac"):
                self.issues.append(_issue(doc, here, "err.invalid_ref", (
                    f"a {kind} is more than one roll, so no one player can say its die; "
                    "leave it out and the engine rolls it.")))

    def words(self) -> TemplateWords | None:
        """The words of the game's language, its overrides included; None when it has no package."""
        own = next((o for _, o in self.loaded.lang.values() if o.locale == self.game.language), None)
        try:
            return load_lang(self.game.language, own.override if own else None).words
        except PackageError:
            return None  # the issues on the language and its override say why

    def ruleset_words(self, doc: SourceDoc, override: LangOverrideFile | None) -> None:
        """Check that the game's language has a word for each of the ruleset's names."""
        if self.ruleset is None:
            return
        try:
            lang = load_lang(self.game.language, override.override if override else None)
        except PackageError:
            return  # the issues on the language and its override say why
        plain = load_ruleset(self.game.ruleset.use)
        if self.game.announcer is not None and self.game.announcer.physical_dice:
            self.issues += [_issue(doc, ("announcer", "physical_dice"), "err.missing_lang_key",
                                   f"{message}.") for message in dice_issues(lang, plain)]
        for message in ruleset_word_issues(lang, plain):
            self.issues.append(_issue(doc, ("language",), "err.missing_lang_key", f"{message}."))
        lang = with_rule_words(lang, self.loaded.rules)
        if self.loaded.rules is not None and not self.issues:
            self.issues += [_issue(self.loaded.docs[GAME_RULES], (), "err.missing_lang_key",
                                   f"{message}.")
                            for message in ruleset_word_issues(lang, self.ruleset)]
        own: list[tuple[str, DataPath, ItemAction | EncounterAction]] = [
            ("content/items.yaml", (item_id, "actions", index), action)
            for item_id, item in (self.loaded.items.items if self.loaded.items else {}).items()
            for index, action in enumerate(item.actions)]
        own += [(rel, ("extra_actions", index), action)
                for rel, encounter in self.loaded.encounters.values()
                for index, action in enumerate(encounter.extra_actions or ())]
        for rel, here, action in own:
            for reason in action.legal_when:
                self.issues += [_issue(self.loaded.docs[rel], (*here, "legal_when", reason),
                                       "err.missing_lang_key", f"{message}.")
                                for message in reason_issues(lang, [reason])]

    def own_rules(self, items: Mapping[str, Item]) -> None:
        """Check what ``rules.yaml`` changes, with all that it leaves as the ruleset has it."""
        from galdr.rules.modes import rule_issues

        own, loaded = self.loaded.rules, self.loaded
        if own is None or self.ruleset is None or loaded.cast is None:
            return
        doc, base = loaded.docs[GAME_RULES], load_ruleset(self.game.ruleset.use)
        for name, action in own.actions.items():
            if name not in base.actions and action.label is None:
                self.issues.append(_issue(doc, ("actions", name), "err.missing_field", (
                    f"the ruleset has no action {name}, so it needs a label, examples and a "
                    "narration of its own.")))
            self.slot_words(doc, ("actions", name), action)
            if action.instead_of is not None:
                here = ("actions", name, "instead_of")
                if action.instead_of == name:
                    self.issues.append(_issue(doc, here, "err.invalid", (
                        f"'{name}' cannot take its own place; name the action it is said "
                        "instead of.")))
                elif action.instead_of not in self.ruleset.actions:
                    self._unknown(doc, here, "the action", action.instead_of,
                                  set(self.ruleset.actions))
        for name, order in (own.orders or {}).items():
            if name not in base.orders and order.words is None:
                self.issues.append(_issue(doc, ("orders", name), "err.missing_field", (
                    f"the ruleset has no order {name}, so it needs words of its own.")))
            for key, text, slots in order.words.texts() if order.words is not None else ():
                self.issues += [_issue(doc, ("orders", name, "words", key), "err.template",
                                       f"{message}.") for message in slot_issues(text, slots)]
        for name, condition in own.conditions.items():
            if name not in base.conditions and condition.word is None:
                self.issues.append(_issue(doc, ("conditions", name), "err.missing_field", (
                    f"the ruleset has no condition {name}, so it needs a word of its own.")))
        for name, number in own.numbers.items():
            if name not in base.numbers and number.name is None:
                self.issues.append(_issue(doc, ("numbers", name), "err.missing_field", (
                    f"the ruleset has no number {name}, so it needs a name of its own.")))
        if own.hp_per_level is not None and base.progression is None:
            self.issues.append(_issue(doc, ("hp_per_level",), "err.invalid_ref", (
                f"{base.ref} has no progression.yaml, so no level adds hit points.")))
        decls = declarations(self.state, loaded.party, loaded.cast, list(loaded.scenes),
                             loaded.reads, self.ruleset)
        self.issues += rule_issues(self.ruleset, with_combatants(
            mode_declarations(decls, self.ruleset, items),
            [encounter for _, encounter in loaded.encounters.values()], in_all=True), self.words())
        # A sound the ruleset asks for by itself is one a game may do without.
        for path, cue in _cues_in(doc.data):
            if cue not in base.cues():
                self.cue(doc, path, cue)

    def unused(self, content: Mapping[str, Any]) -> None:
        """Stop a name that ``rules.yaml`` adds and nothing in the package uses."""
        own = self.loaded.rules
        if own is None:
            return
        base = load_ruleset(self.game.ruleset.use)
        # A moment's words can hold its name, so only an effect that raises it counts.
        raised = set(_raised(content))
        for name in (one for one in own.orders or () if one not in {*base.orders, *raised}):
            self.issues.append(_issue(
                self.loaded.docs[GAME_RULES], ("orders", name), "err.unknown_ref",
                f"nothing in the game has the effect moment with {name}, so an order for it can "
                "never be carried out.", suggestion=suggest(name, {*base.orders, *raised})))
        parts: dict[DataPath, tuple[str, Collection[str], Collection[str]]] = {
            ("damage_types",): ("kind of damage", own.damage_types, base.info.damage_types),
            ("weapon_categories",): (
                "kind of weapon", own.weapon_categories, base.info.weapon_categories),
            ("actor", "budget"): ("part of a turn", own.actor.budget, base.info.actor.budget),
            ("actor", "derived"): ("derived value", own.actor.derived, base.info.actor.derived),
            ("range_bands",): ("range band", own.range_bands, base.info.range_bands),
            ("conditions",): ("condition", own.conditions, base.conditions),
            ("numbers",): ("number", own.numbers, base.numbers),
            ("menus",): ("menu", own.menus, base.menus),
            ("actions",): ("action", own.actions, base.actions),
            ("rules",): ("rule", own.rules, base.rules),
            ("modes",): ("mode", own.modes, base.modes),
        }
        changes = content["rules"]
        used = {*_names({key: part for key, part in content.items() if key != "rules"}),
                *_names(changes.get("weapon_range"))}
        for path in parts:
            entries = changes
            for key in path:
                entries = entries[key]
            if isinstance(entries, dict):
                used.update(_names(list(entries.values())))
        for path, (what, added, there) in parts.items():
            for index, name in enumerate(added):
                if name not in there and name not in used:
                    at = index if isinstance(added, list) else name
                    self.issues.append(_issue(
                        self.loaded.docs[GAME_RULES], (*path, at), "err.unknown_ref",
                        f"the ruleset has no {what} '{name}' to replace, and nothing in the game "
                        "uses one.", suggestion=suggest(name, set(there))))

    def spoken_names(
        self, doc: SourceDoc, present: list[str], cast: CastFile, small_words: Collection[str]
    ) -> None:
        """Stop two present cast members whose spoken names begin with the same word (decision 32).

        A name that begins with one of the language's small words is a description, such as
        ``the woman with the chisel``. The players say all of it, so it is compared whole.
        """
        first: dict[str, str] = {}
        for member in present:
            if member not in cast.members:
                continue
            spoken = (cast.members[member].name, *cast.members[member].spoken_aliases)
            for name in spoken:
                phrase = normalize_phrase(name)
                word = phrase.split(" ")[0]
                if word in small_words:
                    word = phrase
                other = first.setdefault(word, member)
                if word and other != member:
                    self.issues.append(_issue(
                        doc, ("present",), "err.invalid_name",
                        f"{other} and {member} are both present, and a spoken name of each "
                        f"begins with '{word}'; a player could not tell them apart.",
                    ))

    def party_scores(self, doc: SourceDoc, party: PartyFile) -> None:
        """Check ``party.yaml`` against the ruleset: its creation method and every score."""
        ruleset = self.ruleset
        if ruleset is None:
            return
        creation = ruleset.abilities_file.creation
        methods = {creation.id} if creation is not None else set()
        if party.creation not in methods:
            self._unknown(doc, ("creation",), "the creation method", party.creation, methods)
        if ruleset.progression is not None and party.level > ruleset.highest_level:
            self.issues.append(_issue(doc, ("level",), "err.invalid_ref", (
                f"the party is at level {party.level}, and the last level of {ruleset.ref} is "
                f"{ruleset.highest_level}.")))
        for role_id, role in party.roles.items():
            self.proficiencies(doc, ("roles", role_id, "proficiencies"), role.proficiencies)
        for pc_id, pc in party.pcs.items():
            self.scores(doc, ("pcs", pc_id, "abilities"), pc.abilities)
            self.carried(doc, ("pcs", pc_id, "items"), pc.items)
            self.numbers(doc, ("pcs", pc_id, "numbers"), pc.numbers or {})
            if pc.tactics is not None and pc.tactics not in self.tables():
                self._unknown(doc, ("pcs", pc_id, "tactics"), "the tactics table", pc.tactics,
                              set(self.tables()))

    def proficiencies(self, doc: SourceDoc, path: DataPath, known: Proficiencies) -> None:
        """Check that proficiencies name the ruleset's abilities, skills and weapon categories."""
        ruleset = self.ruleset
        if ruleset is None:
            return
        for key, what, names in (
            ("saves", "the ability", ruleset.abilities), ("skills", "the skill", ruleset.skills),
            ("weapons", "the weapon category", ruleset.info.weapon_categories),
        ):
            for index, name in enumerate(getattr(known, key)):
                if name not in names:
                    self._unknown(doc, (*path, key, index), what, name, set(names))

    def carried(self, doc: SourceDoc, path: DataPath, carried: list[str]) -> None:
        """Check that what someone carries is among the game's items, each thing once."""
        items = self.loaded.items.items if self.loaded.items is not None else {}
        for index, item in enumerate(carried):
            if item not in items:
                self._unknown(doc, (*path, index), "the item", item, set(items))
            elif item in carried[:index]:
                self.issues.append(_issue(doc, (*path, index), "err.duplicate_id",
                                          f"the item '{item}' is listed twice."))

    def numbers(self, doc: SourceDoc, path: DataPath, begins: dict[str, int]) -> None:
        """Check that what someone begins with names the game's own numbers, within their limits."""
        there = self.ruleset.numbers if self.ruleset is not None else {}
        for name, value in begins.items():
            if name not in there:
                self._unknown(doc, (*path, name), "the number", name, set(there))
            elif not there[name].holds(value):
                self.issues.append(_issue(doc, (*path, name), "err.invalid",
                                          f"{name} {value} is {there[name].limits}."))

    def scores(self, doc: SourceDoc, path: DataPath, abilities: dict[str, int]) -> None:
        """Check that ability scores name the ruleset's abilities and stay within its bounds."""
        ruleset = self.ruleset
        if ruleset is None:
            return
        scores = ruleset.abilities_file.scores
        for ability, score in abilities.items():
            here = (*path, ability)
            if ability not in ruleset.abilities:
                self._unknown(doc, here, "the ability", ability, set(ruleset.abilities))
            elif not scores.min <= score <= scores.max:
                self.issues.append(_issue(
                    doc, here, "err.invalid",
                    f"the score {score} is outside {scores.min} to {scores.max}.",
                ))

    def check(self, doc: SourceDoc, check: dict[str, Any], path: DataPath,
              outcomes: dict[str, Any], outcomes_path: DataPath) -> None:
        """Type one check against the ruleset: its kind, ability, skill, dc and outcomes."""
        ruleset = self.ruleset
        if ruleset is None:
            return
        name = ruleset.ref
        use = check["use"]
        if use not in ruleset.checks.kinds:
            self._unknown(doc, (*path, "use"), f"the check kind of {name}", use,
                          set(ruleset.checks.kinds))
            return
        kind = ruleset.kind(use)
        if kind.ability != "named":
            self.issues.append(_issue(doc, (*path, "use"), "err.not_playable", (
                f"the ruleset's rules roll {use} in an encounter; a scene cannot.")))
            return
        ability = check.get("ability")
        if ability is None:
            self.issues.append(_issue(doc, path, "err.invalid_ref", f"a {use} names an ability."))
        elif ability not in ruleset.abilities:
            self._unknown(doc, (*path, "ability"), f"the ability of {name}", ability,
                          set(ruleset.abilities))
        skill = check.get("skill")
        if skill is not None:
            if kind.skill == "none":
                self.issues.append(_issue(doc, (*path, "skill"), "err.invalid_ref",
                                          f"a {use} names no skill."))
            elif skill not in ruleset.skills:
                self._unknown(doc, (*path, "skill"), f"the skill of {name}", skill,
                              set(ruleset.skills))
        if kind.versus in ("dc", "group") and check.get("dc") is None:
            self.issues.append(_issue(doc, path, "err.invalid_ref", f"a {use} needs a dc."))
        for key in ("advantage_when", "disadvantage_when"):
            if check.get(key) is not None and not ruleset.checks.advantage:
                self.issues.append(_issue(doc, (*path, key), "err.invalid_ref",
                                          f"{name} has no advantage or disadvantage."))
        keys = set(ruleset.outcome_keys(use))
        for key in outcomes:
            if key not in keys:
                self._unknown(doc, (*outcomes_path, key), f"the outcome of a {use}", key, keys)

    def items(self) -> dict[str, Item]:
        """Check every item against the ruleset, and return the items by id."""
        file, ruleset = self.loaded.items, self.ruleset
        items = file.items if file is not None else {}
        if ruleset is None or not items:
            return items
        doc = self.loaded.docs["content/items.yaml"]
        for item_id, item in items.items():
            if item_id in ruleset.actions:
                self.issues.append(_issue(doc, (item_id,), "err.duplicate_id", (
                    f"the item's id '{item_id}' is also an action of {ruleset.ref}; give it "
                    "another.")))
            for key, what, names in (
                ("category", "the weapon category", ruleset.info.weapon_categories),
                ("ability", "the ability", ruleset.abilities),
                ("damage_type", "the damage type", ruleset.info.damage_types),
            ):
                name = getattr(item, key)
                if name is not None and name not in names:
                    self._unknown(doc, (item_id, key), what, name, set(names))
            if item.range is not None and item.range not in ruleset.info.range_bands:
                self._unknown(doc, (item_id, "range"), f"the range band of {ruleset.ref}",
                              item.range, set(ruleset.info.range_bands))
            if item.recharge is not None and item.recharge not in ruleset.rests:
                there = f"those that do are {', '.join(sorted(ruleset.rests))}" \
                    if ruleset.rests else f"{ruleset.ref} has none that does"
                self.issues.append(_issue(
                    doc, (item_id, "recharge"), "err.unknown_ref",
                    f"'{item.recharge}' is no rest that gives charges back; {there}.",
                    suggestion=suggest(item.recharge, ruleset.rests)))
            if item.damage is not None:
                try:
                    parse_dice(item.damage)
                except ExprError as exc:
                    self.issues.append(_issue(doc, (item_id, "damage"), exc.code, f"{exc}"))
            for index, action in enumerate(item.actions):
                self.slot_words(doc, (item_id, "actions", index), action)
                for effect in nested(action.do):
                    if effect.cue is not None:
                        self.cue(doc, (item_id, "actions", index, "do"), effect.cue.id)
        return items

    def _unknown(
        self, doc: SourceDoc, path: DataPath, what: str, ref: str, known: set[str]
    ) -> None:
        self.issues.append(
            _issue(
                doc,
                path,
                "err.unknown_ref",
                f"{what} '{ref}' does not exist.",
                suggestion=suggest(ref, known),
            )
        )

    def scene_ref(self, doc: SourceDoc, path: DataPath, ref: str, folder: str) -> str:
        qualified = _qualify(ref, folder)
        if qualified not in self.scene_ids:
            self._unknown(doc, path, "the scene", qualified, self.scene_ids)
        return qualified

    def cast_ref(self, doc: SourceDoc, path: DataPath, ref: str) -> None:
        if ref not in self.cast_ids:
            self._unknown(doc, path, "the cast member", ref, self.cast_ids)

    def effects(self, doc: SourceDoc, effects: list[Any], path: DataPath, folder: str) -> None:
        """Resolve a list of dumped effects in place, with the lists nested in them."""
        for index, effect in enumerate(effects):
            here = (*path, index)
            if "goto" in effect:
                effect["goto"] = self.scene_ref(doc, (*here, "goto"), effect["goto"], folder)
            if "line" in effect:
                self.cast_ref(doc, (*here, "line", "cast"), effect["line"]["cast"])
            if "cue" in effect:
                self.cue(doc, (*here, "cue", "id"), effect["cue"]["id"])
            if "set" in effect:
                for key, value in effect["set"].items():
                    self.variable(doc, (*here, "set", key), key, value)
            if "add" in effect:
                for key in effect["add"]:
                    self.variable(doc, (*here, "add", key), key, None)
            if "start" in effect:
                encounter = effect["start"]["encounter"]
                if encounter not in self.loaded.encounters:
                    self._unknown(doc, (*here, "start", "encounter"), "the encounter", encounter,
                                  set(self.loaded.encounters))
            if "keep_line" in effect:
                flags = self.state.flags
                for key in ("text", "speaker"):
                    ref = effect["keep_line"][key]
                    if ref.partition(".")[2] not in flags:
                        self._unknown(doc, (*here, "keep_line", key), "the flag", ref,
                                      {f"flag.{f}" for f in flags})
            for branch in ("then", "else"):
                if branch in effect:
                    self.effects(doc, effect[branch], (*here, branch), folder)
            if "for_each" in effect:
                self.effects(doc, effect["for_each"]["do"], (*here, "for_each", "do"), folder)
            if "check" in effect:
                outcomes = effect["check"]["outcomes"]
                self.check(doc, effect["check"], (*here, "check"), outcomes,
                           (*here, "check", "outcomes"))
                for tier, listed in outcomes.items():
                    self.effects(doc, listed, (*here, "check", "outcomes", tier), folder)

    def cue(self, doc: SourceDoc, path: DataPath, cue: str) -> None:
        """Check that the game has a sound it asks for itself."""
        voices = self.loaded.voices
        system = voices.system if voices is not None else None
        cues = set((system.cues if system is not None else None) or ())
        if cue not in cues:
            self._unknown(doc, path, "the sound", cue, cues)

    def variable(self, doc: SourceDoc, path: DataPath, ref: str, value: Any) -> None:
        """Check that a ``set`` or ``add`` names a declared variable, and a literal's type.

        A value that is an expression is type-checked with every other
        expression (``galdr.pkg.expressions``).
        """
        namespace, _, name = ref.partition(".")
        if namespace not in ("flag", "counter"):
            self.issues.append(_issue(doc, path, "err.unknown_ref",
                                      f"set writes a flag or a counter, not '{ref}'."))
            return
        if namespace == "counter":
            counters = self.state.counters
            if name not in counters:
                self._unknown(doc, path, "the counter", ref, {f"counter.{c}" for c in counters})
            elif value is not None and isinstance(value, bool):
                message = f"{ref} is a counter, not true or false."
                self.issues.append(_issue(doc, path, "err.type_mismatch", message))
            return
        flags = self.state.flags
        if name not in flags:
            self._unknown(doc, path, "the flag", ref, {f"flag.{f}" for f in flags})
            return
        flag = flags[name]
        if flag.type in ("text", "actor"):
            if not isinstance(value, str):
                message = (
                    f"{ref} is {'text' if flag.type == 'text' else 'an actor'}; its value is an "
                    "expression, such as \"'words'\" or speaker."
                )
                self.issues.append(_issue(doc, path, "err.type_mismatch", message))
            return
        if not is_literal_value(flag_decl(name, flag), value):
            return
        if flag.type == "bool" and not isinstance(value, bool):
            self.issues.append(
                _issue(doc, path, "err.type_mismatch", f"{ref} is true or false, not {value!r}.")
            )
        elif flag.type == "enum" and (isinstance(value, bool) or value not in flag.values):
            self.issues.append(
                _issue(
                    doc,
                    path,
                    "err.type_mismatch",
                    f"{ref} takes one of {', '.join(flag.values)}, not {value!r}.",
                    suggestion=suggest(str(value), flag.values),
                )
            )

    def stat_blocks(self) -> dict[str, StatBlock]:
        """Check every stat block against the ruleset, and return the blocks by id."""
        file = self.loaded.statblocks
        blocks = file.blocks if file is not None else {}
        items = self.loaded.items.items if self.loaded.items is not None else {}
        for block_id, block in blocks.items():
            doc = self.loaded.docs["content/statblocks.yaml"]
            self.scores(doc, (block_id, "abilities"), block.abilities)
            self.proficiencies(doc, (block_id, "proficiencies"), block.proficiencies)
            self.carried(doc, (block_id, "items"), block.items)
            self.numbers(doc, (block_id, "numbers"), block.numbers or {})
            for index, item in enumerate(block.items):
                if item in items and items[item].kind != "weapon":
                    self.issues.append(_issue(doc, (block_id, "items", index), "err.not_playable", (
                        f"a stat block carries weapons, and '{item}' is a {items[item].kind}; no "
                        "creature can choose to use one yet.")))
            struck = block.reaction_weapon
            if struck is not None and (
                    struck not in block.items or struck not in items or items[struck].ranged):
                self.issues.append(_issue(doc, (block_id, "reaction_weapon"), "err.invalid_ref", (
                    f"'{struck}' is not one of the melee weapons in the block's items.")))
            for index, item in enumerate(block.multiattack):
                if item not in block.items:
                    self.issues.append(_issue(doc, (block_id, "multiattack", index),
                                              "err.invalid_ref", (
                        f"'{item}' is not one of the weapons in the block's items.")))
            self.written_lines(doc, (block_id, "lines"), block.lines or {})
            tables = self.tables()
            if block.tactics is not None and block.tactics not in tables:
                self._unknown(doc, (block_id, "tactics"), "the tactics table", block.tactics,
                              set(tables))
            types = self.ruleset.info.damage_types if self.ruleset is not None else []
            for key in ("immune", "resist", "vulnerable"):
                for index, kind in enumerate(getattr(block, key)):
                    if self.ruleset is not None and kind not in types:
                        self._unknown(doc, (block_id, key, index), "the damage type", kind,
                                      set(types))
        return blocks

    def written_lines(self, doc: SourceDoc, here: DataPath, lines: dict[str, list[str]]) -> None:
        """Check a stat block's lines: what each is for, and the slots it says."""
        facts = fact_slots()
        conditions = self.ruleset.conditions if self.ruleset is not None else {}
        of_conditions = sorted(fact for fact, slots in facts.items() if "condition" in slots)
        for key, texts in lines.items():
            fact, _, condition = key.partition(".")
            if fact not in facts:
                self._unknown(doc, (*here, key), "the outcome", fact, set(facts))
                continue
            if condition and fact not in of_conditions:
                self.issues.append(_issue(doc, (*here, key), "err.invalid", (
                    f"'{fact}' is said of no condition; only {' and '.join(of_conditions)} take "
                    "one after a dot.")))
            elif condition and self.ruleset is not None and condition not in conditions:
                self._unknown(doc, (*here, key), "the condition", condition, set(conditions))
            for index, text in enumerate(texts):
                self.issues += [_issue(doc, (*here, key, index), "err.template", f"{message}.")
                                for message in slot_issues(text, facts[fact])]

    def gives_up(self, doc: SourceDoc, encounter: EncounterFile) -> None:
        """Check that the turn of a player who gets nowhere has a way to go on without them."""
        assert self.ruleset is not None
        for name, state in self.ruleset.modes[encounter.mode].states.items():
            menu = self.ruleset.menus.get(state.await_.menu, ()) if state.await_ is not None else ()
            if state.await_ is not None and not any(
                    self.ruleset.actions[one].gives_up_turn for one in menu
                    if one in self.ruleset.actions):
                self.issues.append(_issue(doc, ("patience", "pass_after"), "err.not_playable", (
                    f"the mode {encounter.mode} waits for a player in its state '{name}' with a "
                    "menu where no action only gives the turn up.")))

    def happenings(self, doc: SourceDoc, encounter: EncounterFile, data: dict[str, Any]) -> None:
        """Resolve an encounter's clock and its own actions: names, checks, words and exits."""
        listed: list[tuple[DataPath, list[Any], Sequence[Effect]]] = []
        if encounter.clock is not None:
            listed.append((("clock", "on_round_start"), data["clock"]["on_round_start"],
                           encounter.clock.on_round_start))
        taken = {**dict.fromkeys(self.loaded.items.items if self.loaded.items else (), "an item"),
                 **dict.fromkeys(self.ruleset.actions if self.ruleset is not None else (),
                                 "an action of the ruleset")}
        for index, action in enumerate(encounter.extra_actions or ()):
            here, dumped = ("extra_actions", index), data["extra_actions"][index]
            if action.id in taken:
                self.issues.append(_issue(doc, (*here, "id"), "err.duplicate_id", (
                    f"'{action.id}' is {taken[action.id]} already, so the action needs another "
                    "id.")))
            taken[action.id] = "another action of the encounter"
            self.slot_words(doc, here, action)
            if action.check is not None:
                self.check(doc, dumped["check"], (*here, "check"), dumped["outcomes"],
                           (*here, "outcomes"))
            listed.append(((*here, "do"), dumped["do"], action.do))
            listed += [((*here, "outcomes", tier), dumped["outcomes"][tier], effects)
                       for tier, effects in action.outcomes.items()]
        for path, dumped_effects, effects in listed:
            self.effects(doc, dumped_effects, path, "")
            for effect in nested(effects):
                if effect.exit is not None and effect.exit not in encounter.exits:
                    self._unknown(doc, path, "the exit", effect.exit, set(encounter.exits))

    def slot_words(self, doc: SourceDoc, here: DataPath,
                   action: ItemAction | EncounterAction | GameRuleAction) -> None:
        """The slots an action's own words name are slots it has."""
        own = isinstance(action, GameRuleAction)
        told, ordered = (action.told, action.ordered) if own else (None, None)
        for key, texts, slots in (("label", [action.label], action.slots),
                                  ("examples", action.examples, action.slots),
                                  ("narration", [action.narration], action.slots),
                                  ("ordered", [ordered], action.slots),
                                  ("told", [told], {*action.slots, "name"})):
            for text in texts:
                self.issues += [_issue(doc, (*here, key), "err.template", f"{message}.")
                                for message in slot_issues(text or "", slots)]
        for key in ("verbs", "when_said"):
            for index, said in enumerate(getattr(action, key, None) or ()):
                if "{{" in said or not normalize_phrase(said):
                    self.issues.append(_issue(doc, (*here, key, index), "err.invalid", (
                        f"'{said}' is no word a player can say; {key} are words alone, and what "
                        "a slot holds is told from the rest of the line.")))

    def tables(self) -> dict[str, TacticTable]:
        """The tactics tables someone in the game can act by: the ruleset's, then its own."""
        own = self.loaded.tactics.tables if self.loaded.tactics is not None else {}
        return {**(self.ruleset.tactics if self.ruleset is not None else {}), **own}

    def tactics(self, blocks: dict[str, StatBlock]) -> dict[str, TableUse]:
        """The game's own tactics tables, each with where it is used.

        What a table names to use has to be carried by someone who acts by it.
        """
        assert self.ruleset is not None and self.loaded.tactics is not None
        assert self.loaded.cast is not None
        doc, cast = self.loaded.docs["content/tactics.yaml"], self.loaded.cast.members
        items = self.loaded.items.items if self.loaded.items is not None else {}
        every = {zone for _, one in self.loaded.encounters.values() for zone in one.zones or ()}
        users: dict[str, list[tuple[Sequence[str], EncounterFile]]] = {}
        others: set[str] = set()
        pcs = self.loaded.party.pcs.values() if self.loaded.party is not None else ()
        players = {pc.tactics for pc in pcs}
        for _, encounter in self.loaded.encounters.values():
            mode = self.ruleset.modes.get(encounter.mode)
            for one in encounter.combatants:
                ref = cast[one.ref].statblock if one.ref in cast else one.ref
                if ref not in blocks or mode is None:
                    continue
                named = blocks[ref].tactics
                for table in {named} if named is not None else {
                        state.choose.tactics for state in mode.states.values() if state.choose}:
                    users.setdefault(table, []).append((blocks[ref].items, encounter))
                    others.add(table)
            for pc in pcs:
                if pc.tactics is not None:
                    users.setdefault(pc.tactics, []).append((pc.items, encounter))
        found = {}
        for table_id, table in self.loaded.tactics.tables.items():
            by = users.get(table_id, [])
            for index, row in enumerate(table.rows):
                for number, step in enumerate(row.do):
                    if by and step.item in items \
                            and all(step.item not in carried for carried, _ in by):
                        self.issues.append(_issue(
                            doc, (table_id, "rows", index, "do", number, "item"),
                            "err.invalid_ref",
                            f"nobody who acts by {table_id} carries '{step.item}'."))
            where = [one for _, one in by] or [one for _, one in self.loaded.encounters.values()]
            found[table_id] = TableUse(
                table, every.intersection(*(one.zones or () for _, one in by)), where,
                others=table_id in others or not by,
                players=table_id in players)
        return found

    def encounter(self, rel: str, encounter: EncounterFile,
                  blocks: dict[str, StatBlock]) -> dict[str, Any]:
        """Resolve one encounter: its mode, its combatants and where its exits lead."""
        doc = self.loaded.docs[rel]
        data = _dump(encounter)
        assert self.loaded.cast is not None
        cast = self.loaded.cast.members
        party = self.loaded.party
        if party is None or not party.pcs:
            self.issues.append(_issue(doc, ("combatants",), "err.invalid_ref", (
                "an encounter needs the player characters in party.yaml.")))
        taken = {**dict.fromkeys(party.pcs if party is not None else (), "a player character"),
                 **dict.fromkeys(cast, "a cast member")}
        for index, combatant in enumerate(encounter.combatants):
            here = ("combatants", index)
            ident = combatant.id or combatant.ref
            member = cast.get(combatant.ref)
            if member is not None:
                if member.statblock is None:
                    self.issues.append(_issue(doc, (*here, "ref"), "err.invalid_ref", (
                        f"the cast member '{combatant.ref}' has no statblock in cast.yaml.")))
                elif ident != combatant.ref:
                    self.issues.append(_issue(doc, (*here, "id"), "err.invalid_ref", (
                        f"the cast member '{combatant.ref}' keeps its own id in an encounter.")))
                elif taken[ident] == "a combatant":
                    self.issues.append(_issue(doc, here, "err.duplicate_id", (
                        f"the cast member '{ident}' is in the encounter twice.")))
                taken[combatant.ref] = "a combatant"
                continue
            if combatant.ref not in blocks:
                self._unknown(doc, (*here, "ref"), "the stat block or cast member", combatant.ref,
                              {*blocks, *(m for m, spec in cast.items() if spec.statblock)})
            if ident in taken:
                self.issues.append(_issue(doc, here, "err.duplicate_id", (
                    f"the combatant's id '{ident}' is also {taken[ident]}'s; give it an id of "
                    "its own.")))
            taken[ident] = "a combatant"
        self.zones(doc, encounter, taken)
        mode = self.ruleset.modes.get(encounter.mode) if self.ruleset is not None else None
        named = {effect.exit for effect in nested([
            *(encounter.clock.on_round_start if encounter.clock is not None else ()),
            *(one for action in encounter.extra_actions or () for one in action.effects)])}
        if self.ruleset is not None and mode is None:
            self._unknown(doc, ("mode",), f"the mode of {self.ruleset.ref}", encounter.mode,
                          set(self.ruleset.modes))
        elif mode is not None:
            for name in mode.exits:
                if name not in encounter.exits:
                    self.issues.append(_issue(doc, ("exits",), "err.missing_field", (
                        f"the mode {encounter.mode} can end in '{name}', which needs an exit.")))
            for name in encounter.exits:
                if name not in mode.exits and name not in named:
                    self._unknown(doc, ("exits", name), f"the exit of the mode {encounter.mode}",
                                  name, set(mode.exits))
            if encounter.patience is not None and encounter.patience.pass_after is not None:
                self.gives_up(doc, encounter)
        self.happenings(doc, encounter, data)
        for name, way in data["exits"].items():
            way["goto"] = self.scene_ref(doc, ("exits", name, "goto"), way["goto"], "")
            self.effects(doc, way["do"], ("exits", name, "do"), "")
        return data

    def zones(self, doc: SourceDoc, encounter: EncounterFile, taken: Mapping[str, str]) -> None:
        """Check an encounter's zones: that they hang together, and that everyone stands in one.

        Args:
            doc: The encounter's file.
            encounter: The encounter.
            taken: The ids of those who can be in an encounter, with whose they are.
        """
        zones = encounter.zones or {}
        begins: list[tuple[DataPath, str, bool]] = [
            (("combatants", index), f"'{one.id or one.ref}' needs a zone", one.zone is not None)
            for index, one in enumerate(encounter.combatants)]
        begins.append((("start_positions",), "the party needs start_positions",
                       encounter.start_positions is not None))
        for path, needs, given in begins:
            if zones and not given:
                self.issues.append(_issue(doc, path, "err.missing_field", (
                    f"{needs}, for the encounter has zones.")))
            elif given and not zones:
                self.issues.append(_issue(doc, path, "err.invalid_ref", (
                    "the encounter has no zones to begin in.")))
        for ident, zone in zones.items():
            here = ("zones", ident)
            if ident in taken:
                self.issues.append(_issue(doc, here, "err.duplicate_id", (
                    f"the zone's id '{ident}' is also {taken[ident]}'s; give it an id of its own.")))
            for index, other in enumerate(zone.adjacent):
                step = (*here, "adjacent", index)
                if other not in zones:
                    self._unknown(doc, step, "the zone", other, set(zones))
                elif other == ident or other in zone.adjacent[:index]:
                    self.issues.append(_issue(doc, step, "err.duplicate_id", (
                        f"'{other}' is the zone itself." if other == ident
                        else f"'{other}' is listed twice.")))
                elif ident not in zones[other].adjacent:
                    self.issues.append(_issue(doc, step, "err.invalid_ref", (
                        f"the zone '{other}' does not name '{ident}' as adjacent; a way between "
                        "two zones goes both ways.")))
        if zones and all(other in zones for zone in zones.values() for other in zone.adjacent):
            first = next(iter(zones))
            beyond = [ident for ident in zones if ident not in reached(zones, first)]
            if beyond:
                self.issues.append(_issue(doc, ("zones", beyond[0]), "err.invalid_ref", (
                    f"no way leads from the zone '{first}' to {', '.join(beyond)}.")))

    def _game_pack(self, game_doc: SourceDoc) -> LangPackFile | None:
        """Load the engine's language package for the game's language.

        Every game needs one, whether or not it overrides any of its texts.

        Args:
            game_doc: The loaded game.yaml, for the line of ``language``.

        Returns:
            The package, or None when the engine has none for the language;
            the issue is then recorded against ``language`` in game.yaml.
        """
        try:
            return load_lang(self.game.language).pack
        except PackageError as exc:
            message = exc.issues[0].message if exc.issues else "it cannot be loaded."
            self.issues.append(_issue(game_doc, ("language",), "err.missing_lang_pack", message))
            return None

    def _check_overrides(
        self, doc: SourceDoc, override: LangOverrideFile, pack: LangPackFile | None
    ) -> None:
        """Check a language override against the engine's package for its locale.

        Args:
            doc: The loaded ``lang/<locale>.yaml``.
            override: The validated overrides.
            pack: The engine's package for the game's language; None when it
                is missing, which the issue on game.yaml already reports.
        """
        if pack is None:
            return
        _, issues = override_issues(pack, override.override, doc, doc.file)
        self.issues.extend(issues)

    def _check_files(self) -> list[PackageIssue]:
        """Check ``proofs.yaml`` and the files under ``tests/`` against the package."""
        loaded = self.loaded
        scenes = {ref: scene for ref, (_, scene) in loaded.scenes.items()}
        decls = declarations(self.state, loaded.party, loaded.cast, list(scenes), loaded.reads,
                             self.ruleset)
        return check_files(
            loaded.checks, loaded.docs, decls, scenes, self.state, loaded.party,
            sorted(self.cast_ids), (self.game.players.min, self.game.players.max), self.ruleset,
            {ident: one for ident, (_, one) in loaded.encounters.items()},
            loaded.items.items if loaded.items is not None else {},
            [evening.id for evening in self.game.evenings],
        )

    def run(self) -> dict[str, Any]:
        """Resolve everything and return the compiled content without its hash."""
        loaded = self.loaded
        docs = loaded.docs
        game = _dump(self.game)
        game_doc = docs["game.yaml"]
        game_pack = self._game_pack(game_doc)
        small_words = set(game_pack.matcher.small_words) if game_pack is not None else set()
        self.resolve_ruleset(game_doc)
        self.physical_dice(game_doc)
        self.narration(game_doc)
        game["start"] = self.scene_ref(game_doc, ("start",), game["start"], "")
        for index, evening in enumerate(game["evenings"]):
            path = ("evenings", index, "start")
            evening["start"] = self.scene_ref(game_doc, path, evening["start"], "")
            if not evening["start"].startswith(f"{evening['id']}/"):
                self.issues.append(
                    _issue(
                        game_doc,
                        path,
                        "err.invalid_ref",
                        f"the evening '{evening['id']}' starts outside its folder "
                        f"scenes/{evening['id']}/.",
                    )
                )

        voice_ids = set(loaded.voices.voices) if loaded.voices else set()
        scenes: dict[str, Any] = {}
        scene_docs: dict[str, SourceDoc] = {}
        for qualified, (rel, scene) in sorted(loaded.scenes.items()):
            doc = docs[rel]
            folder, _, stem = qualified.rpartition("/")
            if scene.id != stem:
                self.issues.append(
                    _issue(
                        doc,
                        ("id",),
                        "err.invalid_ref",
                        f"the scene id '{scene.id}' must be the file name '{stem}'.",
                    )
                )
            data = _dump(scene)
            for index, member in enumerate(data["present"]):
                self.cast_ref(doc, ("present", index), member)
            self.spoken_names(doc, scene.present, loaded.cast, small_words)
            for member, voice in data["voices"].items():
                if voice not in voice_ids:
                    self._unknown(doc, ("voices", member), "the voice", voice, voice_ids)
            if "route" in data:
                route = data["route"]
                route["goto"] = self.scene_ref(doc, ("route", "goto"), route["goto"], folder)
            rooms = set(self.game.rooms)
            if data.get("location") is not None and data["location"] not in rooms:
                self._unknown(doc, ("location",), "the room", data["location"], rooms)
            for room in list(data["exits"]):
                if room not in rooms:
                    self._unknown(doc, ("exits", room), "the room", room, rooms)
                data["exits"][room] = self.scene_ref(doc, ("exits", room), data["exits"][room],
                                                     folder)
            for index, segment in enumerate(data["opening"]):
                for speaker in segment:
                    self.cast_ref(doc, ("opening", index, speaker), speaker)
            self.effects(doc, data["on_enter"], ("on_enter",), folder)
            for a_index, action in enumerate(data["actions"]):
                if action.get("check") is not None:
                    self.check(doc, action["check"], ("actions", a_index, "check"),
                               action["outcomes"], ("actions", a_index, "outcomes"))
                self.effects(doc, action["do"], ("actions", a_index, "do"), folder)
                for m_index, member in enumerate(action["addressees"]):
                    self.cast_ref(doc, ("actions", a_index, "addressees", m_index), member)
                for tier, effects in action["outcomes"].items():
                    self.effects(doc, effects, ("actions", a_index, "outcomes", tier), folder)
            for t_index, trigger in enumerate(data["triggers"]):
                self.effects(doc, trigger["do"], ("triggers", t_index, "do"), folder)
            scenes[qualified] = data
            scene_docs[qualified] = doc
        for qualified, data in scenes.items():
            for room, target in data["exits"].items():
                if target in scenes and scenes[target].get("location") != room:
                    self.issues.append(_issue(
                        scene_docs[qualified], ("exits", room), "err.invalid_ref",
                        f"the exit to '{room}' arrives in {target}, which is not in that room.",
                    ))

        items, blocks = self.items(), self.stat_blocks()
        self.own_rules(items)
        encounters = {
            ident: self.encounter(rel, encounter, blocks)
            for ident, (rel, encounter) in sorted(loaded.encounters.items())
        }
        modes = self.ruleset.modes if self.ruleset is not None else {}
        most = loaded.game.limits.steps_per_turn
        # A mode with a fault can lead nowhere, or round for ever.
        for name in sorted({one.mode for _, one in loaded.encounters.values()} & set(modes)) \
                if not self.issues else ():
            if modes[name].most_steps > most:
                self.issues.append(_issue(
                    docs["game.yaml"], ("limits", "steps_per_turn"), "err.invalid",
                    f"the mode {name} passes up to {modes[name].most_steps} states in one turn, "
                    f"and steps_per_turn is {most}.",
                ))

        state = _dump(self.state)
        state_doc = docs.get("state.yaml", SourceDoc(file="state.yaml", data=None))
        for hook, effects in state["hooks"].items():
            self.effects(state_doc, effects, ("hooks", hook), "")

        cast = _dump(loaded.cast)
        cast_doc = docs["cast.yaml"]
        taken = {"speaker": "the name of who speaks", **dict.fromkeys(
            loaded.party.pcs if loaded.party is not None else (), "a player character's")}
        for member_id, member in loaded.cast.members.items():
            if member.voice not in voice_ids:
                self._unknown(cast_doc, (member_id, "voice"), "the voice", member.voice, voice_ids)
            # Effects name creatures and player characters in the same way.
            if member.statblock is not None and member_id in taken:
                self.issues.append(_issue(cast_doc, (member_id,), "err.duplicate_id", (
                    f"the cast member '{member_id}' has a statblock, so its id cannot also be "
                    f"{taken[member_id]}.")))
            if member.statblock is not None and member.statblock not in blocks:
                self._unknown(cast_doc, (member_id, "statblock"), "the stat block",
                              member.statblock, set(blocks))

        party = _dump(loaded.party) if loaded.party else None
        if loaded.party is not None:
            roles = set(loaded.party.roles)
            for pc_id, pc in loaded.party.pcs.items():
                if pc.role is not None and pc.role not in roles:
                    path = ("pcs", pc_id, "role")
                    self._unknown(docs["party.yaml"], path, "the role", pc.role, roles)
            self.party_scores(docs["party.yaml"], loaded.party)

        lang: dict[str, Any] = {}
        for rel, (_, override) in sorted(loaded.lang.items()):
            doc = docs[rel]
            stem = rel.removeprefix("lang/").removesuffix(".yaml")
            if override.locale != stem:
                self.issues.append(
                    _issue(
                        doc,
                        ("locale",),
                        "err.invalid_ref",
                        f"the file for locale '{override.locale}' must be "
                        f"lang/{override.locale}.yaml.",
                    )
                )
            elif override.locale != self.game.language:
                self.issues.append(
                    _issue(
                        doc,
                        ("locale",),
                        "err.invalid_ref",
                        f"the game's language is {self.game.language}, not {override.locale}.",
                    )
                )
            else:
                self._check_overrides(doc, override, game_pack)
            lang[override.locale] = _dump(override)

        tactics = self.tactics(blocks) if loaded.tactics is not None \
            and self.ruleset is not None and loaded.cast is not None else {}
        if not self.issues and game_pack is not None:
            own = next((o for _, o in loaded.lang.values() if o.locale == self.game.language), None)
            self.ruleset_words(game_doc, own)
        if self.issues:
            return {}
        self.sites, issues = check_expressions(
            docs, self.game, self.state, loaded.party, loaded.cast, loaded.scenes, loaded.reads,
            self.words(), self.ruleset,
            loaded.encounters, items, tactics,
        )
        self.issues.extend(issues)
        self.issues.extend(self._check_files())
        content: dict[str, Any] = {
            "format": COMPILED_FORMAT,
            "engine_api": ENGINE_API,
            "game": game,
            "state": state,
            "cast": cast,
            "voices": _dump(loaded.voices) if loaded.voices else {},
            "scenes": scenes,
            "lang": lang,
        }
        if party is not None:
            content["party"] = party
            if list(party["pcs"]) != sorted(party["pcs"]):
                content["seats"] = list(party["pcs"])
        if encounters:
            content["encounters"] = encounters
        if blocks:
            content["statblocks"] = {ident: _dump(block) for ident, block in blocks.items()}
        if items:
            content["items"] = {ident: _dump(item) for ident, item in items.items()}
        if tactics:
            content["tactics"] = {ident: _dump(use.table) for ident, use in tactics.items()}
        if loaded.rules is not None:
            content["rules"] = _dump(loaded.rules)
            self.unused(content)
        return content


@dataclass(frozen=True)
class CheckedPackage:
    """A package that compiled, with what the compiled package leaves out.

    Attributes:
        package: The compiled package.
        sites: Every expression the game reads, type-checked, file by file.
        checks: The package's proofs and tests.
    """

    package: CompiledPackage
    sites: list[Site]
    checks: CheckFiles


def load_package(package_dir: Path) -> CheckedPackage:
    """Compile a game package and keep its checked expressions, proofs and tests.

    Args:
        package_dir: The package folder, which holds ``game.yaml``.

    Returns:
        The compiled package with its expressions, proofs and tests.

    Raises:
        PackageError: With every issue found, each with its file and line.
    """
    loaded = _load(package_dir)
    resolver = _Resolver(loaded)
    content = resolver.run()
    if resolver.issues:
        raise PackageError(resolver.issues)
    content["content_hash"] = content_hash(content)
    package = CompiledPackage.model_validate(content)
    if issues := evening_issues(package, loaded.docs):
        raise PackageError(issues)
    return CheckedPackage(package, resolver.sites, loaded.checks)


def compile_package(package_dir: Path) -> CompiledPackage:
    """Validate a game package, resolve its references and compile it.

    Args:
        package_dir: The package folder, which holds ``game.yaml``.

    Returns:
        The compiled package with its content hash.

    Raises:
        PackageError: With every issue found, each with its file and line.
    """
    return load_package(package_dir).package


def expression_sites(package_dir: Path) -> list[Site]:
    """Every expression the game reads, type-checked, with where it stands.

    Args:
        package_dir: The package folder.

    Returns:
        The checked expressions, file by file, without those in ``proofs.yaml``.

    Raises:
        PackageError: The package does not compile.
    """
    return load_package(package_dir).sites


def compiled_json(package: CompiledPackage) -> str:
    """Return the text of ``compiled.json``: indented, sorted keys, UTF-8 text."""
    return json.dumps(_dump(package), sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def write_compiled(package: CompiledPackage, package_dir: Path) -> Path:
    """Write ``build/compiled.json`` in the package folder atomically.

    Args:
        package: The compiled package.
        package_dir: The package folder.

    Returns:
        The path written.
    """
    target = package_dir / BUILD_DIR / COMPILED_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(compiled_json(package), encoding="utf-8", newline="\n")
    os.replace(tmp, target)
    return target


def load_compiled(path: Path) -> CompiledPackage:
    """Read a ``compiled.json`` and check its content hash.

    Args:
        path: The compiled file.

    Returns:
        The compiled package.

    Raises:
        PackageError: The file is not valid compiled JSON, or its content
            does not match its hash.
    """
    name = path.as_posix()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        package = CompiledPackage.model_validate(data)
    except (ValueError, ValidationError) as exc:
        raise PackageError(
            [PackageIssue(code="err.compiled", file=name, message=f"not a compiled package: {exc}")]
        ) from None
    if content_hash(data) != package.content_hash:
        raise PackageError(
            [
                PackageIssue(
                    code="err.hash_mismatch",
                    file=name,
                    message=(
                        "the content does not match its content_hash; compile the package again."
                    ),
                )
            ]
        )
    return package

