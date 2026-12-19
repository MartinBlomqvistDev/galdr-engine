"""Checks under a ruleset, and the random number port the dice come from.

The equivalence tests hold ``galdr-classic`` to the skill check format 1
rolled before rulesets were packages. ``_format1_check`` and
``_format1_odds`` are that code, copied unchanged in what they compute, so
the tests keep the old behaviour as their oracle after the module is gone.
"""

from __future__ import annotations

import random

import pytest
from galdr.core import saves
from galdr.core.state import GameState
from galdr.rules.checks import CheckError, Roller, check_odds, resolve_check
from galdr.rules.rng import ForcedRng, KeyedRng, RngError, StreamRng, keyed_face, session_rng
from galdr.rules.rulesets import (
    CLASSIC,
    RULESET_ROOT,
    fill_ruleset_text,
    load_ruleset,
    ruleset_cases,
)

SRD = "srd521@1.0.0"
ABILITIES = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")


def _format1_check(rng: random.Random, score: int, dc: int) -> tuple[int, int, str, bool]:
    """Format 1's skill check: face, total, tier and success."""
    modifier = (score - 10) // 2
    die = rng.randint(1, 20)
    total = die + modifier
    margin = total - dc
    if die == 20:
        return die, total, "spectacular", True
    if die == 1:
        return die, total, "disaster", False
    success = total >= dc
    if margin >= 10:
        quality = "spectacular"
    elif margin >= 5:
        quality = "solid"
    elif margin >= 0:
        quality = "narrow"
    elif margin >= -10:
        quality = "failure"
    else:
        quality = "disaster"
    return die, total, quality, success


def _format1_odds(score: int, dc: int) -> int:
    """Format 1's odds: the faces of a d20 that succeed, in thousandths."""
    modifier = (score - 10) // 2
    wins = sum(1 for face in range(1, 21) if face == 20 or (face != 1 and face + modifier >= dc))
    return wins * 1000 // 20


def test_ten_thousand_seeded_rolls_match_format_1():
    classic = load_ruleset(CLASSIC)
    driver = random.Random(2026)
    rolls = 0
    for seed in range(100):
        old = random.Random(seed)
        state = GameState(rng_seed=seed)
        rng = StreamRng(state)
        for _ in range(100):
            ability = driver.choice(ABILITIES)
            score = driver.randint(1, 20)
            dc = driver.randint(5, 25)
            state.character.stats[ability] = score
            face, total, tier, success = _format1_check(old, score, dc)
            result = resolve_check(classic, "skill_check", ability, [Roller(score=score)], rng,
                                   dc=dc)
            assert (result.faces, result.total, result.tier, result.success) == (
                [face], total, tier, success), (seed, ability, score, dc)
            rolls += 1
    assert rolls == 10_000


@pytest.mark.parametrize("score", range(1, 21))
def test_odds_match_format_1(score):
    classic = load_ruleset(CLASSIC)
    for dc in range(31):
        assert check_odds(classic, "skill_check", "wisdom", [Roller(score=score)], dc=dc) \
            == _format1_odds(score, dc)


@pytest.mark.parametrize(("dc", "face", "tier"), [
    (2, 12, "spectacular"),   # margin 10
    (3, 12, "solid"),         # margin 9
    (7, 12, "solid"),         # margin 5
    (8, 12, "narrow"),        # margin 4
    (12, 12, "narrow"),       # margin 0
    (13, 12, "failure"),      # margin -1
    (12, 2, "failure"),       # margin -10
    (13, 2, "disaster"),      # margin -11
    (30, 20, "spectacular"),  # a natural 20 on every roll
    (1, 1, "disaster"),       # a natural 1 on every roll
])
def test_every_tier_limit_of_galdr_classic(dc, face, tier):
    classic = load_ruleset(CLASSIC)
    result = resolve_check(classic, "skill_check", "strength", [Roller(score=10)],
                           ForcedRng([face]), dc=dc)
    assert result.tier == tier
    old_face, _, old_tier, _ = _format1_check(_Faces([face]), 10, dc)
    assert (old_face, old_tier) == (face, tier)


class _Faces(random.Random):
    """A generator whose ``randint`` gives listed faces, for the oracle."""

    def __init__(self, faces: list[int]) -> None:
        super().__init__(0)
        self.faces = list(faces)

    def randint(self, a: int, b: int) -> int:
        return self.faces.pop(0)


@pytest.mark.parametrize("ref", sorted(f"{p.name}@1.0.0" for p in RULESET_ROOT.iterdir()))
def test_each_rulesets_fixed_face_cases(ref):
    ruleset = load_ruleset(ref)
    for case in ruleset_cases(ruleset).cases:
        scores = case.scores or [case.score if case.score is not None else 10]
        rollers = [Roller(score=s, proficient=case.proficient, level=case.level) for s in scores]
        rng = ForcedRng(case.faces)
        result = resolve_check(ruleset, case.kind, case.ability, rollers, rng, skill=case.skill,
                               dc=case.dc, opponent=case.opponent, advantage=case.advantage,
                               disadvantage=case.disadvantage, options=case.options)
        assert result.tier == case.expect.tier, case
        if case.expect.total is not None:
            assert result.total == case.expect.total, case
        assert not rng.faces, f"faces left over: {case}"


def test_advantage_keeps_the_higher_face_and_disadvantage_the_lower():
    srd = load_ruleset(SRD)
    roller = [Roller(score=10)]
    high = resolve_check(srd, "ability_check", "dexterity", roller, ForcedRng([3, 17]), dc=10,
                         advantage=True)
    low = resolve_check(srd, "ability_check", "dexterity", roller, ForcedRng([3, 17]), dc=10,
                        disadvantage=True)
    assert (high.faces, high.total, high.advantage) == ([3, 17], 17, True)
    assert (low.faces, low.total, low.disadvantage) == ([3, 17], 3, True)


