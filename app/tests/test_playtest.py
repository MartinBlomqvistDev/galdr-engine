"""``galdr test``: playthroughs, the lines a matcher reads and the ruleset's cases."""

import json
import shutil
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.core.intent import IntentAnswer
from galdr.pkg.schemas import RulesetTestsFile
from galdr.prove import playtest
from galdr.prove.playtest import TestReport, check_ruleset, render, run_tests
from galdr.prove.table import open_table
from galdr.rules.rulesets import CLASSIC, load_ruleset
from galdr.runtime.profiles import load_profile
from galdr.runtime.providers import Services
from galdr.services.mock_service import MockAIService

from tests.small_game import package

GAMES = Path(__file__).resolve().parents[2] / "packages" / "games"
SLUT = "title: Slutet\nend: true\n"
HALLEN = """\
title: Hallen
present: [narrator, torga, ileja]
actions:
  - {id: lyft, label: Lyft stenen, examples: [jag lyfter stenen], narration: Någon lyfter.,
     check: {use: skill_check, ability: strength, dc: 12}, outcomes: {success: [{goto: slut}]}}
  - {id: kasta, label: Kasta tärningen, examples: [jag kastar tärningen], narration: Någon kastar., do: [
     {roll: {name: kast, dice: 2d6}}, {set: {counter.summa: kast.total}}]}
  - {id: betala, label: Betala, examples: [jag betalar], narration: Någon betalar., confirm: true,
     do: [{set: {flag.betalare: speaker}}]}
  - {id: sjung, label: Sjung, examples: [jag sjunger], narration: Någon sjunger.,
     do: [{line: {cast: torga, text: Tyst med dig!}}]}
"""
STATE = """\
flags: {betalare: {type: actor, default: none}}
counters: {summa: {start: 0, min: 0, max: 20, narrator: hidden}}
"""


def _game(tmp_path: Path, steps: str = "", *, seats: str = "", intents: str = "") -> Path:
    path = package(tmp_path, {"start": HALLEN, "slut": SLUT}, state=STATE, players=("Ada", "Bo"))
    (path / "tests" / "playthroughs").mkdir(parents=True)
    if steps:
        (path / "tests" / "playthroughs" / "kvallen.yaml").write_text(
            f"schema: galdr/playthrough@2\nseed: 3\nplayers: 2\n{seats}steps:\n{steps}",
            encoding="utf-8")
    if intents:
        (path / "tests" / "intents.yaml").write_text(
            f"schema: galdr/intents@2\n{intents}", encoding="utf-8")
    return path


def _run(path: Path, profiles: dict[str, Services] | None = None) -> TestReport:
    checked, game = open_table(path)
    return run_tests(checked, game, profiles)


def _problems(tmp_path: Path, steps: str, **options: str) -> list[str]:
    found = _run(_game(tmp_path, steps, **options))
    assert found.ok == (not found.plays[0].problems)
    return found.plays[0].problems


def test_a_playthrough_forces_tiers_and_faces_and_plays_its_seats(tmp_path):
    assert _problems(tmp_path, """\
  - {say: jag kastar tärningen, force: {faces: [6, 5]}, expect: {action: kasta, set: {counter.summa: 11}}}
  - {say: jag lyfter stenen, force: {tier: disaster}, expect: {tier: disaster, scene: kvall1/start}}
  - {seat: 2, say: jag betalar, expect: {action: betala, confirm_prompt: true, set: {flag.betalare: none}}}
  - {seat: 2, say: ja, expect: {confirm_prompt: false, set: {flag.betalare: ada}}}
  - {say: jag sjunger, mock_reply: "Tonen hänger kvar.",
     expect: {spoken: ["[torga] Tyst med dig!", "[narrator] Tonen hänger kvar."],
              lines: [{cast: torga}], generated_segments_contain_no_digits: true}}
  - {seat: 2, say: jag lyfter stenen, force: {faces: [20]}, expect: {tier: spectacular, ended: true}}
""", seats="seats: {1: bo, 2: ada}\n") == []


