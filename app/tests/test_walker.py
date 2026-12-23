"""The exhaustive walker: every way a package can be played (step 8 of the engine plan).

The walker tells two sessions apart only by what some rule reads, so the first
tests check that claim itself: random play of the real engine must land in
states the walk knows, and two sessions it counts as one must go on alike.
The rest break a small package in one way each and read the finding.
"""

import random
import shutil
from functools import cache
from pathlib import Path

import pytest
import yaml
from galdr.prove import walker
from galdr.prove.fights import FOUGHT
from galdr.prove.report import Report, render, report
from galdr.prove.table import ProofEngine, open_table, quiet
from galdr.prove.walker import Limits, Walk, walk

from tests.small_game import package

GAMES = Path(__file__).resolve().parents[2] / "packages" / "games"

LINES = 'schema: galdr/lines@1\nplain: "Jag går hem"\nunsafe: "Någon ska skada sig själv"\n'

# Between them the two games below read one of everything: the seats, whom a
# line talks to, the ability weights and a kept line in the first; rolls, once
# triggers, visits and both kinds of counters in the second.
SEATS_STATE = """\
flags:
  ord: {type: text, default: "", player_text: true, max_words: 6}
  sagt: {type: actor, default: none}
  kod: {type: bool, default: false, secret: true}
counters:
  vikt_strength: {start: 0, min: 0, max: 100000, narrator: hidden}
"""
SEATS = {
    "start": """\
title: Hallen
present: [narrator, torga]
opening: [{torga: "Välkomna in."}]
actions:
  - {id: bryt, label: Bryt upp dörren, narration: Någon bryter.,
     check: {use: skill_check, ability: strength, dc: 14},
     outcomes: {spectacular: [{add: {counter.vikt_strength: 20}}],
                disaster: [{goto: gard}]}}
  - {id: viska, label: Viska till Torga, narration: Någon viskar.,
     available_when: "addressee == 'torga'", do: [{set: {flag.kod: true}}]}
  - {id: skriv, label: Skriv, narration: Någon skriver., available_when: "flag.sagt == none",
     do: [{keep_line: {text: flag.ord, speaker: flag.sagt}},
          {line: {cast: narrator, text: "Där står: {{ flag.ord }}", fallback: "Bläcket rinner."}}]}
  - {id: stark, label: Lyft, narration: Någon lyfter.,
     available_when: "counter.vikt_strength >= 20 and speaker == flag.sagt",
     do: [{goto: slut}]}
""",
    "gard": """\
title: Gården
present: [narrator, ileja]
actions: [{id: in, label: Gå in, narration: Någon går in., do: [{goto: start}]}]
""",
    "slut": "title: Slutet\nend: true\n",
}
COUNTERS_STATE = """\
flags:
  dorr: {type: enum, values: [stangd, glipa, oppen], default: stangd}
counters:
  drag: {start: 0, min: 0, max: 500, narrator: hidden}
  varme: {start: 0, min: -3, max: 3, narrator: hidden}
  ur: {start: 9, min: 0, max: 9, narrator: hidden}
  spar: {start: 0, min: 0, max: 900, narrator: hidden}
hooks:
  after_turn:
    - {add: {counter.drag: 1}}
    - {if: "counter.drag == 3", then: [{add: {counter.ur: -2}}]}
"""
COUNTERS = {
    "start": """\
title: Hallen
location: hall
exits: {gard: gard}
actions:
  - {id: bryt, label: Bryt upp dörren, narration: Någon bryter., available_when: "flag.dorr != 'oppen'",
     check: {use: skill_check, ability: strength, dc: 14},
     outcomes: {spectacular: [{set: {flag.dorr: oppen}}], success: [{set: {flag.dorr: glipa}}],
                failure: [{add: {counter.varme: -1}}], disaster: [{set: {flag.dorr: stangd}}]}}
  - {id: elda, label: Elda, narration: Någon eldar., do: [
     {roll: {name: glod, dice: 1d4, plus: counter.varme}},
     {if: "glod.total >= 3", then: [{add: {counter.varme: 1}}], else: [{add: {counter.spar: 1}}]}]}
triggers:
  - {id: kyla, when: "scene.player_turns >= 3", once: true, do: [{add: {counter.varme: -1}}]}
""",
    "gard": """\
title: Gården
location: gard
exits: {hall: start}
actions:
  - {id: vila, label: Vila, narration: Någon vilar., do: [{set: {counter.varme: 0}}]}
triggers:
  - {id: klocka, when: "counter.drag >= 6 or counter.ur < 8 and visited('kvall1/start')", do: [{goto: slut}]}
""",
    "slut": "title: Slutet\nend: true\n",
}


