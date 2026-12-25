"""The one factory that builds the services the engine runs on, from a runtime profile.

``build_services(profile)`` is the only place that chooses a provider class.
The voice loop, the server and the text runner call it and never build a
model or speech client themselves. A provider's module is imported only when
the profile names it, so the mock profile imports no Azure, OpenAI,
Anthropic or ElevenLabs code and opens no network connection. The
``mock_voice`` profile is the same for the voice loop: its speech is the
console, which prints what would be said and reads typed lines.

Keys are read from ``app/.env`` through ``galdr.config.Settings``; a profile
that needs a key which is not there stops with the name of the key.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from galdr.runtime.profiles import ModelRole, RuntimeProfile, Synthesis
from galdr.runtime.speech_cache import KeptSpeech
from galdr.services.interfaces import LLMService, TTSService, VoiceParams
from galdr.services.mock_service import MockAIService

if TYPE_CHECKING:
    from galdr.config import Settings


class MissingKeyError(RuntimeError):
    """The profile names a provider whose key is not in ``app/.env``."""


class MicrophoneSTT(Protocol):
    """A speech recognizer that listens on the microphone for one line."""

    async def listen_from_mic(self, within_ms: int = 0, phrases: Sequence[str] = (),
                              free_line: bool = False) -> str:
        """Listen until the player stops speaking.

        Args:
            within_ms: How long to wait for somebody to begin; 0 waits as
                long as the recognizer does by itself.
            phrases: Names and phrases that are likely to be said.
            free_line: The line may be long and hold pauses, as a speech does.

        Returns:
            The recognized line, or an empty string when nothing was heard.
        """
        ...


class SilentTTS:
    """The synthesizer of a profile without speech: every text is silence."""

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        return b""


@dataclass
class Services:
    """What a profile runs on.

    Attributes:
        profile: The profile the services were built from.
        narrate: The narrator model.
        intent: The intent model, or None for the offline word matcher.
        tts: The speech synthesizer; silent when the profile has none.
        stt: The speech recognizer, or None when the profile has none.
        written: The synthesizer of written lines, which keeps them on disk;
            None when the profile keeps none and ``tts`` says them too.
    """

    profile: RuntimeProfile
    narrate: LLMService
    intent: LLMService | None
    tts: TTSService
    stt: MicrophoneSTT | None
    written: TTSService | None = None

    def engine_options(self) -> dict[str, Any]:
        """The profile's values for ``GaldrEngine``, other than the services.

        Returns:
            Keyword arguments for ``GaldrEngine``: the turn options and the
            outside services' timeout and cache.
        """
        profile = self.profile
        return {
            **turn_options(profile),
            "ambient_timeout_seconds": profile.ambient.timeout_seconds,
            "ambient_cache_seconds": profile.ambient.cache_seconds,
        }


def turn_options(profile: RuntimeProfile) -> dict[str, Any]:
    """The profile's values that every turn reads, for ``GaldrEngine.set_turn_options``.

    The budget guard's switch hands the fallback profile's values to the
    engine with this, so no client copies them one by one.

    Args:
        profile: The runtime profile.

    Returns:
        Keyword arguments for ``GaldrEngine.set_turn_options``.
    """
    intent = profile.roles.intent
    return {
        "wait_after_seconds": profile.narration.wait_line_after_seconds,
        "token_floor": profile.narration.token_floor,
        "tokenizer_percent": profile.narration.tokenizer_percent,
        "intent_min_confidence": intent.min_confidence if intent else None,
        "intent_fight_confidence": intent.fight_confidence if intent else None,
        "written_fights": profile.narration.combat == "written",
    }


_MODEL_KEYS = {"azure_openai": ["azure_openai_api_key", "azure_openai_endpoint"],
               "openai": ["openai_api_key"]}
_SPEECH_KEYS = {"azure_speech": "azure_speech_key", "elevenlabs": "elevenlabs_api_key"}


def _needs_keys(profile: RuntimeProfile) -> bool:
    """Whether any service the profile names calls out, and so may need a key."""
    roles = (profile.roles.narrate, profile.roles.intent)
    speech = (profile.speech.synthesis, profile.speech.recognition)
    return any(role is not None and role.provider != "mock" for role in roles) or any(
        service is not None and service.provider != "console" for service in speech
    )


def keys_of(profile: RuntimeProfile) -> list[str]:
    """The settings a profile's services read their keys and addresses from, by name."""
    names: list[str] = []
    for role in (profile.roles.narrate, profile.roles.intent):
        if role is None or role.is_local:
            continue
        if role.provider == "anthropic":
            names.append("anthropic_api_key" if role.region is None
                         else "anthropic_vertex_project_id")
        elif role.provider != "mock":
            names += _MODEL_KEYS[role.provider]
    for service in (profile.speech.synthesis, profile.speech.recognition):
        if service is not None and service.provider != "console":
            names.append(_SPEECH_KEYS[service.provider])
    return list(dict.fromkeys(names))


def _require(settings: Settings, names: tuple[str, ...], what: str) -> None:
    missing = [name.upper() for name in names if not getattr(settings, name)]
    if missing:
        raise MissingKeyError(f"{what} needs {' and '.join(missing)} in app/.env")


