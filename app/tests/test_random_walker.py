"""The random walker: personas that play whole evenings, and the runs that fail."""

import asyncio
import shutil
from collections import Counter
from pathlib import Path

import pytest
from galdr import cli
from galdr.cli import main
from galdr.core.engine import GaldrEngine
from galdr.pkg.game import load_game
from galdr.prove import random_walker
from galdr.prove.random_walker import PERSONAS, Failure, play_at_random, replay
from galdr.prove.report import _share
from galdr.prove.table import Move, ProofEngine, open_table, quiet
from galdr.prove.walker import walk
from galdr.runtime.journal import ReplayMismatch, mask_journal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import package

GAMES = Path(__file__).resolve().parents[2] / "packages" / "games"
SLUT = "title: Slutet\nend: true\n"
QUESTIONS = """\
title: Hallen
present: [narrator, torga, ileja]
actions:
  - {id: betala, label: Betala, narration: Någon betalar., confirm: true, do: [{add: {counter.guld: -1}}]}
  - {id: fraga, label: Fråga om vägen, narration: Någon frågar., addressees: [torga, ileja], do: []}
  - {id: hem, label: Gå hem, narration: Hem., available_when: "counter.guld < 3", do: [{goto: slut}]}
"""


def _open(path: Path):
    checked, game = open_table(path)
    return checked, ProofEngine(game)


def _ship(tmp_path: Path, proofs: str) -> Path:
    copy = tmp_path / "fixture_ship"
    shutil.copytree(GAMES / "fixture_ship", copy, ignore=shutil.ignore_patterns("build"))
    (copy / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{proofs}", encoding="utf-8")
    return copy


def _questions(tmp_path: Path, state: str = "") -> Path:
    return package(
        tmp_path, {"start": QUESTIONS, "slut": SLUT}, players=("Ada", "Bo"),
        state=state or "counters: {guld: {start: 5, min: 0, max: 9, narrator: hidden}}\n")


def test_a_broken_invariant_gives_a_journal_that_comes_to_the_same_failure(tmp_path, capsys):
    path = _ship(tmp_path, "never: [counter.larar == 2]\n")
    checked, engine = _open(path)
    play = play_at_random(checked, engine, runs=10, journals=tmp_path / "failed")
    assert [f.failure for f in play.failures] == [
        Failure(code="never", scene="kvall1/kajen", message="counter.larar == 2")]
    failed = play.failures[0]
    assert failed.runs == sum(one.failed for one in play.personas) > 1
    assert len(list((tmp_path / "failed").iterdir())) == failed.runs
    for journal in (tmp_path / "failed").iterdir():
        records = read_journal(journal)
        assert replay(checked, engine, records) == (failed.failure, len(records) - 1)
        # The game's own engine rolls the same dice: the run is one a table could play.
        ai, game = MockAIService(), load_game(path)
        state = asyncio.run(replay_journal(
            GaldrEngine(game.scenario, ai, ai, package=game.package), records))
        assert state.current_node_id == records[-1].to_node

    assert main(["prove", str(path), "--runs", "10"]) == 1
    out = capsys.readouterr().out
    assert "FAILED never in kvall1/kajen: counter.larar == 2" in out
    assert "1 failure in random play" in out
    journal = out.split("--replay ")[1].splitlines()[0]
    assert Path(journal).parent == path.resolve() / "build" / "failed"
    assert main(["prove", str(path), "--replay", journal]) == 1
    assert capsys.readouterr().out.startswith(
        "FAILED never in kvall1/kajen: counter.larar == 2, at turn ")


def test_a_turn_that_stops_with_an_error_ends_the_run_and_replays_to_it(tmp_path):
    checked, engine = _open(_questions(
        tmp_path, "counters: {guld: {start: 5, min: 4, max: 9, overflow: error, narrator: hidden}}\n"))
    play = play_at_random(checked, engine, runs=10, journals=tmp_path / "failed")
    assert [f.failure.code for f in play.failures] == ["turn_fails"]
    assert "counter.guld" in play.failures[0].failure.message
    records = read_journal(Path(play.failures[0].journal))
    assert replay(checked, engine, records) == (play.failures[0].failure, len(records) - 1)


def test_a_trigger_chain_the_engine_stops_fails_the_run(tmp_path):
    path = package(tmp_path, {
        "start": "title: A\nactions: [{id: ut, label: Ut, narration: Ut., do: [{goto: b}]}]\n",
        "b": 'title: B\ntriggers: [{id: vidare, when: "true", do: [{goto: c}]}]\n'
             "actions: [{id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}]\n",
        "c": 'title: C\ntriggers: [{id: tillbaka, when: "true", do: [{goto: b}]}]\n'
             "actions: [{id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}]\n",
        "slut": SLUT})
    game = path / "game.yaml"
    text = game.read_text(encoding="utf-8")
    assert "limits:" not in text
    game.write_text(text + "limits: {trigger_chain: 1}\n", encoding="utf-8")
    checked, engine = _open(path)
    play = play_at_random(checked, engine, runs=5)
    assert {f.failure.code for f in play.failures} == {"trigger_loop"}
    assert play.failures[0].journal == ""


def test_a_journal_from_before_a_change_is_not_called_the_same(tmp_path, capsys):
    path = _ship(tmp_path, "never: [counter.larar == 2]\n")
    assert main(["prove", str(path), "--runs", "10"]) == 1
    journal = capsys.readouterr().out.split("--replay ")[1].splitlines()[0]
    scene = path / "scenes" / "kvall1" / "kajen.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace(
        "add: {counter.larar: 1}", "add: {counter.larar: 3}"), encoding="utf-8")
    assert main(["prove", str(path), "--replay", journal]) == 1
    assert capsys.readouterr().out.startswith("differs at turn ")
    checked, engine = _open(path)
    with pytest.raises(ReplayMismatch):
        replay(checked, engine, read_journal(Path(journal)))
    assert main(["prove", str(path), "--replay", str(tmp_path / "none.jsonl")]) == 2


