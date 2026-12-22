"""What ``galdr prove`` and ``galdr validate`` say of a game that gives its players inspiration."""

import asyncio
from pathlib import Path

import pytest
from galdr.pkg.compiler import compile_package
from galdr.pkg.lint import lint
from galdr.prove import random_walker
from galdr.prove.proofs import Finding
from galdr.prove.random_walker import PERSONAS, play_at_random, replay
from galdr.prove.report import Report, render
from galdr.prove.table import ProofEngine, open_table, quiet
from galdr.prove.walker import Walk

from tests.small_game import package
from tests.test_encounters import _game
from tests.test_inspiration import KEY
from tests.test_prove_encounters import START as TO_THE_FIGHT
from tests.test_prove_encounters import _proof
from tests.test_walker import proved
from tests.test_window import EXPLICIT, WAITS

BE = ("  - {id: be, label: Be, narration: Någon ber., "
      "do: [{call: {rule: grant_inspiration, with: {who: speaker}}}]}\n")
BE_EN_GANG = BE.replace("narration:", "available_when: not flag.bett, narration:").replace(
    "}}}]", "}}}, {set: {flag.bett: true}}]")
LYFT = """\
  - id: lyft
    label: Lyft
    narration: Någon lyfter.
    check: {use: ability_check, ability: strength, dc: 12}
    outcomes: {success: [{goto: slut}], failure: []}
"""
VISA = ("  - {id: visa, label: Visa, narration: Någon visar., "
        "available_when: speaker.heroic_inspiration, do: []}\n")
BANDET = LYFT.replace("[{goto: slut}]", "[{if: \"check.band == 'good'\", then: [{goto: slut}]}]")
BETT = "flags: {bett: {type: bool, default: false}}\n"
SLUT = "title: Slutet\nend: true\n"


def _hall(tmp_path: Path, *actions: str, line: str = WAITS, state: str = BETT, dc: int = 12,
          more: str = "") -> Path:
    path = package(tmp_path, {"start": f"title: Hallen\n{more}actions:\n{''.join(actions)}".replace(
        "dc: 12", f"dc: {dc}"), "slut": SLUT}, state=state, players=("Ada", "Bo"), game=f"\n{line}")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    return path


def _again(found: Report) -> list[Finding]:
    return [one for one in found.findings if one.code == "given_again"]


def _gave(seen: Walk) -> set[str]:
    """What the dice gave on the ways that changed something."""
    return {gave for edge in seen.edges for gave in edge.step.gave}


# The odds


def test_the_report_has_the_odds_with_and_without_what_can_be_spent(tmp_path):
    _, found = proved(_hall(tmp_path, BE, LYFT))
    assert [(one.spends, one.success, one.band) for one in found.odds] == [
        ("", 450, "even"), (KEY, 697, "even")]
    text = render(found)
    assert "strength 12 with 10: 45 % (" in text
    assert f"strength 12 with 10 and {KEY} spent: 69.7 % (" in text
    assert f"A check is listed twice where its player can spend {KEY}" in text
    assert "No condition can tell afterwards whether it was spent" in text
    assert "it is spent on 50 % of the rolls that can take it by the wanderer, 100 % " in text


@pytest.mark.parametrize("line", ["", "announcer: {confirm: {mode: none}}"])
def test_where_no_roll_waits_there_is_nothing_to_spend(tmp_path, line):
    seen, found = proved(_hall(tmp_path, BE, LYFT, line=line))
    assert [one.spends for one in found.odds] == [""]
    assert not seen.reads.spends and "listed twice" not in render(found)


def test_a_game_that_gives_none_has_one_row_of_odds(tmp_path):
    seen, found = proved(_hall(tmp_path, LYFT))
    assert [one.spends for one in found.odds] == [""]
    assert not seen.giving and not seen.reads.fields


# What the walk tells apart


def test_what_nothing_reads_is_not_told_apart(tmp_path):
    seen, _ = proved(_hall(tmp_path, BE, LYFT))
    assert not seen.reads.fields and len(seen.places) == 2  # the hall and the end
    assert _gave(seen) == {"pass"}


