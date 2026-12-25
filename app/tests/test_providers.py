"""build_services: the one factory, from a runtime profile, without a network."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from galdr.config import Settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.runtime.profiles import PROFILE_ROOT, load_profile
from galdr.runtime.providers import MissingKeyError, SilentTTS, build_services, turn_options
from galdr.services.azure_service import (
    AzureOpenAIService,
    AzureSpeechSTTService,
    AzureSpeechTTSService,
)
from galdr.services.interfaces import SynthesisError, VoiceParams
from galdr.services.mock_service import MockAIService
from galdr.services.openai_service import OpenAIService

APP = Path(__file__).resolve().parents[1]
CALLOUSED = APP / "scenarios" / "calloused_prologue.json"


def _keys(**extra: str) -> Settings:
    keys = {
        "azure_openai_api_key": "k",
        "azure_openai_endpoint": "https://example.invalid",
        "azure_speech_key": "s",
    }
    return Settings(_env_file=None, **{**keys, **extra})


class _FakeCompletions:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        message = SimpleNamespace(content=self.answer)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


def test_the_mock_profile_builds_the_mock_and_nothing_else():
    services = build_services(load_profile("mock"))
    assert isinstance(services.narrate, MockAIService)
    assert services.intent is None
    assert isinstance(services.tts, SilentTTS)
    assert services.stt is None
    assert services.engine_options() == {
        "wait_after_seconds": 4.0, "token_floor": 80, "tokenizer_percent": 100,
        "intent_min_confidence": None, "intent_fight_confidence": None, "written_fights": False,
        "ambient_timeout_seconds": 3.0, "ambient_cache_seconds": 600,
    }


def test_the_mock_voice_profile_builds_console_speech_without_keys(monkeypatch):
    from galdr import config
    from galdr.services.console_service import ConsoleSTT, ConsoleTTS

    def no_settings() -> None:
        raise AssertionError("the mock_voice profile read app/.env")

    monkeypatch.setattr(config, "load_settings", no_settings)
    services = build_services(load_profile("mock_voice"))
    assert isinstance(services.narrate, MockAIService) and services.intent is None
    assert isinstance(services.tts, ConsoleTTS) and isinstance(services.stt, ConsoleSTT)


def test_the_mock_profile_imports_no_provider_and_opens_no_connection():
    script = f"""
import asyncio, socket, sys

LOCAL = ("127.0.0.1", "::1", "localhost")
connect, getaddrinfo = socket.socket.connect, socket.getaddrinfo

def guarded_connect(self, address):
    # The event loop's own self-pipe connects on loopback; nothing else may connect.
    if isinstance(address, tuple) and address[0] not in LOCAL:
        raise AssertionError(f"a network connection was opened to {{address}}")
    return connect(self, address)

def guarded_getaddrinfo(host, *args, **kwargs):
    if host not in LOCAL:
        raise AssertionError(f"a host was looked up: {{host}}")
    return getaddrinfo(host, *args, **kwargs)

socket.socket.connect = guarded_connect
socket.getaddrinfo = guarded_getaddrinfo
from galdr.runtime.text_runner import play

lines = iter(["survey_the_crater", "read_the_ground", "quit"])

async def read_line():
    return next(lines, None)

class Out:
    def write(self, text):
        pass

asyncio.run(play(__import__("pathlib").Path({str(CALLOUSED)!r}), read_line, Out(), seed=3))
loaded = [name for name in sys.modules
          if name.split(".")[0] in ("azure", "openai", "anthropic", "elevenlabs")
          or name in ("galdr.config", "galdr.services.azure_service",
                      "galdr.services.openai_service", "galdr.services.anthropic_service",
                      "galdr.services.elevenlabs_service")]
