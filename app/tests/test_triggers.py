"""Triggers after a turn, `once` for the whole save, hooks and a path chosen without input (step 7.4)."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, InputKind, SegmentSource
from galdr.pkg.game import load_game
from galdr.services.mock_service import MockAIService
from galdr.story.triggers import trigger_key

from tests.small_game import Table, package, spoken

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

STATE = """\
schema: galdr/state@2
counters:
  ticks: {start: 0, min: 0, max: 99}
  val: {start: 0, min: 0, max: 3}
  steg: {start: 0, min: 0, max: 99}
hooks:
  after_turn: [{add: {counter.steg: 1}}]
"""

START = """\
schema: galdr/scene@2
id: start
title: Kajen
direction: En kaj.
actions:
  - {id: vanta, label: Vänta, do: []}
  - {id: ga, label: Gå in, do: [{goto: hallen}]}
  - {id: vaga, label: Våga, do: [{add: {counter.val: 2}}, {goto: vagskal}]}
triggers:
  - id: klocka
    when: "scene.player_turns >= 4"
    once: true
    do: [{add: {counter.ticks: 1}}, {line: {cast: narrator, text: Klockan slår.}}]
"""

HALLEN = """\
schema: galdr/scene@2
id: hallen
title: Hallen
direction: En hall.
actions:
  - {id: tillbaka, label: Tillbaka, do: [{goto: start}]}
triggers:
  - {id: klocka, when: "true", once: true, do: [{add: {counter.ticks: 10}}]}
