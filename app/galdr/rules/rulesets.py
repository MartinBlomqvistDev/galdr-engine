"""Ruleset packages: abilities, scores, check kinds, tiers and odds bands as data.

A ruleset lives in ``packages/rulesets/<id>/``: ``ruleset.yaml`` (identity,
source and options), ``abilities.yaml``, ``checks.yaml`` and
``tests/checks.yaml``, cases with fixed faces that the test suite plays. One
whose games have encounters also has ``modes/<mode>.yaml``, the modes they are
played in, ``actions.yaml``, what an actor can do in them, ``rules/<name>.yaml``,
the rules they call, ``conditions.yaml``, the states those rules put someone
in, and ``tests/rules.yaml``, cases for the rules; ``galdr.rules.modes`` checks
them when the ruleset loads. A ruleset with a source needs ``ATTRIBUTION.md``
beside it. The engine holds no ability, skill, tier, condition or mode name of
its own: every one comes from here, or from the ``rules.yaml`` of a game, which
adds to the ruleset's combat and replaces named entries of it (``game_ruleset``).

``galdr-classic`` is the engine's own rules since format 1, and every format 1
scenario plays under it. ``srd521`` holds the checks and the combat of the SRD
5.2.1, as far as the engine plays it.

The documents that describe a ruleset's tiers and difficulty scale do not
repeat them by hand: ``fill_ruleset_text`` writes them between the markers
``<!-- ruleset <id@version> <part> -->`` and ``<!-- /ruleset -->``, where
the part is ``tiers`` (a list, one tier per line) or ``difficulty`` (one
line), and a test keeps the documents current.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from galdr.pkg.loader import (
    DataPath,
    PackageError,
    PackageIssue,
    SourceDoc,
    load_yaml_file,
    validate_doc,
)
from galdr.pkg.schemas import (
    AbilitiesFile,
    ActionsFile,
    CheckKind,
    ChecksFile,
    Condition,
    ConditionsFile,
    Effect,
    GameRulesFile,
    ModeFile,
    ModeSpec,
    OwnNumber,
    ProgressionFile,
    RuleAction,
    RuleOrder,
    RulesetFile,
    RulesetTestsFile,
    RulesFile,
    RuleSpec,
    RuleTestsFile,
    StrictModel,
    TacticsFile,
    TacticTable,
    Tier,
    nested,
)

if TYPE_CHECKING:
    from galdr.pkg.compiler import CompiledPackage

__all__ = ["CLASSIC", "GAME_RULES", "RULESET_ROOT", "Entry", "RuleFiles", "Ruleset",
           "fields_set", "fill_ruleset_text", "game_ruleset", "load_ruleset", "ruleset_markdown",
           "spent_in"]

RULESET_ROOT = Path(__file__).resolve().parents[3] / "packages" / "rulesets"

# The ruleset every format 1 scenario plays under.
CLASSIC = "galdr-classic@1.0.0"

# The file in which a game changes how its encounters are played.
GAME_RULES = "rules.yaml"


@dataclass(frozen=True)
class Entry[T]:
    """A named part of a ruleset, with where it is written."""

    doc: SourceDoc
    path: DataPath
    value: T


@dataclass(frozen=True)
class RuleFiles:
    """What says how a ruleset's modes are played, by name, with its sources.

    Attributes:
        info: ``ruleset.yaml``, which holds what the ruleset adds to an actor.
        conditions: The conditions.
        menus: The actions each menu offers.
        actions: The actions.
        rules: The named rules.
        modes: The modes.
        tactics: The tactics tables, without those the game has its own of.
        own: The game's ``rules.yaml``; None for the ruleset by itself.
        tables: The names of the game's own tactics tables.
        numbers: The game's own numbers.
    """

    info: SourceDoc
    conditions: Mapping[str, Entry[Condition]]
    menus: Mapping[str, Entry[list[str]]]
    actions: Mapping[str, Entry[RuleAction]]
    rules: Mapping[str, Entry[RuleSpec]]
    modes: Mapping[str, Entry[ModeSpec]]
    tactics: Mapping[str, Entry[TacticTable]]
    orders: Mapping[str, Entry[RuleOrder]] = field(default_factory=dict)
    own: SourceDoc | None = None
    tables: frozenset[str] = frozenset()
    numbers: Mapping[str, Entry[OwnNumber]] = field(default_factory=dict)
    progression: Entry[ProgressionFile] | None = None


def _values[T](entries: Mapping[str, Entry[T]]) -> dict[str, T]:
    return {name: entry.value for name, entry in entries.items()}


def _entries[T](doc: SourceDoc, part: str, values: Mapping[str, T]) -> dict[str, Entry[T]]:
    return {name: Entry(doc, (part, name), value) for name, value in values.items()}


class Ruleset:
    """A loaded ruleset package, with what a game changes in it.

    Attributes:
        info: ``ruleset.yaml``.
        abilities_file: ``abilities.yaml``.
        checks: ``checks.yaml``.
        folder: The package folder.
        files: How its modes are played, with where each part is written.
        conditions: The conditions its rules give and take away, by id.
        actions: What an actor can do in a mode, by id.
        menus: The actions each menu offers.
        rules: The named rules.
        modes: The modes, by id.
        tactics: The tables for creatures whose stat blocks name none, by id.
        numbers: The game's own numbers, by id; a ruleset by itself has none.
    """

    def __init__(self, info: RulesetFile, abilities: AbilitiesFile, checks: ChecksFile,
                 folder: Path, files: RuleFiles) -> None:
        self.progression = files.progression.value if files.progression is not None else None
        self.info = info
        self.abilities_file = abilities
        self.checks = checks
        self.folder = folder
        self.files = files
        self.conditions: Mapping[str, Condition] = _values(files.conditions)
        self.actions: Mapping[str, RuleAction] = _values(files.actions)
        self.menus: Mapping[str, list[str]] = _values(files.menus)
        self.rules: Mapping[str, RuleSpec] = _values(files.rules)
        self.modes: Mapping[str, ModeSpec] = _values(files.modes)
        self.tactics: Mapping[str, TacticTable] = _values(files.tactics)
        self.numbers: Mapping[str, OwnNumber] = _values(files.numbers)
        self.orders: Mapping[str, RuleOrder] = _values(files.orders)

    def changed_by(self, rules: GameRulesFile, doc: SourceDoc | None = None,
                   tables: Collection[str] = ()) -> Ruleset:
        """The ruleset as a game plays it: each entry the game names in place of the ruleset's.

        Args:
            rules: The game's ``rules.yaml``.
            doc: The file as loaded, for the line of each fault.
            tables: The names of the game's own tactics tables.

        Returns:
            The ruleset. ``galdr.rules.modes.rule_issues`` says whether it can
            be played.
        """
        doc = doc if doc is not None else SourceDoc(file=GAME_RULES, data=None)
        base, actor, files = self.info, self.info.actor, self.files
        info = base.model_copy(update={
            "damage_types": list(dict.fromkeys([*base.damage_types, *rules.damage_types])),
            "weapon_categories": list(dict.fromkeys(
                [*base.weapon_categories, *rules.weapon_categories])),
            "range_bands": {**base.range_bands, **rules.range_bands},
            "weapon_range": rules.weapon_range or base.weapon_range,
            "actor": actor.model_copy(update={
                "budget": {**actor.budget, **rules.actor.budget},
                "unarmoured": rules.actor.unarmoured or actor.unarmoured,
                "derived": {**actor.derived, **rules.actor.derived},
                "fields": {**actor.fields, **rules.actor.fields},
                "spent_for_advantage": (rules.actor.spent_for_advantage
                                        or actor.spent_for_advantage),
            }),
        })
        progression = files.progression
        if progression is not None and rules.hp_per_level is not None:
            progression = Entry(doc, (), progression.value.model_copy(
                update={"hp_per_level": rules.hp_per_level}))
        return Ruleset(info, self.abilities_file, self._checks_with(rules.tiers), self.folder, replace(
            files,
            conditions={**files.conditions, **_entries(doc, "conditions", rules.conditions)},
            menus={**files.menus, **_entries(doc, "menus", rules.menus)},
            actions={**files.actions, **_entries(doc, "actions", rules.actions)},
            rules={**files.rules, **_entries(doc, "rules", rules.rules)},
            modes={**files.modes, **_entries(doc, "modes", rules.modes)},
            orders={**files.orders, **_entries(doc, "orders", rules.orders or {})},
            tactics={name: entry for name, entry in files.tactics.items() if name not in tables},
            own=doc,
            tables=frozenset(tables),
            numbers={**files.numbers, **_entries(doc, "numbers", rules.numbers)},
            progression=progression,
        ))

    def _checks_with(self, tiers: list[Tier] | None) -> ChecksFile:
        """The checks with a game's tiers, if it has any; the naturals then give the first and last."""
        if tiers is None:
            return self.checks
        naturals = self.checks.naturals
        if naturals is not None:
            naturals = naturals.model_copy(update={
                "highest": tiers[0].id if naturals.highest is not None else None,
                "lowest": tiers[-1].id if naturals.lowest is not None else None})
        return self.checks.model_copy(update={"tiers": tiers, "naturals": naturals})

    @property
    def ref(self) -> str:
        """``id@version``, as a game names it."""
        return f"{self.info.id}@{self.info.version}"

    @property
    def abilities(self) -> list[str]:
        """The abilities, in declaration order."""
        return list(self.abilities_file.abilities)

    @property
    def skills(self) -> dict[str, str]:
        """Each skill's ability."""
        return dict(self.abilities_file.skills)

    @property
    def tier_ids(self) -> list[str]:
        """Every tier of every table, in order."""
        c = self.checks
        return [t.id for t in c.tiers + c.contest_tiers + c.group_tiers]

    @property
    def band_ids(self) -> list[str]:
        """The odds bands' ids, highest first."""
        return [band.id for band in self.checks.odds_bands]

    def fields_in(self, effects: Iterable[Effect], *, given: bool = False) -> set[str]:
        """The player characters' yes or no fields that some effects can set.

        Args:
            effects: The effects. Those nested in them count, and so do those
                of the rules they call.
            given: Only those they can set to true.
        """
        found: set[str] = set()
        left, called = list(effects), set[str]()
        while left:
            for effect in nested([left.pop()]):
                for target, value in (effect.set or {}).items():
                    root, _, name = target.partition(".")
                    if name in self.info.actor.fields and root not in ("flag", "counter") \
                            and not (given and value in (False, "false")):
                        found.add(name)
                if effect.call is not None and effect.call.rule not in called:
                    called.add(effect.call.rule)
                    left += self.rules[effect.call.rule].do
        return found

    # Scores

    def default_scores(self) -> dict[str, int]:
        """Every ability at its default score, in declaration order."""
        default = self.abilities_file.scores.default
        return {ability: default for ability in self.abilities}

    def score(self, stats: dict[str, int], ability: str) -> int:
        """An ability's score; the default when nothing has set it."""
        return stats.get(ability, self.abilities_file.scores.default)

    def modifier(self, stats: dict[str, int], ability: str) -> int:
        """An ability's modifier: (score - base) // per."""
        mod = self.abilities_file.modifier
        return (self.score(stats, ability) - mod.base) // mod.per

    def modifier_of(self, score: int) -> int:
        """The modifier a score gives."""
        mod = self.abilities_file.modifier
        return (score - mod.base) // mod.per

    def proficiency(self, level: int) -> int:
        """The proficiency bonus at a level; 0 when the ruleset has none."""
        if self.progression is None:
            return 0
        table = self.progression.proficiency
        return table[min(level, len(table)) - 1]

    @property
    def rests(self) -> set[str]:
        """The rests a device can be recharged by: those its rules give charges back for."""
        return {rest for rule in self.rules.values() for effect in nested(rule.do)
                if effect.restore is not None for rest in effect.restore.recharge or ()}

    @property
    def highest_level(self) -> int:
        """The last level of ``progression.yaml``; 1 for a ruleset without one."""
        return 1 if self.progression is None else len(self.progression.proficiency)

    def crystallize(self, weights: dict[str, float]) -> dict[str, int]:
        """Scores from the weights of the actions taken.

        The highest weight gets the first score in the creation array. Equal
        weights rank as ``tie_break`` says.

        Args:
            weights: Accumulated weight per ability; missing means 0.

        Returns:
            Every ability's score, in declaration order.

        Raises:
            ValueError: The ruleset has no creation method.
        """
        creation = self.abilities_file.creation
        if creation is None:
            raise ValueError(f"the ruleset {self.ref} crystallizes no scores")
        if creation.tie_break == "first_letter":
            ranked = sorted(
                self.abilities, key=lambda a: (weights.get(a, 0.0), -ord(a[0])), reverse=True,
            )
        else:
            ranked = sorted(self.abilities, key=lambda a: weights.get(a, 0.0), reverse=True)
        scores = dict(zip(ranked, creation.array, strict=True))
        return {ability: scores[ability] for ability in self.abilities}

    # Options and checks

    def option(self, options: Mapping[str, str | bool], name: str) -> str | bool:
        """An option's value: the game's choice, else the default."""
        return options.get(name, self.info.options[name].default)

    def kind(self, name: str) -> CheckKind:
        """A check kind."""
        return self.checks.kinds[name]

    def tiers(self, kind: str) -> list[Tier]:
        """The tier table a kind reads."""
        versus = self.kind(kind).versus
        if versus == "opponent":
            return self.checks.contest_tiers
        if versus == "group":
            return self.checks.group_tiers
        return self.checks.tiers

    def outcome_keys(self, kind: str) -> list[str]:
        """What a kind's outcomes may be keyed by: its tiers, then the groups."""
        return [t.id for t in self.tiers(kind)] + ["success", "failure"]

    def naturals_apply(self, options: Mapping[str, str | bool], kind: str) -> bool:
        """Whether the highest and lowest face decide a check of a kind."""
        naturals = self.checks.naturals
        if naturals is None:
            return False
        if naturals.option is None or self.kind(kind).naturals == "always":
            return True
        return self.option(options, naturals.option) == naturals.when

    def band(self, odds_permille: int) -> str:
        """The id of the odds band the odds fall in."""
        for band in self.checks.odds_bands:
            if odds_permille >= band.min_permille:
                return band.id
        raise AssertionError("the last band starts at 0")

    def cues(self) -> set[str]:
        """The sounds the ruleset asks for, by name; a game has those it wants."""
        listed = [*(rule.do for rule in self.rules.values()),
                  *(action.do for action in self.actions.values()),
                  *(state.do for mode in self.modes.values() for state in mode.states.values())]
        asked = {effect.cue.id for effects in listed for effect in nested(effects)
                 if effect.cue is not None}
        return asked | ({self.checks.cue} if self.checks.cue is not None else set())

    def announced(self) -> Iterator[tuple[str, Collection[str]]]:
        """Every line the rules, actions and modes announce, with the names of its slots."""
        states = [state for mode in self.modes.values() for state in mode.states.values()]
        for listed in (*self.rules.values(), *self.actions.values(), *states):
            for effect in nested(listed.do):
                if effect.announce is not None:
                    yield effect.announce.key, effect.announce.slots
        for state in states:
            for way in state.route:
                if way.announce is not None:
                    yield way.announce.key, way.announce.slots
        for mode in self.modes.values():
            if mode.over is not None:
                yield mode.over.key, mode.over.slots


