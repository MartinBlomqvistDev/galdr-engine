"""What the player hears when the narrator model fails."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, Segment
from galdr.runtime.providers import SilentTTS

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


def _setup(llm: Any, fallback_line: str = "", node_id: str = "the_dark"):
    scenario = Scenario.load_from_file(SCENARIO_PATH)
    scenario.fallback_line = fallback_line
    engine = GaldrEngine(scenario, llm, SilentTTS())
    state = engine.create_session(rng_seed=4)
    state.current_node_id = node_id
    return engine, state, scenario


def _narrator_entries(state) -> list[str]:
    return [e.text for e in state.dialog_history if e.speaker != "player"]


def _heard(engine: GaldrEngine, state: GameState, line: str) -> list[str]:
    """What a client that speaks while the model writes gets, piece by piece."""
    pieces: list[str] = []

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        if stream is None:
            pieces.append(segment.text)
            return
        async for sentence in stream:
            pieces.append(sentence)

    asyncio.run(engine.process_turn(state.session_id, InputEvent.say(line), sink=sink))
    return pieces


def test_failing_model_without_fallback_line_says_nothing(caplog):
    engine, state, _ = _setup(NoStreamFailingLLM())
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        # go_still leads to cryo_room on both outcomes, a node without opening text
        response = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("go_still")))
    assert response.dice is not None
    assert response.text == ""
    assert response.segments == []
    assert _narrator_entries(state) == []
    assert "fallback_line is empty" in caplog.text


@pytest.mark.parametrize(
    ("node_id", "line"),
    [("the_dark", "go_still"), ("cryo_room", "take_it_in"), ("cryo_room", "Hmm.")],
)
def test_failing_model_never_speaks_direction_or_numbers(node_id, line):
    engine, state, scenario = _setup(NoStreamFailingLLM(), FALLBACK, node_id=node_id)
    node = scenario.get_node(node_id)
    response = asyncio.run(engine.process_turn(state.session_id, InputEvent.say(line)))
    spoken = response.text
    assert spoken == FALLBACK
    assert node.system_prompt[:40] not in spoken
    assert not any(ch.isdigit() for ch in spoken)
    assert "[" not in spoken


def test_failing_model_on_entry_says_nothing_without_fallback_line():
    engine, state, _ = _setup(NoStreamFailingLLM(), node_id="cryo_room")
    response = asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    assert response.text == ""
    assert response.segments == []
    assert _narrator_entries(state) == []


def test_stream_error_before_any_text_yields_the_fallback_line():
    engine, state, _ = _setup(FailingLLM(), FALLBACK, node_id="cryo_room")
    assert _heard(engine, state, "Hmm.") == [FALLBACK]
    assert _narrator_entries(state) == [FALLBACK]


def test_stream_error_before_any_text_without_fallback_line_yields_nothing():
    engine, state, _ = _setup(FailingLLM(), node_id="cryo_room")
    assert _heard(engine, state, "Hmm.") == []
    assert _narrator_entries(state) == []


def test_stream_error_after_two_chunks_adds_nothing():
    """Both sentences the model finished before it failed are spoken, and no
    fallback line follows."""
    chunks = ["The pods hum. ", "Frost creeps along the glass."]
    engine, state, _ = _setup(FailingLLM(chunks), FALLBACK, node_id="cryo_room")
    assert _heard(engine, state, "Hmm.") == ["The pods hum.", "Frost creeps along the glass."]
    assert _narrator_entries(state) == ["The pods hum. Frost creeps along the glass."]


def test_stream_error_mid_sentence_leaves_the_open_sentence_unspoken():
    chunks = ["The pods hum. ", "Frost creeps along"]
    engine, state, _ = _setup(FailingLLM(chunks), FALLBACK, node_id="cryo_room")
    assert _heard(engine, state, "Hmm.") == ["The pods hum."]
    assert _narrator_entries(state) == ["The pods hum."]


def test_fallback_line_loads_from_scenario_data():
    data = Scenario.load_from_file(SCENARIO_PATH).model_dump()
    data["fallback_line"] = FALLBACK
    assert Scenario.model_validate(data).fallback_line == FALLBACK


def test_without_fallback_line_the_language_package_line_is_said():
    engine, state, scenario = _setup(NoStreamFailingLLM())
    scenario.fallback_line = None
    line = engine.lang.text("engine_lines.fallback")
    assert line == "Sorry, I lost the thread."
    response = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("go_still")))
    assert response.text == line


def test_a_swedish_scenario_falls_back_on_the_swedish_line():
    from galdr.services.mock_service import MockAIService

    data = Scenario.load_from_file(SCENARIO_PATH).model_dump()
    data.update(language="sv-SE", fallback_line=None)
    scenario = Scenario.model_validate(data)
    scenario.nodes["cryo_room"].forbidden_topics = ["religion"]
    ai = MockAIService(["Kylan biter. Din religion betyder inget här."])
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=4)
    state.current_node_id = "cryo_room"
    response = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("Hmm.")))
    assert response.text == "Kylan biter. Förlåt, jag tappade tråden."
