"""The Anthropic adapter and its Vertex AI client, on fake clients and without the SDK."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from galdr.config import Settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.pkg.loader import PackageError
from galdr.runtime.profiles import PROFILE_ROOT, load_profile
from galdr.runtime.providers import MissingKeyError, SilentTTS, build_services
from galdr.services.anthropic_service import AnthropicService, MissingPackageError
from galdr.services.interfaces import LLMStop, LLMUsage, ModelRefusal, StopReason

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "anthropic_messages.json").read_text(encoding="utf-8")
)
MESSAGES = [
    {"role": "system", "content": "You narrate the ship."},
    {"role": "user", "content": "Earlier line."},
    {"role": "assistant", "content": "Earlier answer."},
    {"role": "user", "content": "I wait."},
]
SAMPLING_PARAMETERS = ("temperature", "top_p", "top_k")


def _namespace(value: Any) -> Any:
    """A JSON value as the SDK's objects: attributes instead of keys."""
    if isinstance(value, dict):
        return SimpleNamespace(**{key: _namespace(item) for key, item in value.items()})
    if isinstance(value, list):
        return [_namespace(item) for item in value]
    return value


class FakeMessages:
    """``client.messages``: records each call and replays a recorded response."""

    def __init__(self, stream: str = "stream") -> None:
        self.calls: list[dict[str, Any]] = []
        self.stream = stream

    async def create(self, **params: Any) -> Any:
        self.calls.append(params)
        if not params.get("stream"):
            return _namespace(RECORDED["message"])
        events = [_namespace(event) for event in RECORDED[self.stream]]

        async def replay():
            for event in events:
                yield event

        return replay()


def _service(model: str = "claude-haiku-5-5", stream: str = "stream") -> AnthropicService:
    client = SimpleNamespace(messages=FakeMessages(stream))
    return AnthropicService(model, max_tokens=250, timeout=30, max_retries=1, client=client)


def _drain(service: AnthropicService, **kwargs: Any) -> list:
    async def run() -> list:
        return [item async for item in service.generate_text_stream(MESSAGES, **kwargs)]
    return asyncio.run(run())


def _calls(service: AnthropicService) -> list[dict[str, Any]]:
    return service._client.messages.calls


def test_the_anthropic_adapter_never_sends_temperature():
    service = _service()
    items = _drain(service, max_tokens=120, temperature=0.8, top_p=0.9)
    answer = asyncio.run(service.generate_text(MESSAGES, temperature=0))
    assert answer == '{"action_id": "wait"}'
    assert items[:2] == ["The hatch ", "opens. The corridor beyond"]
    for params in _calls(service):
        assert not set(SAMPLING_PARAMETERS) & set(params)
    assert _calls(service)[0]["max_tokens"] == 120
    assert _calls(service)[1]["max_tokens"] == 250


def test_the_system_text_goes_to_the_top_level_field_with_cache_breakpoints():
    service = _service()
    asyncio.run(service.generate_text(MESSAGES))
    params = _calls(service)[0]
    assert params["system"] == [{
        "type": "text", "text": "You narrate the ship.", "cache_control": {"type": "ephemeral"},
    }]
    assert [m["role"] for m in params["messages"]] == ["user", "assistant", "user"]
    assert params["messages"][-1]["content"] == [{
        "type": "text", "text": "I wait.", "cache_control": {"type": "ephemeral"},
    }]
    assert "cache_control" not in params["messages"][0]["content"][0]


@pytest.mark.parametrize(("model", "thinking"), [
    ("claude-haiku-5-5", {"type": "disabled"}),
    ("claude-sonnet-5-5", {"type": "between_tools"}),
    ("claude-opus-5-5", None),
])
def test_thinking_is_set_by_model(model, thinking):
    service = _service(model)
    asyncio.run(service.generate_text(MESSAGES))
    assert _calls(service)[0].get("thinking") == thinking


def test_a_model_without_a_known_thinking_setting_stops_the_start():
    with pytest.raises(ValueError, match="no thinking setting is known for the Claude model"):
        _service("claude-unknown-1")


def test_a_response_schema_becomes_output_config_format():
    schema = {"type": "object", "properties": {"action_id": {"type": "string"}},
              "required": ["action_id"], "additionalProperties": False}
    service = _service()
    asyncio.run(service.generate_text(MESSAGES, response_schema=schema))
    assert _calls(service)[0]["output_config"] == {
        "format": {"type": "json_schema", "schema": schema}
    }
    asyncio.run(service.generate_text(MESSAGES))
    assert "output_config" not in _calls(service)[1]


def test_the_stream_reports_usage_with_the_cache_and_why_it_stopped():
    items = _drain(_service())
    assert items[-2] == LLMUsage(
        prompt_tokens=952, completion_tokens=9, cache_read_tokens=900, cache_write_tokens=40,
    )
    assert items[-1] == LLMStop(reason=StopReason.MAX_TOKENS, raw="max_tokens")


def test_a_refusal_is_reported_on_the_stream_and_raised_for_a_whole_answer():
    items = _drain(_service(stream="refusal_stream"))
    assert items[-1] == LLMStop(reason=StopReason.REFUSAL, raw="refusal", detail="cyber")
    service = _service()
    refused = dict(RECORDED["message"], stop_reason="refusal",
                   stop_details={"type": "refusal", "category": "bio", "explanation": "x"})

    async def create(**params: Any) -> Any:
        return _namespace(refused)

    service._client.messages.create = create
    with pytest.raises(ModelRefusal, match="bio"):
        asyncio.run(service.generate_text(MESSAGES))


