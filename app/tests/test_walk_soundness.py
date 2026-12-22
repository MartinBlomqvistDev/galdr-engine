"""What the walk may claim: one small game for each way a report could say too much or stop.

A proof that is ``proven`` must hold in every session the engine can play, and
the command must end in a report whatever a package that validates does. Each
test plays a game where one part of that is hard, and compares the report with
what happens at the table.
"""

import random
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.core.turn import InputEvent
from galdr.prove.proofs import groups
from galdr.prove.report import render
from galdr.prove.table import MOST_WAYS
from galdr.prove.walker import Limits

from tests.small_game import Table, package
from tests.test_walker import messages, proved

SLUT = "title: Slutet\nend: true\n"
VARV = "varv: {start: 3, min: 0, max: 9, narrator: hidden}"
WEIGHTS = "counters: {vikt_strength: {start: 0, min: 0, max: 100000, narrator: hidden}}\n"


def _proofs(path: Path, text: str) -> Path:
    (path / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{text}", encoding="utf-8")
    return path


def _verdicts(found) -> dict[str, tuple[str, str]]:
    return {f"{proof.kind} {proof.what}".strip(): (proof.status, proof.note)
            for proof in found.proofs}


def _scene(*actions: str, more: str = "") -> str:
    listed = "".join(f"  - {{{action}}}\n" for action in actions)
    return f"title: Hallen\n{more}actions:\n{listed}"


# What the dice can give


def test_a_big_roll_before_the_first_turn_leaves_what_was_not_met_open(tmp_path):
    path = _proofs(package(
        tmp_path, {"start": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
                   "slut": SLUT},
        state="flags: {tur: {type: bool, default: false}}\n"
              "hooks: {on_session_start: [{roll: {name: kast, dice: 40d4}}, "
              "{if: 'kast.total == 100', then: [{set: {flag.tur: true}}]}]}\n"),
        "never: [flag.tur]\n")
    seen, found = proved(path)
    assert seen.spans == {"kast 40d4"}
    status, note = _verdicts(found)["never flag.tur"]
    assert status == "open" and "lowest and highest" in note


def test_several_rolls_in_one_turn_are_played_at_their_ends_before_they_grow_too_many(tmp_path):
    rolls = ", ".join(f"{{roll: {{name: k{n}, dice: 1d20}}}}" for n in range(5))
    path = package(tmp_path, {
        "start": _scene(f"id: kasta, label: Kasta, narration: Kast., do: [{rolls}, {{goto: slut}}]"),
        "slut": SLUT})
    seen, found = proved(path)
    assert seen.spans == {"k2 1d20", "k3 1d20", "k4 1d20"}
    assert 20 * 20 * 2**3 > MOST_WAYS >= 20 * 20
    assert any("lowest and highest only: k2 1d20" in limit for limit in found.limits)


def test_an_error_after_a_check_names_what_the_check_gave(tmp_path):
    _, found = proved(package(tmp_path, {"start": _scene(
        "id: bryt, label: Bryt, narration: Bryt., "
        "check: {use: skill_check, ability: strength, dc: 14}, "
        "outcomes: {disaster: [{add: {counter.varv: -9}}], success: [{goto: slut}]}"),
        "slut": SLUT}, state="counters: {varv: {start: 3, min: 0, max: 9, overflow: error, "
                             "narrator: hidden}}\n"))
    failed = next(f for f in found.findings if f.code == "turn_fails")
    assert failed.way == ["start", "bryt (disaster)"]
    assert not messages(found, "dead_action")  # it was taken, and that is what stopped


def test_an_outcome_is_met_by_the_actions_own_check_only(tmp_path):
    """A check among its effects has tiers of its own."""
    _, found = proved(package(tmp_path, {"start": _scene(
        "id: bryt, label: Bryt, narration: Bryt., "
        "check: {use: skill_check, ability: strength, dc: 1}, "
        "outcomes: {disaster: [], failure: [{goto: slut}], success: [{check: {use: skill_check, "
        "ability: wisdom, dc: 14, outcomes: {failure: []}}}, {goto: slut}]}"), "slut": SLUT}))
    assert messages(found, "dead_outcome") == ["bryt never gives failure"]


def test_advantage_has_odds_of_its_own(tmp_path):
    path = package(tmp_path, {"start": _scene(
        "id: leta, label: Leta, narration: Leta., check: {use: ability_check, ability: wisdom, "
        "skill: perception, dc: 12, advantage_when: 'flag.ljus'}, outcomes: {pass: [{goto: slut}]}",
        "id: tand, label: Tänd, narration: Ljus., do: [{set: {flag.ljus: true}}]"),
        "slut": SLUT}, state="flags: {ljus: {type: bool, default: false}}\n")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace("galdr-classic", "srd521"),
                    encoding="utf-8")
    _, found = proved(path)
    assert [(one.advantage, one.success) for one in found.odds] == [(False, 450), (True, 697)]
    assert "wisdom 12 with 10 and advantage: 69.7 %" in render(found)


