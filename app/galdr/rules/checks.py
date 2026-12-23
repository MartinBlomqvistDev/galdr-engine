"""Checks, resolved by the ruleset before any narration.

``resolve_check`` looks up the check kind, draws its dice through the random
number port, adds the modifier, applies the natural faces when the ruleset
says so and reads the tier from the ruleset's ordered table. Advantage draws
a second die and keeps the higher face, disadvantage the lower; both cancel
to one die. A contest draws the roller's die, then the opponent's; a group
check draws one die per member, in order. An attack roll is a check whose
difficulty is the target's armour class. Someone who fails whatever the dice
say, as a condition can decide, draws none.

``check_odds`` gives the chance of success exactly, by counting faces: 20
cases for one die, 400 with advantage or disadvantage, and for a group the
chance that at least as many members pass as the tier table asks. The odds
fall in one of the ruleset's bands, by id; a language package gives the
band's word (decision 33). ``tier_odds`` counts the same faces tier by tier,
for the prover.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from itertools import product

from pydantic import BaseModel, Field

from galdr.pkg.schemas import Tier
from galdr.rules.rng import Rng
from galdr.rules.rulesets import Ruleset

__all__ = ["CheckError", "CheckResult", "Roller", "TierOdds", "check_odds", "resolve_check",
           "tier_odds"]


class CheckError(Exception):
    """A check names what its ruleset does not have, or lacks what its kind needs."""


class Roller(BaseModel):
    """Who rolls: an ability score, and proficiency at a level.

    Attributes:
        score: The score in the check's ability; not read by a kind without one.
        proficient: Proficient in the check's skill, the save or the weapon.
        level: The level, for the proficiency bonus.
        bonus: The proficiency bonus itself, for a creature, which has no level.
        penalty: What a condition takes from the roll.
        plus: What conditions, the weapon and the rule add to it.
        fails: A condition decides that it fails, whatever the dice say.
    """

    score: int
    proficient: bool = False
    level: int = 1
    bonus: int | None = None
    penalty: int = 0
    plus: int = 0
    fails: bool = False


class CheckResult(BaseModel):
    """A resolved check.

    Attributes:
        kind: The check kind.
        ability: The ability; None for a kind without one.
        skill: The skill, if any.
        dc: The difficulty, or the armour class; None for a contest.
        faces: Every face the roller drew, in order; none for one who fails without a roll.
        face: The face kept.
        declared: A player rolled the die and said the face.
        modifier: The ability modifier with any proficiency bonus, penalty and other bonus.
        total: Face plus modifier.
        margin: Total minus difficulty; for a contest total minus the
            opponent's; for a group twice the members who passed minus the
            members.
        tier: The tier's id.
        success: Whether the tier is in the success group.
        crit: Whether an attack roll is a critical hit.
        natural: ``highest`` or ``lowest`` when that face decided the tier.
        advantage: Rolled with advantage that disadvantage did not cancel.
        disadvantage: Rolled with disadvantage that advantage did not cancel.
        odds_permille: The chance of success before the draw, in thousandths.
        band: The odds band's id.
        opponent_faces: A contest opponent's faces.
        opponent_total: A contest opponent's total.
        members: A group check's members, one result each.
    """

    kind: str
    ability: str | None
    skill: str | None = None
    dc: int | None = None
    faces: list[int]
    face: int
    declared: bool = False
    modifier: int
    total: int
    margin: int
    tier: str
    success: bool
    crit: bool = False
    natural: str | None = None
    advantage: bool = False
    disadvantage: bool = False
    odds_permille: int
    band: str
    opponent_faces: list[int] = Field(default_factory=list)
    opponent_total: int | None = None
    members: list[CheckResult] = Field(default_factory=list)


def _tier(table: Sequence[Tier], margin: int) -> Tier:
    for tier in table:
        if tier.min_margin is None or margin >= tier.min_margin:
            return tier
    raise AssertionError("the last tier takes every margin")


def _by_id(ruleset: Ruleset, tier_id: str) -> Tier:
    return next(t for t in ruleset.checks.tiers if t.id == tier_id)


def _modifier(ruleset: Ruleset, kind: str, roller: Roller, skill: str | None) -> int:
    spec = ruleset.kind(kind)
    modifier = 0 if spec.ability == "none" else ruleset.modifier_of(roller.score)
    if roller.proficient and (spec.proficiency in ("save", "weapon") or skill is not None):
        modifier += ruleset.proficiency(roller.level) if roller.bonus is None else roller.bonus
    return modifier - roller.penalty + roller.plus


def _validate(ruleset: Ruleset, kind: str, ability: str | None, skill: str | None,
              advantage: bool, disadvantage: bool) -> None:
    if kind not in ruleset.checks.kinds:
        raise CheckError(f"the ruleset {ruleset.ref} has no check kind {kind}")
    if (ability is None) != (ruleset.kind(kind).ability == "none"):
        raise CheckError(f"a {kind} {'needs' if ability is None else 'has'} "
                         f"{'an' if ability is None else 'no'} ability")
    if ability is not None and ability not in ruleset.abilities:
        raise CheckError(f"the ruleset {ruleset.ref} has no ability {ability}")
    if skill is not None:
        if ruleset.kind(kind).skill == "none":
            raise CheckError(f"a {kind} names no skill")
        if ruleset.skills.get(skill) is None:
            raise CheckError(f"the ruleset {ruleset.ref} has no skill {skill}")
    if (advantage or disadvantage) and not ruleset.checks.advantage:
        raise CheckError(f"the ruleset {ruleset.ref} has no advantage or disadvantage")


def _keep(faces: list[int], advantage: bool, disadvantage: bool) -> int:
    if advantage and not disadvantage:
        return max(faces)
    if disadvantage and not advantage:
        return min(faces)
    return faces[0]


def _draw(rng: Rng, die: int, advantage: bool, disadvantage: bool) -> list[int]:
    count = 2 if advantage != disadvantage else 1
    return [rng.draw(die) for _ in range(count)]


def _single_tier(ruleset: Ruleset, kind: str, options: Mapping[str, str | bool], face: int,
                 margin: int) -> tuple[Tier, str | None]:
    naturals = ruleset.checks.naturals
    if naturals is not None and ruleset.naturals_apply(options, kind):
        if face == ruleset.checks.die and naturals.highest is not None:
            return _by_id(ruleset, naturals.highest), "highest"
        if face == 1 and naturals.lowest is not None:
            return _by_id(ruleset, naturals.lowest), "lowest"
    return _tier(ruleset.checks.tiers, margin), None


class TierOdds(BaseModel):
    """One tier a check can give, and how likely it is.

    Attributes:
        tier: The tier's id.
        faces: How many of the equally likely draws give it.
        of: How many draws there are: 20 for one d20, 400 for two.
        example: The faces of one draw that gives it, the middle one.
    """

    tier: str
    faces: int
    of: int
    example: list[int]


def tier_odds(ruleset: Ruleset, kind: str, ability: str | None, roller: Roller, *,
              skill: str | None = None, dc: int, advantage: bool = False,
              disadvantage: bool = False,
              options: Mapping[str, str | bool] | None = None) -> list[TierOdds]:
    """The tiers a check against a difficulty can give, with exact odds.

    Args:
        ruleset: The ruleset.
        kind: The check kind, one against a difficulty.
        ability: The ability.
        roller: Who rolls.
        skill: The skill, if any.
        dc: The difficulty.
        advantage: With advantage.
        disadvantage: With disadvantage.
        options: The game's ruleset options.

    Returns:
        The tiers some draw gives, in the ruleset's order.
    """
    _validate(ruleset, kind, ability, skill, advantage, disadvantage)
    if ruleset.kind(kind).versus not in ("dc", "ac"):
        raise CheckError(f"a {kind} is not rolled against a difficulty")
    if roller.fails:
        return [TierOdds(tier=ruleset.checks.tiers[-1].id, faces=1, of=1, example=[])]
    modifier = _modifier(ruleset, kind, roller, skill)
    count = 2 if advantage != disadvantage else 1
    given: dict[str, list[list[int]]] = {}
    for drawn in product(range(1, ruleset.checks.die + 1), repeat=count):
        face = _keep(list(drawn), advantage, disadvantage)
        tier, _ = _single_tier(ruleset, kind, options or {}, face, face + modifier - dc)
        given.setdefault(tier.id, []).append(list(drawn))
    of = ruleset.checks.die ** count
    return [
        TierOdds(tier=tier.id, faces=len(given[tier.id]), of=of,
                 example=given[tier.id][len(given[tier.id]) // 2])
        for tier in ruleset.checks.tiers if tier.id in given
    ]


def _faces_win(ruleset: Ruleset, kind: str, options: Mapping[str, str | bool], modifier: int,
               dc: int, advantage: bool, disadvantage: bool) -> Fraction:
    die = ruleset.checks.die
    count = 2 if advantage != disadvantage else 1
    wins = total = 0
    for faces in product(range(1, die + 1), repeat=count):
        face = _keep(list(faces), advantage, disadvantage)
        tier, _ = _single_tier(ruleset, kind, options, face, face + modifier - dc)
        wins += tier.group == "success"
        total += 1
    return Fraction(wins, total)


def _contest_win(ruleset: Ruleset, modifier: int, opponent: int, advantage: bool,
                 disadvantage: bool) -> Fraction:
    die = ruleset.checks.die
    count = 2 if advantage != disadvantage else 1
    wins = total = 0
    for faces in product(range(1, die + 1), repeat=count):
        face = _keep(list(faces), advantage, disadvantage)
        for other in range(1, die + 1):
            tier = _tier(ruleset.checks.contest_tiers, face + modifier - other - opponent)
            wins += tier.group == "success"
            total += 1
    return Fraction(wins, total)


def _group_win(ruleset: Ruleset, chances: list[Fraction]) -> Fraction:
    # The chance of each count of members passing, then the tiers it reaches.
    counts = [Fraction(1)]
    for chance in chances:
        nxt = [Fraction(0)] * (len(counts) + 1)
        for passed, p in enumerate(counts):
            nxt[passed] += p * (1 - chance)
            nxt[passed + 1] += p * chance
        counts = nxt
    members = len(chances)
    return sum(
        (p for passed, p in enumerate(counts)
         if _tier(ruleset.checks.group_tiers, 2 * passed - members).group == "success"),
        Fraction(0),
    )


def _permille(chance: Fraction) -> int:
    return chance.numerator * 1000 // chance.denominator


def check_odds(ruleset: Ruleset, kind: str, ability: str | None, rollers: Sequence[Roller], *,
               skill: str | None = None, dc: int | None = None, opponent: int | None = None,
               advantage: bool = False, disadvantage: bool = False,
               options: Mapping[str, str | bool] | None = None) -> int:
    """The chance a check succeeds, in thousandths, rounded down.

    Args:
        ruleset: The ruleset.
        kind: The check kind.
        ability: The ability.
        rollers: Who rolls: one, or a group's members.
        skill: The skill, if any.
        dc: The difficulty, for a check against one.
        opponent: The opponent's modifier, for a contest.
        advantage: With advantage.
        disadvantage: With disadvantage.
        options: The game's ruleset options.

    Returns:
        The odds, 0 to 1000.
    """
    options = options or {}
    _validate(ruleset, kind, ability, skill, advantage, disadvantage)
    versus = ruleset.kind(kind).versus
    if versus == "opponent":
        if opponent is None:
            raise CheckError(f"a {kind} needs the opponent's modifier")
        modifier = _modifier(ruleset, kind, rollers[0], skill)
        return _permille(_contest_win(ruleset, modifier, opponent, advantage, disadvantage))
    dc = ruleset.kind(kind).dc if dc is None else dc
    if dc is None:
        raise CheckError(f"a {kind} needs a dc")
    chances = [
        Fraction(0) if roller.fails else
        _faces_win(ruleset, kind, options, _modifier(ruleset, kind, roller, skill), dc,
                   advantage, disadvantage)
        for roller in rollers
    ]
    if versus == "group":
        return _permille(_group_win(ruleset, chances))
    return _permille(chances[0])


def resolve_check(ruleset: Ruleset, kind: str, ability: str | None, rollers: Sequence[Roller],
                  rng: Rng, *, skill: str | None = None, dc: int | None = None,
                  opponent: int | None = None, advantage: bool = False,
                  disadvantage: bool = False, crits: bool = False,
                  options: Mapping[str, str | bool] | None = None,
                  declared: int | None = None) -> CheckResult:
    """Resolve a check: draw, add the modifier, read the tier.

    Args:
        ruleset: The ruleset.
        kind: The check kind, such as ``skill_check``.
        ability: The ability, one the ruleset declares.
        rollers: Who rolls: one roller, or a group check's members.
        rng: Where the dice come from.
        skill: The skill, if the kind takes one.
        dc: The difficulty, for a check against one or a group check.
        opponent: The opponent's modifier, for a contest.
        advantage: With advantage.
        disadvantage: With disadvantage.
        crits: An attack roll that hits is a critical hit, whatever the die shows.
        options: The game's ruleset options.
        declared: The face a player's own die showed, in place of a draw; with
            advantage or disadvantage the one of two that counts.

    Returns:
        The result, with the odds it had before the draw and their band.

    Raises:
        CheckError: The ruleset has no such kind, ability or skill, has no
            advantage, or the kind lacks its difficulty or opponent; or the
            declared face is not on the die, or the kind is more than one roll.
    """
    options = options or {}
    dc = ruleset.kind(kind).dc if dc is None and kind in ruleset.checks.kinds else dc
    odds = check_odds(ruleset, kind, ability, rollers, skill=skill, dc=dc, opponent=opponent,
                      advantage=advantage, disadvantage=disadvantage, options=options)
    band = ruleset.band(odds)
    die = ruleset.checks.die
    versus = ruleset.kind(kind).versus
    lone = advantage != disadvantage
    shared = {"kind": kind, "ability": ability, "skill": skill, "odds_permille": odds,
              "band": band, "advantage": lone and advantage,
              "disadvantage": lone and disadvantage}
    if versus == "group":
        assert dc is not None
        members = [
            resolve_check(ruleset, ruleset_member_kind(ruleset), ability, [roller], rng,
                          skill=skill, dc=dc, advantage=advantage, disadvantage=disadvantage,
                          options=options)
            for roller in rollers
        ]
        passed = sum(member.success for member in members)
        margin = 2 * passed - len(members)
        tier = _tier(ruleset.checks.group_tiers, margin)
        return CheckResult(**shared, dc=dc, faces=[], face=0, modifier=0, total=passed,
                           margin=margin, tier=tier.id, success=tier.group == "success",
                           members=members)
    roller = rollers[0]
    modifier = _modifier(ruleset, kind, roller, skill)
    if roller.fails and versus != "opponent":
        return CheckResult(**shared, dc=dc, faces=[], face=0, modifier=modifier, total=0,
                           margin=-dc, tier=ruleset.checks.tiers[-1].id, success=False)
    if declared is not None and (versus not in ("dc", "ac") or not 1 <= declared <= die):
        raise CheckError(f"the declared face {declared} does not fit a {kind} on a d{die}")
    faces = [declared] if declared is not None else _draw(rng, die, advantage, disadvantage)
    face = _keep(faces, advantage, disadvantage)
    total = face + modifier
    if versus == "opponent":
        assert opponent is not None
        other = [rng.draw(die)]
        opponent_total = other[0] + opponent
        margin = total - opponent_total
        tier = _tier(ruleset.checks.contest_tiers, margin)
        return CheckResult(**shared, faces=faces, face=face, modifier=modifier, total=total,
                           margin=margin, tier=tier.id, success=tier.group == "success",
                           opponent_faces=other, opponent_total=opponent_total)
    assert dc is not None
    margin = total - dc
    tier, natural = _single_tier(ruleset, kind, options, face, margin)
    success = tier.group == "success"
    return CheckResult(**shared, dc=dc, faces=faces, face=face, modifier=modifier, total=total,
                       margin=margin, tier=tier.id, success=success, natural=natural,
                       declared=declared is not None,
                       crit=versus == "ac" and success and (crits or natural == "highest"))


def ruleset_member_kind(ruleset: Ruleset) -> str:
    """The kind a group check's members each roll: the first kind against a difficulty."""
    return next(name for name, kind in ruleset.checks.kinds.items() if kind.versus == "dc")
