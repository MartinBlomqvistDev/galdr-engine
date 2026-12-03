"""Strict scenario loading: unknown fields stop the load and name the field."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from galdr.core.nodes import Scenario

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