print("LOADED", loaded)
"""
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=APP, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    assert "LOADED []" in done.stdout


def test_the_azure_profile_builds_azure_clients_with_the_profile_values():
    services = build_services(load_profile("azure"), _keys())
    narrate, intent = services.narrate, services.intent
    assert isinstance(narrate, AzureOpenAIService) and isinstance(intent, AzureOpenAIService)
    assert narrate is not intent
    assert (narrate.deployment, narrate.temperature, narrate.max_tokens) == ("gpt-4o", 0.8, 250)
    assert (intent.deployment, intent.temperature, intent.max_tokens) == ("gpt-4o", 0, 40)
    for client in (narrate._client, intent._client):
        assert client.default_query == {"api-version": "2025-01-01-preview"}
        assert (client.timeout, client.max_retries) == (30, 1)
    assert isinstance(services.tts, AzureSpeechTTSService)
    assert (services.tts._region, services.tts.reverb) == ("swedencentral", True)
    assert services.tts.sample_rate == 24000
    assert isinstance(services.stt, AzureSpeechSTTService)
    assert (services.stt._region, services.stt._language) == ("swedencentral", "en-US")


def test_the_eu_profile_builds_the_same_azure_chain():
    services = build_services(load_profile("eu"), _keys())
    assert isinstance(services.narrate, AzureOpenAIService)
    assert isinstance(services.tts, AzureSpeechTTSService)


def test_the_intent_call_takes_its_sampling_from_the_intent_role():
    services = build_services(load_profile("azure"), _keys())
    assert isinstance(services.intent, AzureOpenAIService)
    completions = _FakeCompletions("go_still")
    services.intent._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    narrator = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), narrator, narrator,
                         intent_llm=services.intent)
    state = engine.create_session(rng_seed=1)
    state.current_node_id = "the_dark"
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("I freeze")))
    assert result.resolution is not None and result.resolution.action is not None
    assert result.resolution.action.id == "go_still"
    assert len(completions.calls) == 1
    call = completions.calls[0]
    assert (call["model"], call["temperature"], call["max_tokens"]) == ("gpt-4o", 0, 40)


def test_the_local_profile_reaches_a_server_on_this_machine_without_a_key():
    services = build_services(load_profile("local"), Settings(_env_file=None))
    narrate = services.narrate
    assert isinstance(narrate, OpenAIService) and isinstance(services.intent, OpenAIService)
    assert str(narrate._client.base_url) == "http://localhost:11434/v1/"
    assert (narrate.model, narrate._client.max_retries, narrate._client.timeout) == (
        "gemma4:12b", 0, 60
    )
    assert isinstance(services.tts, SilentTTS) and services.stt is None


def test_the_openai_key_goes_only_to_openai_or_a_server_elsewhere(tmp_path):
    keyed = Settings(_env_file=None, openai_api_key="sk-test")
    local = build_services(load_profile("local"), keyed)
    assert local.narrate._client.api_key == "local"
    remote_text = (PROFILE_ROOT / "local.yaml").read_text(encoding="utf-8").replace(
        "http://localhost:11434/v1", "https://api.example.invalid/v1"
    ).replace("residency: eu", "residency: any")
    remote = tmp_path / "remote.yaml"
    remote.write_text(remote_text, encoding="utf-8")
    assert build_services(load_profile(remote), keyed).narrate._client.api_key == "sk-test"
    with pytest.raises(MissingKeyError, match="OPENAI_API_KEY"):
        build_services(load_profile(remote), Settings(_env_file=None, openai_api_key=""))


def test_a_missing_key_stops_with_its_name(tmp_path):
    with pytest.raises(MissingKeyError, match="AZURE_OPENAI_API_KEY and AZURE_OPENAI_ENDPOINT"):
        build_services(load_profile("azure"), Settings(_env_file=None))
    with pytest.raises(MissingKeyError, match="AZURE_SPEECH_KEY"):
        build_services(load_profile("azure"), _keys(azure_speech_key=""))
    openai_profile = PROFILE_ROOT / "local.yaml"
    text = openai_profile.read_text(encoding="utf-8").replace(
        "    base_url: http://localhost:11434/v1\n", ""
    ).replace("residency: eu", "residency: any")
    path = tmp_path / "openai.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(MissingKeyError, match="OPENAI_API_KEY"):
        build_services(load_profile(path), Settings(_env_file=None))


def test_an_elevenlabs_profile_builds_elevenlabs_with_its_model_and_format(tmp_path):
    from galdr.services.elevenlabs_service import ElevenLabsTTSService

    text = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8").replace(
        "  synthesis:\n    provider: azure_speech\n    region: swedencentral\n",
        "  synthesis: {provider: elevenlabs, model: eleven_multilingual_v2,"
        " voice: v1, output_format: pcm_22050}\n",
    ).replace("recognition_per_hour: 1.00}",
              "recognition_per_hour: 1.00}\n    elevenlabs: {synthesis_per_million_chars: 80.0}")
    path = tmp_path / "eleven.yaml"
    path.write_text(text, encoding="utf-8")
    services = build_services(load_profile(path), _keys(elevenlabs_api_key="e"))
    tts = services.tts
    assert isinstance(tts, ElevenLabsTTSService)
    assert (tts.model, tts.output_format, tts._voice_id_default, tts.reverb) == (
        "eleven_multilingual_v2", "pcm_22050", "v1", True
    )
    assert tts.sample_rate == 22050


def test_the_narrator_is_the_hd_voice_and_its_ssml_keeps_style_and_tempo():
    narrator = AzureSpeechTTSService._NARRATOR
    assert narrator == AzureSpeechTTSService._DEFAULT_VOICE == "en-GB-Ollie:DragonHDLatestNeural"
    ssml = AzureSpeechTTSService("key", "region", reverb=False)._ssml(
        "The hum follows you.", VoiceParams(emotion="nostalgic", tempo=0.95))
    assert '<voice name="en-GB-Ollie:DragonHDLatestNeural">' in ssml
    assert '<mstts:express-as style="narration-professional"><prosody rate="0.95">' in ssml


def _profile_with(tmp_path: Path, old: str, new: str) -> Path:
    text = (PROFILE_ROOT / "mock.yaml").read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "tuned.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path


def test_the_token_floor_comes_from_the_runtime_profile(tmp_path):
    scenario = Scenario.load_from_file(CALLOUSED)
    node = scenario.nodes["the_dark"].model_copy(update={"max_response_length": 10})
    for path, floor in [(PROFILE_ROOT / "mock.yaml", 80),
                        (_profile_with(tmp_path, "token_floor: 80", "token_floor: 120"), 120)]:
        services = build_services(load_profile(path))
        engine = GaldrEngine(scenario, services.narrate, services.tts, **services.engine_options())
        assert engine._max_tokens(node) == floor


def test_the_token_limit_scales_with_the_tokenizer_percent_in_the_runtime_profile(tmp_path):
    scenario = Scenario.load_from_file(CALLOUSED)
    node = scenario.nodes["the_dark"].model_copy(update={"max_response_length": 80})
    for path, limit in [(PROFILE_ROOT / "mock.yaml", 120),
                        (PROFILE_ROOT / "haiku.yaml", 216),
                        (_profile_with(tmp_path, "tokenizer_percent: 100", "tokenizer_percent: 200"),
                         240)]:
        profile = load_profile(path)
        options = {**build_services(load_profile("mock")).engine_options(),
                   "tokenizer_percent": profile.narration.tokenizer_percent}
        engine = GaldrEngine(scenario, MockAIService(), SilentTTS(), **options)
        assert engine._max_tokens(node) == limit


def test_a_runtime_profile_without_a_tokenizer_percent_is_refused(tmp_path):
    path = _profile_with(tmp_path, "  tokenizer_percent: 100", "")
    with pytest.raises(Exception, match="tokenizer_percent"):
        load_profile(path)


def test_the_ambient_time_limit_and_cache_time_come_from_the_runtime_profile(tmp_path, monkeypatch):
    from galdr.ambient import daylight, weather

    path = _profile_with(tmp_path, "  timeout_seconds: 3.0\n  cache_seconds: 600\n",
                         "  timeout_seconds: 1.5\n  cache_seconds: 90\n")
    services = build_services(load_profile(path))
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), services.narrate, services.tts,
                         **services.engine_options())
    assert engine.ambient.cache_seconds == 90
    asked: list[float] = []

    def urlopen(url: str, timeout: float) -> Any:
        asked.append(timeout)
        raise OSError("no network in tests")

    monkeypatch.setattr(weather.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(daylight.urllib.request, "urlopen", urlopen)
    for kind in ("weather", "sun"):
        with pytest.raises(OSError):
            asyncio.run(engine.ambient._fetchers[kind](55.6, 13.0))
    assert asked == [1.5, 1.5]


def test_the_history_depth_comes_from_the_game_and_the_sampling_from_the_profile(tmp_path):
    import shutil

    from galdr.pkg.game import load_game

    package = tmp_path / "ship"
    shutil.copytree(APP.parent / "packages" / "games" / "fixture_ship", package,
                    ignore=shutil.ignore_patterns("build"))
    game_file = package / "game.yaml"
    game_file.write_text(
        game_file.read_text(encoding="utf-8") + "turn_policy: {history_turns: 3}\n",
        encoding="utf-8",
    )
    game = load_game(package)
    services = build_services(load_profile("mock"))
    engine = GaldrEngine(game.scenario, services.narrate, services.tts,
                         package=game.package, **services.engine_options())
    assert engine._history_turns() == 3


def _reasoning_profile(tmp_path: Path, intent_sampling: str) -> Path:
    text = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8")
    old = "      temperature: 0\n      max_tokens: 40         # the JSON answer: an action id and a confidence\n"
    assert old in text
    path = tmp_path / "reasoning.yaml"
    path.write_text(text.replace(old, intent_sampling), encoding="utf-8")
    return path


def test_a_reasoning_model_gets_max_completion_tokens_and_its_effort(tmp_path):
    path = _reasoning_profile(tmp_path, "      reasoning_effort: none\n      max_tokens: 20\n")
    services = build_services(load_profile(path), _keys())
    intent = services.intent
    completions = SimpleNamespace(kwargs={})

    async def create(**kwargs: Any):
        completions.kwargs = kwargs
        message = SimpleNamespace(content="wait", refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")],
                               usage=None)

    intent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    asyncio.run(intent.generate_text([{"role": "user", "content": "x"}]))
    assert completions.kwargs["max_completion_tokens"] == 20
    assert completions.kwargs["reasoning_effort"] == "none"
    assert "max_tokens" not in completions.kwargs and "temperature" not in completions.kwargs
    narrate = services.narrate
    narrate._client = intent._client
    asyncio.run(narrate.generate_text([{"role": "user", "content": "x"}]))
    assert (completions.kwargs["max_tokens"], completions.kwargs["temperature"]) == (250, 0.8)
    assert "max_completion_tokens" not in completions.kwargs


def test_a_chat_role_needs_a_temperature_or_a_reasoning_effort(tmp_path):
    from galdr.pkg.loader import PackageError

    with pytest.raises(PackageError, match="sampling.reasoning_effort for a reasoning model"):
        load_profile(_reasoning_profile(tmp_path, "      max_tokens: 20\n"))


def test_the_azure_intent_call_sends_the_answer_schema_as_strict_structured_output():
    services = build_services(load_profile("azure"), _keys())
    completions = _FakeCompletions('{"action_id": "go_still", "confidence": 0.95}')
    services.intent._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    narrator = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), narrator, narrator,
                         intent_llm=services.intent)
    state = engine.create_session(rng_seed=1)
    state.current_node_id = "the_dark"
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("I freeze")))
    assert (result.resolution.action.id, result.resolution.confidence) == ("go_still", 0.95)
    response_format = completions.calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    enum = response_format["json_schema"]["schema"]["properties"]["action_id"]["enum"]
    assert enum[-1] == "none" and "go_still" in enum


def test_the_turn_options_are_every_value_the_engine_takes_on_a_budget_switch():
    import inspect

    options = turn_options(load_profile("haiku"))
    taken = set(inspect.signature(GaldrEngine.set_turn_options).parameters) - {"self"}
    assert set(options) == taken
    assert options["tokenizer_percent"] == 180 and options["intent_min_confidence"] == 0.8
    assert not options["written_fights"] and turn_options(load_profile("local"))["written_fights"]
    engine_options = build_services(load_profile("mock")).engine_options()
    assert engine_options.keys() - options.keys() == {
        "ambient_timeout_seconds", "ambient_cache_seconds",
    }


class _Signal:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def connect(self, handler: Any) -> None:
        self.handlers.append(handler)

    def disconnect_all(self) -> None:
        self.handlers.clear()


class _Synthesizer:
    """A stand-in for the Speech SDK's synthesizer: it sends its pieces, then the result."""

    def __init__(self, pieces: list[bytes], audio: bytes, reason: Any) -> None:
        import types

        self.synthesizing = _Signal()
        self._pieces, self._result = pieces, types.SimpleNamespace(reason=reason, audio_data=audio)

    def speak_ssml_async(self, ssml: str) -> Any:
        import types

        def get() -> Any:
            for piece in self._pieces:
                for handler in list(self.synthesizing.handlers):
                    handler(types.SimpleNamespace(result=types.SimpleNamespace(audio_data=piece)))
            return self._result

        return types.SimpleNamespace(get=get)

    def stop_speaking_async(self) -> None:
        return None