def test_a_prefilled_answer_or_a_late_system_message_is_refused():
    service = _service()
    with pytest.raises(ValueError, match="no prefilled answer"):
        asyncio.run(service.generate_text(MESSAGES[:3]))
    late = [*MESSAGES, {"role": "system", "content": "Later."}, {"role": "user", "content": "x"}]
    with pytest.raises(ValueError, match="system text first"):
        asyncio.run(service.generate_text(late))


def test_a_sentence_the_token_cap_cut_on_claude_is_not_spoken():
    scenario = Scenario.model_validate({
        "id": "c", "title": "C", "description": "d", "start_node": "a",
        "fallback_line": "The signal breaks up for a moment.",
        "nodes": {"a": {"id": "a", "title": "A", "description": "d",
                        "actions": [{"id": "wait", "label": "Wait"}]}},
    })
    service = _service()
    engine = GaldrEngine(scenario, service, SilentTTS())
    state = engine.create_session(rng_seed=1)
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("wait")))
    assert result.text == "The hatch opens."
    assert [(e.kind, e.sentence) for e in result.guard_events] == [
        ("token_cap", "The corridor beyond")
    ]
    assert result.usage.prompt_tokens == 952
    assert "system" in _calls(service)[0]


# ---------------------------------------------------------------------------
# Profiles and the factory
# ---------------------------------------------------------------------------

def _profile(tmp_path: Path, residency: str = "any", region: str | None = None,
             temperature: str = "") -> Path:
    text = (PROFILE_ROOT / "mock.yaml").read_text(encoding="utf-8")
    role = (
        "  narrate:\n    provider: anthropic\n    model: claude-haiku-5-5\n"
        + (f"    region: {region}\n" if region else "")
        + f"    sampling:\n{temperature}      max_tokens: 250\n"
        "    timeout_seconds: 30\n    max_retries: 1\n"
    )
    text = text.replace("  narrate:\n    provider: mock\n", role)
    text = text.replace("residency: any", f"residency: {residency}")
    text = text.replace(
        "  models: {}",
        "  models:\n    claude-haiku-5-5: {input: 0.10, cached_input: 0.01, output: 0.50}",
    )
    path = tmp_path / "claude.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class _FakeClient:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.messages = FakeMessages()


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """An ``anthropic`` module with the two async clients, recording how they were built."""
    module = ModuleType("anthropic")
    module.AsyncAnthropic = type("AsyncAnthropic", (_FakeClient,), {})
    module.AsyncAnthropicVertex = type("AsyncAnthropicVertex", (_FakeClient,), {})
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


def test_profile_eu_selects_the_vertex_client(tmp_path, fake_sdk):
    profile = load_profile(_profile(tmp_path, residency="eu", region="eu"))
    keys = Settings(_env_file=None, anthropic_vertex_project_id="galdr-test")
    narrate = build_services(profile, keys).narrate
    assert isinstance(narrate, AnthropicService)
    client = narrate._client
    assert type(client).__name__ == "AsyncAnthropicVertex"
    assert client.kwargs == {
        "project_id": "galdr-test", "region": "eu", "timeout": 30.0, "max_retries": 1,
    }


def test_without_a_region_claude_runs_on_anthropics_api_with_its_key(tmp_path, fake_sdk):
    profile = load_profile(_profile(tmp_path))
    with pytest.raises(MissingKeyError, match="ANTHROPIC_API_KEY"):
        build_services(profile, Settings(_env_file=None))
    narrate = build_services(profile, Settings(_env_file=None, anthropic_api_key="a")).narrate
    assert type(narrate._client).__name__ == "AsyncAnthropic"
    assert narrate._client.kwargs["api_key"] == "a"
    vertex = load_profile(_profile(tmp_path, region="eu"))
    with pytest.raises(MissingKeyError, match="ANTHROPIC_VERTEX_PROJECT_ID"):
        build_services(vertex, Settings(_env_file=None))


def test_the_claude_profile_builds_sonnet_haiku_and_azure_speech(fake_sdk):
    keys = Settings(_env_file=None, anthropic_api_key="a", azure_speech_key="s")
    services = build_services(load_profile("claude"), keys, stt_language="sv-SE")
    assert (services.narrate.model, services.intent.model) == ("claude-sonnet-5-5", "claude-haiku-5-5")
    assert not isinstance(services.tts, SilentTTS)
    assert (services.stt._region, services.stt._language) == ("swedencentral", "sv-SE")
    assert services.engine_options()["intent_min_confidence"] == 0.85
    lean = build_services(load_profile("claude_lean"), keys, stt_language="sv-SE")
    assert (lean.narrate.model, lean.intent.model) == ("claude-haiku-5-5", "claude-haiku-5-5")
    assert not isinstance(lean.tts, SilentTTS) and lean.stt is not None


def test_residency_eu_needs_claude_on_vertex_in_eu(tmp_path):
    for region in (None, "us"):
        with pytest.raises(PackageError, match="residency eu needs region: eu"):
            load_profile(_profile(tmp_path, residency="eu", region=region))


def test_an_anthropic_role_takes_no_temperature_and_a_known_region(tmp_path):
    with pytest.raises(PackageError, match="take no sampling parameters"):
        load_profile(_profile(tmp_path, temperature="      temperature: 0.8\n"))
    with pytest.raises(PackageError, match="not one Claude runs in"):
        load_profile(_profile(tmp_path, region="europe-west4"))
    with pytest.raises(PackageError, match="no sampling.reasoning_effort"):
        load_profile(_profile(tmp_path, temperature="      reasoning_effort: low\n"))


def test_a_missing_sdk_stops_with_the_package_name(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)
    profile = load_profile(_profile(tmp_path))
    with pytest.raises(MissingPackageError, match="'anthropic'"):
        build_services(profile, Settings(_env_file=None, anthropic_api_key="a"))
