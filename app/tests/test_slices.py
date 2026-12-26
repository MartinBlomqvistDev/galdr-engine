"""A walk of its own for one ``never`` or ``at``, and what random evenings carry.

A walk that is cut before its first turn stands in for a game too large to
walk, so that each verdict here comes from the walk of its own alone. The last tests
let small games that can be walked to their end say what is true, and compare.
"""

import random
from dataclasses import dataclass
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.prove.random_walker import RandomPlay, play_at_random
from galdr.prove.report import Report, render, report
from galdr.prove.slices import Slice, _Sliced, slices
from galdr.prove.table import Branch, ProofEngine, open_table
from galdr.prove.walker import Limits, Walk, walk

from tests.small_game import package
from tests.test_encounter_clock import AFTER, ONCE
from tests.test_encounter_clock import _game as clock_game
from tests.test_encounters import _game
from tests.test_prove_encounters import EFTER, SEGER, STANGD, STATE
from tests.test_prove_inspiration import _hall
from tests.test_walk_soundness import SLUT, _proofs, _scene, _verdicts
from tests.test_walker import COUNTERS, COUNTERS_STATE, counters_game, seats_game

TRYCK = "tryck: {start: 0, min: 0, max: 9, narrator: hidden}"
LAGER = "lager: {start: 0, min: 0, max: 3, narrator: hidden}"
NYCKEL = "nyckel: {type: bool, default: false}"


def _cut(checked, engine: ProofEngine, played: RandomPlay | None = None) -> Walk:
    """A walk that was cut before the first turn after the start, with the limits of any other."""
    seen = walk(checked, engine, Limits(turns=0),
                possible=played.fought if played else frozenset())
    assert seen.cut
    seen.limits = Limits()
    return seen


def _alone(path: Path, *, runs: int = 0, limits: Limits | None = None,
           ) -> tuple[dict[str, Slice], Report, RandomPlay | None]:
    """Prove a package whose own walk saw nothing but the start."""
    checked, game = open_table(path)
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=runs, turns=30) if runs else None
    seen = _cut(checked, engine, played)
    seen.limits = limits or seen.limits
    found = slices(checked, engine, seen, played.broke if played else None)
    return {one.what: said for one, said in found.items()}, \
        report(checked, engine, seen, played, found), played


def _whole(path: Path) -> list[str]:
    """What the walk of the whole game says of each proof, with nothing left unwalked."""
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine)
    assert not seen.cut
    return [proof.status for proof in report(checked, engine, seen).proofs]


def _one(tmp_path: Path, never: str, *actions: str, flags: str = NYCKEL, more: str = "",
         ) -> tuple[Slice, str, list[str]]:
    """What a game of one scene and an end comes to for one ``never``, and the way of its proof."""
    scenes = {"start": _scene(*actions, "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
                              more=more), "slut": SLUT}
    path = _proofs(package(tmp_path, scenes, state=(
        f"flags: {{{flags}}}\ncounters: {{{TRYCK}, {LAGER}}}\n")), f'never: ["{never}"]\n')
    said, found, _ = _alone(path)
    [proof] = found.proofs
    return said[never], proof.status, proof.way


# What a walk of its own proves


def test_it_proves_what_a_cut_walk_leaves_open_and_follows_only_what_the_proof_reads(tmp_path):
    names = [f"f{number}" for number in range(12)]
    toggles = [f"id: {name}, label: {name}, narration: Vrid., available_when: not flag.{name}, "
               f"do: [{{set: {{flag.{name}: true}}}}]" for name in names]
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: tryck, label: Tryck, narration: Tryck., available_when: counter.tryck < 3, "
        "do: [{add: {counter.tryck: 1}}]", *toggles), "slut": SLUT},
        state=f"flags: {{{', '.join(f'{n}: {{type: bool, default: false}}' for n in names)}}}\n"
              f"counters: {{{TRYCK}}}\n"), "never: [counter.tryck > 3]\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine, Limits(states=50))
    assert _verdicts(report(checked, engine, seen))["never counter.tryck > 3"] == (
        "open", "not met before the walk was cut")
    found = report(checked, engine, seen, None, slices(checked, engine, seen))
    assert _verdicts(found)["never counter.tryck > 3"] == (
        "proven", "by a walk of its own, 4 states told apart by counter.tryck")
    assert found.ok and render(found).splitlines()[-1].endswith("not every way was walked")


def test_a_cut_walk_with_no_proof_to_show_is_never_called_ok(tmp_path):
    checked, game = open_table(package(tmp_path, {"start": _scene(
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT}))
    engine = ProofEngine(game)
    whole, cut = (report(checked, engine, walk(checked, engine, limits))
                  for limits in (Limits(), Limits(turns=0)))
    assert whole.ok and cut.cut and not cut.proofs and not cut.ok
    assert not [found for found in cut.findings if found.level == "error"]


def test_a_break_is_shown_by_a_way_the_real_engine_went(tmp_path):
    said, status, way = _one(
        tmp_path, "counter.tryck > 2",
        "id: hitta, label: Hitta, narration: Hittar., do: [{set: {flag.nyckel: true}}]",
        "id: las, label: Lås upp, narration: Låser., available_when: flag.nyckel, "
        "do: [{add: {counter.tryck: 3}}]")
    assert (said.status, status) == ("broken", "broken")
    assert way == ["start", "hitta", "las"]
    assert "flag.nyckel" in said.follows


def test_a_break_only_forgetting_allows_is_looked_into_and_then_ruled_out(tmp_path):
    said, status, _ = _one(
        tmp_path, "counter.tryck > 2",
        "id: tappa, label: Tappa, narration: Tappar., do: [{set: {flag.nyckel: false}}]",
        "id: las, label: Lås upp, narration: Låser., available_when: flag.nyckel, "
        "do: [{add: {counter.tryck: 3}}]")
    assert (said.status, status) == ("proven", "proven")
    assert said.follows == ("counter.tryck", "flag.nyckel")


def test_only_the_first_wrong_supposition_is_kept(tmp_path):
    """``annat`` was supposed too, but the way is already wrong at ``nyckel``."""
    said, status, _ = _one(
        tmp_path, "counter.tryck > 2",
        "id: ta, label: Ta, narration: Tar., available_when: flag.nyckel, "
        "do: [{if: flag.annat, then: [{add: {counter.tryck: 3}}]}, {set: {flag.annat: true}}]",
        flags=f"{NYCKEL}, annat: {{type: bool, default: false}}")
    assert status == "proven" and "flag.annat" not in said.follows


@pytest.mark.parametrize(("most", "status"), [(5, "proven"), (4, "broken")])
def test_a_value_that_reads_a_forgotten_counter_is_never_guessed(tmp_path, most, status):
    """The roll adds what is in store, which nothing but the walk itself finds out."""
    said, judged, _ = _one(
        tmp_path, f"counter.tryck > {most}",
        "id: fyll, label: Fyll, narration: Fyller., do: [{add: {counter.lager: 1}}]",
        "id: kasta, label: Kasta, narration: Kastar., do: "
        "[{roll: {name: kast, dice: 1d2, plus: counter.lager}}, {set: {counter.tryck: kast.total}}]")
    assert (said.status, judged) == (status, status)
    assert "counter.lager" in said.follows


@pytest.mark.parametrize(("most", "status"), [(2, "proven"), (1, "broken")])
def test_a_once_trigger_that_may_have_run_is_followed_when_it_matters(tmp_path, most, status):
    said, judged, _ = _one(
        tmp_path, f"counter.tryck > {most}",
        "id: vanta, label: Vänta, narration: Väntar., do: [{set: {flag.nyckel: true}}]",
        more="triggers: [{id: en, when: flag.nyckel, once: true, do: [{add: {counter.tryck: 2}}]}]\n")
    assert (said.status, judged) == (status, status)
    assert ("skeleton/kvall1/start#en" in said.follows) == (status == "proven")


@pytest.mark.parametrize(("most", "status"), [(1, "proven"), (0, "broken")])
def test_the_turns_in_a_scene_are_followed_when_they_matter(tmp_path, most, status):
    said, judged, _ = _one(
        tmp_path, f"counter.tryck > {most}",
        "id: forst, label: Först, narration: Först., available_when: scene.player_turns == 0, "
        "do: [{add: {counter.tryck: 1}}]")
    assert (said.status, judged) == (status, status)
    assert ("scene.player_turns" in said.follows) == (status == "proven")


@pytest.mark.parametrize(("when", "status"), [
    ("scene.player_turns >= 1", "proven"), ("scene.player_turns == 0", "broken")])
def test_a_scene_come_to_this_turn_is_known_to_have_had_no_turns(tmp_path, when, status):
    """Nobody is still up as evening comes, unless it comes in the turn that led to the yard."""
    path = _proofs(package(tmp_path, {
        "start": _scene("id: in, label: In, narration: In., do: [{goto: gard}]"),
        "gard": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
                       more="on_enter: [{set: {flag.nyckel: true}}]\n"
                            f"triggers:\n  - {{id: dags, when: {when}, do: [{{goto: kvall}}]}}\n"
                            "  - {id: sova, when: flag.nyckel, do: [{set: {flag.nyckel: false}}]}\n"),
        "kvall": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "slut": SLUT}, state=f"flags: {{{NYCKEL}}}\n"), "at: {kvall1/kvall: not flag.nyckel}\n")
    assert _whole(path) == [status]
    [one] = _alone(path)[0].values()
    assert one.status == status and "scene.player_turns" not in one.follows


