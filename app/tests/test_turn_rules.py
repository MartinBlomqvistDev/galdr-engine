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