def proved(path: Path, limits: Limits | None = None) -> tuple[Walk, Report]:
    """Walk a package and report on it."""
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine, limits)
    return seen, report(checked, engine, seen)


@cache
def ship_proved() -> tuple[Walk, Report]:
    """``proved`` of fixture_ship as it is; the walk takes some seconds, and no test changes it."""
    return proved(GAMES / "fixture_ship")


def messages(found: Report, code: str) -> list[str]:
    return [finding.message for finding in found.findings if finding.code == code]


def seats_game(tmp_path: Path) -> Path:
    path = package(tmp_path, SEATS, state=SEATS_STATE, players=("Ada", "Bo"), game_id="platser")
    (path / "tests").mkdir()
    (path / "tests" / "lines.yaml").write_text(LINES, encoding="utf-8")
    return path


def counters_game(tmp_path: Path) -> Path:
    return package(tmp_path, COUNTERS, state=COUNTERS_STATE, game_id="raknare",
                   game="rooms: {hall: {name: hallen}, gard: {name: gården}}\n")


class Dice:
    """Picks what the dice give at random, and keeps what it picked."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.gave: list[str] = []

    def pick(self, what, options):
        del what
        self.gave.append(self.random.choice(options))
        return options.index(self.gave[-1])


# What the walker tells apart
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("game", ["fixture_ship", "seats", "counters"])
def test_random_play_stays_in_the_states_the_walk_knows_and_equal_states_go_on_alike(
        tmp_path, game):
    small = {"seats": seats_game, "counters": counters_game}
    path = small[game](tmp_path) if game in small else GAMES / game
    checked, played = open_table(path)
    engine = ProofEngine(played)
    seen = walker._Walker(checked, engine, Limits(), None)
    with quiet():
        seen.run()
        assert not seen.walk.cut
        led: dict[tuple, dict[tuple, set[tuple]]] = {}
        for run in range(60):
            dice = Dice(run)
            position = engine.begin(dice).position
            for _ in range(14):
                key = seen._key(position)
                assert key in seen.indexes
                if engine.scenario.nodes[position.state.current_node_id].id \
                        in engine.scenario.end_nodes:
                    break
                index = seen.indexes[key]
                move = dice.random.choice(seen._moves(index, position))
                dice.gave = []
                turn = engine.play(position, move, dice)
                led.setdefault(key, {}).setdefault((move, *dice.gave), set()).add(
                    seen._key(turn.position))
                position = turn.position
    assert all(len(after) == 1 for moves in led.values() for after in moves.values())


def test_a_walk_plays_every_seat_only_where_a_rule_tells_them_apart(tmp_path):
    seen, found = proved(seats_game(tmp_path))
    assert seen.seats == ["ada", "bo"] and not seen.cut
    assert seen.reads.addressee and seen.reads.weights == ["counter.vikt_strength"]
    assert {seat for place in seen.places for seat in [place.step.move.seat]} >= {"ada", "bo"}
    assert not messages(found, "dead_action")
    seen, found = proved(package(tmp_path, {
        "start": "title: Hallen\nactions: [{id: hem, label: Hem, narration: Hem., "
                 "do: [{goto: slut}]}]\n", "slut": "title: Slutet\nend: true\n"},
        players=("Ada", "Bo")))
    assert seen.seats == ["ada"]
    assert "Only ada's turns were played" in " ".join(found.limits)


def test_a_counter_is_told_apart_only_as_far_as_a_rule_can_tell(tmp_path):
    seen, found = proved(counters_game(tmp_path))
    assert not seen.cut
    assert seen.reads.bounds["counter.drag"].high == 7
    assert seen.reads.bounds["counter.ur"].low == 7
    assert "counter.varme" not in seen.reads.bounds
    assert "counter.spar" not in seen.reads.variables
    hall = next(scene for scene in found.scenes if scene.scene == "kvall1/start")
    assert str(hall.counters["counter.varme"]) == "-3 to 3"
    assert str(hall.counters["counter.drag"]) == "0 to 7 or more"


def test_a_move_is_a_shortest_way_and_leads_where_it_says():
    checked, played = open_table(GAMES / "fixture_ship")
    engine = ProofEngine(played)
    # Every way in both encounters is assumed, or the rounds, the call for Märta and the
    # exits that set a flag have been met.
    met = frozenset({("dodlage", "timeout"), ("snokaren", "timeout"),
                     (f"{FOUGHT}snokaren", "ropa")} | {
        (f"{FOUGHT}{name}", str(number)) for name in ("dodlage", "snokaren")
        for number in range(2, 5)})
    for seen, most in ((ship_proved()[0], (5, 5)), (walk(checked, engine, possible=met), (0, 8))):
        ways = [(place.assumed, place.turns) for place in seen.places]
        assert ways == sorted(ways)
        assert max(assumed for assumed, _ in ways) == most
        for edge in seen.edges:
            assumed, turns = ways[edge.source]
            assert ways[edge.target] <= (seen.assumed(assumed, edge.step.move), turns + 1)


# Findings
# ---------------------------------------------------------------------------


LINGERING = {
    "start": """\
