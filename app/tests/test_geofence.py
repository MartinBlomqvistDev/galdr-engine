"""Tester för geofencing."""

from galdr.core.nodes import NarrativeNode, Scenario
from galdr.geo.geofence import (
    GeoPoint,
    calculate_reverb,
    check_proximity,
    find_nearest_nodes,
    haversine_distance,
)


def test_haversine_same_point():
    p = GeoPoint(lat=55.6059, lon=13.0007)
    assert haversine_distance(p, p) == 0.0


def test_haversine_known_distance():
    # Stortorget till Lilla Torg i Malmö (~100m)
    p1 = GeoPoint(lat=55.6059, lon=13.0007)
    p2 = GeoPoint(lat=55.6049, lon=13.0000)
    distance = haversine_distance(p1, p2)
    assert 80 < distance < 200  # Rimligt avstånd


def test_check_proximity_within():
    node = NarrativeNode(
        id="torget",
        title="Stortorget",
        description="Test",
        geo_lat=55.6059,
        geo_lon=13.0007,
        geo_radius_meters=50,
    )
    # Spelare vid samma plats
    player = GeoPoint(lat=55.6059, lon=13.0007)
    result = check_proximity(player, node)
    assert result is not None
    assert result.within_radius is True
    assert result.distance_meters < 1


def test_check_proximity_outside():
    node = NarrativeNode(
        id="torget",
        title="Stortorget",
        description="Test",
        geo_lat=55.6059,
        geo_lon=13.0007,
        geo_radius_meters=30,
    )
    # Spelare 200m bort
    player = GeoPoint(lat=55.608, lon=13.003)
    result = check_proximity(player, node)
    assert result is not None
    assert result.within_radius is False


def test_check_proximity_no_geo():
    node = NarrativeNode(id="test", title="Test", description="Ingen GPS")
    player = GeoPoint(lat=55.6, lon=13.0)
    result = check_proximity(player, node)
    assert result is None


def test_signal_strength():
    node = NarrativeNode(
        id="test", title="Test", description="Test",
        geo_lat=55.6059, geo_lon=13.0007, geo_radius_meters=50,
    )
    # Vid noden
    player_at = GeoPoint(lat=55.6059, lon=13.0007)
    result = check_proximity(player_at, node)
    assert result.signal_strength > 0.9

    # Långt bort
    player_far = GeoPoint(lat=55.610, lon=13.005)
    result_far = check_proximity(player_far, node)
    assert result_far.signal_strength < 0.5


def test_calculate_reverb():
    assert calculate_reverb(0, 50) == 0.05  # Vid noden
    assert calculate_reverb(100, 50) == 0.8  # Utanför
    # Mitt emellan
    mid = calculate_reverb(50, 50)
    assert 0.3 < mid < 0.6


def test_find_nearest_nodes():
    nodes = [
        NarrativeNode(
            id="near", title="Nära", description="",
            geo_lat=55.6059, geo_lon=13.0007, geo_radius_meters=50,
        ),
        NarrativeNode(
            id="far", title="Långt bort", description="",
            geo_lat=55.700, geo_lon=13.100, geo_radius_meters=50,
        ),
        NarrativeNode(
            id="no_geo", title="Ingen GPS", description="",
        ),
    ]
    player = GeoPoint(lat=55.606, lon=13.001)
    results = find_nearest_nodes(player, nodes, max_distance=500)
    assert len(results) == 1
    assert results[0].node_id == "near"


def test_a_radius_of_zero_stops_the_load():
    import pytest
    from pydantic import ValidationError

    for radius in (0, -5):
        with pytest.raises(ValidationError, match="geo_radius_meters"):
            NarrativeNode(id="n", title="N", description="", geo_lat=55.0, geo_lon=13.0,
                          geo_radius_meters=radius)