"""

VAGSKAL = """\
schema: galdr/scene@2
id: vagskal
title: Vägskälet
direction: Ett vägskäl.
triggers:
""" + "".join(
    f"  - {{id: val{n}, when: \"counter.val == {n}\", do: [{{goto: slut_{n}}}]}}\n"
    for n in range(4)
)


def _end(n: int) -> str:
    return f"schema: galdr/scene@2\nid: slut_{n}\ntitle: Slut {n}\ndirection: Slutet.\nend: true\n"


@pytest.fixture
def engine(tmp_path):
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    folder = target / "scenes" / "kvall1"
    for name, text in (("start", START), ("hallen", HALLEN), ("vagskal", VAGSKAL),
                       *((f"slut_{n}", _end(n)) for n in range(4))):
        (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    game = load_game(target)
    ai = MockAIService()
    return GaldrEngine(game.scenario, ai, ai, package=game.package)


def _start(engine):
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    return state


def _choose(engine, state, action: str):
    event = InputEvent(kind=InputKind.CHOOSE, action_id=action)
    return asyncio.run(engine.process_turn(state.session_id, event))


def test_a_trigger_fires_after_four_player_turns_and_says_its_line(engine):
    state = _start(engine)
    for _ in range(3):
        _choose(engine, state, "vanta")
    assert state.variables["counter.ticks"] == 0
    result = _choose(engine, state, "vanta")
    assert state.variables["counter.ticks"] == 1
    assert "Klockan slår." in [s.text for s in result.segments]
    assert state.variables["counter.steg"] == 4  # after_turn ran once a turn


def test_once_holds_after_a_new_visit_and_after_saving_and_loading(engine, tmp_path, monkeypatch):
    state = _start(engine)
    for _ in range(4):
        _choose(engine, state, "vanta")
    _choose(engine, state, "ga")
    _choose(engine, state, "tillbaka")
    for _ in range(4):
        _choose(engine, state, "vanta")
    assert state.variables["counter.ticks"] == 11
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    saves.save_group(state, "gruppen", "skeleton")
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None
    engine.resume(loaded)
    _choose(engine, loaded, "ga")
    assert loaded.variables["counter.ticks"] == 11


def test_the_same_trigger_id_in_two_scenes_is_two_triggers(engine):
    state = _start(engine)
    for _ in range(4):
        _choose(engine, state, "vanta")
    _choose(engine, state, "ga")
    assert state.fired_triggers == [
        trigger_key("skeleton", "kvall1/start", "klocka"),
        trigger_key("skeleton", "kvall1/hallen", "klocka"),
    ]


def test_a_path_without_input_reaches_the_right_one_of_four_ends(engine):
    state = _start(engine)
    result = _choose(engine, state, "vaga")
    assert state.current_node_id == "slut_2"
    assert result.resolution is not None and result.resolution.node_id == "slut_2"


def test_the_key_starts_with_the_package():
    assert trigger_key("a", "kvall1/start", "t") != trigger_key("b", "kvall1/start", "t")


def test_a_once_trigger_whose_way_is_closed_fires_when_the_way_opens(tmp_path):
    table = Table(package(tmp_path, {
        "start": (
            "title: Porten\nactions:\n"
            "  - {id: vanta, label: Vänta, do: []}\n"
            "  - {id: oppna, label: Öppna, do: [{set: {flag.oppen: true}}]}\n"
            "triggers: [{id: in, when: 'scene.player_turns >= 1', once: true,"
            " do: [{goto: hall}]}]\n"
        ),
        "hall": "title: Hallen\nenter_when: flag.oppen\n",
    }, state="flags:\n  oppen: {type: bool, default: false}\n"))
    closed = table.choose("vanta")
    assert closed.blocked == ["hall"] and table.state.fired_triggers == []
    table.choose("oppna")
    assert table.state.current_node_id == "hall"
    assert table.state.fired_triggers == ["skeleton/kvall1/start#in"]


def _lines(result) -> list[str]:
    return [text for _, text in spoken(result)]


COUNT = "counters:\n  steg: {start: 0, min: 0, max: 99}\n"
WAIT = "actions: [{id: vanta, label: Vänta, do: []}]\n"


def test_a_line_before_a_triggers_goto_is_said_before_the_next_scenes_opening(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\n" + WAIT + (
            "triggers: [{id: slag, when: 'true', do: [{line: {cast: narrator, text: Klockan slår.}},"
            " {goto: hall}]}]\n"),
        "hall": (
            "title: Hallen\nopening: [{narrator: Ni står i hallen.}]\n"
            "on_enter: [{line: {cast: torga, text: Där är ni.}}]\n"
            "triggers: [{id: eko, when: 'true', do: [{line: {cast: narrator, text: Det ekar.}}]}]\n"),
    }))
    assert _lines(table.choose("vanta")) == [
        "Klockan slår.", "Ni står i hallen.", "Där är ni.", "Det ekar."]


def test_after_turn_and_the_triggers_are_read_in_the_scene_a_route_ends_in(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\nactions: [{id: ga, label: Gå, do: [{goto: mellan}]}]\n",
        "mellan": "title: Trappan\nopening: [{narrator: En trappa.}]\nroute: {goto: slutrum}\n",
        "slutrum": (
            "title: Rummet\nopening: [{narrator: Ett rum.}]\n"
            "triggers: [{id: in, when: 'true', do: [{add: {counter.framme: 1}}]}]\n"),
    }, state=COUNT + "  framme: {start: 0, min: 0, max: 9}\n"
        "hooks: {after_turn: [{if: \"scene.id == 'kvall1/slutrum'\","
        " then: [{add: {counter.steg: 1}}]}]}\n"))
    result = table.choose("ga")
    assert _lines(result) == ["En trappa.", "Ett rum."]
    assert result.path == ["mellan", "slutrum"]
    assert table.state.variables["counter.framme"] == 1
    assert table.state.variables["counter.steg"] == 1


def test_a_trigger_that_moves_on_follows_the_next_scenes_route(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\n" + WAIT
                 + "triggers: [{id: ut, when: 'true', do: [{goto: mellan}]}]\n",
        "mellan": "title: Trappan\nopening: [{narrator: En trappa.}]\nroute: {goto: slutrum}\n",
        "slutrum": "title: Rummet\nopening: [{narrator: Ett rum.}]\n",
    }))
    assert _lines(table.choose("vanta")) == ["En trappa.", "Ett rum."]
    assert table.state.current_node_id == "slutrum"


def test_a_trigger_that_moves_the_group_after_an_unmatched_line_gives_an_arrival(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\ntriggers: [{id: ut, when: 'true', do: [{goto: hall}]}]\n",
        "hall": "title: Hallen\n",
    }))
    table.say("hej på er")
    assert "[Ankomst]" in table.prompt and "Ingen handling har avgjorts" not in table.prompt


@pytest.mark.parametrize("hall, action, said", [
    ("arrival: written\non_enter: [{line: {cast: narrator, text: Det drar.}}]\n", "", ["Det drar."]),
    ("arrival: written\n", "{line: {cast: narrator, text: Dörren går igen.}}, ", ["Dörren går igen."]),
    ("arrival: written\n", "", None),
    ("on_enter: [{line: {cast: narrator, text: Det drar.}}]\n", "", None),
])
def test_a_written_arrival_adds_nothing_to_the_written_lines(tmp_path, hall, action, said):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\nactions: [{id: ga, label: Gå in, do: ["
                 f"{action}{{goto: hall}}]}}]\n",
        "hall": "title: Hallen\n" + hall,
    }))
    result = table.choose("ga")
    generated = [s for s in result.segments if s.source is SegmentSource.GENERATED]
    if said is None:
        assert generated, "with nothing written about the way in, the narrator tells it"
    else:
        assert not generated and _lines(result) == said


def test_a_scene_a_trigger_sends_back_from_tells_the_return(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\nactions: [{id: ga, label: Gå in i hallen, do: [{goto: hall}]}]\n",
        "hall": (
            "title: Hallen\nopening: [{narrator: En hall.}]\n"
            "triggers: [{id: ut, when: 'true', do: [{line: {cast: torga, text: Ut med er!}},"
            " {goto: start}]}]\n"),
    }))
    result = table.choose("ga")
    assert result.path == ["hall", "start"] and result.resolution.node_id == "start"
    assert _lines(result)[0] == "Ut med er!"
    assert result.segments[-1].node_id == "start"
    assert "Handling: Gå in i hallen" in table.prompt and "[Ankomst]" in table.prompt


def test_a_trigger_whose_way_is_closed_does_not_stop_the_ones_after_it(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\n" + WAIT + (
            "triggers:\n"
            "  - {id: stangd, when: 'true', do: [{goto: hall}]}\n"
            "  - {id: ocksa, when: 'true', do: [{goto: vind}]}\n"
            "  - {id: rakna, when: 'true', do: [{add: {counter.steg: 1}}]}\n"),
        "hall": "title: Hallen\nenter_when: 'false'\n",
        "vind": "title: Vinden\nenter_when: 'false'\n",
    }, state=COUNT))
    for _ in range(3):
        assert table.choose("vanta").blocked == ["hall", "vind"]
    assert table.state.variables["counter.steg"] == 3


def test_a_chain_of_triggers_past_the_limit_is_logged_and_journalled(tmp_path, caplog):
    triggers = "".join(
        f"  - {{id: t{n}, when: 'true', do: [{{add: {{counter.steg: 1}}}}]}}\n" for n in range(5))
    table = Table(package(tmp_path, {"start": f"title: Kajen\n{WAIT}triggers:\n{triggers}"},
                          state=COUNT, game="limits: {trigger_chain: 3}\n"))
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        result = table.choose("vanta")
    assert table.state.variables["counter.steg"] == 3
    chain = " -> ".join(f"skeleton/kvall1/start#t{n}" for n in range(4))
    assert [(e.kind, e.sentence) for e in result.guard_events] == [("trigger_chain", chain)]
    assert "Trigger chain stopped after 3 triggers" in caplog.text


def test_two_scenes_that_send_each_other_on_do_it_once_a_turn(tmp_path):
    def scene(title: str, to: str) -> str:
        return (f"title: {title}\n{WAIT}"
                f"triggers: [{{id: till, when: 'true', do: [{{goto: {to}}}]}}]\n")

    table = Table(package(tmp_path, {"start": scene("Kajen", "hall"), "hall": scene("Hall", "start")},
                          game="limits: {trigger_chain: 4}\n"))
    result = table.choose("vanta")
    assert result.path == ["hall", "start"]  # each trigger fires once a turn
    assert result.guard_events == []


def test_the_opening_of_a_scene_a_trigger_passed_through_is_read_when_the_group_stops(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\nactions: [{id: ga, label: Gå in, do: [{goto: hall}]}]\n",
        "hall": (
            "title: Hallen\nopening: [{narrator: En hall.}]\n"
            "actions: [{id: ut, label: Gå ut, do: [{goto: start}]}]\n"
            "triggers: [{id: ut, when: 'not flag.sett',"
            " do: [{set: {flag.sett: true}}, {goto: start}]}]\n"),
    }, state="flags:\n  sett: {type: bool, default: false}\n"))
    passed = table.choose("ga")
    assert passed.path == ["hall", "start"] and "En hall." not in _lines(passed)
    place = table.state.world.locations["hall"]
    assert place.visited and place.visit_count == 1  # what conditions read counts it
    assert _lines(table.choose("ga")) == ["En hall."]
    assert place.visit_count == 2
    table.choose("ut")
    assert "En hall." not in _lines(table.choose("ga"))  # and it is read once