def test_actions_that_come_to_the_same_are_taken_once(tmp_path):
    """Only what the proof asks about tells two actions apart, and a check is not rolled for it."""
    same = [f"id: h{number}, label: Hopp {number}, narration: Hopp., do: "
            f"[{{set: {{flag.nyckel: true}}}}, {{add: {{counter.lager: {number}}}}}]"
            for number in range(1, 4)]
    rolled = "id: leta, label: Leta, narration: Letar., check: {use: skill_check, ability: wisdom, " \
        "dc: 12}, outcomes: {success: [{set: {flag.nyckel: true}}], " \
        "failure: [{set: {flag.nyckel: true}}]}"
    path = _proofs(package(tmp_path, {"start": _scene(
        rolled, *same, "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "slut": SLUT}, state=f"flags: {{{NYCKEL}}}\ncounters: {{{TRYCK}, {LAGER}}}\n"),
        "never: [flag.nyckel and counter.tryck > 0]\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen, played = _cut(checked, engine), []
    before = _Sliced._try
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_Sliced, "_try", lambda self, index, move, *rest: (
            played.append((index, move.action)), before(self, index, move, *rest))[1])
        [one] = slices(checked, engine, seen).values()
    assert one.status == "proven"
    assert {action for index, action in played if index is not None} == {"h1", "hem", ""}


@pytest.mark.parametrize(("first", "second", "status"), [
    (60, 10, "broken"), (10, 60, "broken"), (60, 60, "proven")])
def test_a_roll_that_cannot_go_a_way_does_not_stand_for_one_that_can(
        tmp_path, first, second, status):
    """At 60 only a natural 20 helps, and that is spectacular: the key takes a plain success."""
    rolls = [f"id: {name}, label: {name}, narration: Letar., check: {{use: skill_check, "
             f"ability: wisdom, dc: {dc}}}, outcomes: {{spectacular: [], "
             "success: [{set: {flag.nyckel: true}}], failure: []}"
             for name, dc in (("ett", first), ("tva", second))]
    path = _proofs(package(tmp_path, {"start": _scene(
        *rolls,
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT},
        state=f"flags: {{{NYCKEL}}}\n"), "never: [flag.nyckel]\n")
    assert _whole(path) == [status]
    [one] = _alone(path)[0].values()
    assert one.status == status


@pytest.mark.parametrize(("back", "status"), [("slut", "proven"), ("start", "broken")])
def test_an_at_is_followed_for_as_long_as_its_scene_lies_ahead(tmp_path, back, status):
    """What the counter comes to in the yard says nothing of the first scene, unless it leads back."""
    path = _proofs(package(tmp_path, {
        "start": _scene("id: ut, label: Ut, narration: Ut., do: [{goto: gard}]"),
        "gard": _scene("id: mer, label: Mer, narration: Mer., do: [{add: {counter.tryck: 1}}]",
                       f"id: hem, label: Hem, narration: Hem., do: [{{goto: {back}}}]"),
        "slut": SLUT}, state=f"counters: {{{TRYCK}}}\n"), "at: {kvall1/start: counter.tryck == 0}\n")
    assert _whole(path) == [status]
    [one] = _alone(path)[0].values()
    assert one.status == status
    assert (one.states == 2) == (status == "proven")


@pytest.mark.parametrize(("most", "status"), [(3, "proven"), (2, "broken")])
def test_what_one_action_does_beside_the_others_is_not_lost(tmp_path, most, status):
    said, judged, _ = _one(
        tmp_path, f"counter.tryck > {most}",
        "id: ett, label: Ett, narration: Ett., available_when: counter.tryck == 0, "
        "do: [{set: {counter.tryck: 1}}]",
        "id: tva, label: Två, narration: Två., available_when: flag.nyckel, "
        "do: [{set: {counter.tryck: 3}}]",
        "id: hitta, label: Hitta, narration: Hittar., do: [{set: {flag.nyckel: true}}]",
        "id: igen, label: Igen, narration: Igen., do: [{set: {counter.tryck: 1}}]")
    assert (said.status, judged) == (status, status)


@pytest.mark.parametrize(("most", "status"), [(1, "proven"), (0, "broken")])
def test_a_visit_is_followed_when_it_matters(tmp_path, most, status):
    path = _proofs(package(tmp_path, {
        "start": _scene("id: ut, label: Ut, narration: Ut., available_when: "
                        "\"not visited('kvall1/gard')\", do: [{add: {counter.tryck: 1}}, {goto: gard}]",
                        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "gard": _scene("id: in, label: In, narration: In., do: [{goto: start}]"),
        "slut": SLUT}, state=f"counters: {{{TRYCK}}}\n"), f"never: [counter.tryck > {most}]\n")
    said, found, _ = _alone(path)
    [one] = said.values()
    assert one.status == found.proofs[0].status == status
    assert ("visited('kvall1/gard')" in one.follows) == (status == "proven")


def test_what_only_a_visit_opens_is_found(tmp_path):
    """The hall before the yard and the hall after it differ in the visit alone."""
    path = _proofs(package(tmp_path, {
        "start": _scene("id: ut, label: Ut, narration: Ut., do: [{goto: gard}]",
                        "id: ta, label: Ta, narration: Tar., "
                        "available_when: \"visited('kvall1/gard')\", do: [{add: {counter.tryck: 1}}]",
                        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "gard": _scene("id: in, label: In, narration: In., do: [{goto: start}]"),
        "slut": SLUT}, state=f"counters: {{{TRYCK}}}\n"), "never: [counter.tryck > 0]\n")
    _, found, _ = _alone(path)
    assert (found.proofs[0].status, found.proofs[0].way) == ("broken", ["start", "ut", "in", "ta"])


def test_writing_a_visit_counter_visits_its_scene(tmp_path):
    path = _proofs(package(tmp_path, {
        "start": _scene("id: minns, label: Minns, narration: Minns., "
                        "do: [{set: {counter.besok_gard: 1}}]",
                        "id: ta, label: Ta, narration: Tar., "
                        "available_when: \"visited('kvall1/gard')\", do: [{add: {counter.tryck: 1}}]",
                        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "gard": _scene("id: in, label: In, narration: In., do: [{goto: start}]"),
        "slut": SLUT}, state=f"counters: {{{TRYCK}, besok_gard: "
                             "{start: 0, min: 0, max: 99, narrator: hidden}}\n"),
        "never: [counter.tryck > 0]\n")
    _, found, _ = _alone(path)
    assert (found.proofs[0].status, found.proofs[0].way) == ("broken", ["start", "minns", "ta"])


def test_a_word_a_player_must_say_is_said(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: viska, label: Viska, narration: Viskar., "
        "do: [{keep_line: {text: flag.ord, speaker: flag.vem}}]",
        "id: in, label: In, narration: In., available_when: \"flag.ord == 'sesam'\", "
        "do: [{add: {counter.tryck: 1}}, {goto: slut}]"), "slut": SLUT},
        state="flags: {ord: {type: text, default: '', player_text: true, max_words: 6}, "
              f"vem: {{type: actor, default: none}}}}\ncounters: {{{TRYCK}}}\n"),
        "never: [counter.tryck > 0]\n")
    _, found, _ = _alone(path)
    assert (found.proofs[0].status, found.proofs[0].way) == (
        "broken", ["start", 'viska "sesam"', "in"])


def test_an_at_says_nothing_of_a_scene_no_walk_and_no_run_enters(tmp_path):
    scenes = {"start": _scene("id: hem, label: Hem, narration: Hem., available_when: flag.nyckel, "
                              "do: [{goto: slut}]",
                              "id: ut, label: Ut, narration: Ut., do: [{goto: gard}]"),
              "gard": "title: Gården\nend: true\n", "slut": SLUT,
              "borta": "title: Borta\nend: true\n"}
    path = _proofs(package(tmp_path, scenes, state=(
        f"flags: {{{NYCKEL}}}\ncounters: {{{TRYCK}}}\n")),
        "at: {kvall1/slut: counter.tryck == 0, kvall1/gard: counter.tryck == 0, "
        "kvall1/borta: counter.tryck == 0}\n")
    _, found, _ = _alone(path)
    said = _verdicts(found)
    # The walk of its own does not know the key is never found.
    status, note = said["at kvall1/slut: counter.tryck == 0"]
    assert status == "open" and "nothing shows that it can be" in note
    assert said["at kvall1/gard: counter.tryck == 0"][0] == "open"
    assert said["at kvall1/borta: counter.tryck == 0"] == (
        "broken", "no way leads there, so it says nothing")
    _, found, _ = _alone(path, runs=5)
    assert _verdicts(found)["at kvall1/gard: counter.tryck == 0"][0] == "proven"


def test_a_proof_that_takes_too_many_turns_is_left_open(tmp_path, monkeypatch):
    monkeypatch.setattr("galdr.prove.slices.MOST_TURNS", 5)
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: mer, label: Mer, narration: Mer., do: [{add: {counter.tryck: 1}}]"), "slut": SLUT},
        state=f"counters: {{{TRYCK}}}\n"), "never: [counter.tryck > 8 and counter.tryck < 9]\n")
    said, found, _ = _alone(path, limits=Limits(states=6))
    [one] = said.values()
    assert one.note == "nor in the 6 turns a walk of its own may play"
    assert found.proofs[0].status == "open"
    assert found.proofs[0].note == f"not met before the walk was cut; {one.note}"
    # A walk that may keep more states gives each of them more turns as well.
    assert _alone(path, limits=Limits(states=40))[1].proofs[0].status == "proven"


def test_an_error_on_the_way_leaves_it_open(tmp_path):
    """A counter that may not leave its bounds is followed, since an evening ends there."""
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: mer, label: Mer, narration: Mer., do: [{add: {counter.fast: 1}}]"), "slut": SLUT},
        state=f"counters: {{{TRYCK}, fast: {{start: 0, min: 0, max: 2, overflow: error, "
              "narrator: hidden}}\n"), "never: [counter.tryck > 0]\n")
    said, found, _ = _alone(path)
    [one] = said.values()
    assert one.follows == ("counter.fast", "counter.tryck")
    assert found.proofs[0].status == "open" and "stopped with an error" in one.note
    # The walk was cut before the error, so the report has it from here.
    [error] = [finding for finding in found.findings if finding.level == "error"]
    assert error.code == "turn_fails" and "outside 0 to 2" in error.message
    assert error.way == ["start", "mer", "mer", "mer"]


