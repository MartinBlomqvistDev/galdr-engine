"""OpenAI's chat completions: OpenAI itself and every server with the same API.

The helpers ``chat_request``, ``chat_answer`` and ``stream_chat`` are shared
with the Azure OpenAI adapter, which speaks the same API.
"""

import logging
from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI
from galdr.services.interfaces import (
    LLMService,
    LLMStop,
    LLMUsage,
    ModelRefusal,
    StopReason,
    STTService,
    TTSService,
    VoiceParams,
)

logger = logging.getLogger(__name__)

# OpenAI's finish_reason in the engine's terms.
_FINISH_REASONS = {
    "stop": StopReason.END,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}


def chat_stop(finish_reason: str | None) -> LLMStop:
    """Translate a chat completion's ``finish_reason``.

    Args:
        finish_reason: The provider's value; None when the stream never gave one.

    Returns:
        The stop in the engine's terms.
    """
    raw = finish_reason or ""
    return LLMStop(reason=_FINISH_REASONS.get(raw, StopReason.OTHER), raw=raw)


def chat_request(
    model: str,
    messages: list[dict[str, str]],
    kwargs: dict[str, Any],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    """The parameters of one chat completion call.

    Args:
        model: The model, or the Azure deployment.
        messages: The chat messages.
        kwargs: The engine's call options: ``max_tokens``, ``temperature``
            and ``response_schema``.
        temperature: The role's temperature, for a call that sets none.
        max_tokens: The role's token limit, for a call that sets none.

    Returns:
        Keyword arguments for ``chat.completions.create``.
    """
    params: dict[str, Any] = {
        "model": kwargs.get("model", model),
        "messages": messages,
        "max_tokens": kwargs.get("max_tokens", max_tokens),
        "temperature": kwargs.get("temperature", temperature),
    }
    schema = kwargs.get("response_schema")
    if schema is not None:
        params["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": schema, "strict": True},
        }
    return params


def chat_answer(response: Any) -> str:
    """The text of a whole chat completion.

    Raises:
        ModelRefusal: The provider's content filter stopped the answer.
    """
    choice = response.choices[0]
    stop = chat_stop(getattr(choice, "finish_reason", None))
    if stop.reason == StopReason.REFUSAL:
        raise ModelRefusal(stop)
    return choice.message.content or ""


async def stream_chat(stream: Any) -> AsyncIterator[str | LLMUsage | LLMStop]:
    """Translate a chat completion stream that was asked for usage.

    Args:
        stream: The events of ``chat.completions.create(stream=True)``.

    Yields:
        Text chunks, then one ``LLMUsage`` when the stream carried one, then
        one ``LLMStop``.
    """
    finish: str | None = None
    usage: LLMUsage | None = None
    async for event in stream:
        if event.choices:
            choice = event.choices[0]
            if choice.delta.content:
                yield choice.delta.content
            finish = getattr(choice, "finish_reason", None) or finish
        if getattr(event, "usage", None):
            usage = LLMUsage(
                prompt_tokens=event.usage.prompt_tokens,
                completion_tokens=event.usage.completion_tokens,
            )
    if usage is not None:
        yield usage
    yield chat_stop(finish)


class OpenAIService(LLMService, TTSService, STTService):
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float,
        max_retries: int,
        temperature: float,
        max_tokens: int,
        base_url: str | None = None,
    ):
        """Create the client. Every value but the key comes from the runtime profile.

        Args:
            api_key: The OpenAI key, or any text for a local server without keys.
            model: The chat model.
            timeout: Seconds before a call is given up (the SDK default is 600 s).
            max_retries: Retries after a failed call.
            temperature: The sampling temperature of a call that sets none.
            max_tokens: The token limit of a call that sets none.
            base_url: The address of a server with the OpenAI API, such as
                Ollama; None is OpenAI itself.
        """
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout, max_retries=max_retries
        )
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        try:
            response = await self._client.chat.completions.create(
                **chat_request(self.model, messages, kwargs, self.temperature, self.max_tokens)
            )
        except Exception as e:
            logger.error(f"OpenAI LLM error: {e}")
            raise
        return chat_answer(response)

    async def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs: Any
    ) -> AsyncIterator[str | LLMUsage | LLMStop]:
        """Stream the answer in chunks as they arrive.

        Args:
            messages: The chat messages, system first.
            **kwargs: ``model``, ``max_tokens`` and ``temperature``.

        Yields:
            Text chunks, then one ``LLMUsage`` with the token counts, then
            one ``LLMStop``.

        Raises:
            Exception: The client's error when the call or the stream fails.
        """
        try:
            stream = await self._client.chat.completions.create(
                **chat_request(self.model, messages, kwargs, self.temperature, self.max_tokens),
                stream=True,
                stream_options={"include_usage": True},
            )
            async for item in stream_chat(stream):
                yield item
        except Exception as e:
            logger.error("OpenAI stream error: %s", e)
            raise

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        # Map narrative parameters to available OpenAI TTS voices.
        # Reverb is currently simulated via speech tempo scaling as a placeholder
        # for custom neural voice model integration.
        try:
            voice_map = {
                "narrator": "onyx",
                "mystic": "shimmer",
                "aggressive": "fable",
                "friendly": "nova",
            }
            voice = voice_map.get(params.style, "onyx")
            
            response = await self._client.audio.speech.create(
                model="tts-1",
                voice=voice,
                input=text,
                speed=1.0 + (params.reverb * 0.2), 
            )
            return await response.read()
        except Exception as e:
            logger.error(f"OpenAI TTS error: {e}")
            return b""

    async def transcribe(self, audio_data: bytes) -> str:
        try:
            # Whisper requires a file-like object with a name attribute.
            from io import BytesIO
            audio_file = BytesIO(audio_data)
            audio_file.name = "audio.wav"
            
            response = await self._client.audio.transcriptions.create(
                model="whisper-1",
                file=audio_file,
            )
            return response.text
        except Exception as e:
            logger.error(f"OpenAI STT error: {e}")
            return ""
