import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario, NarrativeNode, NodeAction
from galdr.services.mock_service import MockAIService

@pytest.fixture
def mock_scenario():
    return Scenario(
        id="test",
        title="Test Scenario",
        description="Two-node scenario for the orchestration loop",
        start_node="start",
        nodes={
            "start": NarrativeNode(
                id="start",
                title="Start Node",
                description="Start node",
                system_prompt="Start prompt",
                actions=[
                    NodeAction(id="go", label="Go", target_node="end")
                ]
            ),
            "end": NarrativeNode(
                id="end",
                title="End Node",
                description="End node",
                system_prompt="End prompt"
            )
        }
    )

@pytest.mark.asyncio
async def test_engine_orchestration_loop(mock_scenario):
    # Setup
    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    
    session = engine.create_session("Tester")
    
    # 1. Test entry
    response = await engine.enter_node(session.session_id)
    assert response.text == "Mock AI response"
    assert "llm_gen" in response.step_latencies
    
    # 2. Test input processing
    ai.next_response = "You walk through the door."
    response = await engine.process_input(session.session_id, "go")
    
    # Verify the 8-step loop results
    assert response.text == "You walk through the door."
    assert session.current_node_id == "end"
    
    # Verify latencies are tracked for all steps
    steps = ["gps_ambient", "intent_match", "mechanics", "transition", "llm_gen", "content_filter", "tts"]
    for step in steps:
        assert step in response.step_latencies
        assert response.step_latencies[step] >= 0


def test_every_session_gets_a_logged_seed(mock_scenario, caplog):
    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    with caplog.at_level("INFO", logger="galdr.core.engine"):
        first = engine.create_session("Tester")
        second = engine.create_session("Tester")
    assert isinstance(first.rng_seed, int)
    assert isinstance(second.rng_seed, int)
    assert f"seed {first.rng_seed}" in caplog.text
    assert f"seed {second.rng_seed}" in caplog.text


def test_a_given_seed_is_kept(mock_scenario):
    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    assert engine.create_session("Tester", rng_seed=0).rng_seed == 0


def test_a_logged_seed_replays_the_same_dice(mock_scenario):
    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    first = engine.create_session("Tester")
    replay = engine.create_session("Tester", rng_seed=first.rng_seed)
    assert [first.rng.randint(1, 20) for _ in range(5)] == [replay.rng.randint(1, 20) for _ in range(5)]


def test_unknown_session_reads_the_same_on_every_path(mock_scenario):
    import asyncio

    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    response = asyncio.run(engine.process_input("nope", "go"))
    assert response.error == "session_not_found"
    assert response.text == ""
    assert response.node_id == ""
    assert response.available_actions == []
    assert response.dice_result is None

    partial, stream = asyncio.run(engine.process_input_stream("nope", "go"))

    async def drain():
        return [chunk async for chunk in stream]

    assert (partial.error, partial.text) == ("session_not_found", "")
    assert asyncio.run(drain()) == []
    entered = asyncio.run(engine.enter_node("nope"))
    assert (entered.error, entered.text) == ("session_not_found", "")


def test_a_session_on_a_node_the_scenario_lacks_gets_node_not_found(mock_scenario):
    import asyncio

    from galdr.core.turn import InputEvent

    ai = MockAIService()
    engine = GaldrEngine(mock_scenario, ai, ai)
    session = engine.create_session("Tester")
    session.current_node_id = "gone"
    result = asyncio.run(engine.process_turn(session.session_id, InputEvent.say("go")))
    assert result.error == "node_not_found"
    assert result.segments == []
    response = asyncio.run(engine.process_input(session.session_id, "go"))
    assert (response.error, response.text) == ("node_not_found", "")
