"""Strict scenario loading: unknown fields stop the load and name the field."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "calloused_prologue.json"


def _data() -> dict:
    return json.loads(SCENARIO_PATH.read_text(encoding="utf-8-sig"))


def _load_error(data: dict) -> str:
    with pytest.raises(ValidationError) as excinfo:
        Scenario.model_validate(data)
    return str(excinfo.value)


def test_calloused_loads_strictly():
    scenario = Scenario.model_validate(_data())
    assert scenario.id == "calloused_prologue"


def test_misspelled_action_field_names_node_and_field():
    data = _data()
    action = data["nodes"]["the_dark"]["actions"][0]
    action["targt_node"] = action.pop("target_node")
    message = _load_error(data)
    assert "nodes.the_dark.actions.0.targt_node" in message
    assert "Extra inputs are not permitted" in message


@pytest.mark.parametrize(
    "path",
    [
        ("start_nod",),
        ("nodes", "the_dark", "opening_txt"),
        ("nodes", "the_dark", "voice", "emotoin"),
        ("nodes", "the_dark", "biome", "ambient_tag"),
        ("nodes", "the_fall", "on_enter", 0, "amout"),
        ("nodes", "the_dark", "actions", 0, "consequences_typo"),
    ],
)
def test_unknown_field_anywhere_stops_the_load(path):
    data = copy.deepcopy(_data())
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = "x"
    message = _load_error(data)
    assert ".".join(str(p) for p in path) in message


def test_unknown_condition_field_stops_the_load():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["conditions"] = [
        {"type": "flag", "kye": "met", "value": True}
    ]
    assert "nodes.the_dark.actions.0.conditions.0.kye" in _load_error(data)


# ---------------------------------------------------------------------------
# References between nodes
# ---------------------------------------------------------------------------

def test_dangling_target_names_node_action_and_field():
    data = _data()
    data["nodes"]["the_dark"]["actions"][2]["target_node"] = "nowhere"
    message = _load_error(data)
    assert "node 'the_dark', action 'charge_at_it', field target_node: unknown node 'nowhere'" in message


def test_dangling_failure_node_stops_the_load():
    data = _data()
    data["nodes"]["the_dark"]["actions"][2]["failure_node"] = "dark_wonded"
    assert "field failure_node: unknown node 'dark_wonded'" in _load_error(data)


def test_dangling_auto_next_stops_the_load():
    data = _data()
    data["nodes"]["the_fall"]["auto_next"] = "facility_scna"
    assert "node 'the_fall', field auto_next: unknown node 'facility_scna'" in _load_error(data)


def test_unknown_start_and_end_nodes_stop_the_load():
    data = _data()
    data["start_node"] = "crater"
    data["end_nodes"] = ["prologue_end"]
    message = _load_error(data)
    assert "start_node: unknown node 'crater'" in message
    assert "end_nodes: unknown node 'prologue_end'" in message


def test_node_key_must_be_its_id():
    data = _data()
    data["nodes"]["the_dark"]["id"] = "dark"
    assert "node 'the_dark', field id: 'dark' does not match its key" in _load_error(data)


def test_node_cannot_have_both_actions_and_auto_next():
    data = _data()
    data["nodes"]["the_dark"]["auto_next"] = "cryo_room"
    assert "node 'the_dark': has both actions and auto_next" in _load_error(data)


def test_every_broken_reference_is_listed():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["target_node"] = "a"
    data["nodes"]["cryo_room"]["actions"][0]["target_node"] = "b"
    message = _load_error(data)
    assert "unknown node 'a'" in message
    assert "unknown node 'b'" in message


def test_empty_target_means_stay():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["target_node"] = ""
    data["nodes"]["the_dark"]["actions"][0]["failure_node"] = ""
    Scenario.model_validate(data)


# ---------------------------------------------------------------------------
# Ability names
# ---------------------------------------------------------------------------

def test_misspelled_ability_in_condition_stops_the_load():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["conditions"] = [
        {"type": "stat", "ability": "wisdon", "min": 12}
    ]
    assert "nodes.the_dark.actions.0.conditions.0.ability" in _load_error(data)


def test_stat_condition_without_ability_stops_the_load():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["conditions"] = [{"type": "stat", "min": 12}]
    assert "a condition of type 'stat' needs an ability" in _load_error(data)


def test_misspelled_stat_weight_stops_the_load():
    data = _data()
    data["nodes"]["the_dark"]["actions"][0]["stat_weights"] = {"dexterty": 1.0}
    assert "nodes.the_dark.actions.0.stat_weights.dexterty" in _load_error(data)


def test_stat_weights_accumulate_under_plain_ability_names():
    import asyncio

    from galdr.core.engine import GaldrEngine
    from galdr.services.mock_service import MockAIService

    scenario = Scenario.model_validate(_data())
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=1)
    state.current_node_id = "the_dark"
    asyncio.run(engine.process_turn(state.session_id, InputEvent.say("go_still")))
    accumulator = state.pc().stat_accumulator
    assert accumulator
    assert all(type(key) is str for key in accumulator)


# ---------------------------------------------------------------------------
# Removed calibration
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field", ["calibration_enabled", "calibration_node"])
def test_calibration_fields_are_unknown_now(field):
    data = _data()
    data[field] = None
    assert field in _load_error(data)


def test_db_package_is_gone():
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("galdr.db")


def test_calibration_module_is_gone():
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("galdr.core.calibration")