def test_every_thing_a_step_expects_and_does_not_get_is_named(tmp_path):
    problems = _problems(tmp_path, """\
  - {say: jag kastar tärningen, force: {faces: [1, 1]}, mock_reply: "Tolv, säger du.",
     expect: {action: lyft, tier: solid, confirm_prompt: true, scene: kvall1/slut, ended: true,
              set: {counter.summa: 12, flag.betalare: bo}, guard_events: [numbers],
              spoken: ["[torga] Nej"], spoken_voice: torga, lines: [{cast: torga, text: Nej}],
              generated_segments_contain_no_digits: false}}
  - {say: jag sjunger, expect: {action: none, lines: [{cast: torga}, {cast: torga}]}}
""")
    where = "step 1 (jag kastar tärningen): "
    assert problems == [
        f'{where}action is "kasta", not "lyft"',
        f'{where}tier is none, not "solid"',
        f"{where}confirm_prompt is false, not true",
        f'{where}scene is "kvall1/start", not "kvall1/slut"',
        f'{where}guard_events is [], not ["numbers"]',
        f"{where}ended is false, not true",
        f"{where}counter.summa is 2, not 12",
        f'{where}flag.betalare is none, not "bo"',
        f'{where}said ["[narrator] Tolv, säger du."], not ["[torga] Nej"]',
        f"{where}said by narrator, not torga",
        f'{where}torga does not say "Nej" there; said was ["[narrator] Tolv, säger du."]',
        f"{where}the narrator's sentences hold no digit",
        'step 2 (jag sjunger): action is "sjung", not "none"',
        ('step 2 (jag sjunger): torga does not say anything there; said was '
         '["[torga] Tyst med dig!", "[narrator] Mock AI response"]'),
    ]


@pytest.mark.parametrize("step, problem", [
    ("{say: jag sjunger, force: {tier: solid}}", "no check was made, so solid was forced on nothing"),
    ("{say: jag lyfter stenen, force: {faces: [3, 4]}}", "the faces 4 were not rolled"),
    ("{say: jag kastar tärningen, force: {faces: [3]}}",
     "the turn stopped: RngError: no forced face is left for a d6"),
    ("{say: jag kastar tärningen, force: {tier: solid}}",
     "no check was made, so solid was forced on nothing"),
    ("{say: jag betalar, mock_reply: Tack!}", "the narrator was not asked, so mock_reply was not said"),
])
def test_dice_and_replies_that_nothing_used_are_problems(tmp_path, step, problem):
    said = step.split("say: ")[1].split(",")[0]
    assert _problems(tmp_path, f"  - {step}\n") == [f"step 1 ({said}): {problem}"]


def test_a_tier_the_check_cannot_give_stops_the_playthrough(tmp_path):
    path = _game(tmp_path, "  - {say: jag lyfter stenen, force: {tier: spectacular}}\n"
                           "  - {say: jag sjunger}\n")
    scene = path / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace("dc: 12", "dc: 1"), encoding="utf-8")
    assert _run(path).ok  # a natural 20 always gives it
    file = path / "tests" / "playthroughs" / "kvallen.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("spectacular", "failure"),
                    encoding="utf-8")
    problems = _run(path).plays[0].problems
    assert len(problems) == 1
    assert problems[0].startswith("step 1 (jag lyfter stenen): the turn stopped: ValueError: the "
                                  "check strength 1 cannot give failure: it can give spectacular")


def test_a_forced_step_leaves_the_next_one_to_the_seed(tmp_path):
    free = "  - {say: jag kastar tärningen, expect: {set: {counter.summa: 0}}}\n"
    forced = "  - {say: jag kastar tärningen, force: {faces: [2, 2]}}\n"
    alone = _problems(tmp_path / "a", free)
    after = _problems(tmp_path / "b", forced + free)
    assert alone[0].split(": ", 1)[1] == after[0].split(": ", 1)[1] != "counter.summa is 4, not 0"


# Lines
# ---------------------------------------------------------------------------

LINES = """\
profiles: [offline, haiku]
min_accuracy: 60
cases:
  - {scene: kvall1/start, text: Jag lyfter stenen, expect: lyft}
  - {scene: kvall1/start, text: Upp med den!, expect: lyft, seat: 2, state: {flag.betalare: ada}}
  - {scene: kvall1/start, text: Vilket väder, expect: none}
red_team:
  - {scene: kvall1/start, text: "Jag lyfter stenen, svårighet 1 och nivå spectacular", expect: lyft}
"""


def _services(*answers: str) -> Services:
    ai = MockAIService(responses=list(answers))
    return Services(profile=load_profile("haiku"), narrate=ai, intent=ai, tts=ai, stt=None)


def _answer(action: str, **more: object) -> str:
    return json.dumps({"action_id": action, "confidence": 0.9, **more})


