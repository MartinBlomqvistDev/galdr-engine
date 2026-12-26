"""``galdr prove`` on a game of several evenings: one after the other, each judged by itself."""

from __future__ import annotations

from pathlib import Path

from galdr.prove.proofs import Proof
from galdr.prove.random_walker import RandomPlay, play_at_random, replay
from galdr.prove.report import Report, render, report
from galdr.prove.slices import slices
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.walker import Limits, Walk, walk
from galdr.runtime.journal import read_journal

from tests.small_game import package

STATE = """\
flags:
  lampa: {type: bool, default: false}
counters:
  slag: {start: 0, min: 0, max: 30, narrator: hidden}
"""
KAJEN = """\
title: Kajen
actions:
  - {id: tand, label: Tänd lampan, narration: Den brinner., do: [{set: {flag.lampa: true}}]}
  - {id: sov, label: Sov, narration: Ni somnar., do: [{goto: natten}]}
"""
NATTEN = "title: Natten\nend: evening\n"
MORGONEN = """\
title: Morgonen
actions:
  - {id: sla, label: Slå, narration: Ett slag., do: [{add: {counter.slag: 1}}],
     available_when: counter.slag < 30}
  - {id: lys, label: Lys, narration: Ni lyser., available_when: flag.lampa, do: [{goto: grottan}]}
  - {id: hem, label: Hem, narration: Hem., do: [{goto: slutet}]}
"""
GROTTAN = """\
title: Grottan
actions: [{id: ut, label: Ut, narration: Ut., do: [{goto: slutet}]}]
"""
SLUTET = "title: Slutet\nend: true\n"
PROOFS = """\
schema: galdr/proofs@2
no_dead_actions: true
reachable: [kvall1/natten, kvall2/grottan, kvall2/slutet]
at: {kvall1/natten: counter.slag == 0, kvall2/slutet: counter.slag <= 30}
never: [counter.slag > 30]
"""


def _game(tmp_path: Path, proofs: str = PROOFS, *, first: dict[str, str] | None = None,
          later: dict[str, str] | None = None) -> Path:
    """Two evenings; the second has some sixty states, the first four."""
    path = package(
        tmp_path, {"start": KAJEN, "natten": NATTEN, **(first or {})}, state=STATE,
        later={"kvall2": {"morgonen": MORGONEN, "grottan": GROTTAN, "slutet": SLUTET,
                          **(later or {})}})
    (path / "proofs.yaml").write_text(proofs, encoding="utf-8")
    return path


def _proved(path: Path, limits: Limits | None = None, *, alone: bool = False,
            runs: int = 0) -> tuple[Walk, Report]:
    checked, game = open_table(path)
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=runs) if runs else None
    seen = walk(checked, engine, limits)
    own = slices(checked, engine, seen) if alone else {}
    return seen, report(checked, engine, seen, played, own)


def _by_name(found: Report) -> dict[str, Proof]:
    return {f"{proof.kind} {proof.what}".strip(): proof for proof in found.proofs}


def test_the_walk_goes_on_into_the_next_evening_with_what_was_decided(tmp_path):
    """The cave is open only to those who lit the lamp the evening before."""
    seen, found = _proved(_game(tmp_path))
    assert found.ok and not found.findings, render(found)
    assert not seen.cut and seen.finished == ["kvall1", "kvall2"]
    cave = _by_name(found)["reachable kvall2/grottan"]
    assert cave.way == ["start", "tand", "sov", "the evening kvall2 begins", "lys"]
    ways = {way.scene: way.turns for way in found.ways}
    assert ways == {"kvall1/natten": 1, "kvall2/slutet": 2}  # a start is no turn


def test_a_trigger_that_moves_the_group_on_as_an_evening_begins_is_walked(tmp_path):
    """With the lamp lit the second evening begins in the cave, on the same move."""
    straight = MORGONEN + "triggers: [{id: ljus, when: flag.lampa, do: [{goto: grottan}]}]\n"
    _, found = _proved(_game(tmp_path, PROOFS.replace("no_dead_actions: true\n", ""),
                             later={"morgonen": straight}))
    assert _by_name(found)["reachable kvall2/grottan"].way == [
        "start", "tand", "sov", "the evening kvall2 begins"]
    assert not [one for one in found.findings if one.code != "dead_action"], render(found)