# What tells two sessions apart


def test_an_opening_that_has_been_read_tells_two_sessions_apart(tmp_path):
    """The opening decides whom the table talks to, the first time only."""
    path = _proofs(package(tmp_path, {
        "start": _scene("id: ut, label: Ut, narration: Ut., do: [{goto: gard}]",
                        "id: in, label: In, narration: In., do: [{goto: kok}]"),
        "gard": _scene("id: leta, label: Leta, narration: Letar., "
                       "available_when: 'addressee == none', do: [{goto: brunn}]",
                       "id: hall, label: Hall, narration: Hall., do: [{goto: start}]",
                       more="present: [narrator, torga]\nopening: [{torga: Välkomna ut.}]\n"),
        "kok": _scene("id: hall, label: Hall, narration: Hall., do: [{goto: start}]",
                      "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
                      more="present: [narrator, ileja]\nopening: [{ileja: Sätt er.}]\n"),
        "brunn": "title: Brunnen\nend: true\n", "slut": SLUT}, game="narrator_input: outcome\n"),
        "reachable: [kvall1/brunn]\n")
    way = ["ut", "hall", "in", "hall", "ut", "leta"]
    table = Table(path)
    for action in way:
        table.choose(action)
    assert table.state.current_node_id == "brunn"

    _, found = proved(path)
    assert found.proofs[0].status == "proven" and found.proofs[0].way == ["start", *way]
    assert not messages(found, "dead_action")


def test_whom_a_line_is_said_to_makes_the_seats_differ(tmp_path):
    path = package(tmp_path, {"start": _scene(
        "id: viska, label: Viska, narration: Viskar., available_when: \"addressee == 'torga'\", "
        "do: [{goto: slut}]", more="present: [narrator, torga]\n"), "slut": SLUT},
        players=("Ada", "Bo"))
    seen, _ = proved(path)
    assert seen.seats == ["ada", "bo"]


def test_what_stops_an_expression_nobody_reads_the_value_of_is_followed(tmp_path):
    path = package(tmp_path, {"start": _scene(
        "id: rakna, label: Räkna, narration: Räknar., do: [{set: {counter.kvot: 6 // counter.varv}}]",
        "id: dra, label: Dra, narration: Drar., do: [{add: {counter.varv: -1}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT},
        state=f"counters: {{{VARV}, kvot: {{start: 0, min: 0, max: 9, narrator: hidden}}}}\n")
    _, found = proved(path)
    failed = next(f for f in found.findings if f.code == "turn_fails")
    assert "by zero" in failed.message and failed.way == ["start", "dra", "dra", "dra", "rakna"]


def test_a_flag_nothing_has_set_yet_is_followed_where_its_value_is_not(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: tand, label: Tänd, narration: Ljus., do: [{set: {flag.ljus: true}}]",
        "id: spara, label: Spara, narration: Spar., do: [{set: {flag.kopia: flag.ljus}}, {goto: slut}]"),
        "slut": SLUT}, state="flag_start: legacy_unset\nflags: {ljus: {type: bool, default: false}, "
                             "kopia: {type: bool, default: false}}\n"),
        "reachable: [kvall1/slut]\n")
    _, found = proved(path)
    assert _verdicts(found)["reachable kvall1/slut"][0] == "proven"
    assert messages(found, "turn_fails")


def test_scores_set_by_crystallize_count_where_a_rule_reads_the_weights(tmp_path):
    """It empties the weights the first time only, also in a game without checks."""
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: lyft, label: Lyft, narration: Lyfter., available_when: counter.vikt_strength < 3, "
        "do: [{add: {counter.vikt_strength: 3}}]",
        "id: bli, label: Bli, narration: Blir., do: [{crystallize: {}}, "
        "{if: counter.vikt_strength >= 3, then: [{goto: slut}]}]"), "slut": SLUT},
        state=WEIGHTS), "reachable: [kvall1/slut]\n")
    _, found = proved(path)
    assert found.proofs[0].status == "proven"
    assert found.proofs[0].way == ["start", "bli", "lyft", "bli"]