def test_a_run_is_the_same_whatever_else_is_played():
    checked, engine = _open(GAMES / "fixture_ship")
    few, again = (play_at_random(checked, engine, runs=5, seed=3) for _ in range(2))
    assert few == again
    assert few != play_at_random(checked, engine, runs=5, seed=4)
    runner = random_walker._Runner(checked, engine, 3, 100)
    with quiet():
        alone = asyncio.run(runner.run(PERSONAS[1], 5))
        asyncio.run(runner.run(PERSONAS[0], 1))
        after = asyncio.run(runner.run(PERSONAS[1], 5))
    left_out = {"at", "session_id", "timing", "usage"}
    assert [r.model_dump(exclude=left_out) for r in alone.session.records] \
        == [r.model_dump(exclude=left_out) for r in after.session.records]


def test_the_hits_add_up_and_the_shares_are_of_all_runs():
    checked, engine = _open(GAMES / "fixture_ship")
    play = play_at_random(checked, engine, runs=20)
    assert [one.persona for one in play.personas] == [
        "wanderer", "explorer", "talker", "lingerer"]
    assert all(sum(one.ended.values()) + one.unfinished + one.failed == 20
               for one in play.personas)
    scenes = {scene.scene: scene for scene in play.scenes}
    assert scenes["kvall1/kajen"].runs == 80
    luckan = next(a for a in scenes["kvall1/kajen"].actions if a.action == "oppna_luckan")
    assert luckan.taken == sum(luckan.tiers.values()) > 0
    ends = Counter()
    for one in play.personas:
        ends.update(one.ended)
    assert ends == {name: scenes[name].runs for name in ("kvall1/lastrummet", "kvall1/pa_drift")}


def test_the_engine_is_asked_and_answered_as_at_a_table(tmp_path):
    checked, engine = _open(_questions(tmp_path))
    runner = random_walker._Runner(checked, engine, 0, 100)
    records = []
    with quiet():
        for number in range(10):
            run = asyncio.run(runner.run(PERSONAS[0], number))
            assert run.session.failure is None
            assert replay(checked, engine, run.session.records) is None
            records += run.session.records
    assert {record.seat for record in records} >= {"ada", "bo"}
    assert any(record.asked and record.matched == "betala" for record in records)
    assert any(record.asked and record.matched == "fraga" for record in records)
    assert any(record.confirmed for record in records)
    assert any(record.stopped == "betala" for record in records)
    assert any(record.answer and record.matched == "fraga" for record in records)
    assert not engine.sessions and not engine.ai.requests


def test_each_persona_chooses_by_its_own_rule():
    moves = [Move("act", action="a"), Move("act", action="b"), Move("line")]
    choose = {persona.name: persona.choose for persona in PERSONAS}
    past = random_walker._Past()
    past.tried["hall", random_walker._what(moves[0])] = 1
    past.last = random_walker._what(moves[0])
    given = {name: Counter(len(rule(moves, "hall", past, random_walker._Luck(name, n)))
                           for n in range(400)) for name, rule in choose.items()}
    assert given["wanderer"] == {3: 400}
    assert given["explorer"] == {2: 400}
    assert 160 < given["talker"][1] < 240
    assert 260 < given["lingerer"][1] < 340


