"""What an author who has given a game an announcer is stopped from or warned about.

A line or a sound that nobody hears is easy to write: a misspelt key, a hook that
runs too early, a value without words. Each is found when the package loads.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.cli import main
from galdr.core.turn import InputEvent
from galdr.pkg.compiler import compile_package
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import run_tests
from galdr.prove.random_walker import play_at_random, replay
from galdr.prove.table import ProofEngine, open_table
from galdr.runtime.journal import read_journal

from tests.small_game import Table
from tests.test_announcer import _aloud, _fight, _hall, _said
from tests.test_combat import STRID, _path
from tests.test_encounters import _force
from tests.test_inspiration import KEY, _holders, _holding, _written
from tests.test_walker import proved
from tests.test_window import FALLS, ROCK, WAITS, _struck

RYT = """\
schema: galdr/game_rules@1
menus:
  combat_actions: [attack, ryta, pass_turn]
actions:
  ryta:
    label: "Ryt åt {{ slot.target }}"
    examples: ["jag ryter åt {{ slot.target }}"]
    narration: "Rollpersonen ryter åt {{ slot.target }}."
    slots:
      target: {from: combatants, where: "target.side != current.side and not target.out"}
    cost: {action: 1}
    do: [DO]
"""
WORDS = """\
schema: galdr/lang@1
locale: sv-SE
override:
  announcer.rop: "Ropet gäller {{ slot.vad }}."
"""


def _state(path: Path, state: str) -> None:
    (path / "state.yaml").write_text(f"schema: galdr/state@2\n{state}\n", encoding="utf-8")


def _own_rules(tmp_path: Path, effect: str) -> Path:
    path = _aloud(_path(tmp_path))
    (path / "rules.yaml").write_text(RYT.replace("DO", effect), encoding="utf-8")
    (path / "lang").mkdir(exist_ok=True)
    (path / "lang" / "sv-SE.yaml").write_text(WORDS, encoding="utf-8")
    return path


def _stopped(path: Path) -> list[tuple[str, int | None, str]]:
    with pytest.raises(PackageError) as stopped:
        compile_package(path)
    return [(issue.file, issue.line, issue.message) for issue in stopped.value.issues]


@pytest.mark.parametrize(("effect", "message"), [
    ("{announce: {key: rop, slots: {vad: target.side}}}", "no words under enum_words"),
    ("{announce: {key: rap, slots: {vad: target}}}", "there is no line announcer.rap"),
    ("{announce: {key: rop}}", "has no slot 'vad'"),
    ("{cue: {id: klang}}", "the sound"),
])
def test_an_action_of_the_games_own_is_checked_where_it_stands(tmp_path, effect, message):
    [(file, line, said)] = _stopped(_own_rules(tmp_path, effect))
    assert (file, line) == ("rules.yaml", 12) and message in said


def test_an_action_of_the_games_own_can_ask_for_the_rulesets_sounds(tmp_path):
    path = _own_rules(tmp_path, "{cue: {id: turn}}, {announce: {key: rop, slots: {vad: target}}}")
    table, _ = _fight(path, [14])
    assert _said(table.choose("ryta/vakt", seat="Ada"))[0] == "Ropet gäller vakten."


def test_a_line_whose_text_is_empty_is_not_said(tmp_path):
    path = _written(tmp_path, extra=(
        "  - {id: las, label: Läs skylten, narration: Någon läser.,\n"
        "     do: [{announce: {key: rop, slots: {vad: flag.skylt}}}]}\n"))
    _state(path, "flags:\n  skylt: {type: text, default: ''}")
    (path / "lang").mkdir(exist_ok=True)
    (path / "lang" / "sv-SE.yaml").write_text(WORDS, encoding="utf-8")
    assert _said(Table(path).choose("las", seat="Ada")) == ["*"]


def test_a_misspelt_line_is_warned_of(tmp_path):
    path = _own_rules(tmp_path, "{announce: {key: rop, slots: {vad: target}}}")
    lang = path / "lang" / "sv-SE.yaml"
    lang.write_text(lang.read_text(encoding="utf-8")
                    + '  announcer.attack_mised: "Bom."\n  announcer.victory: "Klart."\n',
                    encoding="utf-8")
    assert [line for line in lint(compile_package(path)) if "nothing says it" in line] == [
        ("lang/sv-SE.yaml has the line announcer.attack_mised, and nothing says it; "
         "did you mean announcer.attack_missed?")]


@pytest.mark.parametrize(("effect", "what"), [
    ("{call: {rule: grant_inspiration, with: {who: \"'ada'\"}}}", "announce"),
    ("{line: {cast: torga, text: Välkomna.}}", "line"),
])
def test_what_is_said_before_anybody_listens_is_warned_of(tmp_path, effect, what):
    path = _written(tmp_path)
    _state(path, f"hooks:\n  on_session_start: [{effect}]")
    [warning] = [line for line in lint(compile_package(path)) if "on_session_start" in line]
    assert f"has a {what}, and nothing in it is heard" in warning


def test_an_encounters_own_action_is_told_that_it_cannot_read_its_check(tmp_path):
    own = ("extra_actions:\n  - {id: knuffa, label: Knuffa, examples: [jag knuffar],"
           " narration: Någon knuffar., cost: {action: 1},\n"
           "     check: {use: ability_check, ability: strength, dc: 8},\n"
           "     outcomes: {success: [{if: \"check.band == 'good'\", then: "
           "[{set: {flag.slut: true}}]}], failure: []}}\nexits:")
    issues = _stopped(_path(tmp_path, encounter=STRID.replace("exits:", own)))
    assert any("An encounter's own actions cannot read it." in message for *_, message in issues)


# What the tests and the proofs do with a roll that waits


CHECK = """\
title: Hallen
actions:
  - {id: be, label: Be, examples: [jag ber], narration: Någon ber.,
     do: [{call: {rule: grant_inspiration, with: {who: speaker}}}]}
  - id: lyft
    label: Lyft
    examples: [jag lyfter]
    narration: Någon lyfter.
    check: {use: ability_check, ability: strength, dc: 11}
    outcomes:
      success: [LYCKAT]
      failure: []