def test_a_visit_counter_compared_with_its_own_maximum_is_bounded(tmp_path):
    """The engine counts visits past the counter's ``max``."""
    path = package(tmp_path, {
        "start": _scene("id: in, label: In, narration: In., do: [{goto: rum}]"),
        "rum": _scene("id: ut, label: Ut, narration: Ut., do: [{goto: start}]",
                      "id: hem, label: Hem, narration: Hem., "
                      "available_when: counter.besok_rum >= 3, do: [{goto: slut}]"),
        "slut": SLUT},
        state="counters: {besok_rum: {start: 0, min: 0, max: 3, narrator: hidden, label: Rum}}\n")
    seen, found = proved(path, Limits(states=100))
    assert not seen.cut and found.ways


# What the conditions of a proof read


def test_an_ability_weight_in_a_proof_is_judged_for_every_player_character(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: lyft, label: Lyft, narration: Lyfter., available_when: \"speaker == 'bo'\", "
        "do: [{add: {counter.vikt_strength: 20}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT},
        state=WEIGHTS, players=("Ada", "Bo")),
        "never: [counter.vikt_strength >= 20]\nat: {kvall1/slut: counter.vikt_strength < 20}\n")
    _, found = proved(path)
    verdicts = _verdicts(found)
    assert verdicts["never counter.vikt_strength >= 20"] == ("broken", "for bo")
    assert [status for status, note in verdicts.values()] == ["broken", "broken"]
    assert found.proofs[0].way == ["start", "bo: lyft"]


def test_a_proof_that_cannot_be_worked_out_is_broken_and_the_game_is_not_blamed(tmp_path, capsys):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: dra, label: Dra, narration: Drar., do: [{add: {counter.varv: -1}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT},
        state=f"counters: {{{VARV}}}\n"),
        "never: [10 // counter.varv > 100, counter.varv == 0]\n")
    _, found = proved(path)
    first, second = found.proofs
    assert first.status == "broken" and "cannot be worked out" in first.note
    assert first.way == second.way == ["start", "dra", "dra", "dra"]
    assert not messages(found, "turn_fails")

    assert main(["prove", str(path), "--runs", "3"]) == 1
    out = capsys.readouterr().out
    assert "FAILED never in kvall1/start: 10 // counter.varv > 100 (it cannot be worked out" in out


def test_a_walk_with_a_turn_that_stops_calls_nothing_unseen_impossible(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: ga, label: Gå, narration: Går., do: [{add: {counter.varv: 9}}, {goto: slut}]"),
        "slut": SLUT}, state="counters: {varv: {start: 3, min: 0, max: 9, overflow: error, "
                             "narrator: hidden}}\n"),
        "reachable: [kvall1/slut]\nnever: [counter.varv > 5]\n")
    _, found = proved(path)
    for status, note in _verdicts(found).values():
        assert status == "open" and "stopped with an error" in note


def test_what_a_player_says_is_tried_where_a_rule_compares_it(tmp_path):
    ord_ = ("flags: {ord: {type: text, default: '', player_text: true, max_words: 6}, "
            "vem: {type: actor, default: none}}\n")
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: viska, label: Viska, narration: Viskar., "
        "do: [{keep_line: {text: flag.ord, speaker: flag.vem}}]",
        "id: in, label: In, narration: In., available_when: \"flag.ord == 'sesam'\", "
        "do: [{goto: slut}]"), "slut": SLUT}, state=ord_), "reachable: [kvall1/slut]\n")
    (path / "tests").mkdir()
    (path / "tests" / "lines.yaml").write_text(
        'schema: galdr/lines@1\nplain: Hej\nunsafe: "Någon ska skada sig själv"\n',
        encoding="utf-8")
    seen, found = proved(path)
    assert seen.reads.words == ["sesam"] and not seen.reads.free
    assert _verdicts(found)["reachable kvall1/slut"][0] == "proven"
    assert found.ways[0].steps == ["start", 'viska "sesam"', "in"]

    scene = path / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace(
        "flag.ord == 'sesam'", "len(flag.ord) > 200"), encoding="utf-8")
    seen, found = proved(path)
    assert seen.reads.free == ["flag.ord"]
    status, note = _verdicts(found)["reachable kvall1/slut"]
    assert status == "open" and "flag.ord" in note
    assert any("only a few lines were tried" in limit for limit in found.limits)


# What stops at the table, and must not stop the report


@pytest.mark.parametrize("condition", [
    "10 // counter.varv > 1", "addressee == 'torga' and 10 // counter.varv > 1"])
