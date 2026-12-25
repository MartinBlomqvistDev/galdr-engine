"""Meta commands and `match: any` (decision 36)."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada}
  bo: {name: Bo}
"""

START = """\
schema: galdr/scene@2
id: start
title: Hallen
direction: En tyst hall.
opening:
  - narrator: "Hallen är tyst."
actions:
  - id: svara
    label: Svara vakten
    available_when: "speaker == 'ada'"
    match: any
    do: [{set: {flag.svarat: true}}]
"""

STATE = """\
schema: galdr/state@2
flags:
  svarat: {type: bool, default: false}
"""

MENU = """\
schema: galdr/scene@2
id: start
title: Hallen
actions:
  - {id: a, label: Ett, examples: [ett]}
  - {id: b, label: Två, examples: [två]}
  - {id: c, label: Tre, examples: [tre]}
  - {id: d, label: Fyra, examples: [fyra]}
"""


def _package(tmp_path: Path, start: str = START) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "party.yaml").write_text(PARTY, encoding="utf-8")
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(start, encoding="utf-8")
    return target


class _Calls:
    """Counts the turns that go to the matcher, where the intent call is made."""

    intent_calls = 0


def _session(tmp_path: Path, start: str = START):
    game = load_game(_package(tmp_path, start))
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    calls = _Calls()
    match = engine._match_action

    async def counted(*args, **kwargs):
        calls.intent_calls += 1
        return await match(*args, **kwargs)

    engine._match_action = counted  # type: ignore[method-assign]
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    return engine, state, calls


def _say(engine: GaldrEngine, state, text: str, seat: str = "ada"):
    event = InputEvent.say(text).model_copy(update={"seat": seat})
    return asyncio.run(engine.process_turn(state.session_id, event))


def _texts(result) -> list[str]:
    return [segment.text for segment in result.segments]


def test_repeat_is_answered_and_is_not_the_line(tmp_path):
    engine, state, ai = _session(tmp_path)
    turns, history = state.player_turns, len(state.dialog_history)
    result = _say(engine, state, "Repetera!")
    assert _texts(result) == ["Hallen är tyst."]
    assert result.resolution is None and state.narrative_flags.flags["svarat"] is False
    assert (state.player_turns, len(state.dialog_history), ai.intent_calls) == (turns, history, 0)


def test_once_more_is_answered_as_repeat_and_never_taken_by_match_any(tmp_path):
    engine, state, _ = _session(tmp_path)
    result = _say(engine, state, "en gång till")
    assert _texts(result) == ["Hallen är tyst."]
    assert state.narrative_flags.flags["svarat"] is False


def test_repeat_says_the_last_turn_and_nothing_before_the_first(tmp_path):
    engine, state, _ = _session(tmp_path)
    engine._last_spoken.clear()
    assert _texts(_say(engine, state, "repetera")) == ["Jag har inte sagt något än."]


def test_a_line_with_more_words_is_taken_by_match_any_without_an_intent_call(tmp_path):
    engine, state, ai = _session(tmp_path)
    turns = state.player_turns
    result = _say(engine, state, "vänta, jag tänker")
    assert result.resolution is not None and result.resolution.action.id == "svara"
    assert state.narrative_flags.flags["svarat"] is True
    assert (state.player_turns, ai.intent_calls) == (turns + 1, 0)


def test_a_lone_wait_gets_the_rule_for_unmatched_input(tmp_path):
    engine, state, ai = _session(tmp_path)
    result = _say(engine, state, "Vänta.")
    assert result.resolution is not None and result.resolution.action is None
    assert state.narrative_flags.flags["svarat"] is False and ai.intent_calls == 0


def test_an_empty_transcript_is_never_the_line(tmp_path):
    engine, state, _ = _session(tmp_path)
    result = _say(engine, state, "   ")
    assert result.resolution is None or result.resolution.action is None
    assert state.narrative_flags.flags["svarat"] is False


def test_a_seat_without_the_action_gets_the_rule_for_unmatched_input(tmp_path):
    engine, state, _ = _session(tmp_path)
    result = _say(engine, state, "jag svarar", seat="bo")
    assert result.resolution is not None and result.resolution.action is None
    assert state.narrative_flags.flags["svarat"] is False