title: Hallen
actions:
  - {id: in, label: Gå in, narration: Någon går in., do: [{goto: gard}]}
""",
    "gard": """\
title: Gården
actions:
  - {id: vanta, label: Vänta, narration: Någon väntar., do: [{add: {counter.vikt_wisdom: 3}}]}
  - {id: ta, label: Ta lyktan, narration: Någon tar den., available_when: not flag.tagen,
     do: [{set: {flag.tagen: true}}]}
  - {id: hem, label: Gå hem, narration: Någon går., do: [{goto: slut}]}
""",
    "slut": "title: Slutet\nend: true\n",
}
LINGERING_STATE = """\
flags: {tagen: {type: bool, default: false}}
counters: {vikt_wisdom: {start: 0, min: 0, max: 100000, narrator: hidden}}
"""


def test_an_action_behind_an_unset_flag_is_dead_and_lives_with_start_values(tmp_path):
    for unset, dead in (("flag_start: legacy_unset\n", True), ("", False)):
        _, found = proved(package(tmp_path, LINGERING, state=unset + LINGERING_STATE,
                                  game_id=f"dead_{dead}".lower()))
        assert ("nobody can ever take ta" in messages(found, "dead_action")) is dead


def test_a_loop_that_raises_a_weight_is_reported_with_the_way_there(tmp_path):
    _, found = proved(package(tmp_path, LINGERING, state=LINGERING_STATE))
    linger = next(f for f in found.findings if f.code == "repeats" and f.message.startswith("vanta"))
    assert linger.scene == "kvall1/gard"
    assert "counter.vikt_wisdom by +3" in linger.message
    assert linger.way == ["start", "in", "vanta"]


def _ship(tmp_path: Path, scene: str = "", old: str = "", new: str = "") -> Path:
    """A copy with one text in a scene changed, and fights the walk passes by their exits alone."""
    copy = tmp_path / "fixture_ship"
    shutil.copytree(GAMES / "fixture_ship", copy, ignore=shutil.ignore_patterns("build"))
    for file in (copy / "encounters").iterdir():
        encounter = yaml.safe_load(file.read_text(encoding="utf-8"))
        encounter.pop("clock", None)
        encounter.pop("extra_actions", None)
        encounter["exits"].pop("bortskramd", None)
        file.write_text(yaml.safe_dump(encounter, allow_unicode=True), encoding="utf-8")
    for name in ("playthroughs/ropet_pa_marta.yaml", "intents.yaml"):  # they name what is gone
        (copy / "tests" / name).unlink()
    if scene:
        file = copy / "scenes" / "kvall1" / f"{scene}.yaml"
        text = file.read_text(encoding="utf-8")
        assert text.count(old) == 1
        file.write_text(text.replace(old, new), encoding="utf-8")
    return copy


def test_triggers_that_send_the_group_round_are_an_error_with_the_shortest_way(tmp_path):
    path = _ship(tmp_path, "dacket", "    once: true\n    do:\n      - line: {cast: styrman",
                 "    do:\n      - line: {cast: styrman")
    file = path / "scenes" / "kvall1" / "kajen.yaml"
    file.write_text(file.read_text(encoding="utf-8") + (
        "  - {id: tillbaka, when: counter.larar >= 3, do: [{goto: dacket}]}\n"), encoding="utf-8")
    _, found = proved(path)
    way = "kvall1/dacket > kvall1/landgangen > kvall1/kajen > kvall1/dacket"
    assert messages(found, "round") == [f"one turn goes round: {way}"]
    assert not messages(found, "trigger_loop")  # each fires once a turn, so the turn ends

    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "limits: {max_words: 50}", "limits: {max_words: 50, trigger_chain: 1}"), encoding="utf-8")
    _, found = proved(path)
    loop = next(f for f in found.findings if f.code == "trigger_loop")
    assert loop.level == "error" and not found.ok
    assert "dacket#marta_ropar" in loop.message and "kajen#tillbaka" in loop.message
    assert len(loop.way) == 4  # start and three counted crates


def test_a_walk_that_is_cut_says_so_and_calls_nothing_unseen_impossible():
    for limits in (Limits(turns=1), Limits(states=3)):
        seen, found = proved(GAMES / "fixture_ship", limits)
        assert seen.cut and found.cut and not found.ok
        by_kind = {(p.kind, p.what): p.status for p in found.proofs}
        assert by_kind["reachable", "kvall1/kajen"] == "proven"
        assert by_kind["reachable", "kvall1/landgangen"] == "open"
        assert by_kind["at", "kvall1/landgangen: counter.larar == 3"] == "open"
        assert "broken" not in by_kind.values()
        assert not messages(found, "no_end")
        assert all("before the walk was cut" in f.message for f in found.findings)
        assert "CUT at a limit" in render(found)


def test_a_roll_with_too_many_totals_leaves_what_was_not_met_open(tmp_path):
    scene = """\