"""


def _checked(tmp_path: Path, success: str, state: str) -> Path:
    path = _written(tmp_path, players=("Ada", "Bo"))
    (path / "scenes" / "kvall1" / "start.yaml").write_text(
        "schema: galdr/scene@2\nid: start\n" + CHECK.replace("LYCKAT", success), encoding="utf-8")
    _state(path, state)
    return path


@pytest.mark.parametrize("force", ["{tier: pass}", "{faces: [15, 3]}"])
def test_a_given_tier_is_rolled_with_what_the_player_spends(tmp_path, force):
    """Advantage makes the odds good, which the outcome reads."""
    path = _checked(tmp_path, "{if: \"check.band == 'good'\", then: [{set: {flag.bra: true}}]}",
                    "flags:\n  bra: {type: bool, default: false}")
    plays = path / "tests" / "playthroughs"
    plays.mkdir(parents=True)
    (plays / "lyftet.yaml").write_text(
        "schema: galdr/playthrough@2\nseed: 3\nplayers: 2\nsteps:\n"
        "  - {seat: 1, say: jag ber, expect: {action: be}}\n"
        "  - seat: 1\n    say: jag lyfter\n    window: [{say: med inspiration}]\n"
        f"    force: {force}\n"
        "    expect: {tier: pass, set: {flag.bra: true}, fields: {ada: {heroic_inspiration: false}},"
        " announce: [readback, odds, inspiration_spent, odds, made]}\n", encoding="utf-8")
    [play] = run_tests(*open_table(path)).plays
    assert play.problems == []


def test_a_random_evening_that_stops_at_a_roll_that_was_let_go_replays_to_it(tmp_path, capsys):
    path = _checked(tmp_path, "{add: {counter.kraft: 1}}",
                    "counters:\n  kraft: {start: 0, min: 0, max: 1, overflow: error}")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    play = play_at_random(checked, engine, runs=3)
    failed = [failure for failure in play.failures if failure.failure.code == "turn_fails"]
    assert failed
    main(["prove", str(path), "--runs", "3"])
    journals = [line.partition("--replay ")[2]
                for line in capsys.readouterr().out.splitlines() if "--replay " in line]
    assert journals
    for journal in journals:
        records = read_journal(Path(journal))
        assert replay(checked, engine, records)[1] == len(records) - 1


EACH = ("{for_each: {in: party, as: one, first: true, "
        "do: [{call: {rule: grant_inspiration, with: {who: one}}}]}}")

def test_a_fight_that_gives_inspiration_every_round_is_warned_of(tmp_path):
    path = _aloud(_path(tmp_path, encounter=STRID.replace(
        "exits:", f"clock:\n  on_round_start: [{EACH}]\nexits:")), WAITS)
    _, found = proved(path)
    assert any("grant_inspiration" in finding.message for finding in found.findings)


def test_a_rule_that_only_takes_it_away_gives_nobody_any(tmp_path):
    path = _written(tmp_path)
    (path / "rules.yaml").write_text(
        "schema: galdr/game_rules@1\nrules:\n  ta:\n    params: {who: actor}\n"
        "    do: [{set: {who.heroic_inspiration: false}}]\n", encoding="utf-8")
    scene = path / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace("rule: grant_inspiration", "rule: ta"),
                     encoding="utf-8")
    seen, found = proved(path)
    assert not seen.giving and not any(one.spends for one in found.odds)


# What the table hears


def test_the_one_who_rolled_is_named_to_another_who_asks(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [17, 3, 4], bo=0)
    table.choose("attack/varja/vakt", seat="Ada")
    assert _said(table.say("vad slog jag", seat="Ada")) == [
        "Bo slog senast. Tärningen visade 4. Totalt blev det 4."]
    assert _said(table.say("vad slog jag", seat="Bo")) == ["Tärningen visade 4. Totalt blev det 4."]


def test_a_fight_the_game_ends_itself_is_said_to_be_over(tmp_path):
    own = ("extra_actions:\n  - {id: buga, label: Buga, examples: [jag bugar],"
           " narration: Någon bugar., cost: {action: 1}, do: [{exit: victory}]}\nexits:")
    table, _ = _fight(_aloud(_path(tmp_path, encounter=STRID.replace("exits:", own))), [])
    bowed = table.choose("buga", seat="Ada")
    assert bowed.announced == ["over"] and _said(bowed)[0] == "Striden är över."


def test_a_repeat_after_a_stopped_roll_in_a_game_without_inspiration(tmp_path):
    table = Table(_hall(tmp_path, line=WAITS))  # galdr-classic has nothing to spend
    _force(table.engine, [18])
    table.choose("lyft", "jag lyfter stenen", seat="Ada")
    done = table.play(InputEvent.let_go())
    assert _said(table.say("en gång till", seat="Ada")) == _said(done)


@pytest.mark.parametrize(("answer", "left"), [("med inspiration", []), ("vänta", ["ada"]),
                                              ("", ["ada"])])
def test_a_saving_throw_waits_for_someone_who_has_inspiration(tmp_path, answer, left):
    """A saving throw nobody chose waits too, and cannot be stopped."""
    path = _aloud(_path(tmp_path, encounter=STRID + FALLS), WAITS)
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    table, _ = _fight(path, [15, 4, 15], ada=9, bo=9)
    table.state.party["ada"].marks[KEY] = True
    table.choose("pass_turn", seat="Ada")
    asked = table.choose("pass_turn", seat="Bo")
    assert (asked.window.by, asked.window.use, asked.window.stoppable) == ("ada", "saving_throw", False)
    done = table.say(answer, seat="Ada") if answer else table.play(InputEvent.close_window())
    assert "save_made" in done.announced and done.resolution.stopped == ""
    assert _holders(table) == left


@pytest.mark.parametrize("line", ["ingen inspiration", "nej, ingen inspiration"])
def test_saying_that_none_is_used_spends_none(tmp_path, line):
    table = _holding(tmp_path, [14, 3])
    _struck(table)
    table.say(line, seat="Ada")
    if table.engine.waits_for_roll(table.state.session_id):
        table.play(InputEvent.let_go())
    assert _holders(table) == ["ada"]


def test_one_more_time_after_the_order_was_rolled_says_it_again(tmp_path):
    table, begun = _fight(_aloud(_path(tmp_path), WAITS), [])
    assert _said(table.say("en gång till", seat="Ada")) == _said(begun)


@pytest.mark.parametrize(("policy", "heard"), [("listen", True), ("silence", False)])
def test_a_stopped_roll_gets_the_games_rule_for_a_line_that_meant_nothing(tmp_path, policy, heard):
    path = _hall(tmp_path, line=f"{WAITS}turn_policy: {{unmatched_input: {policy}}}\n")
    table = Table(path)
    _force(table.engine, [18])
    table.choose("lyft", "jag lyfter stenen", seat="Ada")
    stopped = table.say("vänta", seat="Ada")
    assert stopped.resolution.stopped == "lyft"
    assert bool(_said(stopped)) == heard and "*" not in _said(stopped)
