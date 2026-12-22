"""How conditions come and go, and what each of srd521's does to a roll."""

from __future__ import annotations

import pytest
from galdr.core.state import HeldCondition
from galdr.rules.conditions import RollSum, effective, expire, give, roll_sum, take
from galdr.rules.rulesets import load_ruleset

from tests.test_combat import STRID, VERA, _fight

SRD = load_ruleset("srd521@1.0.0")
UP = {"advantage": True}
DOWN = {"disadvantage": True}


@pytest.fixture
def fight(tmp_path):
    """Ada and Bo against the guard and Vera, who is in the cast."""
    encounter = STRID.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: vera}\n")
    table = _fight(tmp_path, [], cast=VERA, encounter=encounter)
    assert set(table.state.mode.combatants) == {"ada", "bo", "vakt", "vera"}
    return table


def _give(fight, ident, condition, **held):
    return give(SRD, fight.engine.rules.book.creatures, fight.state, ident,
                HeldCondition(id=condition, **held))


def _names(fight, ident):
    return sorted(one.id for one in effective(SRD, fight.state, ident))


def _sum(fight, by="ada", use="attack_roll", standing=("ada", "bo", "vakt", "vera"), **more):
    if use == "attack_roll":
        more.setdefault("target", "vakt")
    return roll_sum(SRD, fight.state, by, use, standing=set(standing), **more)


@pytest.mark.parametrize(("who", "condition", "roll", "does"), [
    ("ada", "prone", {}, DOWN),
    ("vakt", "prone", {}, UP),
    ("vakt", "prone", {"ranged": True}, DOWN),
    ("ada", "prone", {"use": "ability_check"}, {}),
    ("ada", "restrained", {}, DOWN),
    ("vakt", "restrained", {}, UP),
    ("ada", "restrained", {"use": "saving_throw", "ability": "dexterity"}, DOWN),
    ("ada", "restrained", {"use": "saving_throw", "ability": "wisdom"}, {}),
    ("ada", "poisoned", {}, DOWN),
    ("ada", "poisoned", {"use": "contest"}, DOWN),
    ("ada", "poisoned", {"use": "saving_throw", "ability": "wisdom"}, {}),
    ("vakt", "poisoned", {}, {}),
    ("ada", "incapacitated", {}, {}),
    ("vakt", "stunned", {}, UP),
    ("ada", "stunned", {"use": "saving_throw", "ability": "strength"}, {"fails": True}),
    ("ada", "stunned", {"use": "saving_throw", "ability": "charisma"}, {}),
    ("vakt", "unconscious", {}, {**UP, "crits": True}),
    ("vakt", "unconscious", {"ranged": True}, {**UP, **DOWN}),
    ("ada", "blinded", {}, DOWN),
    ("vakt", "blinded", {}, UP),
    ("ada", "exhaustion", {"use": "ability_check"}, {"penalty": 2}),
    ("vakt", "exhaustion", {}, {}),
    ("vakt", "dodging", {}, DOWN),
    ("ada", "dodging", {"use": "saving_throw", "ability": "dexterity"}, UP),
    ("ada", "stable", {}, {}),
    ("ada", "surrendered", {}, {}),
])
def test_what_a_condition_does_to_a_roll(fight, who, condition, roll, does):
    _give(fight, who, condition)
    assert _sum(fight, **roll) == RollSum(**does)


@pytest.mark.parametrize(("condition", "source", "standing", "target", "does"), [
    ("grappled", "vakt", ("vakt", "vera"), "vakt", {}),
    ("grappled", "vakt", ("vakt", "vera"), "vera", DOWN),
    ("frightened", "vakt", ("vakt", "vera"), "vera", DOWN),
    ("frightened", "vakt", ("vera",), "vera", {}),
])
def test_what_depends_on_whom_a_condition_comes_from(
        fight, condition, source, standing, target, does):
    _give(fight, "ada", condition, source=source)
    assert _sum(fight, standing=standing, target=target) == RollSum(**does)


def test_levels_add_up_to_the_most_there_are(fight):
    assert _give(fight, "ada", "exhaustion", levels=2) and _give(fight, "ada", "exhaustion")
    assert _sum(fight, use="ability_check") == RollSum(penalty=6)
    assert _give(fight, "ada", "exhaustion", levels=5)
    assert _sum(fight, use="ability_check") == RollSum(penalty=12)
    assert not _give(fight, "ada", "exhaustion")


def test_a_condition_brings_what_it_implies_from_the_same_source(fight):
    assert _give(fight, "ada", "unconscious", source="vakt")
    assert {one.id: one.source for one in effective(SRD, fight.state, "ada")} == {
        "unconscious": "vakt", "incapacitated": "vakt", "prone": "vakt"}
    assert not take(SRD, fight.state, "ada", "prone")
    assert _names(fight, "ada") == ["incapacitated", "prone", "unconscious"]
    assert take(SRD, fight.state, "ada", "unconscious") and _names(fight, "ada") == []


def test_death_ends_the_others_and_lets_none_in(fight):
    for one in ("poisoned", "exhaustion", "unconscious", "stable"):
        assert _give(fight, "bo", one)
    assert _give(fight, "bo", "dead") and _names(fight, "bo") == ["dead"]
    assert not _give(fight, "bo", "poisoned") and _names(fight, "bo") == ["dead"]


def test_what_lasts_is_kept_with_the_one_who_goes_on(fight):
    for ident in ("ada", "vera", "vakt"):
        assert _give(fight, ident, "dead") and not _give(fight, ident, "dead")
    assert fight.state.party["ada"].conditions == ["dead"]
    assert fight.state.cast_conditions == {"vera": ["dead"]}
    assert [one.id for one in fight.state.mode.combatants["vakt"].conditions] == ["dead"]
    fight.state.mode = None
    assert _names(fight, "ada") == _names(fight, "vera") == ["dead"]


def test_a_condition_given_twice_is_over_when_the_last_of_them_is(fight):
    assert _give(fight, "ada", "prone", until="turn_start", of="vakt")
    assert not _give(fight, "ada", "prone", until="turn_end", of="vakt")
    assert expire(SRD, fight.state, "bo", "turn_start") == []
    assert expire(SRD, fight.state, "vakt", "turn_start") == []
    assert _names(fight, "ada") == ["prone"]
    assert expire(SRD, fight.state, "vakt", "turn_end") == [("ada", "prone")]
    assert _names(fight, "ada") == []


def test_what_is_given_until_the_end_of_the_turn_at_hand_waits_for_the_next(fight):
    _give(fight, "bo", "poisoned", until="turn_end", of="ada", skip=True)
    assert expire(SRD, fight.state, "ada", "turn_end") == []
    assert expire(SRD, fight.state, "ada", "turn_end") == [("bo", "poisoned")]
