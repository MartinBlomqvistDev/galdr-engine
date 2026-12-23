"""Service contracts the engine depends on: narrator model, speech synthesis, speech recognition."""

from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class LLMUsage(BaseModel):
    """Token counts a model reports for one call.

    Attributes:
        prompt_tokens: Input tokens, cached ones included.
        completion_tokens: Output tokens.
        cache_read_tokens: Input tokens read from the provider's prompt cache.
        cache_write_tokens: Input tokens written to the provider's prompt
            cache, which some providers bill above the input price.
    """
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


# The usage collector of the call in progress; see ``collect_usage``.
_USAGE_COLLECTOR: ContextVar[list[LLMUsage] | None] = ContextVar("usage_collector", default=None)


def report_usage(usage: LLMUsage) -> None:
    """Hand the token counts of a whole answer to the caller that collects them.

    An adapter calls this in ``generate_text`` with the counts its provider
    reported. Nothing happens when no caller collects. The collector lives in
    a context variable, so calls in other tasks, such as another session's
    turn on a server, never mix their counts.

    Args:
        usage: The counts of one call.
    """
    collector = _USAGE_COLLECTOR.get()
    if collector is not None:
        collector.append(usage)


@contextmanager
def collect_usage() -> Iterator[list[LLMUsage]]:
    """Collect the usage that ``generate_text`` calls report inside the block.

    Yields:
        The list the reports are appended to, one per call.
    """
    collected: list[LLMUsage] = []
    token = _USAGE_COLLECTOR.set(collected)
    try:
        yield collected
    finally:
        _USAGE_COLLECTOR.reset(token)


class StopReason(StrEnum):
    """Why a model stopped writing, in the engine's terms.

    Each adapter translates its provider's own value: OpenAI's ``stop`` and
    Claude's ``end_turn`` are ``end``; ``length`` and ``max_tokens`` are
    ``max_tokens``; OpenAI's ``content_filter`` and Claude's ``refusal`` are
    ``refusal``. Anything else is ``other``.
    """

    END = "end"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    OTHER = "other"


class LLMStop(BaseModel):
    """The last item of a stream: why the model stopped.

    Attributes:
        reason: The reason in the engine's terms.
        raw: The provider's own value, such as ``length`` or ``end_turn``.
        detail: More from the provider when it gives any, such as a
            refusal's category.
    """
    reason: StopReason
    raw: str = ""
    detail: str = ""

    @property
    def finished(self) -> bool:
        """True when the model ended its answer itself."""
        return self.reason == StopReason.END


class MissingPackageError(RuntimeError):
    """A runtime profile names a provider whose Python package is not installed."""


class ModelRefusal(RuntimeError):
    """A whole answer (``generate_text``) was refused by the model or the provider's filter."""

    def __init__(self, stop: LLMStop) -> None:
        super().__init__(f"the model refused ({stop.raw or stop.reason}) {stop.detail}".strip())
        self.stop = stop


class VoiceParams(BaseModel):
    """How a line is spoken: whose voice it is, its settings and its name at each speech provider.

    Attributes:
        character_name: Who speaks.
        pitch_shift: From -1.0 (deep) to 1.0 (high).
        tempo: Speed; 1.0 is normal.
        emotion: The speech service's emotion, such as ``whisper``.
        reverb: From 0.0 (dry) to 1.0 (heavy echo).
        style: The speech service's style, such as ``narrator``.
        bind: The voice's name at each speech provider, as ``bind`` in a
            package's ``voices.yaml`` gives it. Empty for a format 1
            scenario, which names no provider's voice.
        min_delay_ms: The least time from the end of a player's input until
            the voice is heard.
    """

    model_config = ConfigDict(extra="forbid")

    character_name: str = "Narrator"
    pitch_shift: float = 0.0
    tempo: float = 1.0
    emotion: str = "neutral"
    reverb: float = 0.0
    style: str = "narrator"
    bind: dict[str, str] = Field(default_factory=dict, exclude=True)
    min_delay_ms: int = Field(default=0, ge=0, exclude=True)


@runtime_checkable
class LLMService(Protocol):
    """A text model. Every narrator and intent model implements both methods.

    The engine states what a call needs and the adapter translates it for its
    provider: the messages in OpenAI's chat form with the system message
    first, ``max_tokens`` for a short answer, and ``response_schema`` for an
    answer that must be JSON of a fixed shape. Sampling comes from the
    runtime profile's role; an adapter whose models take no sampling
    parameters never sends any.
    """

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        """Return the model's whole answer.

        Args:
            messages: The chat messages, system first.
            **kwargs: Call options: ``max_tokens``, and ``response_schema``,
                a JSON schema the answer must follow (structured output).

        Returns:
            The answer text; with ``response_schema``, the JSON text. An
            adapter that knows the token counts passes them to
            ``report_usage`` before it returns.

        Raises:
            ModelRefusal: The model or the provider's filter refused.
        """
        ...

    def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs: Any
    ) -> AsyncIterator[str | LLMUsage | LLMStop]:
        """Yield the model's answer in chunks as they arrive.

        Args:
            messages: The chat messages, system first.
            **kwargs: Call options such as ``max_tokens``.

        Returns:
            An async iterator of text chunks. A service that knows the token
            counts yields one ``LLMUsage`` after the last chunk, and a
            service that knows why the model stopped yields one ``LLMStop``
            last. The iterator raises when the call fails, also after some
            chunks were yielded.
        """
        ...


@runtime_checkable
class TTSService(Protocol):
    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        ...


class SynthesisError(RuntimeError):
    """A synthesis that had begun to send its audio failed before the end of it."""


class RecognitionError(RuntimeError):
    """The recognizer could not listen, which is not the same as hearing nothing."""


def billed_characters(tts: TTSService, text: str, voice: VoiceParams) -> int:
    """What one synthesis is billed for: the text, unless the synthesizer counts in its own way."""
    count = getattr(tts, "billed_characters", None)
    return count(text, voice) if count is not None else len(text)


async def audio_pieces(tts: TTSService, text: str, voice: VoiceParams) -> AsyncIterator[bytes]:
    """One synthesis's audio: in pieces from a synthesizer that streams, otherwise whole."""
    stream = getattr(tts, "synthesize_stream", None)
    if stream is None:
        yield await tts.synthesize(text, voice)
        return
    async for piece in stream(text, voice):
        yield piece


@runtime_checkable
class STTService(Protocol):
    async def transcribe(self, audio_data: bytes, phrases: Sequence[str] = ()) -> str:
        """The words in a recording, all of it: whoever made it said when it was over.

        Args:
            audio_data: 16-bit mono samples at 16 kHz, without a header.
            phrases: Names and phrases that are likely to be said.

        Returns:
            What was said, or an empty string for silence.
        """
        ...
