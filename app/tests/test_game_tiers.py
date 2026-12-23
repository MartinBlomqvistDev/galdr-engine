"""How a check can go in a game that has tiers of its own (``rules.yaml: tiers``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.pkg.compiler import load_package
from galdr.regi.composer import package_direction
from galdr.rules.rulesets import game_ruleset, load_ruleset

from tests.small_game import Table
from tests.test_combat import START
from tests.test_encounter_clock import _value
from tests.test_encounters import _force
from tests.test_game_rules import FLAT, HEAD, _fight, _game, _refused
from tests.test_walker import proved

TIERS = HEAD + """\
tiers:
  - {id: spectacular, group: success, min_margin: 10}
  - {id: solid, group: success, min_margin: 5}
  - {id: narrow, group: success, min_margin: 0}
  - {id: failure, group: failure, min_margin: -9}
  - {id: disaster, group: failure}
"""
# Each tier leaves its own number behind; a narrow success has only its group's.
OUTCOMES = ("{spectacular: [{set: {counter.gav: 5}}], solid: [{set: {counter.gav: 4}}], "
            "success: [{set: {counter.gav: 3}}], disaster: [{set: {counter.gav: 1}}], "
            "failure: [{set: {counter.gav: 2}}]}")
LIFT = START.replace("{pass: [], fail: []}", OUTCOMES)
STATE = ("flags: {slut: {type: bool, default: false}}\n"
         "counters: {gav: {start: 0, min: 0, max: 5}}\n")


def _lift(tmp_path: Path, rules: str = TIERS, dc: int = 12, **files: str) -> Path:
    return _game(tmp_path, rules, start=LIFT.replace("dc: 12", f"dc: {dc}"), state=STATE, **files)


@pytest.mark.parametrize(("face", "dc", "tier", "gave"), [
    # Ada adds 2 for what she is trained in.
    (20, 12, "spectacular", 5), (19, 12, "solid", 4), (14, 12, "narrow", 3), (1, 12, "failure", 2),
    (1, 13, "disaster", 1),
    # A natural 20 is no more than its total here.
    (20, 13, "solid", 4),
])
def test_the_margin_gives_the_games_own_tier(tmp_path, face, dc, tier, gave):
    table = Table(_lift(tmp_path, dc=dc))
    _force(table.engine, [face])
    assert table.choose("lyft", seat="Ada").resolution.dice.tier == tier
    assert _value(table, "counter.gav") == gave


def test_the_highest_and_the_lowest_face_give_the_first_and_the_last_where_they_decide(tmp_path):
    for face, dc, tier in ((20, 20, "spectacular"), (1, 3, "disaster")):
        path = _lift(tmp_path / str(face), dc=dc, options="naturals_on_checks: crit_tiers")
        table = Table(path)
        _force(table.engine, [face])
        assert table.choose("lyft", seat="Ada").resolution.dice.tier == tier


def test_a_blow_lands_as_it_does_in_the_ruleset(tmp_path):
    """An attack roll hits or misses by its group, whatever the tiers are called."""
    for faces in ([20, 4, 4], [15, 3], [12, 3], [3], [1]):
        told = []
        for name, rules in (("own", TIERS), ("srd", "")):
            path = _game(tmp_path / f"{name}{faces[0]}", rules,
                         start=START.replace("{pass: [], fail: []}", "{success: [], failure: []}"))
            result = _fight(path, [*faces, 2, 2]).choose("attack/varja/vakt", seat="Ada")
            told.append(result.resolution.facts)
        assert told[0] == told[1] and told[0]


def test_the_narrator_and_the_report_know_the_games_tiers(tmp_path):
    path = _lift(tmp_path)
    package = load_package(path).package
    assert list(package_direction(package).tiers)[:6] == [
        "spectacular", "solid", "narrow", "failure", "disaster", "win"]
    lift = next(one for one in proved(path)[1].odds if one.action == "lyft" and one.score == 10)
    assert list(lift.tiers) == ["solid", "narrow", "failure", "disaster"]
    assert list(load_ruleset("srd521@1.0.0").tier_ids)[:3] == ["pass", "fail", "win"]


def test_a_tier_no_language_knows_takes_words_of_the_games_own(tmp_path):
    own = TIERS.replace("id: spectacular", "id: lysande")
    lift = LIFT.replace("spectacular:", "lysande:")
    found = _refused(tmp_path / "a", own, start=lift, state=STATE)
    assert any("prompt.tiers.lysande" in one for one in found), found
    path = _game(tmp_path / "b", own, start=lift, state=STATE)
    (path / "lang").mkdir(exist_ok=True)
    (path / "lang" / "sv-SE.yaml").write_text(
        "schema: galdr/lang@1\nlocale: sv-SE\noverride:\n"
        "  prompt.tiers.lysande: Det gick lysande.\n"
        "  engine_lines.play_tier_lysande: Lysande\n", encoding="utf-8")
    table = Table(path)
    _force(table.engine, [20])
    table.choose("lyft", seat="Ada")
    assert "Det gick lysande." in table.prompt


@pytest.mark.parametrize(("old", "new", "message"), [
    ("min_margin: 5", "min_margin: 11", "the margins must fall, highest first"),
    ("id: solid", "id: narrow", "tier ids are unique"),
    ("  - {id: failure, group: failure, min_margin: -9}\n  - {id: disaster, group: failure}\n",
     "  - {id: disaster, group: success}\n", "a check can both succeed and fail"),
    ("{id: failure, group: failure", "{id: failure, group: success", "is named after a group"),
    ("id: solid", "id: win", "a contest or a group check has the tier win already."),
])
def test_tiers_that_could_not_be_played_stop_the_load(tmp_path, old, new, message):
    assert TIERS.count(old) == 1
    found = _refused(tmp_path, TIERS.replace(old, new), start=LIFT, state=STATE)
    assert any(one.startswith("rules.yaml: ") and message in one for one in found), found


def test_an_outcome_of_the_rulesets_own_tier_is_no_tier_of_such_a_game(tmp_path):
    found = _refused(tmp_path, TIERS)  # its scene still says pass and fail
    assert found and all(one.startswith("scenes/kvall1/start.yaml: ") for one in found), found


def test_a_games_tiers_and_its_rules_go_together(tmp_path):
    rules = TIERS + FLAT.removeprefix(HEAD)
    path = _game(tmp_path, rules, start=LIFT, state=STATE)
    assert game_ruleset(load_package(path).package).tier_ids[0] == "spectacular"
    table = _fight(path, [15, 2, 2])
    table.choose("attack/varja/vakt", seat="Ada")
    assert table.engine.rules.book.creatures.hp(table.state, "vakt") == 4