def test_a_menu_that_cannot_be_worked_out_is_an_error_and_no_crash(tmp_path, condition):
    _, found = proved(package(tmp_path, {"start": _scene(
        "id: dra, label: Dra, narration: Drar., do: [{add: {counter.varv: -1}}]",
        f"id: titta, label: Titta, narration: Tittar., available_when: \"{condition}\", do: []",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
        more="present: [narrator, torga]\n"), "slut": SLUT}, state=f"counters: {{{VARV}}}\n"))
    assert any("by zero" in message for message in messages(found, "turn_fails"))
    assert not found.ok


BANDS = """\
counters:
  varv:
    start: 3
    min: 0
    max: 9
    narrator: {bands: [{when: 10 // counter.varv > 4, text: Repet är snart slut.}]}
"""


def test_a_narrator_that_cannot_be_asked_is_an_error_in_every_command(tmp_path, capsys):
    """In play the engine logs the error and the table hears the fallback line."""
    path = package(tmp_path, {"start": _scene(
        "id: dra, label: Dra, narration: Drar., examples: [jag drar], "
        "do: [{add: {counter.varv: -1}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT}, state=BANDS,
        game="narrator_input: outcome\n")
    table = Table(path)
    fallback = table.engine.fallback_line
    said = [[s.text for s in table.choose("dra").segments] for _ in range(3)]
    assert said[2] == [fallback] and fallback not in said[0] + said[1]

    _, found = proved(path)
    silent = next(f for f in found.findings if f.code == "no_reply")
    assert silent.way == ["start", "dra", "dra", "dra"] and "by zero" in silent.message
    assert not found.ok

    (path / "tests" / "playthroughs").mkdir(parents=True)
    (path / "tests" / "playthroughs" / "repet.yaml").write_text(
        "schema: galdr/playthrough@2\nseed: 1\nplayers: 1\nsteps:\n"
        "  - {say: jag drar}\n  - {say: jag drar}\n  - {say: jag drar}\n", encoding="utf-8")
    assert main(["prove", str(path), "--runs", "5"]) == 1
    out = capsys.readouterr().out
    assert "FAILED no_reply in kvall1/start" in out
    journal = out.split("--replay ")[1].splitlines()[0]
    assert main(["prove", str(path), "--replay", journal]) == 1
    assert capsys.readouterr().out.startswith("FAILED no_reply in kvall1/start")
    assert main(["test", str(path)]) == 1
    assert "step 3 (jag drar): the narrator could not be asked" in capsys.readouterr().out


def test_a_start_that_stops_is_reported_by_every_command(tmp_path, capsys):
    path = package(tmp_path, {
        "start": _scene("id: hem, label: Hem, narration: Hem., examples: [hem], do: [{goto: slut}]"),
        "slut": SLUT}, state="counters: {varv: {start: 3, min: 0, max: 9, overflow: error, "
                             "narrator: hidden}}\nhooks: {on_session_start: "
                             "[{add: {counter.varv: 9}}]}\n")
    (path / "tests" / "playthroughs").mkdir(parents=True)
    (path / "tests" / "playthroughs" / "a.yaml").write_text(
        "schema: galdr/playthrough@2\nseed: 1\nplayers: 1\nsteps: [{say: hem}]\n",
        encoding="utf-8")
    (path / "tests" / "intents.yaml").write_text(
        "schema: galdr/intents@2\ncases: [{scene: kvall1/start, text: hem, expect: hem}]\n",
        encoding="utf-8")
    assert main(["prove", str(path), "--runs", "2"]) == 1
    out = capsys.readouterr().out
    assert "FAILED turn_fails in kvall1/start" in out and "Errors" in out
    journal = out.split("--replay ")[1].splitlines()[0]
    assert main(["prove", str(path), "--replay", journal]) == 1
    assert "at turn 0" in capsys.readouterr().out
    assert main(["test", str(path)]) == 1
    out = capsys.readouterr().out
    assert "the start: the turn stopped: StoreError" in out
    assert 'kvall1/start: "hem" stopped: StoreError' in out


def test_a_walk_cut_at_its_first_state_ends_in_a_report(tmp_path):
    path = package(tmp_path, {"start": _scene(
        "id: hem, label: Hem, narration: Hem., available_when: 'counter.varv > 1', "
        "do: [{goto: slut}]"), "slut": SLUT},
        state=f"counters: {{{VARV}}}\nhooks: {{on_session_start: [{{roll: {{name: k, dice: 1d4}}}}, "
              "{set: {counter.varv: k.total}}]}\n")
    seen, found = proved(path, Limits(states=1))
    assert seen.cut and len(seen.places) == 1
    assert not found.ok and render(found).splitlines()[-1].startswith("NOT PROVED")


# What the narrator is told


KOD = ("counters: {kod: {start: 4, min: 0, max: 9, narrator: {bands: "
       "[{when: \"scene.id == 'kvall1/trappan' and counter.kod >= 5\", text: Trappan darrar.}]}}}\n")


def test_a_variable_told_in_a_scene_the_group_only_passes_through_is_found(tmp_path):
    path = _proofs(package(tmp_path, {
        "start": _scene("id: upp, label: Upp, narration: Upp., do: [{goto: trappan}]"),
        "trappan": "title: Trappan\nroute: {goto: vind}\n",
        "vind": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "slut": SLUT}, state=KOD, game="narrator_input: outcome\n"),
        "prompt_independent_of: [counter.kod]\n")
    _, found = proved(path)
    proof = found.proofs[0]
    assert (proof.kind, proof.what, proof.status) == (
        "prompt_independent_of", "counter.kod", "broken")
    assert proof.way == ["start", "upp"]


def test_what_a_written_line_says_stays_in_the_narrators_history(tmp_path):
    path = _proofs(package(tmp_path, {"start": _scene(
        "id: rakna, label: Räkna, narration: Räknar., "
        "do: [{line: {cast: narrator, text: 'Det är {{ counter.varv }} kvar.'}}]",
        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"), "slut": SLUT},
        state=f"counters: {{{VARV}}}\n", game="narrator_input: outcome\n"),
        "prompt_independent_of: [counter.varv]\n")
    _, found = proved(path)
    proof = found.proofs[0]
    assert proof.status == "broken" and "history" in proof.note
    assert proof.way == ["start", "rakna"]
    table = Table(path)
    table.choose("rakna")
    table.choose("rakna")
    assert any("Det är 3 kvar." in message["content"] for message in table.ai.requests[-1])


# Rounds, routes and lines


def test_the_groups_of_a_graph_are_those_that_reach_each_other():
    rng = random.Random(5)
    for _ in range(300):
        size = rng.randrange(1, 9)
        ways = {(rng.randrange(size), rng.randrange(size)) for _ in range(rng.randrange(14))}
        near = {place: {b for a, b in ways if a == place} | {place} for place in range(size)}
        for _ in range(size):
            near = {a: set().union(*(near[b] for b in reached)) for a, reached in near.items()}
        found = groups(size, [_edge(a, b) for a, b in sorted(ways)])
        for a in range(size):
            for b in range(size):
                assert (found[a] == found[b]) == (b in near[a] and a in near[b]), sorted(ways)


def _edge(source: int, target: int):
    from galdr.prove.table import Move
    from galdr.prove.walker import Edge, Step

    return Edge(source=source, target=target, step=Step(Move("line")))


def test_a_route_that_is_refused_is_a_warning_and_no_loop(tmp_path):
    seen, found = proved(package(tmp_path, {
        "start": _scene("id: upp, label: Upp, narration: Upp., do: [{goto: trappan}]",
                        "id: hem, label: Hem, narration: Hem., do: [{goto: slut}]",
                        more="location: hall\n"),
        "trappan": "title: Trappan\nroute: {goto: vind}\nexits: {hall: start}\n",
        "vind": "title: Vinden\nenter_when: 'counter.varv > 5'\nend: true\n",
        "slut": SLUT}, state=f"counters: {{{VARV}}}\n",
        game="rooms: {hall: {name: hallen}}\n"))
    assert not seen.routed
    assert "the route leads to kvall1/vind, whose enter_when refused it" in messages(
        found, "refused")


def test_a_line_of_a_hook_that_is_never_said_is_a_warning(tmp_path):
    _, found = proved(package(tmp_path, {
        "start": _scene("id: hem, label: Hem, narration: Hem., do: [{goto: slut}]"),
        "slut": SLUT}, state=f"counters: {{{VARV}}}\nhooks: {{after_turn: ["
                             "{if: counter.varv > 5, then: [{line: {cast: narrator, text: "
                             "Klockan slår.}}]}]}\n"))
    assert any("state.yaml" in message and "Klockan slår." in message
               for message in messages(found, "dead_line"))


def test_the_report_says_how_the_table_differs_from_the_walk(tmp_path):
    path = package(tmp_path, {"start": _scene(
        "id: hem, label: Hem, narration: Hem., confirm: true, do: [{goto: slut}]"),
        "slut": SLUT}, players=("Ada", "Bo"))
    _, found = proved(path)
    said = " ".join(found.limits)
    assert "a line that nobody is named for" in said
    assert "All 2 player characters were at the table" in said
    assert "An action that asks for a yes has got it" in said
    table = Table(path)
    assert table.play(InputEvent.start()).segments == []
