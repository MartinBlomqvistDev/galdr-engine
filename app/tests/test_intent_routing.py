"""How the engine routes player input to the intent model and the word matcher."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

import galdr.core.engine as engine_module
from galdr.config import settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.services.mock_service import MockAIService

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "calloused_prologue.json"


class ScriptedLLM(MockAIService):
    """Mock that answers from a queue and records every call."""

    def __init__(self, answers: list[str | Exception] | None = None) -> None:
        super().__init__()
        self.answers = list(answers or [])
        self.calls: list[list[dict[str, str]]] = []

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self.calls.append(messages)
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return self.next_response


def _engine_in_the_dark(intent: ScriptedLLM | None = None, seed: int = 3):
    scenario = Scenario.load_from_file(SCENARIO_PATH)
    narrator = ScriptedLLM()
    engine = GaldrEngine(scenario, narrator, narrator, intent_llm=intent)
    state = engine.create_session(rng_seed=seed)
    state.current_node_id = "the_dark"
    return engine, state, narrator


def test_engine_does_not_read_settings():
    assert not hasattr(engine_module, "settings")


@pytest.mark.parametrize("with_keys", [False, True])
def test_result_is_the_same_with_and_without_env_keys(monkeypatch, with_keys):
    if with_keys:
        monkeypatch.setattr(settings, "openai_api_key", "sk-test")
        monkeypatch.setattr(settings, "azure_openai_api_key", "key")
        monkeypatch.setattr(settings, "azure_openai_endpoint", "https://example.invalid")
    engine, state, narrator = _engine_in_the_dark()
    response = asyncio.run(engine.process_input(state.session_id, "charge_at_it"))
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "strength"
    assert len(narrator.calls) == 1
    assert narrator.calls[0][0]["role"] == "system"


def test_injected_intent_model_is_asked_and_its_answer_used():
    intent = ScriptedLLM(["go_still"])
    engine, state, narrator = _engine_in_the_dark(intent)
    response = asyncio.run(engine.process_input(state.session_id, "I freeze and listen"))
    assert len(intent.calls) == 1
    assert "I freeze and listen" in intent.calls[0][0]["content"]
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "wisdom"
    assert len(narrator.calls) == 1