@pytest.mark.parametrize(
    ("audio", "completed", "expected"),
    [
        (b"abcd", True, [b"ab", b"cd"]),
        # The result holds more than the pieces did: the rest comes last.
        (b"abcdef", True, [b"ab", b"cd", b"ef"]),
        # A failed synthesis raises after the pieces that came.
        (b"", False, [b"ab", b"cd"]),
    ],
)
def test_azure_streams_a_synthesis_in_the_pieces_it_sends(audio, completed, expected):
    speechsdk = pytest.importorskip("azure.cognitiveservices.speech")
    reason = (
        speechsdk.ResultReason.SynthesizingAudioCompleted if completed
        else speechsdk.ResultReason.Canceled
    )
    tts = AzureSpeechTTSService("key", "swedencentral", reverb=False)
    tts._bytes_synth = synth = _Synthesizer([b"ab", b"", b"cd"], audio, reason)

    sent: list[bytes] = []

    async def run() -> None:
        voice = VoiceParams(character_name="Narrator")
        async for piece in tts.synthesize_stream("The hum follows you.", voice):
            sent.append(piece)

    if completed:
        asyncio.run(run())
    else:
        with pytest.raises(SynthesisError, match="failed"):
            asyncio.run(run())
    assert sent == expected
    assert synth.synthesizing.handlers == []
