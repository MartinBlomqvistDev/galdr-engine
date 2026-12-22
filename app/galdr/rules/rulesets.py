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
its own: every one comes from here.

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
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from galdr.pkg.loader import PackageError, PackageIssue, SourceDoc, load_yaml_file, validate_doc
from galdr.pkg.schemas import (
    AbilitiesFile,
    ActionsFile,
    CheckKind,
    ChecksFile,
    Condition,
    ConditionsFile,
    ModeFile,
    RuleAction,
    RulesetFile,
    RulesetTestsFile,
    RulesFile,
    RuleSpec,
    RuleTestsFile,
    StrictModel,
    TacticsFile,
    TacticTable,
    Tier,
)

__all__ = ["CLASSIC", "RULESET_ROOT", "RuleFiles", "Ruleset", "fill_ruleset_text",
           "load_ruleset", "ruleset_markdown"]

RULESET_ROOT = Path(__file__).resolve().parents[3] / "packages" / "rulesets"

# The ruleset every format 1 scenario plays under.
CLASSIC = "galdr-classic@1.0.0"


@dataclass(frozen=True)
class RuleFiles:
    """The files that say how a ruleset's modes are played, with their sources.

    Attributes:
        info: ``ruleset.yaml``, which holds the derived values.
        conditions: ``conditions.yaml`` and its source, or None.
        actions: ``actions.yaml`` and its source, or None.
        rules: Each file under ``rules/`` and its source.
        modes: Each file under ``modes/`` and its source.
        tactics: ``tactics.yaml`` and its source, or None.
    """

    info: SourceDoc
    conditions: tuple[SourceDoc, ConditionsFile] | None
    actions: tuple[SourceDoc, ActionsFile] | None
    rules: list[tuple[SourceDoc, RulesFile]]
    modes: list[tuple[SourceDoc, ModeFile]]
    tactics: tuple[SourceDoc, TacticsFile] | None


class Ruleset:
    """A loaded ruleset package.

    Attributes:
        info: ``ruleset.yaml``.
        abilities_file: ``abilities.yaml``.
        checks: ``checks.yaml``.
        folder: The package folder.
        conditions: The conditions its rules give and take away, by id.
        actions: What an actor can do in a mode, by id.
        menus: The actions each menu offers.
        rules: The named rules.
        modes: The modes, by id.
        tactics: The tables for creatures whose stat blocks name none, by id.
    """

    def __init__(self, info: RulesetFile, abilities: AbilitiesFile, checks: ChecksFile,
                 folder: Path, files: RuleFiles) -> None:
        self.info = info
        self.abilities_file = abilities
        self.checks = checks
        self.folder = folder
        self.conditions: Mapping[str, Condition] = (
            files.conditions[1].conditions if files.conditions is not None else {})
        listed = files.actions[1] if files.actions is not None else None
        self.actions: Mapping[str, RuleAction] = listed.actions if listed is not None else {}
        self.menus: Mapping[str, list[str]] = listed.menus if listed is not None else {}
        self.rules: Mapping[str, RuleSpec] = {
            name: rule for _, file in files.rules for name, rule in file.rules.items()
        }
        self.modes: Mapping[str, ModeFile] = {file.mode: file for _, file in files.modes}
        self.tactics: Mapping[str, TacticTable] = (
            files.tactics[1].tables if files.tactics is not None else {})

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
        table = self.abilities_file.proficiency
        if not table:
            return 0
        return table[min(level, len(table)) - 1]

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


def _rule_files(info: SourceDoc, folder: Path, label: str) -> RuleFiles:
    """Load the files that say how the ruleset's modes are played; each may be missing."""

    def load[T: StrictModel](path: Path, model: type[T]) -> tuple[SourceDoc, T]:
        doc = load_yaml_file(path, f"{label}/{path.relative_to(folder).as_posix()}")
        return doc, validate_doc(doc, model)

    actions, conditions = folder / "actions.yaml", folder / "conditions.yaml"
    tactics = folder / "tactics.yaml"
    return RuleFiles(
        info=info,
        conditions=load(conditions, ConditionsFile) if conditions.is_file() else None,
        actions=load(actions, ActionsFile) if actions.is_file() else None,
        rules=[load(path, RulesFile) for path in sorted((folder / "rules").glob("*.yaml"))],
        modes=[load(path, ModeFile) for path in sorted((folder / "modes").glob("*.yaml"))],
        tactics=load(tactics, TacticsFile) if tactics.is_file() else None,
    )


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
    files = _rule_files(info_doc, folder, label)
    ruleset = Ruleset(info, abilities, checks, folder, files)
    issues = rule_issues(ruleset, files)
    if issues:
        raise PackageError(issues)
    return ruleset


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