def _model(role: ModelRole, name: str, settings: Settings | None) -> LLMService:
    """Build the client for one model role; the mock reads no key."""
    if role.provider == "mock":
        return MockAIService()
    assert settings is not None
    assert role.model and role.sampling and role.timeout_seconds and role.max_retries is not None
    what = f"the {name} role ({role.provider})"
    if role.provider == "anthropic":
        from galdr.services.anthropic_service import AnthropicService

        limits = {
            "max_tokens": role.sampling.max_tokens,
            "timeout": role.timeout_seconds,
            "max_retries": role.max_retries,
        }
        if role.region is not None:
            _require(settings, ("anthropic_vertex_project_id",), what)
            return AnthropicService(
                role.model, vertex_project=settings.anthropic_vertex_project_id,
                vertex_region=role.region, **limits,
            )
        _require(settings, ("anthropic_api_key",), what)
        return AnthropicService(role.model, api_key=settings.anthropic_api_key, **limits)
    common = {
        "timeout": role.timeout_seconds,
        "max_retries": role.max_retries,
        "temperature": role.sampling.temperature,
        "max_tokens": role.sampling.max_tokens,
        "reasoning_effort": role.sampling.reasoning_effort,
    }
    if role.provider == "azure_openai":
        _require(settings, ("azure_openai_api_key", "azure_openai_endpoint"), what)
        from galdr.services.azure_service import AzureOpenAIService

        assert role.api_version is not None
        return AzureOpenAIService(
            api_key=settings.azure_openai_api_key,
            endpoint=settings.azure_openai_endpoint,
            deployment=role.model,
            api_version=role.api_version,
            **common,
        )
    from galdr.services.openai_service import OpenAIService

    if role.is_local:
        # A server on this machine takes any key, and the client refuses to
        # start without one. The OpenAI key is never sent to it.
        key = "local"
    else:
        _require(settings, ("openai_api_key",), what)
        key = settings.openai_api_key
    return OpenAIService(api_key=key, model=role.model, base_url=role.base_url, **common)


def _synthesis(
    synthesis: Synthesis | None, reverb: bool, settings: Settings | None, language: str
) -> TTSService:
    """Build the speech synthesizer, or a silent one."""
    if synthesis is None:
        return SilentTTS()
    if synthesis.provider == "console":
        from galdr.services.console_service import ConsoleTTS

        return ConsoleTTS()
    assert settings is not None
    what = f"speech synthesis ({synthesis.provider})"
    if synthesis.provider == "azure_speech":
        _require(settings, ("azure_speech_key",), what)
        from galdr.services.azure_service import AzureSpeechTTSService

        assert synthesis.region is not None
        return AzureSpeechTTSService(
            key=settings.azure_speech_key, region=synthesis.region, reverb=reverb,
            language=language,
        )
    _require(settings, ("elevenlabs_api_key",), what)
    from galdr.services.elevenlabs_service import ElevenLabsTTSService

    assert synthesis.voice and synthesis.model and synthesis.output_format
    return ElevenLabsTTSService(
        api_key=settings.elevenlabs_api_key,
        voice_id=synthesis.voice,
        model=synthesis.model,
        output_format=synthesis.output_format,
        reverb=reverb,
    )


def build_services(
    profile: RuntimeProfile, settings: Settings | None = None, stt_language: str = "en-US",
    tts_language: str = "en-GB",
) -> Services:
    """Build every service a profile names.

    Args:
        profile: The runtime profile.
        settings: The keys from ``app/.env``; None reads them when a provider
            needs one, and never for the mock profile.
        stt_language: The speech recognizer's language, such as ``en-US``.
        tts_language: The language of what is spoken, such as ``en-GB``.

    Returns:
        The narrator, the intent model, the speech synthesizer and the speech
        recognizer, each as the profile names it.

    Raises:
        MissingKeyError: A provider's key is not in ``app/.env``.
    """
    if settings is None and _needs_keys(profile):
        from galdr.config import load_settings

        settings = load_settings()
    narrate = _model(profile.roles.narrate, "narrate", settings)
    intent = profile.roles.intent
    intent_model = _model(intent, "intent", settings) if intent is not None else None
    tts = _synthesis(profile.speech.synthesis, profile.audio.reverb, settings, tts_language)
    stt: MicrophoneSTT | None = None
    recognition = profile.speech.recognition
    if recognition is not None and recognition.provider == "console":
        from galdr.services.console_service import ConsoleSTT

        stt = ConsoleSTT()
    elif recognition is not None:
        assert settings is not None
        _require(settings, ("azure_speech_key",), f"speech recognition ({recognition.provider})")
        from galdr.services.azure_service import AzureSpeechSTTService

        assert recognition.region is not None
        stt = AzureSpeechSTTService(
            key=settings.azure_speech_key, region=recognition.region, language=stt_language,
            silence_ms=recognition.silence_ms,
            free_line_silence_ms=recognition.free_line_silence_ms,
        )
    return Services(profile=profile, narrate=narrate, intent=intent_model, tts=tts, stt=stt,
                    written=KeptSpeech(tts) if hasattr(tts, "recipe")
                    and profile.audio.keep_written_lines else None)
