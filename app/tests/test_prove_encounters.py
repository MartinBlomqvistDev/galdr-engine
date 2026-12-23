"""What ``galdr prove`` says of a game with an encounter, which its walk does not play.

The walk takes every exit as possible, so it may claim no more than the exits
that random play has met can carry.
"""

from pathlib import Path

import pytest
from galdr.cli import main
from galdr.pkg.compiler import load_package
from galdr.pkg.loader import PackageError
from galdr.prove.random_walker import RandomPlay, play_at_random
from galdr.prove.report import Report, render, report
from galdr.prove.table import Branch, Move, ProofEngine, open_table
from galdr.prove.walker import Limits, Walk, walk

from tests.test_combat import ITEMS, _path
from tests.test_encounters import FACES, PARTY, STRID, _force, _game
from tests.test_walker import messages

START = """\
title: Gården
exits: {dit: efter}
actions:
  - id: anfall
    label: Gå till anfall
    do: [{start: {encounter: strid}}]
"""
EFTER = """\
title: Efteråt
location: dit
actions:
  - id: lat_bli
    label: Låt bli
    do: [{set: {flag.fara: true}}]
"""
STATE = "flags: {slut: {type: bool, default: false}, fara: {type: bool, default: false}}\n"
# Only a victory leads on; the combatants of a round where all pass never win.
SEGER = STRID.replace("victory: {goto: kvall1/start}", "victory: {goto: kvall1/efter}").replace(
    "goto: kvall1/efter\n    do: [{set: {flag.slut: true}}]", "goto: kvall1/start")
STANGD = START.replace("exits: {dit: efter}\n", "")