def test_an_error_both_walks_meet_is_told_once(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: mer, label: Mer, narration: Mer., do: [{add: {counter.fast: 1}}]",
        "id: tryck, label: Tryck, narration: Tryck., available_when: counter.tryck < 9, "
        "do: [{add: {counter.tryck: 1}}]"), "slut": SLUT},
        state=f"counters: {{{TRYCK}, fast: {{start: 0, min: 0, max: 2, overflow: error, "
              "narrator: hidden}}\n"), "never: [counter.tryck > 9]\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine, Limits(turns=4))
    assert seen.cut and len(seen.failed) == 1
    found = slices(checked, engine, seen)
    assert [one.walk is not None for one in found.values()] == [True]
    errors = [one.code for one in report(checked, engine, seen, None, found).findings
              if one.level == "error"]
    assert errors == ["turn_fails"]


def test_a_condition_that_can_stop_the_turn_is_never_guessed(tmp_path):
    said, status, _ = _one(
        tmp_path, "counter.tryck > 5",
        "id: fyll, label: Fyll, narration: Fyller., do: [{add: {counter.lager: 1}}]",
        "id: rakna, label: Räkna, narration: Räknar., "
        "available_when: 10 // (counter.lager - 1) > 1, do: [{add: {counter.tryck: 1}}]")
    assert said.follows == ("counter.lager", "counter.tryck")
    assert status == "open" and "stopped with an error" in said.note