GOLV = "counters: {varv: {start: 3, min: 0, max: 9, overflow: error, narrator: hidden}}\n"


def _every_failure_replays(path: Path, folder: Path, **options) -> None:
    """Play at random and play every failed run's journal again, to the same failure."""
    checked, engine = _open(path)
    play = play_at_random(checked, engine, journals=folder, **options)
    assert play.failures
    for journal in folder.iterdir():
        records = read_journal(journal)
        found = replay(checked, engine, records)
        assert found is not None and found[1] == len(records) - 1
        assert found[0] in [one.failure for one in play.failures]


def test_a_walk_and_a_line_to_someone_that_stop_replay_to_the_same_failure(tmp_path):
    """The record of a turn that stopped has the walk and the addressee."""
    _every_failure_replays(package(tmp_path, {
        "start": "title: Hallen\nlocation: hall\nexits: {brunn: brunn}\nactions:\n"
                 "  - {id: vila, label: Vila, narration: Vilar., do: []}\n",
        "brunn": "title: Brunnen\nlocation: brunn\non_enter: [{add: {counter.varv: -9}}]\n"
                 "actions: [{id: hem, label: Hem, narration: Hem., do: [{goto: slut}]}]\n",
        "slut": SLUT}, state=GOLV, game_id="brunnen",
        game="rooms: {hall: {name: hallen}, brunn: {name: brunnen}}\n"),
        tmp_path / "walks", runs=5)
    _every_failure_replays(package(tmp_path, {"start": """\
title: Hallen
present: [narrator, torga, ileja]
actions:
  - {id: hota, label: Hota, narration: Hotar., addressees: [torga, ileja], do: [{add: {counter.varv: -9}}]}
"""}, state=GOLV, game_id="hotet"), tmp_path / "lines", runs=5)


def test_an_action_named_after_a_cast_member_replays(tmp_path):
    """A replayed choice has the words it was made with, and none are taken from its id."""
    _every_failure_replays(package(tmp_path, {"start": """\
title: Hallen
present: [narrator, torga, ileja]
actions:
  - {id: fraga_torga, label: Fråga, narration: Frågar., addressees: [torga, ileja], do: [{add: {counter.varv: -1}}]}
"""}, state=GOLV), tmp_path / "failed", runs=10)


def test_a_line_separator_in_the_words_does_not_cut_a_journal(tmp_path):
    path = package(tmp_path, {"start": """\
title: Hallen
opening: [{narrator: "Regnet faller.\\u2028Dörren står öppen.\\u0085Kliv in."}]
actions: [{id: dra, label: Dra, narration: Drar., do: [{add: {counter.varv: -1}}]}]
"""}, state=GOLV)
    _every_failure_replays(path, tmp_path / "failed", runs=2)


def test_the_dice_of_the_start_are_the_seeds_own_also_after_a_walk(tmp_path):
    path = package(tmp_path, {
        "start": "title: Hallen\nactions: [{id: hem, label: Hem, narration: Hem., "
                 "available_when: counter.varv > 1, do: [{goto: slut}]}]\n", "slut": SLUT},
        state="counters: {varv: {start: 3, min: 0, max: 100, narrator: hidden}}\n"
              "hooks: {on_session_start: [{roll: {name: k, dice: 1d100}}, "
              "{set: {counter.varv: k.total}}]}\n")
    checked, engine = _open(path)
    alone = play_at_random(checked, engine, runs=2, turns=20)
    assert not sum(one.unfinished for one in alone.personas)
    walk(checked, engine)  # it ends on a roll of 1 at the start
    assert play_at_random(checked, engine, runs=2, turns=20) == alone


def test_a_replay_stops_at_the_turn_that_fails_and_says_which(tmp_path, capsys):
    path = _ship(tmp_path, "never: [counter.larar == 3]\n")
    checked, engine = _open(path)
    play = play_at_random(checked, engine, runs=10, journals=tmp_path / "failed")
    journal = Path(play.failures[0].journal)
    last = len(read_journal(journal)) - 1
    (path / "proofs.yaml").write_text(
        "schema: galdr/proofs@2\nnever: [counter.larar == 1]\n", encoding="utf-8")
    checked, engine = _open(path)
    found = replay(checked, engine, read_journal(journal))
    assert found is not None and found[1] < last
    assert not engine.sessions
    assert main(["prove", str(path), "--replay", str(journal)]) == 1
    assert capsys.readouterr().out.endswith(f"at turn {found[1]}\n")