def _proved(path: Path, runs: int = 0, proofs: str = "") -> tuple[Walk, Report, RandomPlay | None]:
    if proofs:
        (path / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{proofs}", encoding="utf-8")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=runs, turns=30) if runs else None
    seen = walk(checked, engine, possible=played.exits if played else frozenset())
    return seen, report(checked, engine, seen, played), played


def _proof(found: Report, kind: str) -> tuple[str, str]:
    return next((proof.status, proof.note) for proof in found.proofs if proof.kind == kind)


def test_the_walk_goes_on_from_every_exit_and_says_which_it_assumed(tmp_path):
    seen, found, played = _proved(_game(tmp_path, start=START, efter=EFTER, state=STATE), runs=5)
    assert played is not None and played.exits == {("strid", "timeout")}
    # A victory leads to the same state as a defeat here, and of such turns the first is kept.
    assert {edge.step.move.to for edge in seen.edges if edge.step.move.kind == "leave"} == {
        "defeat", "timeout"}
    assert [(one.begun, one.possible, one.assumed) for one in found.encounters] == [
        (["kvall1/start"], ["timeout"], ["defeat", "victory"])]
    hits = played.encounters[0]
    assert hits.begun >= hits.exits["timeout"] > 0 == hits.exits["victory"] + hits.exits["defeat"]
    text = render(found)
    assert "strid: begun in kvall1/start; ended by timeout in random play, only assumed to end " \
           "by defeat, victory" in text
    assert f"the encounter strid: begun {hits.begun} times, ended by timeout " in text
    assert "The walk did not play the encounters" in text


@pytest.mark.parametrize(("kind", "proofs", "without"), [
    ("reachable", "reachable: [kvall1/efter]", "if strid can end by victory"),
    ("never", "never: [flag.fara]", "broken if strid can end by victory"),
    ("at", "at: {kvall1/efter: not flag.slut}", "entered if strid can end by victory"),
    ("no_dead_actions", "no_dead_actions: true",
     "lat_bli in kvall1/efter if strid can end by victory"),
])
def test_a_proof_that_hangs_on_an_exit_no_run_met_is_open(tmp_path, kind, proofs, without):
    path = _game(tmp_path, encounter=SEGER, start=STANGD, efter=EFTER, state=STATE)
    _, found, _ = _proved(path, runs=5, proofs=f"{proofs}\n")
    status, note = _proof(found, kind)
    assert status == "open" and note == f"{without}, which no random run met"
    assert not found.ok


@pytest.mark.parametrize(("kind", "proofs", "with_it"), [
    ("reachable", "reachable: [kvall1/efter]", "proven"),
    ("never", "never: [flag.fara]", "broken"),
    ("no_dead_actions", "no_dead_actions: true", "proven"),
])
def test_what_a_random_run_met_beyond_an_encounter_carries_a_proof(tmp_path, kind, proofs, with_it):
    path = _game(tmp_path, start=STANGD, efter=EFTER, state=STATE)
    _, found, _ = _proved(path, runs=5, proofs=f"{proofs}\n")
    assert _proof(found, kind) == (with_it, "")
    _, found, _ = _proved(path)
    assert _proof(found, kind)[0] == "open"


def test_an_exit_met_in_one_encounter_proves_nothing_of_another_way_into_it(tmp_path):
    """Vera can be beaten when she comes in without hit points, and never when she is unhurt."""
    start = """\
title: Gården
actions:
  - {id: skada, label: Skada, do: [{damage: {amount: 20, target: vera}}, {set: {flag.slut: true}}]}
  - {id: anfall, label: Anfall, do: [{start: {encounter: strid}}]}
  - id: hemligt
    label: Den hemliga gången
    available_when: flag.fara and not flag.slut
    do: [{goto: efter}]
"""
    encounter = """\
schema: galdr/encounter@2
id: strid
mode: combat
combatants: [{ref: vera, side: hostile}]
max_rounds: 1
exits:
  victory: {goto: kvall1/start, do: [{set: {flag.fara: true}}]}
  defeat: {goto: kvall1/start}
  timeout: {goto: kvall1/start}
"""
    path = _game(tmp_path, start=start, efter=EFTER.replace(
        "location: dit\n", ""), state=STATE, encounter=encounter)
    _, found, played = _proved(path, runs=5, proofs=(
        "reachable: [kvall1/efter]\nno_dead_actions: true\n"
        "never: [flag.fara and not flag.slut, flag.fara and flag.slut]\n"))
    assert ("strid", "victory") in played.exits
    doubt = "if strid can end by victory on that way; no random run got that far"
    unhurt, hurt = [proof for proof in found.proofs if proof.kind == "never"]
    assert _proof(found, "reachable") == ("open", doubt)
    assert (unhurt.status, unhurt.note) == ("open", f"broken {doubt}")
    assert (hurt.status, hurt.note) == ("broken", "")
    status, note = _proof(found, "no_dead_actions")
    assert status == "open" and f"hemligt in kvall1/start {doubt}" in note


def test_an_end_only_an_exit_no_run_met_leads_to_is_an_error(tmp_path):
    path = _game(tmp_path, encounter=SEGER, start=STANGD, state=STATE,
                 efter="title: Slut\nend: true\nlocation: dit\n")
    _, found, _ = _proved(path, runs=5)
    [stuck] = [finding for finding in found.findings if finding.code == "no_end"]
    assert (stuck.level, stuck.scene) == ("error", "kvall1/start")
    assert stuck.message == "no end can be reached from here by the exits random play has met"
    assert not found.ok
    # With an exit some run has met on the way, nothing is wrong.
    path = _game(tmp_path / "b", start=STANGD, state=STATE,
                 efter="title: Slut\nend: true\nlocation: dit\n")
    _, found, _ = _proved(path, runs=5)
    assert found.ok


def test_a_walk_that_was_cut_names_the_scene_an_encounter_was_begun_in(tmp_path):
    checked, game = open_table(_game(tmp_path, start=START, efter=EFTER, state=STATE))
    engine = ProofEngine(game)
    seen = walk(checked, engine, Limits(states=1))
    assert seen.cut
    assert [one.begun for one in report(checked, engine, seen).encounters] == [["kvall1/start"]]


def test_a_playthrough_that_forces_a_tier_plays_the_encounter_it_begins(tmp_path):
    start = """\
title: Gården
actions:
  - id: smyg
    label: Smyga förbi
    check: {use: ability_check, ability: dexterity, dc: 12}
    outcomes: {pass: [{goto: efter}], fail: [{start: {encounter: strid}}]}
"""
    path = _game(tmp_path, start=start, efter=EFTER, state=STATE, party=PARTY.replace(
        "  bo: {name: Bo, hp_max: 10}\n", ""), encounter=STRID.replace("rounds: 2", "rounds: 1"))
    (path / "tests" / "playthroughs").mkdir(parents=True)
    (path / "tests" / "playthroughs" / "strid.yaml").write_text("""\
schema: galdr/playthrough@2
seed: 1
players: 1
steps:
  - {say: Smyga förbi, force: {tier: fail}, expect: {tier: fail}}
  - {say: Avstå, expect: {action: pass_turn, scene: kvall1/efter}}
""", encoding="utf-8")
    assert main(["test", str(path)]) == 0


def test_a_way_without_an_encounter_goes_before_a_shorter_through_one(tmp_path):
    """A walk round by another action reaches the scene without the encounter."""
    start = STANGD + """\
  - id: leta
    label: Leta
    available_when: not flag.slut
    do: [{set: {flag.slut: true}}]
  - id: smyg
    label: Smyg
    available_when: flag.slut and not flag.fara
    do: [{set: {flag.fara: true}}]
  - id: ut
    label: Gå ut
    available_when: flag.fara
    do: [{goto: efter}]
"""
    # The way back is what makes the flags matter there, so both ways in are places of their own.
    back = EFTER + "  - {id: tillbaka, label: Gå tillbaka, do: [{goto: start}]}\n"
    path = _game(tmp_path, encounter=SEGER, start=start, efter=back, state=STATE)
    seen, found, _ = _proved(path, proofs="reachable: [kvall1/efter]\n")
    assert max(place.assumed for place in seen.places) == (1, 1)
    proof = next(proof for proof in found.proofs if proof.kind == "reachable")
    assert proof.status == "proven" and not proof.note
    assert [step.rpartition(": ")[2] for step in proof.way] == ["start", "leta", "smyg", "ut"]


def test_an_encounter_no_way_begins_and_an_exit_that_is_refused_are_warnings(tmp_path):
    shut = START.replace("    do:", "    available_when: flag.fara\n    do:")
    seen, found, _ = _proved(_game(tmp_path / "a", start=shut, efter=EFTER.replace(
        "flag.fara: true", "flag.slut: true"), state=STATE))
    assert not seen.begun and "no way begins this encounter" in messages(found, "unreached")
    assert "strid: the walk met no way to begin it" in render(found)
    _, found, _ = _proved(_game(tmp_path / "b", start=START, state=STATE, encounter=STRID.replace(
        "    do: [{set: {flag.slut: true}}]\n", ""), efter=f"enter_when: flag.fara\n{EFTER}"))
    assert messages(found, "refused") == [
        "the exit timeout of the encounter strid leads to kvall1/efter, whose enter_when refused it"]


def test_an_encounter_no_random_run_came_out_of_is_a_warning(tmp_path):
    # Nobody in it is armed, so only the round limit ends it.
    assert STRID.count("max_rounds: 2") == 1
    endless = STRID.replace("max_rounds: 2", "max_rounds: 99")
    warned = "no random evening that began it came out of it in 30 turns"
    for name, encounter, said in (("short", STRID, []), ("endless", endless, [warned])):
        path = _game(tmp_path / name, encounter=encounter, start=START, efter=EFTER, state=STATE)
        assert messages(_proved(path, runs=4)[1], "never_ends") == said, name


def test_an_encounter_a_trigger_began_is_not_the_same_state_as_one_an_action_began(tmp_path):
    """Both stand in it with the same flags and counters; only one has its triggers to come."""
    start = """\
title: Gården
actions:
  - id: rop
    label: Ropa
    available_when: not flag.fara
    do: [{set: {flag.fara: true}}]
  - id: anfall
    label: Gå till anfall
    available_when: not flag.fara
    do: [{set: {flag.fara: true}}, {add: {counter.varv: 1}}, {start: {encounter: strid}}]
triggers:
  - {id: ett, when: flag.fara and scene.player_turns == 1, do: [{add: {counter.varv: 1}}]}
  - id: tva
    when: flag.fara and scene.player_turns == 1 and counter.varv == 1
    do: [{start: {encounter: strid}}]
"""
    state = STATE + "counters: {varv: {start: 0, min: 0, max: 9}}\n"
    path = _game(tmp_path, start=start, efter=EFTER, state=state,
                 encounter=STRID.replace("kvall1/efter", "kvall1/start"))
    _, found, played = _proved(path, runs=5, proofs='never: ["counter.varv == 2"]\n')
    assert played.exits == {("strid", "timeout")}
    assert _proof(found, "never") == ("broken", "")
    [broken] = [proof for proof in found.proofs if proof.kind == "never"]
    assert [step.rpartition(": ")[2] for step in broken.way][1] == "anfall"


def test_random_play_counts_an_encounter_once_for_each_time_it_begins(tmp_path):
    path = _game(tmp_path, start=STANGD, state=STATE, encounter=STRID.replace(
        "defeat: {goto: kvall1/start}", "defeat: {goto: kvall1/efter}"), efter=EFTER + """\
on_enter: [{damage: {amount: 10, target: ada}}, {damage: {amount: 10, target: bo}}]
triggers:
  - {id: ater, once: true, when: 'true', do: [{start: {encounter: strid}}]}
""")
    # The first ends by timeout, and the second is lost as it begins: every one begun has ended.
    _, _, played = _proved(path, runs=5)
    [hits] = played.encounters
    assert hits.exits["defeat"] > 0 and hits.exits["timeout"] > 0
    assert hits.begun >= hits.exits["defeat"] + hits.exits["timeout"]


def test_a_line_of_an_exit_is_said_where_the_encounter_ends(tmp_path):
    talk = STRID.replace("do: [{set: {flag.slut: true}}]",
                         "do: [{line: {cast: vera, text: Nu är det över.}}]")
    seen, found, _ = _proved(_game(tmp_path / "a", start=START, efter=EFTER, state=STATE,
                                   encounter=talk))
    assert ("kvall1/start", "Nu är det över.") in seen.lines
    assert not messages(found, "dead_line")


def test_a_run_that_fails_in_an_encounter_replays_to_the_same_failure(tmp_path, capsys):
    path = _game(tmp_path, start=START, efter=EFTER, state=STATE)
    (path / "proofs.yaml").write_text("schema: galdr/proofs@2\nnever: [flag.slut]\n",
                                      encoding="utf-8")
    assert main(["prove", str(path), "--runs", "5"]) == 1
    out = capsys.readouterr().out
    assert "FAILED never in kvall1/efter: flag.slut" in out
    journal = out.split("--replay ")[1].splitlines()[0]
    assert main(["prove", str(path), "--replay", journal]) == 1
    assert capsys.readouterr().out.startswith("FAILED never in kvall1/efter: flag.slut")


def test_the_sessions_own_dice_play_the_encounter_on_the_provers_table(tmp_path):
    _, game = open_table(_game(tmp_path, start=START, efter=EFTER, state=STATE))
    engine = ProofEngine(game)
    _force(engine, list(FACES))
    begin = Move("act", "ada", "anfall")
    fought = engine.play(engine.begin(None).position, begin, None)
    assert fought.position.state.mode.seat == "ada"
    menu = engine.menu(fought.position, "ada")
    assert menu == ["dodge", "pass_turn"]
    assert [move.kind for move in engine.moves(fought.position.state, menu, "ada", "", [])] == [
        "act", "act", "line"]

    put_up = engine.play(engine.begin(Branch()).position, begin, Branch())
    assert put_up.position.state.mode.order == [] and not put_up.result.rolls
    menu = engine.menu(put_up.position, "ada")
    assert [str(move) for move in engine.moves(put_up.position.state, menu, "ada", "", [])] == [
        "ada: the encounter strid ends by defeat", "ada: the encounter strid ends by timeout",
        "ada: the encounter strid ends by victory", "ada: a line that means nothing here"]


def test_a_playthrough_expects_the_rulesets_actions_only_in_a_game_with_encounters(tmp_path):
    path = _game(tmp_path, start=START, efter=EFTER, state=STATE)
    (path / "tests" / "playthroughs").mkdir(parents=True)
    play = path / "tests" / "playthroughs" / "strid.yaml"
    play.write_text("schema: galdr/playthrough@2\nseed: 1\nplayers: 2\nsteps:\n"
                    "  - {say: Avstå, expect: {action: pass_turn}}\n", encoding="utf-8")
    assert load_package(path).package.encounters
    (path / "encounters" / "strid.yaml").unlink()
    scene = path / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace("{start: {encounter: strid}}", ""),
                     encoding="utf-8")
    with pytest.raises(PackageError, match="the action 'pass_turn' does not exist"):
        load_package(path)


