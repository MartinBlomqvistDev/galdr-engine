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
from galdr.pkg.lang import load_lang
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
    assert narrator.requests
    assert narrator.requests[0][0]["role"] == "system"


def test_injected_intent_model_is_asked_and_its_answer_used():
    intent = ScriptedLLM(["go_still"])
    engine, state, narrator = _engine_in_the_dark(intent)
    response = asyncio.run(engine.process_input(state.session_id, "I freeze and listen"))
    assert len(intent.calls) == 1
    assert "I freeze and listen" in intent.calls[0][0]["content"]
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "wisdom"
    assert len(narrator.requests) == 1


def test_intent_none_gives_no_action_and_no_roll():
    intent = ScriptedLLM(["none"])
    engine, state, narrator = _engine_in_the_dark(intent)
    counters = {"dialog_history", "updated_at", "player_turns", "turns_in_node"}
    before = state.model_dump(exclude=counters)
    response = asyncio.run(engine.process_input(state.session_id, "where am I"))
    assert response.dice_result is None
    assert response.state_changes == []
    assert state.current_node_id == "the_dark"
    assert state.model_dump(exclude=counters) == before


def test_intent_none_also_holds_on_the_streaming_path():
    intent = ScriptedLLM(["None."])
    engine, state, _ = _engine_in_the_dark(intent)
    partial, stream = asyncio.run(engine.process_input_stream(state.session_id, "what is this place"))
    asyncio.run(stream.aclose())
    assert partial.dice_result is None
    assert state.current_node_id == "the_dark"


@pytest.mark.parametrize(
    "answer", ["go_still", "`go_still`", "go_still.", "'go_still'", " GO_STILL\n", "**go_still**"]
)
def test_intent_answer_is_normalized_before_comparison(answer):
    intent = ScriptedLLM([answer])
    engine, state, _ = _engine_in_the_dark(intent)
    response = asyncio.run(engine.process_input(state.session_id, "I freeze"))
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "wisdom"


def test_intent_error_falls_back_to_the_word_matcher():
    intent = ScriptedLLM([RuntimeError("model down")])
    engine, state, _ = _engine_in_the_dark(intent)
    response = asyncio.run(engine.process_input(state.session_id, "charge_at_it"))
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "strength"


def test_unknown_intent_answer_counts_as_error_and_falls_back(caplog):
    intent = ScriptedLLM(["the third one"])
    engine, state, _ = _engine_in_the_dark(intent)
    with caplog.at_level("WARNING", logger="galdr.core.engine"):
        response = asyncio.run(engine.process_input(state.session_id, "charge_at_it"))
    assert response.dice_result is not None
    assert response.dice_result.ability.value == "strength"
    assert "names no available action" in caplog.text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("`slip_through`", "slip_through"), ("None.", "none"), ('"none"', "none"), ("  x_y!  ", "x_y")],
)
def test_normalize_intent_answer(raw, expected):
    assert engine_module.normalize_intent_answer(raw) == expected


@pytest.mark.parametrize("line", ["where am I", "what is this place", "I", "no"])
def test_free_questions_roll_nothing_without_an_intent_model(line):
    engine, state, _ = _engine_in_the_dark()
    response = asyncio.run(engine.process_input(state.session_id, line))
    assert response.dice_result is None
    assert state.current_node_id == "the_dark"


def _old_intent_prompt(player_input: str, available) -> str:
    """The intent prompt as the engine wrote it in code, before the language package."""
    action_descriptions = "\n".join(
        f"- ID: {a.id} | Label: {a.label} | Description: {a.description}" for a in available
    )
    return (
        f"The player said: \"{player_input}\"\n\n"
        f"Available actions:\n{action_descriptions}\n\n"
        f"Which action best matches the player's intent? "
        f"Consider synonyms and creative phrasings (e.g. 'headbutt' matches 'charge at it'). "
        f"Reply with ONLY the action ID, or 'none' if nothing matches.\n"
        f"Answer:"
    )


def test_the_intent_prompt_comes_from_the_language_package():
    intent = ScriptedLLM(["none"])
    engine, state, _ = _engine_in_the_dark(intent)
    asyncio.run(engine.process_input(state.session_id, "I headbutt it"))
    available = engine.scenario.nodes["the_dark"].get_available_actions(state)
    assert intent.calls[0] == [
        {"role": "user", "content": _old_intent_prompt("I headbutt it", available)}
    ]

    swedish = ScriptedLLM(["none"])
    engine, state, _ = _engine_in_the_dark(swedish)
    engine.lang = load_lang("sv-SE")
    asyncio.run(engine.process_input(state.session_id, "jag skallar den"))
    prompt = swedish.calls[0][0]["content"]
    assert 'Spelaren säger: "jag skallar den"' in prompt
    assert "Möjliga handlingar:" in prompt and "- id: charge_at_it | Etikett:" in prompt
    assert "Available actions" not in prompt and "headbutt" not in prompt