def test_the_menu_names_three_actions_at_a_time(tmp_path):
    engine, state, _ = _session(tmp_path, MENU)
    assert _texts(_say(engine, state, "Meny")) == ["Ni kan: Ett, Två, Tre. Säg fler för fler val."]
    assert _texts(_say(engine, state, "fler")) == ["Ni kan: Fyra."]


ASKED = "title: Hallen\npresent: [narrator, torga]\nactions:\n" + "".join(
    f"  - {{id: {name}, label: {label}, examples: [{label}], do: []}}\n"
    for name, label in (("a", "Öppna luckan"), ("b", "Sova")))
TORGA = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
torga: {name: Torga, voice: narrator}
"""


@pytest.mark.parametrize(("line", "menu"), [
    ("Okej, spelledaren, snabbt, vad kan jag göra härifrån som faktiskt funkar?", True),
    ("Hm, vad kan vi göra här inne?", True),
    ("Torga, vad kan vi göra här?", False),
    ("Vad kan vi göra åt taket?", False),
    ("Jag undrar vad kan vi göra här", False),
])
def test_a_longer_question_for_what_can_be_done_gets_the_menu(tmp_path, line, menu):
    table = Table(package(tmp_path, {"start": ASKED}, cast=TORGA))
    before = len(table.state.dialog_history)
    answered = [text for _, text in spoken(table.say(line))]
    assert (answered == ["Ni kan: Öppna luckan, Sova."]) is menu
    assert (len(table.state.dialog_history) == before) is menu


def test_a_question_that_takes_an_action_takes_it_and_gets_no_menu(tmp_path):
    table = Table(package(tmp_path, {"start": ASKED}, cast=TORGA))
    result = table.say("Öppna luckan")
    assert result.resolution is not None and result.resolution.action is not None


@pytest.mark.parametrize("action", [
    "{id: x, label: X, match: any, confirm: true}",
    ("{id: x, label: X, match: any, check: {use: skill_check, ability: wisdom, dc: 10},"
     " outcomes: {success: []}}"),
    ("{id: x, label: X, match: any, do: [{if: 'true', then: [{check: {use: skill_check,"
     " ability: wisdom, dc: 10, outcomes: {success: []}}}]}]}"),
    "{id: x, label: X, match: any, do: [{call: {rule: r}}]}",
])
def test_match_any_stops_the_load_where_a_line_could_reach_a_confirmation_or_a_check(
    tmp_path, action,
):
    start = f"schema: galdr/scene@2\nid: start\ntitle: H\nactions: [{action}]\n"
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path, start))
    assert any("match: any cannot stand" in i.message for i in excinfo.value.issues)


def test_the_lint_skips_an_action_with_match_any(tmp_path):
    game = load_game(_package(tmp_path))
    assert game.package is not None
    assert lint(game.package.compiled) == []


@pytest.mark.parametrize("locale", ["sv-SE", "en-GB"])
def test_both_language_packages_have_the_meta_keys(locale):
    lang = load_lang(locale)
    for key in ("meta.repeat", "meta.retract", "meta.menu", "meta.menu_more", "meta.again"):
        assert lang.phrases(key)
    for key in ("engine_lines.repeat", "engine_lines.menu_more"):
        assert lang.text(key)
    assert "{" not in lang.text("engine_lines.menu", actions="a")


def test_more_begins_from_the_first_action_in_a_new_scene(tmp_path):
    def scene(name: str, to: str) -> str:
        rest = "".join(f"  - {{id: {name}{n}, label: {name} {n}, do: []}}\n" for n in range(2, 6))
        return f"title: {name}\nactions:\n  - {{id: ga, label: {name} 1, do: [{{goto: {to}}}]}}\n{rest}"

    table = Table(package(tmp_path, {"start": scene("kaj", "hall"), "hall": scene("hall", "start")}))
    assert "kaj 1, kaj 2, kaj 3" in spoken(table.say("meny"))[0][1]
    table.choose("ga")
    assert "hall 1, hall 2, hall 3" in spoken(table.say("fler"))[0][1]
    assert "hall 4, hall 5" in spoken(table.say("fler"))[0][1]
