"""Encounters played many times on real dice (``galdr.prove.trials``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.cli import main
from galdr.pkg.loader import PackageError
from galdr.prove.random_walker import play_at_random
from galdr.prove.report import _share, render, report
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.trials import TrialSeen, _judged, try_encounters
from galdr.prove.walker import walk

from tests.test_combat import ARMED, BLOCKS, _path
from tests.test_encounter_clock import ACTION, STATE, STOPPED, VERA, _with
from tests.test_zones import ZONED

# Everyone strikes whoever has the fewest hit points left, or stands over.
STRIKES = "slar: {rows: [{target: {pick: lowest_hp}, do: [{action: attack}]}]}"
# A guard who has a sword, and one who never hits anybody with it.
TOUGH = ARMED.replace("fixed: 7", "fixed: 30").replace("ac: 13", "ac: 16")
SOFT = BLOCKS.replace("fixed: 7", "fixed: 1").replace("ac: 13", "ac: 1")


def _proofs(path: Path, trials: str, personas: str = STRIKES) -> Path:
    (path / "proofs.yaml").write_text(
        f"schema: galdr/proofs@2\nencounters: {{strid: [{trials}]}}\npersonas: {{{personas}}}\n",
        encoding="utf-8")
    return path


def _tried(path: Path, trials: str, personas: str = STRIKES, **how: int) -> list[TrialSeen]:
    checked, game = open_table(_proofs(path, trials, personas))
    return try_encounters(checked, ProofEngine(game), **how)


def _issues(path: Path, trials: str, personas: str = STRIKES) -> list[str]:
    with pytest.raises(PackageError) as stopped:
        open_table(_proofs(path, trials, personas))
    return [issue.message for issue in stopped.value.issues]


# -- the runs --------------------------------------------------------------------------


def test_every_run_ends_and_the_same_seed_gives_the_same_runs(tmp_path):
    path = _path(tmp_path, blocks=ARMED)
    trial = "{persona: slar, runs: 40}"
    [seen] = _tried(path, trial)
    assert (seen.encounter, seen.persona, seen.runs, seen.failed) == ("strid", "slar", 40, 0)
    assert sum(seen.exits.values()) == 40 and set(seen.exits) == {"victory", "defeat", "timeout"}
    assert seen.exits["victory"] and seen.exits["defeat"]
    assert 1 <= seen.rounds[0] <= seen.rounds[1] <= 4
    assert _tried(path, trial) == [seen]
    assert _tried(path, trial, seed=1000) != [seen]
    # Each run has a seed of its own: two halves make the whole.
    first, second = (_tried(path, "{persona: slar, runs: 20}", seed=seed)[0] for seed in (0, 20))
    assert {name: first.exits[name] + second.exits[name] for name in first.exits} == seen.exits


def test_no_more_runs_than_asked_for_and_none_for_nought(tmp_path):
    path = _path(tmp_path)
    assert [one.runs for one in _tried(path, "{persona: slar, runs: 9}", most=4)] == [4]
    assert [one.runs for one in _tried(path, "{persona: slar, runs: 3}", most=4)] == [3]
    assert _tried(path, "{persona: slar}", most=0) == []


def test_a_persona_without_a_step_to_take_gives_the_turn_on(tmp_path):
    # The guard has no weapon, so everybody stands over until the time is out.
    [seen] = _tried(_path(tmp_path), "{persona: star, runs: 3}",
                    "star: {rows: [{when: mode.round > 9, do: [{action: dodge}]}]}")
    assert seen.exits == {"victory": 0, "defeat": 0, "timeout": 3} and seen.rounds == (4, 4)


def test_the_steps_of_a_row_are_taken_in_order_within_the_turn(tmp_path):
    # Bo has nothing to strike with, and Ada her sword and not her bow: she has to go there first.
    zoned = _path(tmp_path / "a", encounter=ZONED, blocks=SOFT)
    there = "gar: {rows: [{target: {pick: nearest}, do: [%s{action: attack, item: varja}]}]}"
    [stays] = _tried(zoned, "{persona: gar, runs: 6}", there % "")
    [goes] = _tried(zoned, "{persona: gar, runs: 6}",
                    there % "{action: move, toward: zone(target)}, ")
    assert stays.exits["timeout"] == 6 and goes.exits["victory"] == 6
    assert goes.rounds[1] <= 2


def test_a_persona_sees_to_its_own_with_a_device(tmp_path):
    """Whoever is down is given the flask, which nobody but Ada carries."""
    heals = ("{target: {from: party, pick: any, among: \"has(target, 'unconscious')\"}, "
             "do: [{action: drick, item: flaska}]}")
    striking = STRIKES.removeprefix("slar: {rows: [").removesuffix("]}")
    path = _path(tmp_path, blocks=TOUGH)
    [alone] = _tried(path, "{persona: slar, runs: 60}")
    [cared] = _tried(path, "{persona: laker, runs: 60}",
                     f"laker: {{rows: [{heals}, {striking}]}}")
    assert not alone.failed and not cared.failed
    # Those who are helped up are out later, so fewer fights are lost in time.
    assert cared.exits["defeat"] < alone.exits["defeat"]


def test_a_persona_takes_the_encounters_own_action(tmp_path):
    path = _path(tmp_path, encounter=_with(ACTION, encounter=STOPPED), state=STATE, cast=VERA)
    [seen] = _tried(path, "{persona: drar, runs: 20}",
                    "drar: {rows: [{when: flag.strom, do: [{action: nodstopp}]}]}")
    assert seen.exits["stoppad"] > 15 and seen.exits["victory"] == 0
    # The trial says how the game stands as it begins.
    [off] = _tried(path, "{persona: drar, runs: 5, state: {flag.strom: false}}",
                   "drar: {rows: [{when: flag.strom, do: [{action: nodstopp}]}]}")
    assert off.exits["timeout"] == 5 and off.state == {"flag.strom": "false"}


def test_whoever_someone_is_left_with_is_counted_once_a_run(tmp_path):
    [seen] = _tried(_path(tmp_path, blocks=TOUGH),
                    "{persona: slar, runs: 60, left_with: {dead: [0, 100], prone: [0, 0]}}")
    assert 0 < seen.left_with["dead"] <= 60 and seen.left_with["prone"] == 0
    assert [share.verdict for share in seen.shares] == ["held", "held"]


def test_a_run_that_stops_at_an_error_breaks_the_trial(tmp_path):
    checked, game = open_table(_proofs(_path(tmp_path), "{persona: slar, runs: 4}"))
    engine = ProofEngine(game)
    whole = engine.rules.context
    engine.rules.context = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("trasig")) \
        if kwargs.get("speaker") == "bo" else whole(*args, **kwargs)
    [seen] = try_encounters(checked, engine)
    assert seen.failed and not seen.ok and seen.failure.startswith("seed ")
    assert seen.failure.endswith("ValueError: trasig")
    assert sum(seen.exits.values()) + seen.failed == 4


# -- the verdict -----------------------------------------------------------------------


@pytest.mark.parametrize(("met", "runs", "least", "most", "verdict"), [
    (70, 100, 55, 90, "held"),
    (55, 100, 55, 90, "held"),
    (90, 100, 55, 90, "held"),
    # Just outside can be chance, and far outside cannot.
    (50, 100, 55, 90, "unclear"),
    (30, 100, 55, 90, "broken"),
    (95, 100, 55, 90, "unclear"),
    (100, 100, 55, 90, "broken"),
    (3, 4, 0, 50, "unclear"),
    # What may never happen has happened, and what always must has not.
    (1, 1000, 0, 0, "broken"),
    (999, 1000, 100, 100, "broken"),
    (0, 1000, 0, 0, "held"),
    (1000, 1000, 100, 100, "held"),
])
def test_a_share_is_broken_only_when_chance_cannot_explain_it(met, runs, least, most, verdict):
    assert _judged("victory", met, runs, least, most).verdict == verdict


def test_the_report_and_the_command_say_what_came_of_it(tmp_path, capsys):
    path = _path(tmp_path, blocks=ARMED)
    _proofs(path, "{persona: slar, runs: 30, exits: {victory: [5, 95]}}")
    assert main(["prove", str(path), "--runs", "0"]) == 0
    out = capsys.readouterr().out
    assert "Encounters played many times" in out and "strid, played by slar: 30 runs" in out
    assert "held    victory " in out and "%, may be 5 to 95 %" in out

    _proofs(path, "{persona: slar, runs: 30, exits: {timeout: [90, 100]}}")
    assert main(["prove", str(path), "--runs", "0"]) == 1
    out = capsys.readouterr().out
    assert "broken  timeout " in out and "NOT PROVED" in out and "1 of 1 trial broken" in out

    assert main(["prove", str(path), "--runs", "0", "--fights", "0"]) == 0
    assert "played many times" not in capsys.readouterr().out

    # The fights can be played alone, and then nobody has looked for what is never met.
    assert main(["prove", str(path), "--no-walk", "--runs", "0"]) == 1
    out = capsys.readouterr().out
    assert "broken  timeout " in out and "Random play, seed" not in out and "Warnings" not in out
    assert out.splitlines()[-1] == ("BROKEN: 0 of 0 proofs proven, 0 errors, 0 warnings, "
                                    "1 of 1 trial broken; no walk was made")


def test_random_evenings_tell_the_shares_of_the_ends_and_of_the_dead(tmp_path):
    checked, game = open_table(_path(tmp_path, blocks=TOUGH))
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=10, turns=40)
    [hits] = played.encounters
    ended = sum(hits.exits.values())
    assert 0 < hits.left_with["dead"] <= ended and set(hits.left_with) == {"dead"}
    text = render(report(checked, engine, walk(checked, engine), played))
    for name, number in (("defeat", hits.exits["defeat"]), ("dead", hits.left_with["dead"])):
        assert f"{name} {number} ({_share(number, ended)} %)" in text


# -- what is refused -------------------------------------------------------------------


@pytest.mark.parametrize(("trials", "personas", "message"), [
    ("{persona: ingen}", STRIKES, "the persona 'ingen' does not exist"),
    ("{persona: slar, exits: {seger: [0, 1]}}", STRIKES, "the exit 'seger' does not exist"),
    ("{persona: slar, left_with: {dod: [0, 1]}}", STRIKES, "the condition 'dod' does not exist"),
    ("{persona: slar, state: {flag.nej: true}}", STRIKES, "'flag.nej' does not exist"),
    ("{persona: slar, exits: {victory: [9, 1]}}", STRIKES, "the least, 9, is more than"),
    ("{persona: slar}", STRIKES + ", annan: {rows: [{do: [{action: pass_turn}]}]}",
     "is played by the persona 'annan'"),
    ("{persona: a}", "a: {rows: [{do: [{action: sla}]}]}", "the action for a player 'sla'"),
    ("{persona: a}", "a: {rows: [{do: [{action: use_item}]}]}",
     "so the step names one of their actions"),
    ("{persona: a}", "a: {rows: [{target: {from: party, pick: any}, do: [{action: drick}]}]}",
     "names it with item: flaska"),
    ("{persona: a}", "a: {rows: [{do: [{action: attack}]}]}", "attack"),
    ("{persona: a}", "a: {rows: [{target: {from: zones, pick: any}, do: [{action: attack}]}]}", "from 'zones'"),
    ("{persona: a}", "a: {rows: [{when: target.hp > 1, do: [{action: pass_turn}]}]}", "target"),
])
def test_a_trial_that_cannot_be_played_is_refused(tmp_path, trials, personas, message):
    found = _issues(_path(tmp_path), trials, personas)
    assert any(message in one for one in found), found


def test_an_encounter_that_is_not_there_is_refused(tmp_path):
    path = _proofs(_path(tmp_path), "{persona: slar}")
    text = (path / "proofs.yaml").read_text(encoding="utf-8")
    (path / "proofs.yaml").write_text(text.replace("{strid:", "{strd:"), encoding="utf-8")
    with pytest.raises(PackageError, match="the encounter 'strd' does not exist"):
        open_table(path)