def _rule_files(info: SourceDoc, folder: Path, label: str) -> tuple[RuleFiles, list[PackageIssue]]:
    """Load the files that say how the ruleset's modes are played; each may be missing."""
    issues: list[PackageIssue] = []

    def load[T: StrictModel](path: Path, model: type[T]) -> tuple[SourceDoc, T]:
        doc = load_yaml_file(path, f"{label}/{path.relative_to(folder).as_posix()}")
        return doc, validate_doc(doc, model)

    conditions: dict[str, Entry[Condition]] = {}
    if (path := folder / "conditions.yaml").is_file():
        doc, states = load(path, ConditionsFile)
        conditions = _entries(doc, "conditions", states.conditions)
    menus: dict[str, Entry[list[str]]] = {}
    actions: dict[str, Entry[RuleAction]] = {}
    orders: dict[str, Entry[RuleOrder]] = {}
    if (path := folder / "actions.yaml").is_file():
        doc, listed = load(path, ActionsFile)
        menus = _entries(doc, "menus", listed.menus)
        actions = _entries(doc, "actions", listed.actions)
        orders = _entries(doc, "orders", listed.orders)
    rules: dict[str, Entry[RuleSpec]] = {}
    numbers: dict[str, Entry[OwnNumber]] = {}
    for path in sorted((folder / "rules").glob("*.yaml")):
        doc, file = load(path, RulesFile)
        for what, known, found in (("rule", rules, _entries(doc, "rules", file.rules)),
                                   ("number", numbers, _entries(doc, "numbers", file.numbers))):
            for name, entry in found.items():
                if name in known:
                    issues.append(PackageIssue(
                        code="err.duplicate_id", file=doc.file, line=doc.line_of(entry.path),
                        message=f"the {what} '{name}' is also in {known[name].doc.file}."))
                known.setdefault(name, entry)
    modes: dict[str, Entry[ModeSpec]] = {}
    for path in sorted((folder / "modes").glob("*.yaml")):
        doc, mode = load(path, ModeFile)
        if mode.mode != path.stem:
            issues.append(PackageIssue(
                code="err.invalid_ref", file=doc.file, line=doc.line_of(("mode",)),
                message=f"the mode '{mode.mode}' must be the file name '{path.stem}'."))
        modes[mode.mode] = Entry(doc, (), mode)
    tactics: dict[str, Entry[TacticTable]] = {}
    if (path := folder / "tactics.yaml").is_file():
        doc, tables = load(path, TacticsFile)
        tactics = {name: Entry(doc, (name,), table) for name, table in tables.tables.items()}
    progression: Entry[ProgressionFile] | None = None
    if (path := folder / "progression.yaml").is_file():
        doc, levels = load(path, ProgressionFile)
        progression = Entry(doc, (), levels)
    return RuleFiles(info, conditions, menus, actions, rules, modes, tactics, orders,
                     numbers=numbers, progression=progression), issues


