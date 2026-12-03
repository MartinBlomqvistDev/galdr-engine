"""The engine's own words come from the scenario's language package."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.services.mock_service import MockAIService


def _scenario(**fields: Any) -> Scenario:
    """One room with one action that leads to a second room; extra top-level fields."""
    return Scenario.model_validate({
        "id": "rooms",
        "title": "Rooms",
        "description": "Two rooms.",
        "start_node": "first",
        "end_nodes": ["second"],
        "unmatched_input": "listen",
        "nodes": {
            "first": {
                "id": "first",
                "title": "First",
                "description": "d",
                "max_response_length": 300,
                "actions": [{"id": "go_on", "label": "Go on", "target_node": "second"}],
            },
            "second": {"id": "second", "title": "Second", "description": "d"},
        },
        **fields,
    })


def _engine(scenario: Scenario) -> GaldrEngine:
    ai = MockAIService()
    return GaldrEngine(scenario, ai, ai)


def test_a_scenario_without_a_language_is_played_in_en_gb():
    engine = _engine(_scenario())
    assert engine.lang.locale == "en-GB"
    assert engine.listen_line == "What do you do?"


def test_the_listen_line_comes_from_the_language_unless_the_scenario_writes_one():
    swedish = _engine(_scenario(language="sv-SE"))
    assert swedish.listen_line == "Jag lyssnar."
    state = swedish.create_session(rng_seed=1)
    result = asyncio.run(swedish.process_turn(state.session_id, InputEvent.say("vad är det här")))
    assert [s.text for s in result.segments] == ["Jag lyssnar."]
    own = _engine(_scenario(language="sv-SE", listen_line="Radion är öppen."))
    assert own.listen_line == "Radion är öppen."
    assert _engine(_scenario(listen_line="")).listen_line == ""


def test_an_unknown_language_stops_the_scenario():
    with pytest.raises(ValueError):
        _scenario(language="svenska")


def test_the_token_limit_follows_the_language():
    node = _scenario().nodes["first"]
    assert _engine(_scenario())._max_tokens(node) == 450
    assert _engine(_scenario(language="sv-SE"))._max_tokens(node) == 540
    node.max_response_length = 40
    assert _engine(_scenario(language="sv-SE"))._max_tokens(node) == 80



def test_the_narrator_is_split_with_the_language_abbreviations():
    for language, said in [
        ("sv-SE", ["Ni ser t.ex. en robot.", "Den står still."]),
        ("en-GB", ["Ni ser t.ex.", "en robot.", "Den står still."]),
    ]:
        ai = MockAIService(["Ni ser t.ex. en robot. Den står still."])
        engine = GaldrEngine(_scenario(language=language, unmatched_input="generate"), ai, ai)
        state = engine.create_session(rng_seed=1)
        sentences: list[str] = []

        async def sink(segment, stream):
            if stream is not None:
                sentences.extend([s async for s in stream])

        asyncio.run(engine.process_turn(state.session_id, InputEvent.say("hej"), sink=sink))
        assert sentences == said, language


def test_the_outcome_message_is_written_in_the_scenario_language():
    for language, words, foreign in [
        ("sv-SE", ["[Utfall]", "Traveler handlade.", "Handling: Go on", "inget slag behövdes"],
         ["[Outcome]", "Actor:", "Result:", "[Arrival]"]),
        ("en-GB", ["[Outcome]", "Actor: Traveler", "Action: Go on", "no roll was needed"],
         ["[Utfall]", "handlade", "[Ankomst]"]),
    ]:
        ai = MockAIService()
        scenario = _scenario(language=language, narrator_input="outcome", unmatched_input="generate")
        scenario.nodes["second"].opening_text = ""
        engine = GaldrEngine(scenario, ai, ai)
        state = engine.create_session(rng_seed=1)
        asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("go_on")))
        user = ai.last_messages[-1]["content"]
        for word in words:
            assert word in user, (language, word)
        for word in foreign:
            assert word not in user, (language, word)


def test_the_geofence_direction_is_in_the_scenario_language():
    for language, arrived, approaching in [
        ("en-GB", "[The player is 0m from the target.", "[The player is 60m away."),
        ("sv-SE", "[Spelaren är 0m från målpunkten.", "[Spelaren är 60m bort."),
    ]:
        scenario = _scenario(language=language)
        node = scenario.nodes["first"]
        node.geo_lat, node.geo_lon, node.geo_radius_meters = 55.0, 14.0, 50.0
        engine = _engine(scenario)
        state = engine.create_session(rng_seed=1)
        state.player_lat, state.player_lon = 55.0, 14.0
        assert asyncio.run(engine._check_geofence(state, node)).startswith(arrived)
        state.player_lat = 55.0 + 60 / 111_195
        assert asyncio.run(engine._check_geofence(state, node)).startswith(approaching)