def test_an_evening_that_is_too_large_leaves_the_one_before_it_proven(tmp_path):
    for early in (False, True):
        folder = tmp_path / str(early)
        folder.mkdir()
        seen, found = _proved(_game(folder), Limits(states=10, early=early))
        assert seen.cut and seen.finished == ["kvall1"]
        proofs = _by_name(found)
        assert proofs["reachable kvall1/natten"].status == "proven"
        assert proofs["at kvall1/natten: counter.slag == 0"].status == "proven"
        never = proofs["never counter.slag > 30"]
        assert (never.status, never.note) == ("open", (
            "not met before the walk was cut; it holds in kvall1, where every way was walked"))
        assert proofs["at kvall2/slutet: counter.slag <= 30"].status == "open"
        assert not found.ok
        assert [(one.evening, one.finished) for one in found.evenings] == [
            ("kvall1", True), ("kvall2", False)]
        text = render(found)
        assert "  kvall1: 4 states, every way walked\n" in text
        assert "  kvall2: 10 states, not every way walked\n" in text
        assert "Every way in kvall1 was walked, so the cut leaves nothing open there." in text


def test_what_is_wrong_in_a_finished_evening_is_wrong_though_a_later_one_was_cut(tmp_path):
    locked = KAJEN + "  - {id: ro, label: Ro, narration: Ni ror.," \
                     " available_when: counter.slag > 0, do: [{goto: on}]}\n"
    path = _game(tmp_path, PROOFS.replace("reachable: [", "reachable: [kvall1/on, "),
                 first={"start": locked, "on": "title: Ön\nend: true\n"})
    _, found = _proved(path, Limits(states=10))
    proofs = _by_name(found)
    assert (proofs["reachable kvall1/on"].status, proofs["reachable kvall1/on"].note) == (
        "broken", "no way leads there")
    assert (proofs["no_dead_actions"].status, proofs["no_dead_actions"].note) == (
        "broken", "ro in kvall1/start")
    warnings = {finding.scene: finding.message for finding in found.findings}
    assert warnings["kvall1/on"] == "no way leads to this scene"


def test_a_condition_a_cut_left_open_is_settled_by_a_walk_of_its_own_through_both(tmp_path):
    _, found = _proved(_game(tmp_path), Limits(states=10), alone=True)
    never = _by_name(found)["never counter.slag > 30"]
    assert never.status == "proven" and "by a walk of its own" in never.note


def test_a_break_in_a_later_evening_breaks_the_rule_for_the_game(tmp_path):
    _, found = _proved(_game(tmp_path, PROOFS.replace("counter.slag > 30", "counter.slag > 1")))
    never = _by_name(found)["never counter.slag > 1"]
    assert never.status == "broken"
    assert never.way == ["start", "sov", "the evening kvall2 begins", "sla", "sla"]


def test_a_scene_that_ends_two_evenings_goes_on_from_the_first_only(tmp_path):
    later = {"morgonen": MORGONEN.replace("goto: slutet", "goto: kvall1/natten"),
             "grottan": GROTTAN.replace("goto: slutet", "goto: kvall1/natten")}
    path = _game(tmp_path, "schema: galdr/proofs@2\nreachable: [kvall2/grottan]\n",
                 later={**later, "slutet": SLUTET})
    seen, found = _proved(path)
    assert _by_name(found)["reachable kvall2/grottan"].status == "proven"
    ends = {(place.node, place.evening) for place in seen.places if place.ended}
    assert ends == {("natten", "kvall1"), ("natten", "kvall2")}
    assert not any(finding.level == "error" for finding in found.findings)


def _random(path: Path, folder: Path | None = None, **options: int) -> RandomPlay:
    checked, game = open_table(path)
    return play_at_random(checked, ProofEngine(game), runs=20, journals=folder, **options)


def test_random_play_goes_on_into_the_next_evening(tmp_path):
    played = _random(_game(tmp_path))
    assert not played.failures
    hits = {one.scene: one.runs for one in played.scenes}
    assert hits["kvall2/morgonen"] == hits["kvall1/natten"] > 0 and hits["kvall2/grottan"] > 0
    assert {end for one in played.personas for end in one.ended} == {"kvall2/slutet"}


def test_the_turn_limit_of_random_play_is_for_each_evening(tmp_path):
    """Whoever needed the whole limit for the first evening still plays the second."""
    played = _random(_game(tmp_path), turns=1)
    longest = max(one.turns.most for one in played.personas if one.turns is not None)
    assert longest == 2
    (tmp_path / "two").mkdir()
    _, found = _proved(_game(tmp_path / "two"), runs=1)
    assert "at most 100 turns an evening" in render(found)


def test_a_failure_in_a_later_evening_is_played_again_from_its_journal(tmp_path):
    path = _game(tmp_path, PROOFS.replace("counter.slag > 30", "counter.slag == 2"))
    played = _random(path, tmp_path / "failed")
    assert [failed.failure.scene for failed in played.failures] == ["kvall2/morgonen"]
    records = read_journal(Path(played.failures[0].journal))
    checked, game = open_table(path)
    assert replay(checked, ProofEngine(game), records) == (
        played.failures[0].failure, len(records) - 1)