def _issue(file: str, message: str) -> PackageIssue:
    return PackageIssue(code="err.ruleset", file=file, message=message)


@cache
def load_ruleset(ref: str) -> Ruleset:
    """Load a ruleset package by ``id@version``.

    Args:
        ref: Such as ``galdr-classic@1.0.0``.

    Returns:
        The ruleset.

    Raises:
        PackageError: There is no such ruleset at that version, a file breaks
            its schema, a mode, action or rule cannot be played, or a ruleset
            with a source has no ``ATTRIBUTION.md``.
    """
    from galdr.rules.modes import rule_issues

    ident, _, version = ref.partition("@")
    folder = RULESET_ROOT / ident
    label = f"rulesets/{ident}"
    if not (folder / "ruleset.yaml").is_file():
        raise PackageError([_issue(label, f"there is no ruleset {ident}")])
    info_doc = load_yaml_file(folder / "ruleset.yaml", f"{label}/ruleset.yaml")
    info = validate_doc(info_doc, RulesetFile)
    issues = []
    if info.id != ident or info.version != version:
        issues.append(_issue(f"{label}/ruleset.yaml",
                             f"the ruleset is {info.id}@{info.version}, not {ref}"))
    if info.source is not None and not (folder / "ATTRIBUTION.md").is_file():
        issues.append(_issue(label, "a ruleset with a source needs ATTRIBUTION.md"))
    if issues:
        raise PackageError(issues)
    abilities = validate_doc(
        load_yaml_file(folder / "abilities.yaml", f"{label}/abilities.yaml"), AbilitiesFile,
    )
    checks = validate_doc(load_yaml_file(folder / "checks.yaml", f"{label}/checks.yaml"),
                          ChecksFile)
    naturals = checks.naturals
    if naturals is not None and naturals.option is not None:
        option = info.options.get(naturals.option)
        if option is None or naturals.when not in option.values:
            raise PackageError([_issue(f"{label}/checks.yaml",
                                       f"naturals: the option {naturals.option} has no value "
                                       f"{naturals.when}")])
    files, issues = _rule_files(info_doc, folder, label)
    ruleset = Ruleset(info, abilities, checks, folder, files)
    issues += rule_issues(ruleset)
    if issues:
        raise PackageError(issues)
    return ruleset