def test_a_way_forks_where_a_condition_reads_who_has_it(tmp_path):
    seen, found = proved(_hall(tmp_path, BE, LYFT, VISA))
    assert seen.reads.fields == [KEY]
    assert _gave(seen) == {"pass", "fail", f"pass with {KEY}", f"fail with {KEY}"}
    assert len(seen.places) == 8  # neither, one, the other or both have it, in two scenes
    assert ("kvall1/start", "visa") in seen.taken
    assert [str(step) for step in seen.way(seen.taken["kvall1/start", "visa"])][1:] == [
        "ada: be", "ada: visa"]
    assert "The walk took every way both with and without" in render(found)


def test_a_way_forks_where_a_condition_reads_the_odds(tmp_path):
    """Strength 10 against 11 is even, and good with advantage."""
    seen, _ = proved(_hall(tmp_path, BE, BANDET, dc=11))
    assert seen.reads.fields == [KEY] and seen.reads.odds
    way = seen.way(seen.entered[next(node for node in seen.entered if node.endswith("slut"))])
    assert [str(step) for step in way][1:] == ["ada: be", f"ada: lyft (pass with {KEY})"]
    (tmp_path / "utan").mkdir()
    seen, _ = proved(_hall(tmp_path / "utan", BANDET, dc=11))
    assert len(seen.entered) == 1


def test_a_roll_no_player_chose_takes_nothing(tmp_path):
    ras = ("triggers:\n  - {id: ras, when: not flag.bett, do: [{check: {use: ability_check, "
           "ability: strength, dc: 12, outcomes: {success: [{set: {flag.bett: true}}], "
           "failure: []}}}]}\n")
    seen, found = proved(_hall(tmp_path, BE, VISA, more=ras))
    assert [one.spends for one in found.odds] == [""]
    assert _gave(seen) == {"pass", "fail"}


# Where it is given


def test_a_place_that_can_give_it_again_is_named(tmp_path):
    _, found = proved(_hall(tmp_path, BE, LYFT))
    [one] = _again(found)
    assert (one.level, one.scene) == ("warning", "kvall1/start")
    assert one.message == "be can call grant_inspiration more than once on the same way"


def test_a_place_that_gives_it_once_is_not(tmp_path):
    seen, found = proved(_hall(tmp_path, BE_EN_GANG, LYFT))
    assert list(seen.giving) == [("kvall1/start", "be", "grant_inspiration")]
    assert not _again(found)


def test_an_effect_of_a_scenes_own_that_gives_it_again_is_named(tmp_path):
    more = ("on_enter: [{for_each: {in: party, as: one, do: ["
            "{call: {rule: grant_inspiration, with: {who: one}}}]}}]\n")
    ut = "  - {id: ut, label: Ut, narration: Ut., do: [{goto: ute}]}\n"
    path = _hall(tmp_path, ut, LYFT, more=more)
    (path / "scenes" / "kvall1" / "ute.yaml").write_text(
        "schema: galdr/scene@2\nid: ute\ntitle: Ute\nactions:\n"
        + ut.replace("goto: ute", "goto: start"), encoding="utf-8")
    _, found = proved(path)
    assert [one.message for one in _again(found)] == [
        "an effect of its own can call grant_inspiration more than once on the same way"]


# A fight, which the walk does not play


@pytest.fixture
def fight(tmp_path: Path) -> Path:
    path = _game(tmp_path, start=TO_THE_FIGHT + BE + VISA)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8") + f"\n{WAITS}", encoding="utf-8")
    return path


def test_whoever_has_it_comes_out_of_a_fight_with_and_without_it(fight):
    seen, _ = proved(fight)
    left = {edge.step.gave for edge in seen.edges if edge.step.move.kind == "leave"}
    kept, spent = f"ada with {KEY}", f"supposing ada comes out without {KEY}"
    assert any(kept in gave for gave in left) and any(spent in gave for gave in left)
    assert () in left  # nobody has it, and nothing in the fight gives it


def test_what_hangs_on_a_fight_having_taken_it_is_left_open(fight):
    text = ("schema: galdr/proofs@2\nnever: ['flag.fara and all(one in party: "
            f"not one.{KEY})']\n")
    (fight / "proofs.yaml").write_text(text, encoding="utf-8")
    scene = fight / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace(
        "available_when: speaker.heroic_inspiration, do: []",
        "do: [{set: {flag.fara: true}}], available_when: speaker.heroic_inspiration"),
        encoding="utf-8")
    _, found = proved(fight)
    status, note = _proof(found, "never")
    assert status == "open"
    assert note.endswith(f"ada comes out without {KEY} there, which no random run met")


