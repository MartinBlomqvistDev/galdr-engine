"""What the player hears when the narrator model fails."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.services.interfaces import VoiceParams

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "calloused_prologue.json"
FALLBACK = "The signal breaks up for a moment."


class FailingLLM:
    """Narrator that raises, optionally after streaming some chunks."""

    def __init__(self, chunks_before_error: list[str] | None = None) -> None:
        self.chunks_before_error = chunks_before_error or []

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        raise RuntimeError("model down")

    async def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs: Any
    ) -> AsyncIterator[str]:
        for chunk in self.chunks_before_error:
            yield chunk
        raise RuntimeError("stream cut")


class NoStreamFailingLLM(FailingLLM):
    """Narrator whose every call raises before any text."""


class RecordingTTS:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.spoken.append(text)
        return b"audio"


def _setup(llm: Any, fallback_line: str = "", node_id: str = "the_dark"):
    scenario = Scenario.load_from_file(SCENARIO_PATH)
    scenario.fallback_line = fallback_line
    tts = RecordingTTS()
    engine = GaldrEngine(scenario, llm, tts)
    state = engine.create_session(rng_seed=4)
    state.current_node_id = node_id
    return engine, state, tts, scenario


def _narrator_entries(state) -> list[str]:
    return [e.text for e in state.dialog_history if e.speaker != "player"]


def _drain(stream: AsyncIterator[str]) -> list[str]:
    async def run() -> list[str]:
        return [chunk async for chunk in stream]
    return asyncio.run(run())


def test_failing_model_without_fallback_line_says_nothing(caplog):
    engine, state, tts, _ = _setup(NoStreamFailingLLM())
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        # go_still leads to cryo_room on both outcomes, a node without opening text
        response = asyncio.run(engine.process_input(state.session_id, "go_still"))
    assert response.dice_result is not None
    assert response.text == ""
    assert tts.spoken == []
    assert _narrator_entries(state) == []
    assert "fallback_line is empty" in caplog.text


@pytest.mark.parametrize(
    ("node_id", "line"),
    [("the_dark", "go_still"), ("cryo_room", "take_it_in"), ("cryo_room", "Hmm.")],
)
def test_failing_model_never_speaks_direction_or_numbers(node_id, line):
    engine, state, tts, scenario = _setup(NoStreamFailingLLM(), FALLBACK, node_id=node_id)
    node = scenario.get_node(node_id)
    response = asyncio.run(engine.process_input(state.session_id, line))
    assert response.text == FALLBACK
    assert tts.spoken == [FALLBACK]
    spoken = " ".join(tts.spoken)
    assert node.system_prompt[:40] not in spoken
    assert not any(ch.isdigit() for ch in spoken)
    assert "[" not in spoken


def test_failing_model_on_entry_says_nothing_without_fallback_line():
    engine, state, tts, _ = _setup(NoStreamFailingLLM(), node_id="cryo_room")
    response = asyncio.run(engine.enter_node(state.session_id))
    assert response.text == ""
    assert tts.spoken == []
    assert _narrator_entries(state) == []


def test_stream_error_before_any_text_yields_the_fallback_line():
    engine, state, _, _ = _setup(FailingLLM(), FALLBACK, node_id="cryo_room")
    _, stream = asyncio.run(engine.process_input_stream(state.session_id, "Hmm."))
    assert _drain(stream) == [FALLBACK]
    assert _narrator_entries(state) == [FALLBACK]


def test_stream_error_before_any_text_without_fallback_line_yields_nothing():
    engine, state, _, _ = _setup(FailingLLM(), node_id="cryo_room")
    _, stream = asyncio.run(engine.process_input_stream(state.session_id, "Hmm."))
    assert _drain(stream) == []
    assert _narrator_entries(state) == []


def test_stream_error_after_two_chunks_adds_nothing():
    """Both sentences the model finished before it failed are spoken, and no
    fallback line follows."""
    chunks = ["The pods hum. ", "Frost creeps along the glass."]
    engine, state, _, _ = _setup(FailingLLM(chunks), FALLBACK, node_id="cryo_room")
    _, stream = asyncio.run(engine.process_input_stream(state.session_id, "Hmm."))
    assert _drain(stream) == ["The pods hum.", "Frost creeps along the glass."]
    assert _narrator_entries(state) == ["The pods hum. Frost creeps along the glass."]


def test_stream_error_mid_sentence_leaves_the_open_sentence_unspoken():
    chunks = ["The pods hum. ", "Frost creeps along"]
    engine, state, _, _ = _setup(FailingLLM(chunks), FALLBACK, node_id="cryo_room")
    _, stream = asyncio.run(engine.process_input_stream(state.session_id, "Hmm."))
    assert _drain(stream) == ["The pods hum."]
    assert _narrator_entries(state) == ["The pods hum."]


def test_fallback_line_loads_from_scenario_data():
    data = Scenario.load_from_file(SCENARIO_PATH).model_dump()
    data["fallback_line"] = FALLBACK
    assert Scenario.model_validate(data).fallback_line == FALLBACK


def test_without_fallback_line_the_language_package_line_is_said():
    engine, state, tts, scenario = _setup(NoStreamFailingLLM())
    scenario.fallback_line = None
    line = engine.lang.text("engine_lines.fallback")
    assert line == "Sorry, I lost the thread."
    response = asyncio.run(engine.process_input(state.session_id, "go_still"))
    assert response.text == line
    assert tts.spoken == [line]


def test_a_swedish_scenario_falls_back_on_the_swedish_line():
    from galdr.services.mock_service import MockAIService

    data = Scenario.load_from_file(SCENARIO_PATH).model_dump()
    data.update(language="sv-SE", narrator_input="outcome", fallback_line=None)
    scenario = Scenario.model_validate(data)
    scenario.nodes["cryo_room"].forbidden_topics = ["religion"]
    ai = MockAIService(["Kylan biter. Din religion betyder inget här."])
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=4)
    state.current_node_id = "cryo_room"
    response = asyncio.run(engine.process_input(state.session_id, "Hmm."))
    assert response.text == "Kylan biter. Förlåt, jag tappade tråden."