def game_ruleset(package: CompiledPackage) -> Ruleset:
    """The ruleset a compiled game is played by, with what its ``rules.yaml`` changes."""
    from galdr.pkg.expressions import as_compiled

    ruleset, own = load_ruleset(package.game.ruleset.use), package.rules
    return ruleset if own is None else ruleset.changed_by(own.model_copy(update={
        "actions": {name: as_compiled(action) for name, action in own.actions.items()}}))


def fields_set(package: CompiledPackage, ruleset: Ruleset, *, given: bool = False) -> set[str]:
    """The player characters' yes or no fields that something in a game sets, in or out of a fight.

    With ``given``, only those that something can set to true.
    """
    from galdr.pkg.compiler import all_effects

    return ruleset.fields_in([
        *(effect for _, effect in all_effects(package)),
        *(effect for item in (package.items or {}).values() for action in item.actions
          for effect in action.do),
        *(effect for action in ruleset.actions.values() for effect in action.do),
        *(effect for ident in {one.mode for one in (package.encounters or {}).values()}
          for state in ruleset.modes[ident].states.values() for effect in state.do),
    ], given=given)


def spent_in(package: CompiledPackage, ruleset: Ruleset) -> str:
    """What a player can spend in a game to roll with advantage; empty when nobody ever has it.

    Whether any roll waits for its player is for the game's ``announcer`` to say.
    """
    actor = ruleset.info.actor
    spent = actor.spent_for_advantage
    if spent is None or not (
            actor.fields[spent].default or spent in fields_set(package, ruleset, given=True)):
        return ""
    return spent


