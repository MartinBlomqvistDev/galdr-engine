"""Model clients: usage on streams and bounded calls, without a network."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.runtime.profiles import load_profile
from galdr.services.azure_service import AzureOpenAIService
from galdr.services.interfaces import LLMUsage
from galdr.services.mock_service import MockAIService
from galdr.services.openai_service import OpenAIService


def _event(content: str | None = None, usage: tuple[int, int] | None = None) -> Any:
    choices = [SimpleNamespace(delta=SimpleNamespace(content=content))] if content else []
    u = SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None
    return SimpleNamespace(choices=choices, usage=u)


class _FakeCompletions:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any):
        self.kwargs = kwargs

        async def events():
            yield _event("The hatch ")
            yield _event("opens.")
            yield _event(usage=(120, 7))

        return events()


def _stream(service) -> list:
    async def run() -> list:
        return [item async for item in service.generate_text_stream([{"role": "user", "content": "x"}])]
    return asyncio.run(run())


_LIMITS = {"timeout": 30.0, "max_retries": 1, "temperature": 0.8, "max_tokens": 250}


def test_azure_stream_asks_for_usage_and_yields_it_last():
    service = AzureOpenAIService(api_key="k", endpoint="https://example.invalid", deployment="d",
                                 api_version="2025-01-01-preview", **_LIMITS)
    completions = _FakeCompletions()
    service._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    items = _stream(service)
    assert completions.kwargs["stream_options"] == {"include_usage": True}
    assert items == ["The hatch ", "opens.", LLMUsage(prompt_tokens=120, completion_tokens=7)]


def test_openai_stream_asks_for_usage_and_yields_it_last():
    service = OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)
    completions = _FakeCompletions()
    service._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    assert _stream(service)[-1] == LLMUsage(prompt_tokens=120, completion_tokens=7)
    assert completions.kwargs["stream_options"] == {"include_usage": True}


def test_clients_have_a_timeout_and_few_retries():
    for name in ("azure", "eu"):
        for role in (load_profile(name).roles.narrate, load_profile(name).roles.intent):
            assert role is not None
            assert (role.timeout_seconds, role.max_retries) == (30.0, 1)
    limits = {**_LIMITS, "timeout": 12.0, "max_retries": 0}
    azure = AzureOpenAIService(api_key="k", endpoint="https://example.invalid", deployment="d",
                               api_version="2025-01-01-preview", **limits)
    openai = OpenAIService(api_key="sk-test", model="gpt-4o", **limits)
    for client in (azure._client, openai._client):
        assert client.timeout == 12.0
        assert client.max_retries == 0


class _UsageLLM(MockAIService):
    async def generate_text_stream(self, messages, **kwargs):
        yield "Dust settles. "
        yield "Nothing else."
        yield LLMUsage(prompt_tokens=300, completion_tokens=5)


def test_a_turn_reports_model_tokens_and_speech_characters():
    scenario = Scenario.model_validate({
        "id": "u", "title": "U", "description": "d", "start_node": "a",
        "nodes": {"a": {"id": "a", "title": "A", "description": "d",
                        "actions": [{"id": "wait", "label": "Wait"}]}},
    })
    llm = _UsageLLM()
    engine = GaldrEngine(scenario, llm, llm)
    state = engine.create_session(rng_seed=1)
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("wait")))
    assert result.text == "Dust settles. Nothing else."
    assert result.usage.llm_calls == 1
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (300, 5)
    assert result.usage.tts_characters == len("Dust settles. Nothing else.")