def test_a_masked_journal_says_that_words_were_not_tried(tmp_path, capsys):
    path = _ship(tmp_path, "never: [counter.larar == 2]\n")
    checked, engine = _open(path)
    play_at_random(checked, engine, runs=10, seed=1, journals=tmp_path / "failed")
    # An evening where somebody says something before it breaks.
    masked = {one: mask_journal(read_journal(one), [])
              for one in sorted((tmp_path / "failed").iterdir())}
    journal = next(one for one, records in masked.items() if any(r.masked for r in records))
    journal.write_text("".join(one.model_dump_json() + "\n" for one in masked[journal]),
                       encoding="utf-8")
    hidden = sum(one.masked for one in read_journal(journal))
    main(["prove", str(path), "--replay", str(journal)])
    out = capsys.readouterr().out
    assert hidden and out.startswith(f"The words of {hidden} masked turn")


def test_the_folder_holds_the_failures_of_the_last_call_only(tmp_path):
    folder = tmp_path / "failed"
    checked, engine = _open(_ship(tmp_path, "never: [counter.larar == 2]\n"))
    play_at_random(checked, engine, runs=10, journals=folder)
    (folder / "anteckning.txt").write_text("min egen", encoding="utf-8")
    before = len(list(folder.iterdir()))
    play_at_random(checked, engine, runs=1, journals=folder)
    assert (folder / "anteckning.txt").exists() and 1 <= len(list(folder.iterdir())) < before


def test_what_stopped_the_evening_is_counted_as_taken(tmp_path):
    checked, engine = _open(package(tmp_path, {"start": (
        "title: Hallen\nactions: [{id: dra, label: Dra, narration: Drar., "
        "do: [{add: {counter.varv: -9}}]}]\n")}, state=GOLV))
    play = play_at_random(checked, engine, runs=3)
    assert play.scenes[0].runs == 12 and play.scenes[0].actions[0].taken == 12


def test_a_line_takes_the_action_that_takes_any_line(tmp_path):
    checked, engine = _open(package(tmp_path, {"start": (
        "title: Hallen\nactions: [{id: svara, label: Svara, narration: Svarar., match: any, "
        "do: [{goto: slut}]}]\n"), "slut": SLUT}))
    play = play_at_random(checked, engine, runs=10)
    assert {one.turns.most for one in play.personas if one.turns} == {1}


def test_a_share_is_100_only_when_it_is_all(capsys):
    assert [_share(number, 3000) for number in (3000, 2999, 2990, 1000)] \
        == ["100", "99.97", "99.7", "33.3"]
    assert _share(99_999, 100_000) == "99.99"
    with pytest.raises(SystemExit):
        main(["prove", str(GAMES / "fixture_ship"), "--runs", "-1"])
    assert "-1 is less than 0" in capsys.readouterr().err


STAIRS = """\
title: Trappan
actions:
  - {id: upp, label: Gå upp, narration: Upp., do: [{add: {counter.varv: 1}}]}
  - {id: ner, label: Gå ner, narration: Ner., do: [{add: {counter.varv: -1}}]}
  - {id: ut, label: Gå ut, narration: Ut., available_when: "counter.varv > 0", do: [{goto: slut}]}
  - {id: in, label: Gå in, narration: In., available_when: "counter.varv == 0", do: [{goto: vinden}]}
"""


