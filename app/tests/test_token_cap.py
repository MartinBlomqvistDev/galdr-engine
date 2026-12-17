"""A sentence the model's token cap cut mid-way is never spoken."""

from __future__ import annotations

import asyncio

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent, TurnResult
from galdr.services.interfaces import StopReason
from galdr.services.mock_service import MockAIService
from galdr.utils.sentence_splitter import split_sentences

FALLBACK = "The signal breaks up for a moment."


def _turn(reply: str, stop: StopReason, fallback_line: str | None = FALLBACK) -> TurnResult:
    scenario = Scenario.model_validate({
        "id": "t", "title": "T", "description": "d", "start_node": "a",
        "fallback_line": fallback_line,
        "nodes": {"a": {"id": "a", "title": "A", "description": "d",
                        "actions": [{"id": "wait", "label": "Wait"}]}},
    })
    llm = MockAIService()
    llm.mock_reply(reply, stop)
    engine = GaldrEngine(scenario, llm, llm)
    state = engine.create_session(rng_seed=1)
    return asyncio.run(engine.process_turn(state.session_id, InputEvent.say("wait")))


def _events(result: TurnResult) -> list[tuple[str, str]]:
    return [(event.kind, event.sentence) for event in result.guard_events]


def test_a_sentence_cut_by_the_token_cap_is_not_spoken():
    result = _turn("The hatch opens. The corridor beyond the", StopReason.MAX_TOKENS)
    assert result.text == "The hatch opens."
    assert _events(result) == [("token_cap", "The corridor beyond the")]


def test_a_cut_first_sentence_gives_the_fallback_line():
    result = _turn("The corridor beyond the", StopReason.MAX_TOKENS)
    assert result.text == FALLBACK
    assert _events(result) == [("token_cap", "The corridor beyond the")]


def test_a_cut_first_sentence_without_a_fallback_line_says_nothing():
    result = _turn("The corridor beyond the", StopReason.MAX_TOKENS, fallback_line="")
    assert result.text == ""


def test_a_finished_last_sentence_at_the_token_cap_is_spoken():
    result = _turn("The hatch opens. Dust settles.", StopReason.MAX_TOKENS)
    assert result.text == "The hatch opens. Dust settles."
    assert _events(result) == [("token_cap", "")]


def test_a_cut_ending_in_an_abbreviation_or_an_ellipsis_is_not_spoken():
    result = _turn("The hatch opens. He turns to Dr.", StopReason.MAX_TOKENS)
    assert result.text == "The hatch opens."
    assert _events(result) == [("token_cap", "He turns to Dr.")]
    result = _turn("The hatch opens. The unit...", StopReason.MAX_TOKENS)
    assert result.text == "The hatch opens."
    assert _events(result) == [("token_cap", "The unit...")]


def test_an_answer_the_model_ended_with_an_ellipsis_is_spoken_whole():
    result = _turn("The hatch opens. The unit waits...", StopReason.END)
    assert result.text == "The hatch opens. The unit waits..."
    assert result.guard_events == []


def test_a_refused_answer_keeps_its_finished_sentences_only():
    result = _turn("The hatch opens. The corridor", StopReason.REFUSAL)
    assert result.text == "The hatch opens."
    assert _events(result) == [("refusal", "The corridor")]


def test_an_answer_the_model_ended_itself_is_spoken_whole():
    result = _turn("The hatch opens. Then the corridor", StopReason.END)
    assert result.text == "The hatch opens. Then the corridor"
    assert result.guard_events == []


def test_the_splitter_asks_before_it_says_an_unfinished_last_sentence():
    async def chunks():
        for chunk in ("The hatch opens. ", "The corridor"):
            yield chunk

    async def run(say: bool) -> tuple[list[str], list[str]]:
        asked: list[str] = []

        def unfinished(sentence: str) -> bool:
            asked.append(sentence)
            return say

        said = [s async for s in split_sentences(chunks(), (), unfinished)]
        return said, asked

    assert asyncio.run(run(False)) == (["The hatch opens."], ["The corridor"])
    assert asyncio.run(run(True)) == (["The hatch opens.", "The corridor"], ["The corridor"])