# Random play


def test_the_personas_spend_it_by_their_own_rule(tmp_path):
    checked, game = open_table(_hall(tmp_path, BE, LYFT, dc=20))
    engine = ProofEngine(game)
    runner = random_walker._Runner(checked, engine, 0, 40)
    spent, waited = {}, {}
    with quiet():
        for persona in PERSONAS:
            sessions = [asyncio.run(runner.run(persona, number)).session for number in range(6)]
            assert all(replay(checked, engine, one.records) is None for one in sessions)
            records = [record for one in sessions for record in one.records]
            waited[persona.name] = sum(record.window is not None
                                       and record.window.inspiration == "held"
                                       for record in records)
            spent[persona.name] = sum(effect.endswith("har använt sin inspiration")
                                      for record in records for effect in record.effects)
    assert all(waited.values())
    assert spent["talker"] == 0 and spent["explorer"] == waited["explorer"]
    assert 0 < spent["wanderer"] < waited["wanderer"]


def test_random_play_meets_what_only_inspiration_leads_to(tmp_path):
    checked, game = open_table(_hall(tmp_path, BE, BANDET, dc=11))
    play = play_at_random(checked, ProofEngine(game), runs=10)
    assert not play.failures
    assert next(scene for scene in play.scenes if scene.scene == "kvall1/slut").runs


# What the validator warns of


def _warned(path: Path) -> list[str]:
    return [line for line in lint(compile_package(path)) if KEY in line]


def test_a_game_where_every_roll_waits_for_silence_is_not_warned_of(tmp_path):
    assert not _warned(_hall(tmp_path, BE, LYFT))


@pytest.mark.parametrize(("line", "says"), [
    ("", "has no announcer"),
    ("announcer: {confirm: {mode: none}}", "no roll waits and nobody can spend it"),
    (EXPLICIT, "has to say yes to each of their rolls"),
])
def test_a_game_whose_rolls_do_not_wait_for_it_is_warned_of(tmp_path, line, says):
    [warned] = _warned(_hall(tmp_path, BE, LYFT, line=line))
    assert warned.startswith(f"the game gives {KEY}") and says in warned


def test_a_game_that_gives_none_is_not_warned_of(tmp_path):
    assert not _warned(_hall(tmp_path, LYFT, line=EXPLICIT))


def test_advantage_from_something_the_table_is_not_told_is_warned_of(tmp_path):
    hidden = LYFT.replace("dc: 12}", "dc: 12, advantage_when: 'flag.bett and not flag.sett'}")
    state = ("flags: {bett: {type: bool, default: false}, "
             "sett: {type: bool, default: false, narrator: {'true': Sett., 'false': Osett.}}}\n")
    [warned] = _warned(_hall(tmp_path, BE, hidden, state=state))
    assert warned.startswith("scene kvall1/start, action lyft: advantage_when reads flag.bett, ")
    (tmp_path / "utan").mkdir()
    assert not _warned(_hall(tmp_path / "utan", hidden, state=state))


@pytest.mark.parametrize(("example", "warned"), [
    ("Med inspiration!", True), ("en gång till", True), ("gå tillbaka", False),
    ("lyft med inspiration", False),
])
def test_an_example_that_is_the_engines_own_phrase_is_warned_of(tmp_path, example, warned):
    path = _hall(tmp_path, BE, LYFT.replace("    narration", f"    examples: ['{example}']\n    narration"))
    said = [line for line in lint(compile_package(path)) if "takes for itself" in line]
    says = (f"scene kvall1/start, action lyft: the example '{example}' is a phrase the engine "
            "takes for itself, so it never gives the action")
    assert said == ([says] if warned else [])


def test_a_phrase_for_a_roll_is_an_ordinary_line_without_an_announcer(tmp_path):
    lyft = LYFT.replace("    narration", "    examples: [med inspiration]\n    narration")
    assert not any("takes for itself" in line
                   for line in lint(compile_package(_hall(tmp_path, lyft, line=""))))