def test_latitude_and_longitude_zero_are_positions():
    """A node and a player on the equator at longitude 0 still get proximity and reverb."""
    import asyncio

    from galdr.core.engine import GaldrEngine
    from galdr.services.interfaces import VoiceParams
    from galdr.services.mock_service import MockAIService

    class Recorder:
        def __init__(self) -> None:
            self.params: list[VoiceParams] = []

        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            self.params.append(params)
            return b"audio"

    scenario = Scenario.model_validate({
        "id": "eq", "title": "Eq", "description": "",
        "start_node": "zero",
        "sources": {"geo": True},
        "nodes": {"zero": {
            "id": "zero", "title": "Zero", "description": "",
            "geo_lat": 0.0, "geo_lon": 0.0, "geo_radius_meters": 50,
        }},
    })
    tts = Recorder()
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, tts)
    state = engine.create_session(rng_seed=1)
    state.player_lat, state.player_lon = 0.0, 0.0
    assert asyncio.run(engine._check_geofence(state, scenario.nodes["zero"])).startswith(
        "[The player is 0m"
    )
    asyncio.run(engine.process_input(state.session_id, "Hmm.", 0.0, 0.0002))
    assert tts.params and tts.params[-1].reverb > 0.05


def test_the_reverb_follows_the_range_in_radii():
    assert calculate_reverb(100, 50, range_radii=2) == 0.8
    assert abs(calculate_reverb(100, 50, range_radii=4) - 0.425) < 1e-9
    assert calculate_reverb(200, 50, range_radii=4) == 0.8


def test_the_engine_gives_the_reverb_the_game_range():
    """With sources.geofence.range_radii 4, a player 2.5 radii away is not yet at full reverb."""
    import asyncio

    from galdr.core.engine import GaldrEngine
    from galdr.services.interfaces import VoiceParams
    from galdr.services.mock_service import MockAIService

    class Recorder:
        def __init__(self) -> None:
            self.params: list[VoiceParams] = []

        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            self.params.append(params)
            return b"audio"

    reverbs = []
    for geofence in ({}, {"range_radii": 4}):
        scenario = Scenario.model_validate({
            "id": "far", "title": "Far", "description": "",
            "start_node": "place",
            "sources": {"geo": True, "geofence": geofence},
            "nodes": {"place": {
                "id": "place", "title": "Place", "description": "",
                "geo_lat": 55.0, "geo_lon": 14.0, "geo_radius_meters": 50,
            }},
        })
        tts = Recorder()
        ai = MockAIService()
        engine = GaldrEngine(scenario, ai, tts)
        state = engine.create_session(rng_seed=1)
        asyncio.run(engine.process_input(state.session_id, "Hmm.", 55.0 + 125 / 111_195, 14.0))
        reverbs.append(tts.params[-1].reverb)
    assert reverbs[0] == 0.8
    assert 0.05 < reverbs[1] < 0.8


def _two_places(**sources) -> Scenario:
    return Scenario.model_validate({
        "id": "walk", "title": "Walk", "description": "",
        "start_node": "first",
        "sources": {"geo": True, **sources},
        "nodes": {
            "first": {
                "id": "first", "title": "First", "description": "",
                "geo_lat": 55.0, "geo_lon": 14.0, "geo_radius_meters": 50,
                "actions": [{"id": "walk_on", "label": "Walk on", "target_node": "second"}],
            },
            "second": {
                "id": "second", "title": "Second", "description": "",
                "geo_lat": 56.0, "geo_lon": 14.0, "geo_radius_meters": 50,
            },
        },
    })


def test_the_geofence_line_is_computed_against_the_scene_after_the_transition():
    import asyncio

    from galdr.core.engine import GaldrEngine
    from galdr.core.turn import InputEvent
    from galdr.services.mock_service import MockAIService

    ai = MockAIService()
    engine = GaldrEngine(_two_places(), ai, ai)
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.say("walk_on", 56.0, 14.0)))
    assert state.current_node_id == "second"
    assert "[The player is 0m from the target." in ai.last_messages[-1]["content"]


def test_the_approach_threshold_and_range_are_game_data():
    import asyncio

    from galdr.core.engine import GaldrEngine
    from galdr.services.mock_service import MockAIService

    approaching = "[The player is 60m away."
    for sources, expected in [
        ({}, True),
        ({"geofence": {"approach_signal_permille": 500}}, False),
        ({"geofence": {"range_radii": 1}}, False),
        ({"geofence": {"range_radii": 4, "approach_signal_permille": 600}}, True),
    ]:
        scenario = _two_places(**sources)
        ai = MockAIService()
        engine = GaldrEngine(scenario, ai, ai)
        state = engine.create_session(rng_seed=1)
        state.player_lat, state.player_lon = 55.0 + 60 / 111_195, 14.0
        line = asyncio.run(engine._check_geofence(state, scenario.nodes["first"]))
        assert line.startswith(approaching) is expected, sources
