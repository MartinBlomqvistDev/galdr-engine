"""Mock text and speech service for tests and offline play, no network."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import AsyncIterator
from typing import TextIO

from pydantic import BaseModel

from galdr.services.interfaces import LLMService, LLMStop, StopReason, TTSService, VoiceParams

DEFAULT_RESPONSE = "Mock AI response"


class MockStreamError(RuntimeError):
    """Raised by the mock stream when it was told to fail."""


class MockReply(BaseModel):
    """A written narrator reply and why the mock says the model stopped.

    Attributes:
        text: The reply, word for word.
        stop: The stop reason the stream reports after the reply; ``max_tokens``
            stands for an answer the token cap cut.
    """

    text: str
    stop: StopReason = StopReason.END


def _chunks(text: str) -> list[str]:
    """Split a text into word chunks, each with its trailing whitespace.

    Args:
        text: The answer to stream.

    Returns:
        Chunks that join back to ``text`` (leading whitespace aside).
    """
    return re.findall(r"\S+\s*", text)


class MockAIService(LLMService, TTSService):
    """A scripted model and a silent speech synthesizer.

    Answers come from a queue, one per call to either text method; when the
    queue is empty ``next_response`` is the answer. A written narrator reply
    (``mock_reply``) goes only to the stream, which is how the engine calls
    its narrator, so a test can give the narrator exact words, such as a
    sentence a guard must catch, while the same mock answers the intent
    calls from the queue. The stream yields the answer word by word, then an
    ``LLMStop`` (``end`` unless the written reply says otherwise), and can be
    told to fail after a number of chunks. The mock makes no network call
    and never retries.
    With ``show_prompt`` set, every call writes the full message list it
    received to that text stream, so a run without a model still shows what
    a model would have been sent.

    Args:
        responses: Answers to give, in order, to either text method.
        replies: Written narrator replies, in order; each streamed call
            takes the next one before it reads ``responses``. A plain text
            ends with the stop reason ``end``.
        fail_after_chunks: Make every stream raise ``MockStreamError`` after
            this many chunks; 0 fails before the first chunk. None never fails.
        show_prompt: A text stream to write each call's messages to.
    """

    def __init__(
        self,
        responses: list[str] | None = None,
        fail_after_chunks: int | None = None,
        show_prompt: TextIO | None = None,
        replies: list[str | MockReply] | None = None,
    ) -> None:
        self.responses: deque[str] = deque(responses or [])
        self.replies: deque[str | MockReply] = deque(replies or [])
        self.next_response = DEFAULT_RESPONSE
        self.fail_after_chunks = fail_after_chunks
        self.show_prompt = show_prompt
        self.last_messages: list[dict[str, str]] = []
        self.requests: list[list[dict[str, str]]] = []

    def mock_reply(self, text: str, stop: StopReason = StopReason.END) -> None:
        """Write the narrator's next reply: the next streamed call answers ``text``.

        Args:
            text: The reply, word for word.
            stop: Why the stream says the model stopped; ``max_tokens``
                makes the reply one the token cap cut.
        """
        self.replies.append(MockReply(text=text, stop=stop))

    def _answer(
        self, messages: list[dict[str, str]], kwargs: dict, stream: bool = False
    ) -> str | MockReply:
        """Record a call and take its answer: a written reply on a stream, else the queue."""
        self.last_messages = messages
        self.requests.append(messages)
        if self.show_prompt is not None:
            self.show_prompt.write(
                "--- request "
                + json.dumps(dict(sorted(kwargs.items())), ensure_ascii=False)
                + " ---\n"
            )
            for message in messages:
                self.show_prompt.write(f"[{message['role']}]\n{message['content']}\n")
            self.show_prompt.write("--- end of request ---\n")
        if stream and self.replies:
            return self.replies.popleft()
        return self.responses.popleft() if self.responses else self.next_response

    async def generate_text(self, messages: list[dict[str, str]], **kwargs) -> str:
        answer = self._answer(messages, kwargs)
        return answer.text if isinstance(answer, MockReply) else answer

    async def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs
    ) -> AsyncIterator[str | LLMStop]:
        answer = self._answer(messages, kwargs, stream=True)
        reply = answer if isinstance(answer, MockReply) else MockReply(text=answer)
        chunks = _chunks(reply.text)
        for index, chunk in enumerate(chunks):
            if self.fail_after_chunks is not None and index >= self.fail_after_chunks:
                raise MockStreamError(f"mock stream failed after {index} chunks")
            yield chunk
        if self.fail_after_chunks is not None and self.fail_after_chunks >= len(chunks):
            raise MockStreamError(f"mock stream failed after {len(chunks)} chunks")
        yield LLMStop(reason=reply.stop, raw=reply.stop.value)

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        return b"fake_audio_data"