def ruleset_cases(ruleset: Ruleset) -> RulesetTestsFile:
    """The ruleset's own cases with fixed faces."""
    path = ruleset.folder / "tests" / "checks.yaml"
    return validate_doc(load_yaml_file(path, f"rulesets/{ruleset.info.id}/tests/checks.yaml"),
                        RulesetTestsFile)


def rule_cases(ruleset: Ruleset) -> RuleTestsFile | None:
    """The ruleset's own cases for its rules; None for one without rules."""
    path = ruleset.folder / "tests" / "rules.yaml"
    if not path.is_file():
        return None
    return validate_doc(load_yaml_file(path, f"rulesets/{ruleset.info.id}/tests/rules.yaml"),
                        RuleTestsFile)


def _margins(tiers: list[Tier]) -> list[str]:
    """Each tier's margins in words: from its limit up to the one above it."""
    words = []
    above: int | None = None
    for tier in tiers:
        low = tier.min_margin
        if above is None:
            words.append(f"a margin of {low} or more" if low is not None else "any margin")
        elif low is None:
            words.append(f"a margin below {above}")
        elif low == above - 1:
            words.append(f"a margin of {low}")
        else:
            words.append(f"a margin of {low} to {above - 1}")
        above = low
    return words


def ruleset_markdown(ruleset: Ruleset, part: str) -> str:
    """A ruleset's tiers or difficulty scale as Markdown.

    Args:
        ruleset: The ruleset.
        part: ``tiers`` for one line per tier of the main table, with its
            group, the natural face that decides it and its margins;
            ``difficulty`` for the scale on one line.

    Returns:
        The text, without the markers.

    Raises:
        ValueError: The part is neither.
    """
    checks = ruleset.checks
    if part == "difficulty":
        return ", ".join(f"{step.dc} {step.id.replace('_', ' ')}" for step in checks.difficulty)
    if part != "tiers":
        raise ValueError(f"a ruleset text is tiers or difficulty, not {part}")
    naturals = checks.naturals
    when = ""
    if naturals is not None and naturals.option is not None:
        when = f" when `{naturals.option}` is `{naturals.when}`"
    lines = []
    for tier, margin in zip(checks.tiers, _margins(checks.tiers), strict=True):
        natural = ""
        if naturals is not None and tier.id == naturals.highest:
            natural = f"a natural {checks.die}{when}, or "
        elif naturals is not None and tier.id == naturals.lowest:
            natural = f"a natural 1{when}, or "
        lines.append(f"- `{tier.id}` ({tier.group}): {natural}{margin}")
    return "\n".join(lines)


_MARKER = re.compile(r"<!-- ruleset (\S+) (\w+) -->(.*?)<!-- /ruleset -->", re.DOTALL)


def fill_ruleset_text(text: str) -> str:
    """Write each marked ruleset text from its ruleset.

    Args:
        text: A Markdown document.

    Returns:
        The document with the text between each pair of markers generated
        anew: a list on lines of its own, a scale on the marker's line.
    """

    def fill(match: re.Match[str]) -> str:
        ref, part = match.group(1), match.group(2)
        body = ruleset_markdown(load_ruleset(ref), part)
        if part == "tiers":
            body = f"\n{body}\n"
        return f"<!-- ruleset {ref} {part} -->{body}<!-- /ruleset -->"

    return _MARKER.sub(fill, text)