def test_without_naturals_a_twenty_or_a_one_decides_nothing():
    srd = load_ruleset(SRD)
    twenty = resolve_check(srd, "ability_check", "wisdom", [Roller(score=10)], ForcedRng([20]),
                           dc=25)
    one = resolve_check(srd, "ability_check", "wisdom", [Roller(score=30)], ForcedRng([1]), dc=5)
    assert (twenty.tier, twenty.natural) == ("fail", None)
    assert (one.tier, one.natural) == ("pass", None)


def test_galdr_classic_has_no_advantage():
    classic = load_ruleset(CLASSIC)
    with pytest.raises(CheckError, match="no advantage"):
        resolve_check(classic, "skill_check", "wisdom", [Roller(score=10)], ForcedRng([5, 6]),
                      dc=10, advantage=True)


def test_a_check_names_only_what_its_ruleset_has():
    classic = load_ruleset(CLASSIC)
    with pytest.raises(CheckError, match="no ability"):
        resolve_check(classic, "skill_check", "luck", [Roller(score=10)], ForcedRng([5]), dc=10)
    with pytest.raises(CheckError, match="no check kind"):
        resolve_check(classic, "saving_throw", "wisdom", [Roller(score=10)], ForcedRng([5]),
                      dc=10)


def test_the_odds_band_is_the_rulesets():
    classic = load_ruleset(CLASSIC)
    result = resolve_check(classic, "skill_check", "wisdom", [Roller(score=10)], ForcedRng([5]),
                           dc=10)
    assert result.odds_permille == 550
    assert result.band == "even" == classic.band(550)
    assert classic.band(1000) == "almost_certain"
    assert classic.band(0) == "almost_none"


def test_keyed_first_die_is_the_same_with_and_without_advantage():
    srd = load_ruleset(SRD)
    for seed in range(50):
        plain = GameState(rng_seed=seed)
        lucky = GameState(rng_seed=seed)
        one = resolve_check(srd, "ability_check", "wisdom", [Roller(score=10)], KeyedRng(plain),
                            dc=12)
        two = resolve_check(srd, "ability_check", "wisdom", [Roller(score=10)], KeyedRng(lucky),
                            dc=12, advantage=True)
        assert one.faces[0] == two.faces[0]
        assert two.faces[1] == keyed_face(seed, 1, 20)
        assert (plain.draw_index, lucky.draw_index) == (1, 2)


def test_keyed_faces_depend_on_seed_and_index_only():
    state = GameState(rng_seed=9)
    rng = KeyedRng(state)
    faces = [rng.draw(20) for _ in range(5)]
    assert faces == [keyed_face(9, i, 20) for i in range(5)]
    assert all(1 <= keyed_face(9, i, 6) <= 6 for i in range(200))
    assert len({keyed_face(9, i, 20) for i in range(400)}) == 20


def test_a_keyed_session_without_a_seed_gets_one():
    state = GameState()
    KeyedRng(state).draw(20)
    assert state.rng_seed is not None and state.draw_index == 1


def test_forced_faces_run_out_and_must_fit_the_die():
    rng = ForcedRng([4])
    assert rng.draw(6) == 4
    with pytest.raises(RngError, match="no forced face"):
        rng.draw(6)
    with pytest.raises(RngError, match="does not fit"):
        ForcedRng([7]).draw(6)


def test_session_rng_follows_the_games_dice():
    state = GameState(rng_seed=1)
    assert isinstance(session_rng(state, "keyed"), KeyedRng)
    assert isinstance(session_rng(state, "stream"), StreamRng)


@pytest.mark.parametrize("mode", ["stream", "keyed"])
def test_a_resumed_session_does_not_roll_its_first_dice_again(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path)
    state = GameState(rng_seed=5)
    rng = session_rng(state, mode)
    before = [rng.draw(20) for _ in range(3)]
    saves.save_checkpoint(state, "slot")
    following = [rng.draw(20) for _ in range(3)]
    resumed = saves.load_checkpoint("slot")
    assert resumed is not None
    again = session_rng(resumed, mode)
    assert resumed.draw_index == 3
    assert [again.draw(20) for _ in range(3)] == following
    assert following != before


def _roll_sequence(seed: int) -> list[int]:
    state = GameState(rng_seed=seed)
    classic = load_ruleset(CLASSIC)
    rng = StreamRng(state)
    return [
        resolve_check(classic, "skill_check", "wisdom", [Roller(score=10)], rng, dc=12).faces[0]
        for _ in range(20)
    ]


def test_same_seed_same_sequence():
    assert _roll_sequence(42) == _roll_sequence(42)


def test_different_seeds_differ():
    assert _roll_sequence(42) != _roll_sequence(43)


def test_seed_survives_serialisation():
    state = GameState(rng_seed=7)
    restored = GameState.model_validate_json(state.model_dump_json())
    assert restored.rng_seed == 7
    assert restored.rng.random() == GameState(rng_seed=7).rng.random()


RULESET_DOCS = (RULESET_ROOT.parents[1] / "Calloused_game" / "SCENARIO_AUTHORING_GUIDE.md",
                RULESET_ROOT.parents[1] / "app" / "ARCHITECTURE.md")


@pytest.mark.parametrize("path", RULESET_DOCS, ids=lambda p: p.name)
def test_the_tier_and_difficulty_text_is_generated_from_the_ruleset(path):
    text = path.read_text(encoding="utf-8")
    assert "<!-- ruleset galdr-classic@1.0.0 tiers -->" in text
    assert fill_ruleset_text(text) == text, (
        f"{path.name} is out of date: write it again with galdr.rules.rulesets.fill_ruleset_text"
    )
