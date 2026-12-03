"""Service contracts the engine depends on: narrator model, speech synthesis, speech recognition."""

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pydantic import BaseModel


class LLMUsage(BaseModel):
    """Token counts a model reports for one call."""
    prompt_tokens: int = 0
    completion_tokens: int = 0


class VoiceParams(BaseModel):
    character_name: str
    pitch_shift: float = 0.0
    tempo: float = 1.0
    emotion: str = "neutral"
    reverb: float = 0.0
    style: str = "narrator"


@runtime_checkable
class LLMService(Protocol):
    """A text model. Every narrator and intent model implements both methods."""

    async def generate_text(self, messages: list[dict[str, str]], **kwargs) -> str:
        """Return the model's whole answer.

        Args:
            messages: The chat messages, system first.
            **kwargs: Call options such as ``max_tokens`` and ``temperature``.

        Returns:
            The answer text.
        """
        ...

    def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs
    ) -> AsyncIterator[str | LLMUsage]:
        """Yield the model's answer in chunks as they arrive.

        Args:
            messages: The chat messages, system first.
            **kwargs: Call options such as ``max_tokens``.

        Returns:
            An async iterator of text chunks. A service that knows the token
            counts yields one ``LLMUsage`` after the last chunk. The iterator
            raises when the call fails, also after some chunks were yielded.
        """
        ...


@runtime_checkable
class TTSService(Protocol):
    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        ...


@runtime_checkable
class STTService(Protocol):
    async def transcribe(self, audio_data: bytes) -> str:
        ...