def test_what_an_exit_does_to_a_counter_decides_how_far_it_is_told_apart(tmp_path):
    """It is raised in the scene and lowered by an exit alone, so no value past 3 is as good as 3."""
    state = f"{STATE}counters: {{varv: {{start: 0, min: 0, max: 9}}}}\n"
    start = START + "  - {id: rakna, label: Räkna, do: [{add: {counter.varv: 1}}]}\n" \
                    "  - {id: ut, label: Ut, available_when: counter.varv >= 3, do: [{goto: efter}]}\n"
    seen, _, _ = _proved(_game(tmp_path / "a", start=start, efter=EFTER, state=state))
    assert seen.reads.bounds["counter.varv"].high == 4
    lowers = STRID.replace("{set: {flag.slut: true}}", "{add: {counter.varv: -2}}")
    seen, _, _ = _proved(_game(tmp_path / "b", start=start, efter=EFTER, state=state,
                               encounter=lowers))
    assert "counter.varv" not in seen.reads.bounds


def test_random_play_mostly_lets_the_player_whose_turn_it_is_speak(tmp_path):
    """Anyone else's line does nothing, so a table where all speak alike sits there twice as long."""
    checked, game = open_table(_game(tmp_path, start=START, efter=EFTER, state=STATE))
    engine = ProofEngine(game)
    play, own = engine.process_turn, []

    async def watched(session_id, event):
        mode = engine.get_session(session_id).mode
        if mode is not None:
            own.append(event.seat == mode.seat)
        return await play(session_id, event)

    engine.process_turn = watched
    play_at_random(checked, engine, runs=10, turns=30)
    assert len(own) > 100 and 0.85 < sum(own) / len(own) < 1


def test_random_play_reports_a_menu_that_cannot_be_worked_out(tmp_path):
    """The one whose turn it becomes has the device, and nobody could go on at the table."""
    items = ITEMS.replace("      cost: {action: 1}\n",
                          "      cost: {action: 1}\n      available_when: 1 // (current.hp - 10) == 1\n")
    checked, game = open_table(_path(tmp_path, items=items))
    failures = [one.failure for one in
                play_at_random(checked, ProofEngine(game), runs=3, turns=10).failures]
    assert failures and {failure.code for failure in failures} == {"turn_fails"}
    assert "'//' by zero" in failures[0].message