@pytest.mark.parametrize("effect", [
    "{line: {cast: narrator, text: '{{ 10 // counter.lager }}'}}",
    "{if: 10 // counter.lager > 1, then: [{set: {flag.nyckel: true}}]}",
    "{set: {flag.nyckel: 10 // counter.lager > 1}}",
])
def test_an_effect_that_can_stop_the_turn_is_not_left_out(tmp_path, effect):
    said, status, _ = _one(tmp_path, "counter.tryck > 5",
                           f"id: gor, label: Gör, narration: Gör., do: [{effect}]")
    assert said.follows == ("counter.lager", "counter.tryck")
    assert status == "open" and "stopped with an error" in said.note


def test_a_roll_played_at_its_ends_only_leaves_it_open(tmp_path):
    said, status, _ = _one(
        tmp_path, "counter.tryck > 0",
        "id: kasta, label: Kasta, narration: Kastar., do: [{roll: {name: kast, dice: 40d4}}, "
        "{if: kast.total == 100, then: [{add: {counter.tryck: 1}}]}]")
    assert status == "open" and "lowest and highest only" in said.note


def test_what_is_supposed_does_not_count_among_the_ways_of_the_dice(tmp_path):
    """Six flags that may be either way and a die with 20 sides are more than 1 000 ways."""
    asked = ", ".join(f"{{if: flag.f{n}, then: [{{add: {{counter.tryck: 0}}}}]}}" for n in range(6))
    said, status, _ = _one(
        tmp_path, "counter.tryck > 0",
        f"id: kasta, label: Kasta, narration: Kastar., do: [{asked}, "
        "{roll: {name: kast, dice: 1d20}}, "
        "{if: kast.total == 10, then: [{add: {counter.tryck: 1}}]}]",
        flags=", ".join(f"f{n}: {{type: bool, default: false}}" for n in range(6)))
    assert (said.status, status) == ("broken", "broken")


def test_an_error_only_forgetting_allows_is_looked_into_too(tmp_path):
    """``rakna`` divides by zero, but it is on offer only once something is in store."""
    said, status, _ = _one(
        tmp_path, "counter.tryck > 5",
        "id: fyll, label: Fyll, narration: Fyller., "
        "do: [{set: {counter.lager: 2}}, {set: {flag.nyckel: true}}]",
        "id: rakna, label: Räkna, narration: Räknar., available_when: flag.nyckel, "
        "do: [{set: {counter.tryck: 10 // counter.lager}}]")
    assert (said.status, status) == ("proven", "proven")
    assert said.follows == ("counter.lager", "counter.tryck", "flag.nyckel") and said.walk is None


VEM = "vem: {type: actor, default: none}"


@pytest.mark.parametrize("asked", [
    "has(flag.vem, 'dead') or flag.nyckel", "not (has(flag.vem, 'dead') and not flag.nyckel)"])
def test_a_condition_that_asks_has_of_nobody_does_not_hold_whatever_else_it_says(tmp_path, asked):
    """``nyckel`` is there from the start, and still the ``else`` runs until ``vem`` is somebody."""
    path = _proofs(_hall(
        tmp_path, "  - {id: peka, label: Peka, narration: Pekar., do: [{set: {flag.vem: speaker}}]}\n",
        f"  - {{id: gor, label: Gör, narration: Gör., do: [{{if: \"{asked}\", then: [], "
        "else: [{add: {counter.tryck: 1}}]}]}\n",
        "  - {id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}\n", line="",
        state=f"flags: {{{VEM}, nyckel: {{type: bool, default: true}}}}\ncounters: {{{TRYCK}}}\n"),
        "never: [counter.tryck > 2 and flag.nyckel]\n")
    assert _compare(path) == ["broken"]


@pytest.mark.parametrize("effect", [
    "{line: {cast: narrator, text: \"{{ if has(flag.vem, 'dead') then 'Borta.' else 'Kvar.' }}\"}}",
    "{set: {flag.annat: \"has(flag.vem, 'dead')\"}}",
    "{set: {counter.besok_gard: 0}}",
])
def test_a_turn_that_stops_between_two_writes_leaves_the_first_of_them(tmp_path, effect):
    """What the effect does means nothing to the condition; that it stops the turn does."""
    path = _proofs(_hall(
        tmp_path, "  - {id: peka, label: Peka, narration: Pekar., do: [{set: {flag.vem: speaker}}]}\n",
        "  - {id: gor, label: Gör, narration: Gör., "
        f"do: [{{set: {{flag.nyckel: true}}}}, {effect}, {{set: {{flag.nyckel: false}}}}]}}\n",
        "  - {id: ut, label: Ut, narration: Ut., do: [{goto: gard}]}\n", line="",
        state=f"flags: {{{VEM}, {NYCKEL}, annat: {{type: bool, default: false}}}}\ncounters: "
              "{besok_gard: {start: 0, min: 0, max: 99, narrator: hidden}}\n"),
        "never: [flag.nyckel]\n")
    (path / "scenes" / "kvall1" / "gard.yaml").write_text(
        "schema: galdr/scene@2\nid: gard\n" + _scene(
            "id: in, label: In, narration: In., do: [{goto: start}]"), encoding="utf-8")
    said, found, _ = _alone(path)
    assert said["flag.nyckel"].status == found.proofs[0].status == "open"
    assert "stopped with an error" in found.proofs[0].note
    [error] = [finding for finding in found.findings if finding.level == "error"]
    assert error.way == ["start", "ada: gor"]
    assert _whole(path) == ["open"]


@pytest.mark.parametrize("effect", [
    "{set: {counter.besok_gard: 0}}", "{set: {flag.annat: \"has(flag.vem, 'dead')\"}}"])