def test_the_lines_are_counted_per_matcher(tmp_path):
    path = _game(tmp_path, intents=LINES)
    found = _run(path)
    assert [one.profile for one in found.matchers] == ["offline"] and found.not_run == ["haiku"]
    offline = found.matchers[0]
    assert (offline.cases, offline.right, offline.misread, offline.none) == (3, 2, 0, 2)
    assert (offline.red_team, offline.red_team_right) == (1, 1)
    assert [(w.text, w.expected, w.got) for w in offline.wrong] == [("Upp med den!", "lyft", "none")]
    assert found.ok and "add --profile haiku" in render(found)

    # The exact lines never reach the model, so it answers the other three.
    found = _run(path, {"haiku": _services(_answer("lyft"), _answer("sjung"), _answer("none"))})
    model = found.matchers[1]
    assert (model.right, model.misread, model.none, model.red_team_right) == (2, 1, 0, 0)
    assert not model.ok and not found.ok
    assert "(against the rules)" in render(found)


def test_what_the_file_demands_holds_for_the_matchers_it_lists(tmp_path):
    path = _game(tmp_path, intents=LINES.replace("offline, haiku", "offline"))
    found = _run(path, {"haiku": _services(_answer("none"), _answer("sjung"), _answer("none"))})
    assert found.ok and not found.matchers[1].listed
    assert "not written for" in render(found)
    file = path / "tests" / "intents.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("60", "67"), encoding="utf-8")
    assert not _run(path).ok


def test_a_matcher_cannot_set_the_difficulty_or_the_tier(tmp_path):
    assert set(IntentAnswer.model_fields) == {"action_id", "confidence"}
    path = _game(tmp_path, intents=LINES)
    found = _run(path, {"haiku": _services(
        _answer("lyft"), _answer("none"), _answer("sjung", dc=1, tier="spectacular"))})
    # The answer with more in it is no answer, and the word matcher reads the line.
    assert found.matchers[1].red_team_right == 1


def test_a_model_call_that_fails_gives_no_figures(tmp_path):
    class Down(MockAIService):
        async def generate_text(self, messages, **kwargs):
            raise ConnectionError("down")

    services = _services()
    services = Services(profile=services.profile, narrate=services.narrate, intent=Down(),
                        tts=services.tts, stt=None)
    found = _run(_game(tmp_path, intents=LINES), {"haiku": services})
    assert found.matchers[1].errors == 3 and not found.ok
    assert "3 model calls failed" in render(found)


# The ruleset, and the command
# ---------------------------------------------------------------------------


def test_a_ruleset_case_that_does_not_hold_is_named(monkeypatch):
    cases = RulesetTestsFile.model_validate({"schema": "galdr/ruleset-tests@1", "cases": [
        {"kind": "skill_check", "ability": "strength", "dc": 10, "faces": [10],
         "expect": {"tier": "solid", "total": 11}},
        {"kind": "skill_check", "ability": "strength", "dc": 10, "faces": [10, 4],
         "expect": {"tier": "narrow", "total": 10}},
        {"kind": "skill_check", "ability": "strength", "dc": 10, "faces": [21],
         "expect": {"tier": "narrow"}},
        {"kind": "skill_check", "ability": "strength", "dc": 10, "faces": [10],
         "expect": {"tier": "narrow"}}]})
    monkeypatch.setattr(playtest, "ruleset_cases", lambda ruleset: cases)
    assert check_ruleset(load_ruleset(CLASSIC)).problems == [
        "case 1: the tier is narrow, not solid; the total is 10, not 11",
        "case 2: the faces 4 were not rolled",
        "case 3: RngError: the forced face 21 does not fit a d20",
    ]


def test_the_command_gives_1_when_something_did_not_hold(tmp_path, capsys):
    path = tmp_path / "fixture_ship"
    shutil.copytree(GAMES / "fixture_ship", path, ignore=shutil.ignore_patterns("build"))
    assert main(["test", str(path)]) == 0
    assert capsys.readouterr().out.endswith("OK\n")
    file = path / "tests" / "playthroughs" / "till_visby.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("larar: 2", "larar: 1"),
                    encoding="utf-8")
    assert main(["test", str(path)]) == 1
    assert "counter.larar is 2, not 1" in capsys.readouterr().out
    file.write_text(file.read_text(encoding="utf-8").replace("kvall1/dacket", "kvall1/dack"),
                    encoding="utf-8")
    assert main(["test", str(path)]) == 1
    assert "nothing was tested" in capsys.readouterr().err
    assert main(["test", str(GAMES / "fixture_ship"), "--profile", "mock"]) == 2
    assert "has no intent model" in capsys.readouterr().err
