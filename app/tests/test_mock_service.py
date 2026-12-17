"""The scripted mock model: one answer per call, streams that fail on request."""

from __future__ import annotations

import asyncio
import io

import pytest

from galdr.services.interfaces import LLMService
from galdr.services.mock_service import DEFAULT_RESPONSE, MockAIService, MockStreamError

MESSAGES = [{"role": "system", "content": "Direction."}, {"role": "user", "content": "Hello."}]


def _stream(mock: MockAIService) -> tuple[list[str], Exception | None]:
    chunks: list[str] = []

    async def run() -> None:
        async for chunk in mock.generate_text_stream(MESSAGES, max_tokens=10):
            if isinstance(chunk, str):
                chunks.append(chunk)

    try:
        asyncio.run(run())
    except MockStreamError as exc:
        return chunks, exc
    return chunks, None


def test_mock_implements_the_streaming_contract():
    assert isinstance(MockAIService(), LLMService)


def test_answers_come_from_the_queue_one_per_call():
    mock = MockAIService(["First.", "Second answer."])
    assert asyncio.run(mock.generate_text(MESSAGES)) == "First."
    assert "".join(_stream(mock)[0]) == "Second answer."
    assert asyncio.run(mock.generate_text(MESSAGES)) == DEFAULT_RESPONSE
    assert len(mock.requests) == 3


def test_stream_yields_word_chunks_that_join_to_the_answer():
    chunks, error = _stream(MockAIService(["The door opens slowly."]))
    assert chunks == ["The ", "door ", "opens ", "slowly."]
    assert error is None


@pytest.mark.parametrize("after, expected", [(0, []), (2, ["The ", "door "]), (4, ["The ", "door ", "opens ", "slowly."])])
def test_stream_fails_after_the_given_number_of_chunks(after, expected):
    chunks, error = _stream(MockAIService(["The door opens slowly."], fail_after_chunks=after))
    assert chunks == expected
    assert isinstance(error, MockStreamError)


def test_show_prompt_writes_the_full_request():
    out = io.StringIO()
    asyncio.run(MockAIService(show_prompt=out).generate_text(MESSAGES, max_tokens=10))
    text = out.getvalue()
    assert '"max_tokens": 10' in text
    assert "[system]\nDirection." in text
    assert "[user]\nHello." in text


def test_a_written_reply_goes_to_the_narrator_stream_and_not_to_the_intent_call():
    mock = MockAIService(["go_still"], replies=["Ni ser en robot."])
    mock.mock_reply("Den står still.")
    assert asyncio.run(mock.generate_text(MESSAGES)) == "go_still"
    assert "".join(_stream(mock)[0]) == "Ni ser en robot."
    assert "".join(_stream(mock)[0]) == "Den står still."
    assert "".join(_stream(mock)[0]) == DEFAULT_RESPONSE
    assert len(mock.requests) == 4