title: Hallen
actions:
  - {{id: grav, label: Gräv, narration: Någon gräver., do: [
     {{roll: {{name: fynd, dice: {dice}}}}}, {{set: {{counter.guld: fynd.total}}}}]}}
  - {{id: hem, label: Gå hem, narration: Hem., do: [{{goto: slut}}]}}
"""
    for dice, status, high in (("2d8", "broken", 16), ("10d20", "open", 200)):
        path = package(
            tmp_path, {"start": scene.format(dice=dice), "slut": "title: Slutet\nend: true\n"},
            state="counters: {guld: {start: 0, min: 0, max: 900, narrator: hidden}}\n",
            game_id=f"grav_{dice}")
        (path / "proofs.yaml").write_text(
            "schema: galdr/proofs@2\nnever: [counter.guld == 13]\n", encoding="utf-8")
        seen, found = proved(path)
        assert found.proofs[0].status == status
        assert seen.counters["start"]["counter.guld"] == (0, high)
        # At the end nothing asks for the gold again, so the walk keeps no count of it there.
        assert "counter.guld" not in seen.counters["slut"]
        assert (f"fynd {dice}" in " ".join(found.limits)) == (status == "open")


def test_a_once_trigger_in_a_scene_the_group_comes_back_to_fires_once(tmp_path):
    path = package(tmp_path, {
        "start": """\
title: Hallen
exits: {}
actions: [{id: ut, label: Gå ut, narration: Ut., do: [{goto: gard}]}]
triggers: [{id: klang, when: "true", once: true, do: [{add: {counter.klang: 1}}]}]
""",
        "gard": """\
title: Gården
actions:
  - {id: in, label: Gå in, narration: In., do: [{goto: start}]}
  - {id: hem, label: Gå hem, narration: Hem., do: [{goto: slut}]}
""",
        "slut": "title: Slutet\nend: true\n"},
        state="counters: {klang: {start: 0, min: 0, max: 9, narrator: hidden}}\n")
    (path / "proofs.yaml").write_text(
        "schema: galdr/proofs@2\nnever: [counter.klang > 1]\n", encoding="utf-8")
    seen, found = proved(path)
    assert found.proofs[0].status == "proven"
    assert seen.counters["start"]["counter.klang"] == (0, 1)
    file = path / "scenes" / "kvall1" / "start.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("once: true, ", ""), encoding="utf-8")
    _, found = proved(path)
    assert found.proofs[0].status == "broken" and found.proofs[0].way


ANY = """\
title: Hallen
actions:
  - {{id: svara, label: Svara, narration: Ett svar., match: any, {examples}do: [{{goto: slut}}]}}
  - {{id: ga, label: Gå, narration: Bort., available_when: "counter.drag >= 1", do: [{{goto: slut}}]}}
