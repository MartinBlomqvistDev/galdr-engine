"""The engine's own words come from the scenario's language package."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Consequence, Scenario
from galdr.core.state import Ability, GameState
from galdr.core.turn import InputEvent
from galdr.services.mock_service import MockAIService


def _scenario(**fields: Any) -> Scenario:
    """One room with one action that leads to a second room; extra top-level fields.

    A scenario in another language than en-GB gets ``narrator_input: outcome``
    unless the fields choose, since the legacy prompt is English only.
    """
    if fields.get("language", "en-GB") != "en-GB":
        fields.setdefault("narrator_input", "outcome")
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


def test_a_swedish_format_1_scenario_without_narrator_input_stops_loading():
    with pytest.raises(ValueError, match="a sv-SE scenario needs narrator_input: outcome"):
        _scenario(language="sv-SE", narrator_input="legacy")
    fields = _scenario().model_dump(exclude={"narrator_input"})
    fields["language"] = "sv-SE"
    with pytest.raises(ValueError, match="original English prompt"):
        Scenario.model_validate(fields)
    assert Scenario.model_validate({**fields, "narrator_input": "outcome"}).language == "sv-SE"
    assert _scenario().narrator_input == "legacy"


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
    with pytest.raises(ValueError, match="no engine language package for de-DE"):
        _scenario(language="de-DE")


def test_the_token_limit_follows_the_language():
    node = _scenario().nodes["first"]
    assert _engine(_scenario())._max_tokens(node) == 450
    assert _engine(_scenario(language="sv-SE"))._max_tokens(node) == 540
    node.max_response_length = 40
    assert _engine(_scenario(language="sv-SE"))._max_tokens(node) == 80



async def _spoken_sentences(engine: GaldrEngine, session_id: str, line: str) -> list[str]:
    """Play one line and return the generated sentences in the order they were spoken."""
    sentences: list[str] = []

    async def sink(segment, stream):
        if stream is not None:
            sentences.extend([s async for s in stream])

    await engine.process_turn(session_id, InputEvent.say(line), sink=sink)
    return sentences


def test_the_narrator_is_split_with_the_language_abbreviations():
    for language, said in [
        ("sv-SE", ["Ni ser t.ex. en robot.", "Den står still."]),
        ("en-GB", ["Ni ser t.ex.", "en robot.", "Den står still."]),
    ]:
        ai = MockAIService(["Ni ser t.ex. en robot. Den står still."])
        engine = GaldrEngine(_scenario(language=language, unmatched_input="generate"), ai, ai)
        state = engine.create_session(rng_seed=1)
        assert asyncio.run(_spoken_sentences(engine, state.session_id, "hej")) == said, language


def test_the_outcome_message_is_written_in_the_scenario_language():
    for language, words, foreign in [
        ("sv-SE", ["[Utfall]", "Traveler handlade.", "Handling: Go on", "inget slag behövdes"],
         ["[Outcome]", "Actor:", "Result:", "[Arrival]"]),
        ("en-GB", ["[Outcome]", "Actor: Traveler", "Action: Go on", "no roll was needed"],
         ["[Utfall]", "handlade", "[Ankomst]"]),
    ]:
        ai = MockAIService()
        scenario = _scenario(
            language=language, narrator_input="outcome", unmatched_input="generate"
        )
        scenario.nodes["second"].opening_text = ""
        engine = GaldrEngine(scenario, ai, ai)
        state = engine.create_session(rng_seed=1)
        asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("go_on")))
        user = ai.last_messages[-1]["content"]
        for word in words:
            assert word in user, (language, word)
        for word in foreign:
            assert word not in user, (language, word)


def test_a_rolled_outcome_names_the_ability_in_the_scenario_language():
    for language, said, foreign in [
        ("sv-SE", "Resultat (visdom): ", "wisdom"),
        ("en-GB", "Result (wisdom): ", "visdom"),
    ]:
        ai = MockAIService()
        scenario = _scenario(
            language=language, narrator_input="outcome", unmatched_input="generate"
        )
        action = scenario.nodes["first"].actions[0]
        action.skill_check, action.dc, action.failure_node = Ability.WISDOM, 10, "second"
        scenario.nodes["second"].opening_text = ""
        engine = GaldrEngine(scenario, ai, ai)
        state = engine.create_session(rng_seed=1)
        asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("go_on")))
        user = ai.last_messages[-1]["content"]
        assert said in user, language
        assert foreign not in user, language


def test_the_geofence_direction_is_in_the_scenario_language():
    for language, arrived, approaching in [
        ("en-GB", "[The player is 0m from the target.", "[The player is 60m away."),
        ("sv-SE", "[Spelaren är 0m från målpunkten.", "[Spelaren är 60m bort."),
    ]:
        scenario = _scenario(language=language)
        scenario.sources.geo = True
        node = scenario.nodes["first"]
        node.geo_lat, node.geo_lon, node.geo_radius_meters = 55.0, 14.0, 50.0
        engine = _engine(scenario)
        state = engine.create_session(rng_seed=1)
        state.player_lat, state.player_lon = 55.0, 14.0
        assert asyncio.run(engine._check_geofence(state, node)).startswith(arrived)
        state.player_lat = 55.0 + 60 / 111_195
        assert asyncio.run(engine._check_geofence(state, node)).startswith(approaching)


def test_state_changes_are_events_reported_in_the_scenario_language():
    consequences = [
        Consequence(type="set_flag", key="door_open", value=True),
        Consequence(type="add_item", item_name="Glass Blade"),
        Consequence(type="modify_hp", amount=-3),
        Consequence(type="modify_pressure", amount=2),
        Consequence(type="modify_lo_trust", amount=-1),
        Consequence(type="crystallize_stats"),
    ]
    state = GameState()
    events = [c.apply(state) for c in consequences]
    assert [e.kind for e in events] == [
        "flag_set", "item_gained", "hp_lost", "counter_raised", "counter_lowered",
        "stats_crystallized",
    ]
    assert events[2].slots == {"amount": 3, "now": 17}
    english = [_engine(_scenario())._describe(e) for e in events]
    swedish = [_engine(_scenario(language="sv-SE"))._describe(e) for e in events]
    assert english == [
        "Flag 'door_open' set to True",
        "You got: Glass Blade",
        "You lost 3 HP (now: 17)",
        "pressure rose to 2",
        "lo_trust fell to 2",
        "Ability scores crystallized from the actions taken",
    ]
    assert swedish[0] == "Flagga 'door_open' satt till True"
    assert swedish[2] == "Du förlorade 3 HP (nu: 17)"


def test_a_turn_reports_its_state_changes_in_the_scenario_language():
    scenario = _scenario(language="sv-SE")
    scenario.nodes["first"].actions[0].consequences = [
        Consequence(type="set_flag", key="gick_vidare", value=True)
    ]
    engine = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("go_on")))
    assert result.effects == ["Flagga 'gick_vidare' satt till True"]


def test_the_matcher_words_come_from_the_language():
    from galdr.core.engine import _content_words
    from galdr.pkg.lang import load_lang

    en, sv = load_lang("en-GB").pack.matcher, load_lang("sv-SE").pack.matcher
    line = "what is that, egentligen? Öppna luckan"
    assert _content_words(line, en) == {"egentligen", "öppna", "luckan"}
    assert _content_words(line, sv) == {"what", "that", "öppna", "luckan"}
    short = en.model_copy(update={"min_prefix": 6})
    assert _content_words(line, short) == {"egentligen", "luckan"}


def test_outside_sources_are_off_unless_the_scenario_turns_them_on():
    from galdr.pkg.schemas import Sources

    scenario = _scenario(language="sv-SE", unmatched_input="generate")
    assert scenario.sources == Sources()
    assert not (scenario.sources.daylight or scenario.sources.weather or scenario.sources.geo)
    node = scenario.nodes["first"]
    node.geo_lat, node.geo_lon = 55.0, 14.0
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.say("Hmm.", 55.0, 14.0)))
    user = ai.last_messages[-1]["content"]
    assert "[Ambient" not in user and "[Spelaren" not in user and "[The player" not in user


def test_calloused_turns_on_daylight_only():
    from galdr.core.nodes import Scenario as LoadedScenario

    path = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    sources = LoadedScenario.load_from_file(path).sources
    assert (sources.daylight, sources.weather, sources.geo) == (True, False, False)