def _stairs(tmp_path: Path, proofs: str) -> Path:
    """A flight of stairs with two ends, which random play is through in no time."""
    path = package(tmp_path, {"start": STAIRS, "slut": SLUT, "vinden": SLUT, "kallaren": SLUT},
                   state="counters: {varv: {start: 1, min: -9, max: 9, narrator: hidden}}\n")
    (path / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{proofs}", encoding="utf-8")
    return path


def test_random_play_can_be_the_whole_proof(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "walk", None)  # nobody may walk
    monkeypatch.setattr(cli, "slices", None)
    path = _stairs(tmp_path, "reachable: [kvall1/slut, kvall1/kallaren]\n"
                             "never: [counter.varv > 9]\nat: {kvall1/kallaren: 'true'}\n")
    assert main(["prove", str(path), "--no-walk", "--runs", "15"]) == 0
    out, err = capsys.readouterr()
    assert err == "50 of 60 random evenings played\n"
    assert out.startswith("skeleton: no walk was made\n")
    assert "Random play, seed 0, at most 100 turns a run" in out
    checked, engine = _open(path)
    play = play_at_random(checked, engine, runs=15)
    ends = play.ends
    assert set(ends) == {"kvall1/slut", "kvall1/vinden", "kvall1/kallaren"}
    assert ends["kvall1/slut"] and ends["kvall1/vinden"] and not ends["kvall1/kallaren"]
    ended = sum(ends.values())
    assert f"  in all, 60 runs: {ended} reached an end, {60 - ended} ran out of turns, 0 failed\n" \
        in out
    for end in ("kvall1/slut", "kvall1/vinden"):
        assert f"{end} {ends[end]} ({_share(ends[end], 60)} %)" in out
    assert ", kvall1/kallaren never\n" in out
    # What a run met is proven, and what none broke is open, which stops nothing.
    assert "proven  reachable kvall1/slut: in random play, first by wanderer " in out
    assert "open    reachable kvall1/kallaren: no walk was made\n" in out
    assert "open    never counter.varv > 9: no walk was made; no random evening broke it\n" in out
    assert "at kvall1/kallaren: true: no walk was made; no random evening came there\n" in out
    assert "kvall1/kallaren: no way leads to this scene (no random evening met it)" in out
    assert "Shortest way to each end" not in out and "\nScenes\n" not in out
    assert "No walk was made: what no random evening met may still be possible" in out
    assert out.splitlines()[-1] \
        == "NOTHING BROKEN: 1 of 4 proofs proven, 0 errors, 1 warning; no walk was made"
    assert main(["prove", str(path), "--no-walk", "--runs", "0", "--fights", "0"]) == 2
    assert "leaves nothing to play" in capsys.readouterr().err


def test_a_rule_broken_in_random_play_alone_comes_with_the_shortest_way_there(tmp_path, capsys):
    path = _stairs(tmp_path, "never: [counter.varv == 3]\n")
    assert main(["prove", str(path), "--no-walk", "--runs", "10"]) == 1
    out = capsys.readouterr().out
    assert "broken  never counter.varv == 3: broken in random play, first by " in out
    assert out.splitlines()[-1].startswith("BROKEN: 0 of 1 proof proven, ")

    checked, engine = _open(path)
    play = play_at_random(checked, engine, runs=10, journals=tmp_path / "failed")
    failed, lengths = play.failures[0], {
        journal.stem: read_journal(journal)[-1].player_turns
        for journal in (tmp_path / "failed").iterdir()}
    shortest = failed.shortest.replace(" ", "-")
    assert Path(failed.journal).stem == shortest and len(lengths) == failed.runs
    assert failed.turns == lengths[shortest] == min(lengths.values()) < max(lengths.values())
    assert failed.shortest != failed.first
    assert f"  FAILED never in kvall1/start: counter.varv == 3 ({failed.runs} runs, first " \
           f"{failed.first})\n" in out
    assert (f"          the shortest, {failed.shortest}: {failed.turns} turns with the dice seed "
            f"{failed.seed}\n          way: {' > '.join(failed.inputs)}\n") in out
    # It can be repeated: those inputs come to the same rule.
    assert failed.inputs[0] == "start" and len(failed.inputs) == failed.turns + 1
    assert failed.inputs.count("upp") - failed.inputs.count("ner") == 2
    records = read_journal(Path(failed.journal))
    assert records[0].seed == failed.seed
    assert replay(checked, engine, records) == (failed.failure, len(records) - 1)


def test_the_inputs_of_a_run_hold_what_was_answered(tmp_path):
    checked, engine = _open(_questions(tmp_path))
    runner = random_walker._Runner(checked, engine, 0, 100)
    said: list[str] = []
    with quiet():
        for number in range(10):
            inputs = random_walker._inputs(
                asyncio.run(runner.run(PERSONAS[0], number)).session.records)
            assert inputs[0] == "start"
            said += inputs
    assert {'ada: "ja"', 'bo: "nej"', "ada: betala", "bo: a line that means nothing here"} \
        <= set(said)
    assert said[said.index('ada: "ja"') - 1].startswith("ada: betala")


def test_an_evening_ends_at_the_turns_it_is_given(tmp_path, capsys):
    path = _stairs(tmp_path, "")
    checked, engine = _open(path)
    left = sum(one.unfinished for one in play_at_random(checked, engine, runs=10, turns=2).personas)
    assert 0 < left < 40
    for walked in ([], ["--no-walk"]):
        assert main(["prove", str(path), *walked, "--runs", "10", "--run-turns", "2"]) == 0
        out = capsys.readouterr().out
        assert "at most 2 turns a run" in out
        assert f"{40 - left} reached an end, {left} ran out of turns, 0 failed" in out