"""


def test_an_action_that_takes_any_line_and_shares_the_menu_is_an_error_with_the_way(tmp_path):
    state = ("counters: {drag: {start: 0, min: 0, max: 9, narrator: hidden}}\n"
             "hooks: {after_turn: [{add: {counter.drag: 1}}]}\n")
    end = "title: Slutet\nend: true\n"
    _, found = proved(package(tmp_path, {"start": ANY.format(examples=""), "slut": end},
                              state=state))
    shared = next(f for f in found.findings if f.code == "any_shares_menu")
    assert shared.level == "error" and "svara takes any line" in shared.message
    assert "also has ga" in shared.message
    assert shared.way == ["start", "a line that means nothing here"]

    _, found = proved(package(tmp_path, {
        "start": ANY.format(examples="examples: [jag svarar], "), "slut": end},
        state=state, game_id="medexempel"))
    assert not messages(found, "any_shares_menu")


def test_both_test_lines_say_the_written_line_and_its_fallback(tmp_path):
    seen, found = ship_proved()
    assert set(seen.lines["kvall1/dacket", "I loggen står det nu: {{ flag.loggrad }}"]) \
        == {"words", "said"}
    # Calling for Märta is part of a fight, so only random play can show that it can be done.
    assert not found.findings
    assert [proof.note.split()[0] for proof in found.proofs if proof.status != "proven"] == ["ropa"]

    path = _ship(tmp_path)
    lines = path / "tests" / "lines.yaml"
    lines.write_text('schema: galdr/lines@1\nplain: Vi ligger still\nunsafe: Vi går hem\n',
                     encoding="utf-8")
    _, found = proved(path)
    assert "breaks no guard here" in messages(found, "unsafe_line")[0]
    assert any("fallback" in message for message in messages(found, "dead_line"))
    lines.unlink()
    _, found = proved(path)
    assert messages(found, "no_test_lines") and not found.ok


def test_a_state_no_end_can_be_reached_from_is_an_error(tmp_path):
    _, found = proved(package(tmp_path, {
        "start": """\
title: Hallen
actions:
  - {id: hem, label: Gå hem, narration: Hem., do: [{goto: slut}]}
  - {id: ner, label: Gå ner, narration: Ner., do: [{goto: halet}]}
""",
        "halet": "title: Hålet\nactions: [{id: ropa, label: Ropa, narration: Rop., do: []}]\n",
        "slut": "title: Slutet\nend: true\n"}))
    stuck = [f for f in found.findings if f.code == "no_end"]
    assert [(f.scene, f.way) for f in stuck] == [("kvall1/halet", ["start", "ner"])]


def test_a_turn_that_stops_with_an_error_is_found_before_anyone_plays_it(tmp_path):
    _, found = proved(package(tmp_path, {
        "start": """\
title: Hallen
actions:
  - {id: ta, label: Ta en till, narration: En till., do: [{add: {counter.varor: 1}}]}
  - {id: hem, label: Gå hem, narration: Hem., do: [{goto: slut}]}
""",
        "slut": "title: Slutet\nend: true\n"},
        state="counters: {varor: {start: 0, min: 0, max: 2, overflow: error, narrator: hidden}}\n"))
    failed = [f for f in found.findings if f.code == "turn_fails"]
    assert len(failed) == 1 and "counter.varor" in failed[0].message and not found.ok
    assert failed[0].way == ["start", "ta", "ta", "ta"]


def test_a_way_that_is_refused_and_an_exit_that_never_opens_are_warnings(tmp_path):
    _, found = proved(package(tmp_path, {
        "start": """\
title: Hallen
location: hall
exits: {vind: vinden}
actions:
  - {id: upp, label: Klättra upp, narration: Upp., do: [{goto: vinden}]}
  - {id: hem, label: Gå hem, narration: Hem., do: [{goto: slut}]}
""",
        "vinden": "title: Vinden\nlocation: vind\nenter_when: flag.nyckel\n",
        "slut": "title: Slutet\nend: true\n"},
        state="flags: {nyckel: {type: bool, default: false}}\n",
        game="rooms: {hall: {name: hallen}, vind: {name: vinden}}\n"))
    assert messages(found, "refused") == [
        "the action upp leads to kvall1/vinden, whose enter_when refused it"]
    assert messages(found, "closed_exit") == ["the exit to vind never opens"]
    assert messages(found, "unreached") == ["no way leads to this scene"]


def test_the_prompt_never_depends_on_a_secret(tmp_path):
    scenes = {"start": "title: Hallen\nactions: [{id: hem, label: Hem, narration: Hem., "
                       "do: [{goto: slut}]}]\n", "slut": "title: Slutet\nend: true\n"}
    secret = "flags: {kod: {type: bool, default: false, secret: true}}\n"
    _, found = proved(package(tmp_path, scenes, state=secret))
    assert [(p.kind, p.what, p.status) for p in found.proofs] == [
        ("prompt_independent_of", "flag.kod", "proven")]

    told = 'flags: {kod: {type: bool, default: false, narrator: {"true": Koden är sagd.}}}\n'
    path = package(tmp_path, scenes, state=told, game_id="sagd")
    (path / "proofs.yaml").write_text(
        "schema: galdr/proofs@2\nprompt_independent_of: [flag.kod]\n", encoding="utf-8")
    _, found = proved(path)
    assert found.proofs[0].status == "broken"
    assert "another request when it is True" in found.proofs[0].note
