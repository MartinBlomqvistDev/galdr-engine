"""The rules of a turn as the engine applies them, on small hand-built scenarios."""

from __future__ import annotations

import asyncio

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.services.mock_service import MockAIService


def _gate_scenario() -> Scenario:
    """A door whose far side needs a key flag; opening it costs HP and sets a flag."""
    return Scenario.model_validate({
        "id": "gate",
        "title": "Gate",
        "description": "Entry conditions on the far side of a door.",
        "start_node": "hall",
        "nodes": {
            "hall": {
                "id": "hall",
                "title": "Hall",
                "description": "d",
                "actions": [{
                    "id": "open_the_door",
                    "label": "Open the door",
                    "target_node": "vault",
                    "consequences": [
                        {"type": "modify_hp", "amount": -3},
                        {"type": "set_flag", "key": "door_tried", "value": True},
                    ],
                }],
            },
            "vault": {
                "id": "vault",
                "title": "Vault",
                "description": "d",
                "entry_conditions": [{"type": "flag", "key": "has_key", "value": True}],
            },
        },
    })


def _engine(scenario: Scenario) -> tuple[GaldrEngine, MockAIService]:
    ai = MockAIService()
    return GaldrEngine(scenario, ai, ai), ai


def test_blocked_transition_applies_no_consequences_and_is_logged(caplog):
    engine, _ = _engine(_gate_scenario())
    state = engine.create_session(rng_seed=1)
    with caplog.at_level("WARNING", logger="galdr.core.engine"):
        response = asyncio.run(engine.process_input(state.session_id, "open_the_door"))
    assert state.current_node_id == "hall"
    assert state.character.hp == 20
    assert state.narrative_flags.get_flag("door_tried") is None
    assert response.state_changes == []
    assert "Transition blocked: action open_the_door in hall cannot enter vault" in caplog.text


def test_open_transition_applies_the_consequences():
    engine, _ = _engine(_gate_scenario())
    state = engine.create_session(rng_seed=1)
    state.narrative_flags.set_flag("has_key", True)
    asyncio.run(engine.process_input(state.session_id, "open_the_door"))
    assert state.current_node_id == "vault"
    assert state.character.hp == 17
    assert state.narrative_flags.get_flag("door_tried") is True


def _loop_scenario() -> Scenario:
    """A room with a wait action that stays, and a door that opens after two turns."""
    return Scenario.model_validate({
        "id": "loop",
        "title": "Loop",
        "description": "Turn counting.",
        "start_node": "room",
        "nodes": {
            "room": {
                "id": "room",
                "title": "Room",
                "description": "d",
                "actions": [
                    {"id": "wait", "label": "Wait", "target_node": "room"},
                    {
                        "id": "leave",
                        "label": "Leave",
                        "target_node": "yard",
                        "conditions": [{"type": "turn", "min": 2, "max": 3}],
                    },
                ],
            },
            "yard": {
                "id": "yard",
                "title": "Yard",
                "description": "d",
                "actions": [{"id": "rest", "label": "Rest", "target_node": "yard"}],
            },
        },
    })


def test_one_exchange_is_one_player_turn():
    engine, _ = _engine(_loop_scenario())
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_input(state.session_id, "wait"))
    assert len(state.dialog_history) == 2
    assert state.player_turns == 1
    assert state.turns_in_node == 1


def test_turns_in_node_start_again_in_a_new_node():
    engine, _ = _engine(_loop_scenario())
    state = engine.create_session(rng_seed=1)
    for _ in range(2):
        asyncio.run(engine.process_input(state.session_id, "wait"))
    asyncio.run(engine.process_input(state.session_id, "leave"))
    assert state.current_node_id == "yard"
    assert state.player_turns == 3
    assert state.turns_in_node == 0


def test_turn_condition_reads_turns_in_the_node_with_min_and_max():
    scenario = _loop_scenario()
    room = scenario.nodes["room"]
    engine, _ = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    seen: list[bool] = []
    for turns in range(5):
        state.turns_in_node = turns
        seen.append("leave" in [a.id for a in room.get_available_actions(state)])
    assert seen == [False, False, True, True, False]
