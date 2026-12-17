"""Claude through the official Anthropic SDK, on Anthropic's own API or on Vertex AI.

The engine speaks OpenAI's chat form; this adapter translates what a call
needs into the Messages API:

- the system message goes to the top-level ``system`` field, never into
  ``messages``, and a system message after the first turn is refused;
- no sampling parameter is ever sent (``temperature``, ``top_p``,
  ``top_k``): Claude's current models refuse a value other than their own;
- thinking is set by model: off where the model can turn it off, left out
  where it cannot (``THINKING``);
- ``response_schema`` becomes ``output_config.format`` (structured output);
- two cache breakpoints: the end of the system text and the last message,
  so the next turn reads the prefix it shares with this one from the cache;
- a stop reason of ``refusal`` is reported as a refusal: the stream says so
  in its ``LLMStop``, and ``generate_text`` raises ``ModelRefusal``.

The SDK is imported only when a runtime profile names the provider, and a
missing package stops with its name. Anthropic's own API keeps no data in
the EU (plan appendix D.2), so a profile with ``residency: eu`` runs Claude
on Vertex AI in the multi-region ``eu`` (decision 26).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from galdr.services.interfaces import LLMStop, LLMUsage, ModelRefusal, StopReason, report_usage

logger = logging.getLogger(__name__)

# The thinking setting per model, from what each model accepts (plan 6.4).
# A model that can turn thinking off gets the setting that does; None leaves
# the field out, which on these models means thinking stays on, and its
# tokens then count against max_tokens.
THINKING: dict[str, dict[str, str] | None] = {
    "claude-haiku-5-5": {"type": "disabled"},
    "claude-sonnet-5-5": {"type": "between_tools"},
    "claude-opus-5-5": None,
    "claude-fable-5-2": None,
}

# Messages API stop reasons in the engine's terms.
_STOP_REASONS = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "max_tokens": StopReason.MAX_TOKENS,
    "model_context_window_exceeded": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}

_CACHE = {"type": "ephemeral"}


class MissingPackageError(RuntimeError):
    """A runtime profile names a provider whose Python package is not installed."""


def claude_stop(stop_reason: str | None, stop_details: Any = None) -> LLMStop:
    """Translate a Messages API stop reason.

    Args:
        stop_reason: The response's ``stop_reason``; None when none came.
        stop_details: The response's ``stop_details``, set on a refusal.

    Returns:
        The stop in the engine's terms; a refusal's category is the detail.
    """
    raw = stop_reason or ""
    category = getattr(stop_details, "category", None) if stop_details is not None else None
    return LLMStop(
        reason=_STOP_REASONS.get(raw, StopReason.OTHER), raw=raw, detail=category or ""
    )


def claude_request(
    model: str,
    messages: list[dict[str, str]],
    kwargs: dict[str, Any],
    max_tokens: int,
) -> dict[str, Any]:
    """The parameters of one Messages API call.

    Args:
        model: The Claude model.
        messages: The engine's chat messages, system first.
        kwargs: The engine's call options; ``max_tokens`` and
            ``response_schema`` are read, and sampling options are dropped.
        max_tokens: The role's token limit, for a call that sets none.

    Returns:
        Keyword arguments for ``messages.create``.

    Raises:
        ValueError: A system message comes after a turn, a role is unknown,
            or the last message is not the user's (Claude takes no
            prefilled answer).
    """
    system: list[str] = []
    turns: list[dict[str, Any]] = []
    for message in messages:
        role = message["role"]
        if role == "system":
            if turns:
                raise ValueError("Claude takes the system text first, before any turn")
            system.append(message["content"])
        elif role in ("user", "assistant"):
            turns.append({"role": role, "content": [{"type": "text", "text": message["content"]}]})
        else:
            raise ValueError(f"Claude takes no message with the role '{role}'")
    if not turns or turns[-1]["role"] != "user":
        raise ValueError("Claude takes no prefilled answer: the last message must be the user's")
    turns[-1]["content"][-1]["cache_control"] = dict(_CACHE)
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": kwargs.get("max_tokens", max_tokens),
        "messages": turns,
    }
    if system:
        params["system"] = [
            {"type": "text", "text": "\n\n".join(system), "cache_control": dict(_CACHE)}
        ]
    thinking = THINKING[model]
    if thinking is not None:
        params["thinking"] = dict(thinking)
    schema = kwargs.get("response_schema")
    if schema is not None:
        params["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    return params


def _usage(usage: Any, output_tokens: int | None = None) -> LLMUsage:
    """Token counts from a Messages API usage object."""
    read = getattr(usage, "cache_read_input_tokens", None) or 0
    write = getattr(usage, "cache_creation_input_tokens", None) or 0
    fresh = getattr(usage, "input_tokens", None) or 0
    out = output_tokens if output_tokens is not None else getattr(usage, "output_tokens", None)
    return LLMUsage(
        prompt_tokens=fresh + read + write,
        completion_tokens=out or 0,
        cache_read_tokens=read,
        cache_write_tokens=write,
    )


class AnthropicService:
    """A Claude model as an ``LLMService``.

    Args:
        model: The model, one of ``THINKING``.
        max_tokens: The token limit of a call that sets none.
        timeout: Seconds before a call is given up.
        max_retries: Retries after a failed call.
        api_key: The Anthropic key, for Anthropic's own API.
        vertex_project: The Google Cloud project, for Vertex AI.
        vertex_region: The Vertex AI region, such as ``eu``; None uses
            Anthropic's own API.
        client: An async client to use instead of building one; tests give
            a fake one.

    Raises:
        ValueError: The model is not in ``THINKING``.
        MissingPackageError: The ``anthropic`` package is not installed.
    """

    def __init__(
        self,
        model: str,
        *,
        max_tokens: int,
        timeout: float,
        max_retries: int,
        api_key: str | None = None,
        vertex_project: str | None = None,
        vertex_region: str | None = None,
        client: Any = None,
    ) -> None:
        if model not in THINKING:
            raise ValueError(
                f"no thinking setting is known for the Claude model '{model}'; "
                f"known models: {', '.join(sorted(THINKING))}"
            )
        self.model = model
        self.max_tokens = max_tokens
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise MissingPackageError(
                    "the anthropic provider needs the Python package 'anthropic' "
                    "('anthropic[vertex]' for Vertex AI), which is not installed"
                ) from exc
            if vertex_region is not None:
                client = anthropic.AsyncAnthropicVertex(
                    project_id=vertex_project, region=vertex_region,
                    timeout=timeout, max_retries=max_retries,
                )
            else:
                client = anthropic.AsyncAnthropic(
                    api_key=api_key, timeout=timeout, max_retries=max_retries
                )
        self._client = client

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        """Return the whole answer; see ``LLMService.generate_text``.

        Raises:
            ModelRefusal: The stop reason was ``refusal``.
        """
        params = claude_request(self.model, messages, kwargs, self.max_tokens)
        response = await self._client.messages.create(**params)
        if getattr(response, "usage", None) is not None:
            report_usage(_usage(response.usage))
        stop = claude_stop(response.stop_reason, getattr(response, "stop_details", None))
        if stop.reason == StopReason.REFUSAL:
            raise ModelRefusal(stop)
        return "".join(
            block.text for block in response.content if getattr(block, "type", "") == "text"
        )

    async def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs: Any
    ) -> AsyncIterator[str | LLMUsage | LLMStop]:
        """Stream the answer; see ``LLMService.generate_text_stream``.

        Yields:
            Text chunks (thinking is never yielded), then one ``LLMUsage``
            with the cache counts, then one ``LLMStop``.
        """
        params = claude_request(self.model, messages, kwargs, self.max_tokens)
        stream = await self._client.messages.create(**params, stream=True)
        start_usage: Any = None
        output_tokens: int | None = None
        stop_reason: str | None = None
        stop_details: Any = None
        async for event in stream:
            kind = getattr(event, "type", "")
            if kind == "message_start":
                start_usage = getattr(event.message, "usage", None)
            elif kind == "content_block_delta":
                if getattr(event.delta, "type", "") == "text_delta" and event.delta.text:
                    yield event.delta.text
            elif kind == "message_delta":
                stop_reason = getattr(event.delta, "stop_reason", None) or stop_reason
                stop_details = getattr(event.delta, "stop_details", None) or stop_details
                if getattr(event, "usage", None) is not None:
                    output_tokens = getattr(event.usage, "output_tokens", None)
        if start_usage is not None or output_tokens is not None:
            yield _usage(start_usage, output_tokens)
        yield claude_stop(stop_reason, stop_details)
