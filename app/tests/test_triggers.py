"""Triggers after a turn, `once` for the whole save, hooks and a path chosen without input (step 7.4)."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.services.mock_service import MockAIService
from galdr.story.triggers import trigger_key

from tests.small_game import Table, package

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
    engine.sessions[loaded.session_id] = loaded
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
