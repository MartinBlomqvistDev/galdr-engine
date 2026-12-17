"""Model clients: usage and stop reasons on streams and bounded calls, without a network."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.runtime.profiles import load_profile
from galdr.services.azure_service import AzureOpenAIService
from galdr.services.interfaces import LLMStop, LLMUsage, ModelRefusal, StopReason
from galdr.services.mock_service import MockAIService
from galdr.services.openai_service import OpenAIService


def _event(
    content: str | None = None,
    usage: tuple[int, int] | None = None,
    finish: str | None = None,
) -> Any:
    choices = (
        [SimpleNamespace(delta=SimpleNamespace(content=content), finish_reason=finish)]
        if content is not None or finish is not None else []
    )
    u = SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None
    return SimpleNamespace(choices=choices, usage=u)


class _FakeCompletions:
    """Chat completions in the shape OpenAI documents: the finish reason on
    the last choice, then a chunk without choices that carries the usage."""

    def __init__(self, finish: str = "stop") -> None:
        self.kwargs: dict[str, Any] = {}
        self.finish = finish

    async def create(self, **kwargs: Any):
        self.kwargs = kwargs
        if not kwargs.get("stream"):
            message = SimpleNamespace(content='{"action_id": "wait"}')
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message, finish_reason=self.finish)],
                usage=SimpleNamespace(prompt_tokens=40, completion_tokens=6),
            )

        async def events():
            yield _event("The hatch ")
            yield _event("opens.")
            yield _event("", finish=self.finish)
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
    assert items == [
        "The hatch ", "opens.", LLMUsage(prompt_tokens=120, completion_tokens=7),
        LLMStop(reason=StopReason.END, raw="stop"),
    ]


def test_openai_stream_asks_for_usage_and_yields_it_last():
    service = OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)
    completions = _FakeCompletions()
    service._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    assert _stream(service)[-2] == LLMUsage(prompt_tokens=120, completion_tokens=7)
    assert completions.kwargs["stream_options"] == {"include_usage": True}


def _azure() -> AzureOpenAIService:
    return AzureOpenAIService(api_key="k", endpoint="https://example.invalid", deployment="d",
                              api_version="2025-01-01-preview", **_LIMITS)


@pytest.mark.parametrize("finish,reason", [
    ("stop", StopReason.END),
    ("length", StopReason.MAX_TOKENS),
    ("content_filter", StopReason.REFUSAL),
    ("tool_calls", StopReason.OTHER),
])
def test_the_chat_adapters_report_why_the_stream_stopped(finish, reason):
    for service in (_azure(), OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)):
        service._client = SimpleNamespace(
            chat=SimpleNamespace(completions=_FakeCompletions(finish))
        )
        assert _stream(service)[-1] == LLMStop(reason=reason, raw=finish)


def test_a_filtered_whole_answer_raises_a_refusal():
    service = _azure()
    service._client = SimpleNamespace(
        chat=SimpleNamespace(completions=_FakeCompletions("content_filter"))
    )
    with pytest.raises(ModelRefusal):
        asyncio.run(service.generate_text([{"role": "user", "content": "x"}]))


def test_a_refusal_in_the_message_is_a_refusal_on_both_paths():
    refused = SimpleNamespace(content=None, refusal="I can't help with that.")

    class Refusing(_FakeCompletions):
        async def create(self, **kwargs: Any):
            if not kwargs.get("stream"):
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=refused, finish_reason="stop")], usage=None
                )

            async def events():
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content=None, refusal="I can't help."),
                    finish_reason=None)], usage=None)
                yield _event("", finish="stop")

            return events()

    for service in (_azure(), OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)):
        service._client = SimpleNamespace(chat=SimpleNamespace(completions=Refusing()))
        with pytest.raises(ModelRefusal) as raised:
            asyncio.run(service.generate_text([{"role": "user", "content": "x"}]))
        assert raised.value.stop.detail == "I can't help with that."
        assert _stream(service)[-1] == LLMStop(
            reason=StopReason.REFUSAL, raw="refusal", detail="I can't help."
        )


def test_the_chat_adapters_translate_a_response_schema_to_structured_output():
    schema = {"type": "object", "properties": {"action_id": {"type": "string"}},
              "required": ["action_id"], "additionalProperties": False}
    for service in (_azure(), OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)):
        completions = _FakeCompletions()
        service._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        answer = asyncio.run(service.generate_text(
            [{"role": "user", "content": "x"}], response_schema=schema
        ))
        assert answer == '{"action_id": "wait"}'
        assert completions.kwargs["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": schema, "strict": True},
        }
        asyncio.run(service.generate_text([{"role": "user", "content": "x"}]))
        assert "response_format" not in completions.kwargs


def test_the_mock_reports_the_stop_its_reply_was_written_with():
    mock = MockAIService(replies=["Dust settles."])
    mock.mock_reply("The door swings", StopReason.MAX_TOKENS)
    assert _stream(mock) == ["Dust ", "settles.", LLMStop(reason=StopReason.END, raw="end")]
    assert _stream(mock) == [
        "The ", "door ", "swings", LLMStop(reason=StopReason.MAX_TOKENS, raw="max_tokens"),
    ]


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


def test_the_openai_adapter_has_no_speech_synthesis():
    service = OpenAIService(api_key="sk-test", model="gpt-4o", **_LIMITS)
    assert not hasattr(service, "synthesize")