def test_what_stops_a_turn_on_the_longer_way_alone_is_found(tmp_path, effect):
    """The shorter way to the last room goes by the yard, and ``vem`` is somebody from there on.

    On the longer way nobody has been in the yard and ``vem`` is nobody, and the turn stops.
    """
    def room(to: str) -> str:
        return _scene(f"id: vidare, label: Vidare, narration: Vidare., do: [{{goto: {to}}}]")

    path = _proofs(package(tmp_path, {
        "start": _scene("id: gard, label: Gård, narration: Ut., do: [{goto: gard}]",
                        "id: trapp, label: Trapp, narration: Upp., do: [{goto: trapp}]"),
        "gard": _scene("id: vidare, label: Vidare, narration: Vidare., "
                       "do: [{set: {flag.vem: speaker}}, {goto: rum}]"),
        "trapp": room("vind"), "vind": room("rum"),
        "rum": _scene("id: noll, label: Noll, narration: Noll., do: [{set: {flag.nyckel: true}}, "
                      f"{effect}, {{set: {{flag.nyckel: false}}}}]",
                      "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "slut": SLUT}, state=f"flags: {{{VEM}, {NYCKEL}, annat: {{type: bool, default: false}}}}\n"
                             "counters: {besok_gard: "
                             "{start: 0, min: 0, max: 99, narrator: hidden}}\n", players=("Ada",)),
        "never: [flag.nyckel]\n")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    said, found, _ = _alone(path)
    assert said["flag.nyckel"].status == "open"
    [error] = [one for one in found.findings if one.code == "turn_fails"]
    assert error.way == ["start", "ada: trapp", "ada: vidare", "ada: vidare", "ada: noll"]
    assert _whole(path) == ["open"]


def test_hit_points_a_scene_takes_are_followed_in_a_game_without_a_fight(tmp_path):
    path = _proofs(_hall(
        tmp_path, "  - {id: snubbla, label: Snubbla, narration: Faller., "
        "do: [{damage: {amount: 6}}]}\n",
        "  - {id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}\n", line="", state=""),
        "never: ['any(p in party: p.hp == 0)', 'any(p in party: p.hp == 5)']\n")
    said, _, _ = _alone(path)
    assert [one.status for one in said.values()] == _whole(path) == ["broken", "proven"]


@pytest.mark.parametrize(("asked", "by", "status"), [
    ("who.hp == 0", "trosta", "broken"),
    ("who.hp_band == 'down'", "ge", "broken"),  # by a rule that the called one calls
    ("not who.is_pc", "trosta", "proven"),
])
def test_a_rule_that_asks_how_someone_is_tells_the_hurt_from_the_unhurt(
        tmp_path, asked, by, status):
    """Only someone who is down is given the inspiration that opens the way to the mark."""
    rules = (f"  {by}: {{params: {{who: actor}}, do: [{{if: \"{asked}\", "
             "then: [{set: {who.heroic_inspiration: true}}]}]}\n")
    if by != "trosta":
        rules += (f"  trosta: {{params: {{who: actor}}, "
                  f"do: [{{call: {{rule: {by}, with: {{who: who}}}}}}]}}\n")
    path = _proofs(_hall(
        tmp_path, "  - {id: snubbla, label: Snubbla, narration: Faller., "
        "do: [{damage: {amount: 6}}]}\n",
        "  - {id: trosta, label: Trösta, narration: Så ja., "
        "do: [{call: {rule: trosta, with: {who: speaker}}}]}\n",
        "  - {id: res, label: Res dig, narration: Upp., available_when: "
        "speaker.heroic_inspiration, do: [{set: {flag.nyckel: true}}]}\n",
        line="", state=f"flags: {{{NYCKEL}}}\n"), "never: [flag.nyckel, 'false']\n")
    (path / "rules.yaml").write_text(f"schema: galdr/game_rules@1\nrules:\n{rules}",
                                     encoding="utf-8")
    said, _, _ = _alone(path)
    assert [one.status for one in said.values()] == _whole(path) == [status, "proven"]


def test_a_field_that_decides_in_a_rule_what_another_one_gets_is_followed(tmp_path, house):
    """Nothing but the rule reads whether someone is afraid."""
    field = "    heroic_inspiration: {type: bool, default: false}\n"
    house("ruleset.yaml", (field, f"{field}    radd: {{type: bool, default: false}}\n"))
    path = _proofs(_hall(
        tmp_path, "  - {id: skram, label: Skräm, narration: Bu., "
        "do: [{call: {rule: skram, with: {who: speaker}}}]}\n",
        "  - {id: trosta, label: Trösta, narration: Så ja., "
        "do: [{call: {rule: trosta, with: {who: speaker}}}]}\n",
        "  - {id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}\n", line="", state=""),
        "never: ['any(p in party: p.heroic_inspiration)']\n")
    (path / "rules.yaml").write_text(
        "schema: galdr/game_rules@1\nrules:\n"
        "  skram: {params: {who: actor}, do: [{set: {who.radd: true}}]}\n"
        "  trosta: {params: {who: actor}, do: [{if: who.radd, "
        "then: [{set: {who.heroic_inspiration: true}}]}]}\n", encoding="utf-8")
    said, _, _ = _alone(path)
    assert [one.status for one in said.values()] == _whole(path) == ["broken"]


# Encounters


def test_healing_after_a_fight_does_not_raise_the_dead(tmp_path):
    heal = "do: [{heal: {target: ada, amount: 8}}, {heal: {target: bo, amount: 8}}]"
    path = _proofs(_game(
        tmp_path, start=STANGD, efter=EFTER, state=STATE,
        encounter=SEGER.replace("{goto: kvall1/start}", f"{{goto: kvall1/start, {heal}}}").replace(
            "{goto: kvall1/efter}", f"{{goto: kvall1/efter, {heal}}}").replace(
            "timeout:\n    goto: kvall1/start", f"timeout:\n    goto: kvall1/start\n    {heal}")),
        "never: ['any(p in party: p.hp == 0)']\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    [proof] = report(checked, engine, walk(checked, engine)).proofs
    assert proof.status == "open" and "dead, which no random run met" in proof.note


@pytest.mark.parametrize(("condition", "met", "unmet"), [
    ("flag.fara and not flag.slut", "proven", "proven"),
    ("flag.fara", "broken", "open"),
])
def test_an_encounter_is_left_by_each_exit_and_a_break_beyond_it_waits_for_a_run(
        tmp_path, condition, met, unmet):
    """Only the exit that a timeout or a victory takes leads on, and it also sets ``slut``."""
    path = _proofs(_game(tmp_path, start=STANGD, efter=EFTER, state=STATE),
                   f"never: ['{condition}']\n")
    said, found, _ = _alone(path)
    [proof] = found.proofs
    assert proof.status == unmet
    assert said[condition].status == met
    if unmet == "open":
        assert proof.note == "broken if strid can end by timeout, which no random run met"
        _, found, _ = _alone(path, runs=5)
        assert found.proofs[0].status == met


@pytest.mark.parametrize(("most", "status"), [(4, "proven"), (3, "broken")])
def test_what_an_encounters_clock_reads_is_followed(tmp_path, most, status):
    """The fight has four rounds, and nobody can begin it again."""
    clock = """\
clock:
  on_round_start:
    - if: flag.strom
      then: [{add: {counter.varme: 1}}]
"""
    path = _proofs(clock_game(tmp_path, clock, encounter=ONCE, efter=AFTER),
                   f"never: [counter.varme > {most}]\n")
    said, _, _ = _alone(path)
    [one] = said.values()
    assert (one.status, one.follows) == (status, ("counter.varme", "flag.strom"))


def test_an_encounter_whose_exit_carries_nothing_over_breaks_what_its_other_exit_keeps(tmp_path):
    path = _proofs(_game(tmp_path, encounter=SEGER, start=STANGD, efter=EFTER, state=STATE),
                   "never: ['flag.fara and not flag.slut']\n")
    said, found, _ = _alone(path)
    assert said["flag.fara and not flag.slut"].status == "broken"
    assert found.proofs[0].status == "open"
    assert "strid can end by victory" in found.proofs[0].note


# What random evenings carry


OPEN = {
    "start": """\
title: Hallen
location: hall
exits: {gard: gard}
actions:
  - {id: bryt, label: Bryt, narration: Bryter.,
     check: {use: skill_check, ability: strength, dc: 14},
     outcomes: {success: [{line: {cast: narrator, text: Det gick.}}],
                failure: [{line: {cast: narrator, text: Det gick inte.}}]}}
triggers:
  - {id: en, when: 'true', once: true, do: [{set: {flag.nyckel: true}}]}
""",
    "gard": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
                   more="location: gard\n"),
    "slut": SLUT,
}
ROOMS = "rooms: {hall: {name: hallen}, gard: {name: gården}}\n"


def _open_game(tmp_path: Path, proofs: str) -> Path:
    return _proofs(package(tmp_path, OPEN, state=f"flags: {{{NYCKEL}}}\n", game=ROOMS), proofs)


def test_a_random_run_that_got_there_proves_a_scene_reachable_and_an_action_alive(tmp_path):
    path = _open_game(tmp_path, "reachable: [kvall1/slut]\nno_dead_actions: true\n")
    _, found, _ = _alone(path)
    assert {status for status, _ in _verdicts(found).values()} == {"open"} and not found.ok
    _, found, played = _alone(path, runs=8)
    assert played is not None and found.ok
    first = played.first("kvall1/slut")
    assert first is not None and first.persona == "wanderer" and first.turn >= 2
    said = _verdicts(found)
    assert said["reachable kvall1/slut"] == ("proven", (
        f"in random play, first by wanderer {first.run}, turn {first.turn}, seed 0"))
    status, note = said["no_dead_actions"]
    assert status == "proven" and note == (
        "2 of 2 only in random play, such as hem in kvall1/gard, first by "
        f"{played.first('kvall1/gard', 'hem')}, seed 0")
    assert played.model_dump()["also"]["lines"] == sorted(played.also.lines) != []
    met = render(found).split("Met in random play")[1]
    assert f"kvall1/slut: 31 runs, first {first}\n" in met
    assert f"), first {played.first('kvall1/start', 'bryt')}\n" in met


def test_a_run_that_stopped_on_its_way_into_a_scene_has_not_come_there(tmp_path):
    """What the yard says as the group comes in divides by zero, so nobody ever stands there."""
    path = _proofs(package(tmp_path, {
        "start": _scene("id: ut, label: Ut, narration: Ut., do: [{goto: gard}]"),
        "gard": _scene("id: in, label: In, narration: In., do: [{goto: start}]", more=(
            "on_enter: [{line: {cast: narrator, text: '{{ 4 // counter.lager }} kvar.'}}]\n"))},
        state=f"counters: {{{LAGER}}}\n"),
        "reachable: [kvall1/gard]\nat: {kvall1/gard: counter.lager < 9}\n")
    _, found, played = _alone(path, runs=2)
    assert played is not None and played.failures
    assert played.first("kvall1/gard") is None
    assert [proof.status for proof in found.proofs] == ["open", "open"]
    assert "unreached" in {finding.code for finding in found.findings}


def test_the_witness_is_the_run_and_the_turn_that_came_there(tmp_path):
    """The run is played again on its own, and its record at that turn shows the scene."""
    checked, game = open_table(_open_game(tmp_path, "never: [flag.nyckel]\n"))
    played = play_at_random(checked, ProofEngine(game), runs=1, journals=tmp_path / "failed")
    first = played.first("kvall1/start", "bryt") or played.first("kvall1/gard")
    [failed] = played.failures
    assert first is not None and first.turn == 1  # the trigger breaks the proof at once
    records = Path(failed.journal).read_text(encoding="utf-8").splitlines()
    assert len(records) == 2 and failed.first == "wanderer 1"


def test_no_finding_claims_what_a_random_run_met_and_a_whole_walk_is_not_touched(tmp_path):
    path = _open_game(tmp_path, "never: [flag.nyckel and not flag.nyckel]\n")
    _, before, _ = _alone(path)
    codes = {finding.code for finding in before.findings}
    assert {"unreached", "dead_action", "dead_trigger", "closed_exit", "dead_line"} <= codes
    _, found, _ = _alone(path, runs=30)
    assert not found.findings
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine)
    assert slices(checked, engine, seen) == {}
    whole, played = report(checked, engine, seen), play_at_random(checked, engine, runs=5)
    beside = report(checked, engine, seen, played)
    assert (whole.proofs, whole.findings) == (beside.proofs, beside.findings)
    assert ", first wanderer" not in render(beside)


def test_what_a_random_run_broke_is_broken_though_the_walk_was_cut(tmp_path):
    said, found, _ = _alone(_open_game(tmp_path, "never: [flag.nyckel]\n"), runs=2)
    assert not said  # nothing is left to look into
    assert _verdicts(found)["never flag.nyckel"] == (
        "broken", "broken in random play, first by wanderer 1")


# A walk of more states than it may keep


@dataclass(frozen=True)
class _Fewer(Limits):
    """The command's limits, with fewer states to wait for."""

    states: int = 900


def test_a_walk_with_more_states_than_it_may_keep_stops_there_and_says_so(
        tmp_path, monkeypatch, capsys):
    """Every state leads to four that no other way comes to."""
    path = _proofs(package(tmp_path, {"start": _scene(*(
        f"id: a{n}, label: Gör {n}, narration: Gör., do: "
        f"[{{set: {{counter.tal: counter.tal * 4 + {n}}}}}]" for n in range(1, 5)), "id: hem, "
        "label: Hem, narration: Hem., available_when: counter.tal < 0, do: [{goto: slut}]"),
        "slut": SLUT},
        state="counters: {tal: {start: 0, min: 0, max: 1000000000, narrator: hidden}}\n"),
        "never: [counter.tal == 3 and counter.tal == 4]\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine, Limits(states=900, early=True))
    assert seen.cut and seen.stopped == 225 and len(seen.places) == 900
    assert report(checked, engine, seen).limits[0].startswith(
        "The walk was cut at 900 states, when it had gone on from 225 of them: what it did not "
        "meet may still be possible.")
    asked = walk(checked, engine, Limits(states=900))
    assert asked.cut and not asked.stopped and len(asked.places) == 900
    # The command stops there on its own, and not when it was told how many to keep.
    monkeypatch.setattr("galdr.cli.Limits", _Fewer)
    monkeypatch.setattr("galdr.prove.slices.MOST_TURNS", 50)
    main(["prove", str(path), "--runs", "0"])
    assert "cut at 900 states, when it had gone on from 225" in capsys.readouterr().out
    main(["prove", str(path), "--runs", "0", "--states", "850"])
    assert "cut at 850 states or 200 turns" in capsys.readouterr().out


def test_a_walk_whose_states_all_fit_is_never_stopped(tmp_path):
    """300 states lead to four ends each: until the last of them it grows as fast as ever."""
    cast = [f"id: k{n}, label: Kast {n}, narration: Kast., available_when: counter.steg == 0, do: "
            "[{roll: {name: r, dice: 1d100}}, {set: {counter.ett: r.total}}, "
            f"{{set: {{counter.steg: {n}}}}}]" for n in range(1, 4)]
    # The last scene reads all three, so no two of its states are the same.
    path = _proofs(package(tmp_path, {"start": _scene(
        *cast, "id: hem, label: Hem, narration: Hem., available_when: counter.steg > 0, do: "
        "[{roll: {name: r, dice: 1d4}}, {set: {counter.tva: r.total}}, {goto: slut}]"),
        "slut": _scene("id: vila, label: Vila, narration: Vila., available_when: "
                       "counter.ett + counter.tva + counter.steg > 250, do: []")}, state="counters: {" + ", ".join(
            f"{name}: {{start: 0, min: 0, max: 100, narrator: hidden}}"
            for name in ("ett", "tva", "steg")) + "}\n"),
        "never: [counter.ett > 100, counter.steg > 3, counter.tva > 4]\n")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine, Limits(states=1501, early=True))
    assert not seen.cut and not seen.stopped and len(seen.places) == 1501
    assert {proof.status for proof in report(checked, engine, seen).proofs} == {"proven"}
    assert walk(checked, engine, Limits(states=1500, early=True)).cut


# The same verdict as a walk of the whole game


def _compare(path: Path) -> list[str]:
    """Judge every condition of a package both ways; the full walk's verdicts."""
    checked, game = open_table(path)
    engine = ProofEngine(game)
    whole = walk(checked, engine)
    assert not whole.cut and not whole.unseen
    told = report(checked, engine, whole).proofs
    cut = _cut(checked, engine)
    found = slices(checked, engine, cut)
    alone = {(one.kind, one.what): said.status for one, said in found.items()}
    # What the start itself breaks needs no walk of its own.
    alone.update({(one.kind, one.what): "broken" for one in cut.broken})
    for proof in told:
        if proof.kind in ("never", "at") and proof.note != "no way leads there, so it says nothing":
            assert alone[proof.kind, proof.what] == proof.status, (proof, found)
    for one, said in found.items():
        if said.walk is not None and said.met is not None:
            _goes(engine, said, one)
    return [proof.status for proof in told]


def _goes(engine: ProofEngine, said: Slice, one) -> None:
    """Play a broken condition's way on a fresh engine, die by die."""
    assert said.walk is not None and said.met is not None
    fresh = ProofEngine(engine.package)
    for name in ("spends", "apart", "fields", "standing"):  # what a walk tells its rules
        setattr(fresh.rules, name, getattr(engine.rules, name))
    broken: list[bool] = []
    fresh.entered = lambda state, node: broken.append(bool(fresh.breaks(state, [one])))
    position = None
    for step in said.walk.way(said.met):
        branch = _Given(step.gave)
        turn = fresh.begin(branch) if position is None \
            else fresh.play(position, step.move, branch)
        position = turn.position
        broken.append(bool(fresh.breaks(position.state, [one])))
    assert any(broken)


class _Given(Branch):
    """Dice that give what a way says they gave, and then anything: it broke before that."""

    def __init__(self, gave: tuple[str, ...]) -> None:
        super().__init__()
        self.left = list(gave)

    def pick(self, what, options):
        return list(options).index(self.left.pop(0)) if self.left else 0


def test_the_game_with_rolls_triggers_visits_and_counters_gets_the_full_walks_verdicts(tmp_path):
    path = _proofs(counters_game(tmp_path), """\
never:
  - counter.varme < -3
  - counter.varme > 2
  - counter.varme == 2 and flag.dorr == 'oppen'
  - counter.ur < 7
  - counter.ur < 8
  - counter.ur < 9 and counter.drag < 3
  - counter.spar > 0 and not visited('kvall1/gard')
  - flag.dorr == 'glipa' and visited('kvall1/slut')
  - flag.dorr == 'oppen' and flag.dorr == 'stangd'
  - visited('kvall1/slut') and counter.ur == 9
  - visited('kvall1/slut') and counter.drag < 3
at:
  kvall1/slut: visited('kvall1/gard')
  kvall1/gard: counter.drag >= 1
""")
    verdicts = _compare(path)
    assert {"proven", "broken"} == set(verdicts)


def test_the_game_with_seats_and_words_gets_the_full_walks_verdicts(tmp_path):
    path = _proofs(seats_game(tmp_path), """\
never:
  - flag.kod and flag.sagt != none
  - flag.sagt == none and visited('kvall1/slut')
at:
  kvall1/slut: flag.kod or flag.sagt != none
""")
    checked, _ = open_table(path)
    assert checked.checks.lines is not None
    assert {"proven", "broken"} == set(_compare(path))


class _Author:
    """Writes a small game at random, with the parts a walk of its own forgets.

    With ``seats`` two players sit at the table, and the game also asks who
    speaks, keeps one of them, weighs their abilities and rolls checks.
    """

    def __init__(self, seed: int, *, seats: bool = False) -> None:
        self.luck = random.Random(seed)
        self.seats = seats
        self.names = 0

    def condition(self, depth: int = 0, *, spoken: bool = False) -> str:
        """A condition; ``spoken`` when it stands where someone has the word."""
        luck = self.luck
        if depth < 2 and luck.random() < 0.45:
            left, right = (self.condition(depth + 1, spoken=spoken) for _ in range(2))
            whole = f"({left} {luck.choice(['and', 'or'])} {right})"
            return f"not {whole}" if luck.random() < 0.3 else whole
        parts = [
            f"flag.f{luck.randrange(3)}", f"not flag.f{luck.randrange(3)}",
            f"counter.c{luck.randrange(2)} {luck.choice(['<', '>=', '=='])} {luck.randrange(1, 4)}",
            f"visited('kvall1/s{luck.randrange(3)}')",
            f"scene.player_turns {luck.choice(['<', '>='])} {luck.randrange(1, 3)}",
            "counter.c0 > counter.c1"]
        if self.seats:
            parts += ["flag.vem == none", "flag.vem == 'ada'", "counter.vikt_strength >= 20",
                      "flag.lage != 'mitt'"]
        if self.seats and spoken:
            parts += ["speaker == flag.vem", "speaker == 'bo'"]
        return luck.choice(parts)

    def effects(self, depth: int = 0, *, spoken: bool = False) -> str:
        listed = (self.effect(depth, spoken) for _ in range(self.luck.randrange(1, 3)))
        return f"[{', '.join(listed)}]"

    def effect(self, depth: int, spoken: bool) -> str:
        luck = self.luck
        flag, one, other = (luck.randrange(count) for count in (3, 2, 2))
        kinds = ["flag", "add", "copy", "line"]
        if self.seats:
            kinds += ["vem", "lage", *(["vikt"] if spoken else [])]
        if depth < (1 if self.seats else 2):
            kinds += ["if", "roll", *(["each", "check"] if self.seats and spoken else [])]
        kind = luck.choice(kinds)

        def then() -> str:
            return self.effects(depth + 1, spoken=spoken)

        match kind:
            case "flag":
                return f"{{set: {{flag.f{flag}: {luck.choice(['true', 'false'])}}}}}"
            case "add":
                return f"{{add: {{counter.c{one}: {luck.choice([-1, 1, 2])}}}}}"
            case "copy":
                return f"{{set: {{counter.c{one}: counter.c{other} + {luck.randrange(2)}}}}}"
            case "line":
                return f"{{line: {{cast: narrator, text: \"Nu {{{{ counter.c{one} }}}}.\"}}}}"
            case "vem":
                return f"{{set: {{flag.vem: {luck.choice(['none', 'speaker'] if spoken else ['none'])}}}}}"
            case "lage":
                return f"{{set: {{flag.lage: {luck.choice(['nere', 'mitt', 'uppe'])}}}}}"
            case "vikt":
                return "{add: {counter.vikt_strength: 20}}"
            case "each":
                self.names += 1
                return f"{{for_each: {{in: party, as: p{self.names}, do: [" \
                       f"{{if: 'p{self.names} == flag.vem', then: {then()}}}]}}}}"
            case "check":
                return "{check: {use: skill_check, ability: strength, dc: 14, " \
                       f"outcomes: {{success: {then()}, failure: {then()}}}}}}}"
            case "if":
                return f"{{if: \"{self.condition(spoken=spoken)}\", then: {then()}, " \
                       f"else: {then()}}}"
        self.names += 1
        return f"{{roll: {{name: r{self.names}, dice: 1d2, plus: counter.c{one}}}}}, " \
               f"{{if: 'r{self.names}.total >= 2', then: {then()}}}"

    def goto(self, chance: float) -> str:
        return f", {{goto: s{self.luck.randrange(4)}}}" if self.luck.random() < chance else ""

    def action(self, index: int) -> str:
        luck, text = self.luck, f"  - {{id: a{index}, label: Gör {index}, narration: Gör., "
        if luck.random() < 0.7:
            text += f"available_when: \"{self.condition(spoken=True)}\", "
        if self.seats and luck.random() < 0.3:
            return text + "check: {use: skill_check, ability: strength, dc: 14}, outcomes: " \
                          f"{{spectacular: {self.effects(spoken=True)[:-1]}{self.goto(0.6)}], " \
                          f"failure: {self.effects(spoken=True)[:-1]}{self.goto(0.3)}]}}}}\n"
        return text + f"do: {self.effects(spoken=True)[:-1]}{self.goto(0.6)}]}}\n"

    def scene(self, number: int) -> str:
        luck, text = self.luck, f"title: Rum {number}\n"
        if number and luck.random() < 0.4:
            text += f"enter_when: \"{self.condition()}\"\n"
        if luck.random() < 0.4:
            text += f"on_enter: {self.effects()}\n"
        text += "actions:\n" + "".join(self.action(index) for index in range(3)) + "triggers:\n"
        for index in range(luck.randrange(1, 3)):
            text += f"  - {{id: t{index}, when: \"{self.condition()}\", " \
                    f"once: {luck.choice(['true', 'true', 'false'])}, " \
                    f"do: {self.effects()[:-1]}{self.goto(0.3)}]}}\n"
        return text

    def write(self, tmp_path: Path) -> Path:
        scenes = {f"s{number}": self.scene(number) for number in range(3)}
        scenes |= {"s3": SLUT, "start": "title: Början\nroute: {goto: s0}\n"}
        flags = [f"f{n}: {{type: bool, default: false}}" for n in range(3)]
        counters = [f"c{n}: {{start: 0, min: 0, max: {2 if self.seats else 3}, narrator: hidden}}"
                    for n in range(2)]
        if self.seats:
            flags += ["vem: {type: actor, default: none}",
                      "lage: {type: enum, values: [nere, mitt, uppe], default: nere}"]
            counters.append("vikt_strength: {start: 0, min: 0, max: 100000, narrator: hidden}")
        hooks = {name: self.effects(1) for name in ("after_turn", "on_scene_enter")
                 if self.luck.random() < 0.4}
        written = f"hooks: {{{', '.join(f'{name}: {do}' for name, do in hooks.items())}}}\n"
        never = "".join(f"  - \"{self.condition()}\"\n" for _ in range(6))
        at = "".join(f"  kvall1/s{n}: \"{self.condition()}\"\n" for n in range(1, 4))
        return _proofs(package(
            tmp_path, scenes, players=("Ada", "Bo") if self.seats else (),
            state=f"flags: {{{', '.join(flags)}}}\ncounters: {{{', '.join(counters)}}}\n"
                  f"{written if hooks else ''}"), f"never:\n{never}at:\n{at}")


def test_an_advantage_a_forgotten_flag_gives_and_what_can_be_spent_get_its_verdicts(tmp_path):
    """A check's band tells whether its player had the advantage, by the flag or by spending."""
    lift = ("id: lyft, label: Lyft, narration: Lyfter., available_when: counter.tryck < 3, "
            "check: {use: ability_check, ability: strength, dc: 10, advantage_when: flag.nyckel}, "
            "outcomes: {success: [{add: {counter.tryck: 1}}, {if: \"check.band == 'good'\", "
            "then: [{set: {counter.tur: 1}}]}], failure: [{set: {counter.tryck: 0}}]}")
    pray = ("id: be, label: Be, narration: Ber., available_when: not flag.bett, do: "
            "[{set: {flag.bett: true}}, {call: {rule: grant_inspiration, with: {who: speaker}}}]")
    path = _hall(tmp_path, *(f"  - {{{action}}}\n" for action in (
        pray, lift, "id: vrid, label: Vrid, narration: Vrider., do: [{set: {flag.nyckel: true}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]")),
        state=f"flags: {{bett: {{type: bool, default: false}}, {NYCKEL}}}\ncounters: {{{TRYCK}, "
              "tur: {start: 0, min: 0, max: 1, narrator: hidden}}\n")
    verdicts = {
        "counter.tryck > 3": "proven", "counter.tryck > 2": "broken", "counter.tur > 0": "broken",
        "counter.tur > 0 and counter.tryck < 1": "broken",
        "counter.tur > 0 and not (flag.bett or flag.nyckel)": "proven",
        "counter.tur > 0 and not flag.nyckel": "broken"}
    assert _compare(_proofs(path, f"never: [{', '.join(verdicts)}]\n")) == [*verdicts.values()]


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5, 6, 9, 11])  # games of few states
def test_a_game_written_at_random_gets_the_full_walks_verdicts(tmp_path, seed):
    _compare(_Author(seed).write(tmp_path))


@pytest.mark.parametrize("seed", [0, 2, 3, 4, 7])  # games of few states
def test_a_game_for_two_written_at_random_gets_the_full_walks_verdicts(tmp_path, seed):
    _compare(_Author(seed, seats=True).write(tmp_path))


def test_the_fixture_reads_what_can_be_forgotten():
    """The games above are only worth comparing while they read all of it."""
    text = "".join([*COUNTERS.values(), COUNTERS_STATE])
    assert all(part in text for part in ("visited(", "scene.player_turns", "once: true", "roll:"))
