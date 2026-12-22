"""The rules of a turn as the engine applies them, on small hand-built scenarios."""

from __future__ import annotations

import asyncio

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.services.mock_service import MockAIService


def _gate_scenario() -> Scenario:
    """A door whose far side needs a key flag; opening it costs HP and sets a flag."""
    return Scenario.model_validate({
        "id": "gate",
        "title": "Gate",
        "description": "Entry conditions on the far side of a door.",
        "start_node": "hall",
        "nodes": {
            "hall": {
                "id": "hall",
                "title": "Hall",
                "description": "d",
                "actions": [{
                    "id": "open_the_door",
                    "label": "Open the door",
                    "target_node": "vault",
                    "consequences": [
                        {"type": "modify_hp", "amount": -3},
                        {"type": "set_flag", "key": "door_tried", "value": True},
                    ],
                }],
            },
            "vault": {
                "id": "vault",
                "title": "Vault",
                "description": "d",
                "entry_conditions": [{"type": "flag", "key": "has_key", "value": True}],
            },
        },
    })


def _engine(scenario: Scenario) -> tuple[GaldrEngine, MockAIService]:
    ai = MockAIService()
    return GaldrEngine(scenario, ai, ai), ai


def test_blocked_transition_applies_no_consequences_and_is_logged(caplog):
    engine, _ = _engine(_gate_scenario())
    state = engine.create_session(rng_seed=1)
    with caplog.at_level("WARNING", logger="galdr.core.engine"):
        response = asyncio.run(engine.process_input(state.session_id, "open_the_door"))
    assert state.current_node_id == "hall"
    assert state.pc().hp == 20
    assert state.narrative_flags.get_flag("door_tried") is None
    assert response.state_changes == []
    assert "Transition blocked: action open_the_door in hall cannot enter vault" in caplog.text


def test_open_transition_applies_the_consequences():
    engine, _ = _engine(_gate_scenario())
    state = engine.create_session(rng_seed=1)
    state.narrative_flags.set_flag("has_key", True)
    asyncio.run(engine.process_input(state.session_id, "open_the_door"))
    assert state.current_node_id == "vault"
    assert state.pc().hp == 17
    assert state.narrative_flags.get_flag("door_tried") is True


def _loop_scenario() -> Scenario:
    """A room with a wait action that stays, and a door that opens after two turns."""
    return Scenario.model_validate({
        "id": "loop",
        "title": "Loop",
        "description": "Turn counting.",
        "start_node": "room",
        "nodes": {
            "room": {
                "id": "room",
                "title": "Room",
                "description": "d",
                "actions": [
                    {"id": "wait", "label": "Wait", "target_node": "room"},
                    {
                        "id": "leave",
                        "label": "Leave",
                        "target_node": "yard",
                        "conditions": [{"type": "turn", "min": 2, "max": 3}],
                    },
                ],
            },
            "yard": {
                "id": "yard",
                "title": "Yard",
                "description": "d",
                "actions": [{"id": "rest", "label": "Rest", "target_node": "yard"}],
            },
        },
    })


def test_one_exchange_is_one_player_turn():
    engine, _ = _engine(_loop_scenario())
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_input(state.session_id, "wait"))
    assert len(state.dialog_history) == 2
    assert state.player_turns == 1
    assert state.turns_in_node == 1


def test_turns_in_node_start_again_in_a_new_node():
    engine, _ = _engine(_loop_scenario())
    state = engine.create_session(rng_seed=1)
    for _ in range(2):
        asyncio.run(engine.process_input(state.session_id, "wait"))
    asyncio.run(engine.process_input(state.session_id, "leave"))
    assert state.current_node_id == "yard"
    assert state.player_turns == 3
    assert state.turns_in_node == 0


def test_turn_condition_reads_turns_in_the_node_with_min_and_max():
    scenario = _loop_scenario()
    room = scenario.nodes["room"]
    engine, _ = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    seen: list[bool] = []
    for turns in range(5):
        state.turns_in_node = turns
        seen.append("leave" in [a.id for a in room.get_available_actions(state)])
    assert seen == [False, False, True, True, False]


# ---------------------------------------------------------------------------
# process_turn: one set of turn rules for every client
# ---------------------------------------------------------------------------

from pathlib import Path

from galdr.core.turn import InputEvent, SegmentKind, SegmentSource


def _chain_scenario(gate_flag: bool = False) -> Scenario:
    """Start, an action into a bridge with an opening that auto-advances twice.

    ``bridge`` costs 2 HP on entry and leads on to ``hall``, which leads on
    to ``end``, a checkpoint end node. With ``gate_flag`` the hall needs a
    flag the player does not have.
    """
    hall: dict = {
        "id": "hall", "title": "Hall", "description": "d",
        "opening_text": "A long hall.", "auto_next": "end", "auto_delay_seconds": 1.5,
    }
    if gate_flag:
        hall["entry_conditions"] = [{"type": "flag", "key": "pass", "value": True}]
    return Scenario.model_validate({
        "id": "chain", "title": "Chain", "description": "auto_next in the engine.",
        "start_node": "start", "end_nodes": ["end"],
        "nodes": {
            "start": {
                "id": "start", "title": "Start", "description": "d",
                "opening_text": "You stand at the start.",
                "on_enter": [{"type": "modify_hp", "amount": -1}],
                "actions": [{"id": "go", "label": "Go", "target_node": "bridge"}],
            },
            "bridge": {
                "id": "bridge", "title": "Bridge", "description": "d",
                "opening_text": "The bridge sways.", "auto_next": "hall",
                "on_enter": [{"type": "modify_hp", "amount": -2}],
            },
            "hall": hall,
            "end": {
                "id": "end", "title": "End", "description": "d",
                "opening_text": "The end.", "is_checkpoint": True,
            },
        },
    })


def _turn(engine: GaldrEngine, sid: str, event: InputEvent, sink=None):
    return asyncio.run(engine.process_turn(sid, event, sink=sink))


def test_the_engine_follows_auto_next_and_reports_end_and_checkpoint():
    engine, _ = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    _turn(engine, state.session_id, InputEvent.start())
    result = _turn(engine, state.session_id, InputEvent.say("go"))
    assert result.path == ["bridge", "hall", "end"]
    assert [s.text for s in result.segments] == ["The bridge sways.", "A long hall.", "The end."]
    assert [s.delay_seconds for s in result.segments] == [0.0, 0.0, 1.5]
    assert all(s.source == SegmentSource.AUTHORED for s in result.segments)
    assert result.checkpoint and result.ended
    assert state.current_node_id == "end"


def test_rest_follows_auto_next_too():
    engine, _ = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    response = asyncio.run(engine.process_input(state.session_id, "go"))
    assert response.node_id == "end"
    assert response.text == "The bridge sways.\n\nA long hall.\n\nThe end."


def test_auto_next_checks_entry_conditions_and_reports_the_block(caplog):
    engine, _ = _engine(_chain_scenario(gate_flag=True))
    state = engine.create_session(rng_seed=1)
    with caplog.at_level("WARNING", logger="galdr.core.engine"):
        result = _turn(engine, state.session_id, InputEvent.say("go"))
    assert result.path == ["bridge"]
    assert result.blocked == ["hall"]
    assert state.current_node_id == "bridge"
    assert "auto_next from bridge cannot enter hall" in caplog.text


def test_on_enter_runs_once_per_entry_whatever_the_client_calls():
    engine, _ = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.enter_node(state.session_id))
    asyncio.run(engine.enter_node(state.session_id))
    assert state.pc().hp == 19
    asyncio.run(engine.process_input(state.session_id, "go"))
    # the old web client called /enter after every /input
    asyncio.run(engine.enter_node(state.session_id))
    assert state.pc().hp == 17


def test_start_reads_once_started():
    engine, _ = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    first = _turn(engine, state.session_id, InputEvent.start())
    second = _turn(engine, state.session_id, InputEvent.start())
    assert [s.text for s in first.segments] == ["You stand at the start."]
    assert second.segments == [] and second.path == []
    assert second.available_actions == [{"id": "go", "label": "Go"}]


def test_choose_takes_the_action_without_matching():
    engine, ai = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    result = _turn(engine, state.session_id, InputEvent.choose("go"))
    assert result.resolution.method == "choose"
    assert result.resolution.action.id == "go"
    assert state.dialog_history[0].text == "Go"


def test_unmatched_input_follows_the_policy_of_the_node_or_the_scenario():
    said: dict[str, list] = {}
    for policy in ("generate", "listen", "silence"):
        scenario = _chain_scenario()
        scenario.nodes["start"].unmatched_input = policy
        engine, ai = _engine(scenario)
        state = engine.create_session(rng_seed=1)
        result = _turn(engine, state.session_id, InputEvent.say("Hmm."))
        said[policy] = [(s.source, s.kind, s.text) for s in result.segments]
        assert len(ai.requests) == (1 if policy == "generate" else 0)
    assert said["generate"] == [(SegmentSource.GENERATED, SegmentKind.NARRATION, "Mock AI response")]
    assert said["listen"] == [(SegmentSource.AUTHORED, SegmentKind.LISTEN, "What do you do?")]
    assert said["silence"] == []
    scenario = _chain_scenario()
    assert scenario.unmatched_input == "generate" and scenario.nodes["start"].unmatched_input is None


def _scripted_scene_scenario() -> Scenario:
    """A scene with opening text, an action that stays, a roll into a second scene."""
    return Scenario.model_validate({
        "id": "scripted", "title": "Scripted", "description": "Decision 17.",
        "start_node": "dock",
        "nodes": {
            "dock": {
                "id": "dock", "title": "Dock", "description": "d",
                "opening_text": "The dock creaks.",
                "actions": [
                    {"id": "look_around", "label": "Look around"},
                    {"id": "force_hatch", "label": "Force the hatch", "skill_check": "strength",
                     "dc": 10, "target_node": "hold", "failure_node": "hold"},
                    {"id": "walk_in", "label": "Walk in", "target_node": "hold"},
                ],
            },
            "hold": {
                "id": "hold", "title": "Hold", "description": "d",
                "opening_text": "The hold is dark.",
                "actions": [{"id": "wait", "label": "Wait"}],
            },
        },
    })


def test_a_matched_action_that_stays_in_a_scripted_scene_gets_a_reply():
    engine, ai = _engine(_scripted_scene_scenario())
    ai.responses.append("Gulls circle the masts.")
    state = engine.create_session(rng_seed=1)
    result = _turn(engine, state.session_id, InputEvent.say("look_around"))
    assert [(s.source, s.text) for s in result.segments] == [
        (SegmentSource.GENERATED, "Gulls circle the masts.")
    ]


def test_a_roll_into_a_scripted_scene_is_told_briefly_before_the_opening():
    engine, ai = _engine(_scripted_scene_scenario())
    ai.responses.append("The hatch gives.")
    state = engine.create_session(rng_seed=1)
    result = _turn(engine, state.session_id, InputEvent.say("force_hatch"))
    assert result.dice is not None
    assert [(s.source, s.node_id, s.text) for s in result.segments] == [
        (SegmentSource.GENERATED, "hold", "The hatch gives."),
        (SegmentSource.AUTHORED, "hold", "The hold is dark."),
    ]


def test_entering_a_scripted_scene_without_a_roll_reads_it_without_a_model_call():
    engine, ai = _engine(_scripted_scene_scenario())
    state = engine.create_session(rng_seed=1)
    result = _turn(engine, state.session_id, InputEvent.say("walk_in"))
    assert [s.text for s in result.segments] == ["The hold is dark."]
    assert ai.requests == []


def test_the_outcome_before_the_opening_can_be_switched_off():
    scenario = _scripted_scene_scenario()
    scenario.nodes["hold"].narrate_outcome_on_entry = False
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    result = _turn(engine, state.session_id, InputEvent.say("force_hatch"))
    assert [s.text for s in result.segments] == ["The hold is dark."]
    assert ai.requests == []


def test_calloused_keeps_its_listen_line_and_narrates_its_lingering_actions():
    scenario = Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    state.current_node_id = "the_dark"
    unmatched = _turn(engine, state.session_id, InputEvent.say("Hmm."))
    assert [(s.kind, s.text) for s in unmatched.segments] == [(SegmentKind.LISTEN, "What do you do?")]
    lingering = _turn(engine, state.session_id, InputEvent.say("hold_position"))
    assert [s.source for s in lingering.segments] == [SegmentSource.GENERATED]


def test_calloused_reads_only_the_opening_after_a_roll():
    """CALLOUSED's legacy narrator input has no short outcome, so the scenario
    keeps today's behaviour until its composer is replaced (decision 18)."""
    scenario = Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    assert scenario.narrate_outcome_on_entry is False
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=8)
    _turn(engine, state.session_id, InputEvent.start())
    result = _turn(engine, state.session_id, InputEvent.choose("read_the_ground"))
    assert result.dice is not None and result.path[0] == "the_fall"
    first = result.segments[0]
    assert (first.source, first.node_id) == (SegmentSource.AUTHORED, "the_fall")
    assert first.text == scenario.nodes["the_fall"].opening_text


class _BrokenTTS:
    """Speech synthesis that always fails."""

    def __init__(self) -> None:
        self.calls = 0

    async def synthesize(self, text, params) -> bytes:
        self.calls += 1
        raise RuntimeError("speech service down")


def test_a_speech_failure_after_the_resolution_still_returns_the_turn(caplog):
    tts = _BrokenTTS()
    engine = GaldrEngine(_gate_scenario(), MockAIService(), tts)
    state = engine.create_session(rng_seed=1)
    state.narrative_flags.set_flag("has_key", True)
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        response = asyncio.run(engine.process_input(state.session_id, "open_the_door"))
    assert tts.calls == 1
    assert response.node_id == "vault"
    assert response.text == "Mock AI response"
    assert response.audio == b""
    assert state.pc().hp == 17
    assert "Speech synthesis failed after the turn was resolved" in caplog.text


def test_a_failing_sink_still_returns_the_turn_and_records_only_what_was_spoken(caplog):
    engine, ai = _engine(_gate_scenario())
    ai.responses.extend(["First sentence. Second sentence."])
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []

    async def sink(segment, stream):
        async for sentence in stream:
            heard.append(sentence)
            raise RuntimeError("speaker unplugged")

    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        result = _turn(engine, state.session_id, InputEvent.say("Hmm."), sink=sink)
    assert heard == ["First sentence."]
    assert [s.text for s in result.segments] == ["First sentence."]
    assert state.dialog_history[-1].text == "First sentence."
    assert "Speech failed in hall" in caplog.text


@pytest.mark.parametrize("line", ["The signal fades.", ""])
def test_a_narrator_request_that_cannot_be_built_says_the_fallback_line(
    caplog, monkeypatch, line,
):
    scenario = _gate_scenario()
    scenario.fallback_line = line
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)

    def broken(*args, **kwargs):
        raise KeyError("missing prompt part")

    heard: list[str] = []

    async def sink(segment, stream):
        assert stream is None
        heard.append(segment.text)

    monkeypatch.setattr(engine, "_compose", broken)
    with caplog.at_level("ERROR", logger="galdr.core.engine"):
        result = _turn(engine, state.session_id, InputEvent.say("open_the_door"), sink=sink)
    said = [line] if line else []
    assert not result.error and [s.text for s in result.segments] == said and heard == said
    assert [s.source for s in result.segments] == [SegmentSource.AUTHORED for _ in said]
    assert [d.text for d in state.dialog_history if d.speaker != "player"] == said
    assert state.player_turns == 1 and state.pc().hp == 20
    assert ai.requests == []
    assert "Narrator request for hall could not be built" in caplog.text


def test_a_forbidden_word_in_the_stream_never_reaches_the_consumer():
    scenario = _gate_scenario()
    scenario.nodes["hall"].forbidden_topics = ["religion"]
    scenario.fallback_line = "The signal fades."
    ai = MockAIService(["The hall is quiet. Your religion means nothing here. Dust falls."])
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []

    async def sink(segment, stream):
        async for sentence in stream:
            heard.append(sentence)

    result = _turn(engine, state.session_id, InputEvent.say("Hmm."), sink=sink)
    assert heard == ["The hall is quiet.", "The signal fades.", "Dust falls."]
    assert not any("religion" in s for s in heard)
    assert [e.kind for e in result.guard_events] == ["forbidden_topic"]
    assert "religion" not in state.dialog_history[-1].text


def test_clients_hold_no_turn_rules():
    """The voice loop and the server only send inputs and present results."""
    app_dir = Path(__file__).resolve().parents[1]
    rules = ("auto_next", "opening_text", "end_nodes", "is_checkpoint", "on_enter", "record_dialog")
    for rel in ("voice_play.py", "galdr/api/routes.py", "galdr/api/websocket.py"):
        source = (app_dir / rel).read_text(encoding="utf-8")
        assert not [r for r in rules if r in source], rel
    html = (app_dir / "static" / "index.html").read_text(encoding="utf-8")
    assert "/enter`" in html  # the first scene is entered once, at session start
    assert html.count("/enter`") == 1


class _SlowLLM(MockAIService):
    """A narrator that takes a moment per sentence, so turns could interleave."""

    async def generate_text_stream(self, messages, **kwargs):
        for chunk in ("Time passes. ", "Nothing moves."):
            await asyncio.sleep(0.02)
            yield chunk


def test_two_inputs_at_once_run_one_after_the_other():
    llm = _SlowLLM()
    engine = GaldrEngine(_loop_scenario(), llm, llm)
    state = engine.create_session(rng_seed=1)

    async def both():
        return await asyncio.gather(
            engine.process_turn(state.session_id, InputEvent.say("wait")),
            engine.process_turn(state.session_id, InputEvent.say("wait")),
        )

    first, second = asyncio.run(both())
    speakers = [e.speaker for e in state.dialog_history]
    assert speakers == ["player", "Narrator", "player", "Narrator"]
    assert state.player_turns == 2
    assert [first.resolution.method, second.resolution.method] == ["exact", "exact"]


# ---------------------------------------------------------------------------
# The written wait line
# ---------------------------------------------------------------------------

class _LateLLM(MockAIService):
    """A narrator whose first chunk comes after a pause."""

    def __init__(self, pause: float) -> None:
        super().__init__()
        self.pause = pause

    async def generate_text_stream(self, messages, **kwargs):
        self.requests.append(messages)
        await asyncio.sleep(self.pause)
        for chunk in ("Time passes. ", "Nothing moves."):
            yield chunk


WAIT = "One moment."


def _waiting_engine(pause: float, scenario: Scenario | None = None) -> GaldrEngine:
    scenario = scenario or _loop_scenario()
    scenario.wait_line = WAIT
    llm = _LateLLM(pause)
    return GaldrEngine(scenario, llm, llm, wait_after_seconds=0.02)


def _hearing_sink(heard: list[str]):
    async def sink(segment, stream):
        if stream is None:
            heard.append(segment.text)
            return
        async for sentence in stream:
            heard.append(sentence)
    return sink


def test_a_late_first_sentence_is_preceded_by_the_wait_line_once():
    engine = _waiting_engine(pause=0.15)
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []
    result = _turn(engine, state.session_id, InputEvent.say("wait"), sink=_hearing_sink(heard))
    assert heard == [WAIT, "Time passes.", "Nothing moves."]
    assert [(s.source, s.kind, s.text) for s in result.segments] == [
        (SegmentSource.AUTHORED, SegmentKind.WAIT, WAIT),
        (SegmentSource.GENERATED, SegmentKind.NARRATION, "Time passes. Nothing moves."),
    ]
    assert WAIT not in [e.text for e in state.dialog_history]


def test_the_wait_line_is_said_once_in_a_turn_with_two_late_beats():
    scenario = Scenario.model_validate({
        "id": "two", "title": "Two", "description": "Two arrivals in one turn.",
        "start_node": "a",
        "nodes": {
            "a": {"id": "a", "title": "A", "description": "d", "auto_next": "b"},
            "b": {"id": "b", "title": "B", "description": "d",
                  "actions": [{"id": "wait", "label": "Wait"}]},
        },
    })
    engine = _waiting_engine(pause=0.1, scenario=scenario)
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []
    result = _turn(engine, state.session_id, InputEvent.start(), sink=_hearing_sink(heard))
    assert heard.count(WAIT) == 1 and heard[0] == WAIT
    assert [s.kind for s in result.segments].count(SegmentKind.WAIT) == 1
    assert len(engine.llm.requests) == 2


def test_no_wait_line_when_the_narrator_is_quick_or_nobody_listens_live():
    quick = _waiting_engine(pause=0.0)
    state = quick.create_session(rng_seed=1)
    heard: list[str] = []
    _turn(quick, state.session_id, InputEvent.say("wait"), sink=_hearing_sink(heard))
    assert WAIT not in heard
    late = _waiting_engine(pause=0.1)
    state = late.create_session(rng_seed=1)
    response = asyncio.run(late.process_input(state.session_id, "wait"))
    assert WAIT not in response.text


def test_no_wait_line_without_a_wait_time():
    scenario = _loop_scenario()
    scenario.wait_line = WAIT
    llm = _LateLLM(0.05)
    engine = GaldrEngine(scenario, llm, llm)
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []
    _turn(engine, state.session_id, InputEvent.say("wait"), sink=_hearing_sink(heard))
    assert heard == ["Time passes.", "Nothing moves."]


def test_closing_the_stream_while_waiting_leaves_no_task_behind():
    engine = _waiting_engine(pause=0.2)
    state = engine.create_session(rng_seed=1)

    async def sink(segment, stream):
        async for _ in stream:
            raise RuntimeError("speaker unplugged")

    async def run():
        result = await engine.process_turn(state.session_id, InputEvent.say("wait"), sink=sink)
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return result, others

    result, others = asyncio.run(run())
    assert others == []
    assert [s.kind for s in result.segments] == [SegmentKind.WAIT]
    assert state.player_turns == 1


# ---------------------------------------------------------------------------
# narrator_input: outcome
# ---------------------------------------------------------------------------

def _outcome_scenario() -> Scenario:
    scenario = _scripted_scene_scenario()
    scenario.narrator_input = "outcome"
    scenario.nodes["dock"].actions[1].description = "Throw your weight against the rusted hatch."
    return scenario


def _last_call(ai: MockAIService) -> list[dict[str, str]]:
    return ai.requests[-1]


def test_outcome_input_states_the_action_and_tier_once_without_numbers():
    engine, ai = _engine(_outcome_scenario())
    state = engine.create_session(rng_seed=1)
    _turn(engine, state.session_id, InputEvent.start())
    result = _turn(engine, state.session_id, InputEvent.say("force_hatch"))
    messages = _last_call(ai)
    user = messages[-1]["content"]
    every_text = "\n".join(m["content"] for m in messages[1:])
    assert result.dice is not None
    assert user.startswith("Traveler: force_hatch\n\n[Outcome]")
    assert "Action: Force the hatch" in user
    assert "Throw your weight against the rusted hatch." in user
    assert "Result (strength):" in user
    assert every_text.count("force_hatch") == 1
    assert not any(ch.isdigit() for ch in every_text)
    assert "DC" not in every_text
    assert "Narrate only this outcome" in user
    assert [m["role"] for m in messages] == ["system", "assistant", "user"]


def test_outcome_input_says_when_no_action_was_resolved():
    scenario = _outcome_scenario()
    scenario.unmatched_input = "generate"
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    _turn(engine, state.session_id, InputEvent.say("Where am I?"))
    user = _last_call(ai)[-1]["content"]
    assert "No action has been resolved. Do not describe anything succeeding or failing." in user
    assert user.count("Where am I?") == 1
    assert [m["role"] for m in _last_call(ai)] == ["system", "user"]


def test_legacy_input_is_unchanged_for_calloused():
    scenario = Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    assert scenario.narrator_input == "legacy"
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    state.current_node_id = "cryo_room"
    _turn(engine, state.session_id, InputEvent.say("take_it_in"))
    messages = _last_call(ai)
    assert [m["role"] for m in messages] == ["system", "user", "user"]
    assert messages[1]["content"] == "take_it_in"
    assert messages[2]["content"].startswith("take_it_in\n\n")


# ---------------------------------------------------------------------------
# One code path, driven by the mock
# ---------------------------------------------------------------------------

import random

import galdr.core.engine as engine_module
import galdr.regi.legacy_calloused as legacy_module


def test_the_turn_is_resolved_and_composed_in_one_place():
    source = Path(engine_module.__file__).read_text(encoding="utf-8")
    assert source.count("def _resolve_turn(") == 1
    assert source.count("resolve_check(") == 1
    assert "build_dice_narrative(" not in source
    # The legacy composer's system prompt, in GaldrEngine.system_prompt.
    assert source.count("build_system_prompt(") == 1
    legacy = Path(legacy_module.__file__).read_text(encoding="utf-8")
    assert legacy.count("build_dice_narrative(") == 2  # its definition and its one call
    assert "_generate_response" not in source
    assert "hasattr(" not in source


def test_the_mock_answer_queue_drives_the_intent_path():
    scenario = Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    intent = MockAIService(["go_still"])
    narrator = MockAIService()
    engine = GaldrEngine(scenario, narrator, narrator, intent_llm=intent)
    state = engine.create_session(rng_seed=2)
    state.current_node_id = "the_dark"
    result = _turn(engine, state.session_id, InputEvent.say("I hold my breath and wait"))
    assert result.resolution.method == "intent"
    assert result.resolution.action.id == "go_still"
    assert len(intent.requests) == 1


def _risky_scenario() -> Scenario:
    """A climb that cannot succeed except on a natural 20; failing hurts beyond the limits."""
    return Scenario.model_validate({
        "id": "risky", "title": "Risky", "description": "Failure consequences and clamping.",
        "start_node": "cliff",
        "nodes": {
            "cliff": {
                "id": "cliff", "title": "Cliff", "description": "d",
                "actions": [{
                    "id": "climb", "label": "Climb", "skill_check": "strength", "dc": 40,
                    "target_node": "top", "failure_node": "ledge",
                    "consequences": [{"type": "set_flag", "key": "climbed", "value": True}],
                    "failure_consequences": [
                        {"type": "modify_hp", "amount": -50},
                        {"type": "modify_pressure", "amount": 25},
                        {"type": "set_flag", "key": "fell", "value": True},
                    ],
                }],
            },
            "top": {"id": "top", "title": "Top", "description": "d"},
            "ledge": {
                "id": "ledge", "title": "Ledge", "description": "d",
                "actions": [{
                    "id": "rest", "label": "Rest",
                    "conditions": [{"type": "flag", "key": "fell", "value": True}],
                }],
            },
        },
    })


def _first_roll_is_20(seed: int) -> bool:
    """Whether the first d20 of a session with this seed shows 20."""
    return random.Random(seed).randint(1, 20) == 20


def test_failure_consequences_are_applied_and_clamped_through_the_engine():
    engine, _ = _engine(_risky_scenario())
    seed = next(s for s in range(50) if not _first_roll_is_20(s))
    state = engine.create_session(rng_seed=seed)
    result = _turn(engine, state.session_id, InputEvent.say("climb"))
    assert result.dice is not None and not result.dice.success
    assert state.current_node_id == "ledge"
    assert state.pc().hp == 0
    assert state.variables["counter.pressure"] == 10
    assert state.narrative_flags.get_flag("climbed") is None
    assert result.available_actions == [{"id": "rest", "label": "Rest"}]


def test_a_mock_stream_that_fails_mid_answer_through_process_turn():
    engine, ai = _engine(_loop_scenario())
    ai.responses.append("The clock ticks. The room waits. Nothing comes.")
    ai.fail_after_chunks = 6  # after "The room waits. ", before "Nothing comes."
    state = engine.create_session(rng_seed=1)
    heard: list[str] = []

    async def sink(segment, stream):
        async for sentence in stream:
            heard.append(sentence)

    result = _turn(engine, state.session_id, InputEvent.say("wait"), sink=sink)
    assert heard == ["The clock ticks.", "The room waits."]
    assert result.text == "The clock ticks. The room waits."


def test_arrival_without_opening_text_is_streamed():
    for composer, marker in (("legacy", "Spelaren anländer"), ("outcome", "[Arrival]")):
        scenario = _loop_scenario()
        scenario.narrator_input = composer
        engine, ai = _engine(scenario)
        state = engine.create_session(rng_seed=1)
        kinds: list[bool] = []

        async def sink(segment, stream):
            kinds.append(stream is not None)
            if stream is not None:
                async for _ in stream:
                    pass

        result = _turn(engine, state.session_id, InputEvent.start(), sink=sink)
        assert kinds == [True]
        assert result.segments[0].source == SegmentSource.GENERATED
        assert marker in ai.requests[-1][-1]["content"]


def test_an_end_node_takes_no_more_input():
    engine, ai = _engine(_chain_scenario())
    state = engine.create_session(rng_seed=1)
    _turn(engine, state.session_id, InputEvent.start())
    _turn(engine, state.session_id, InputEvent.say("go"))
    calls, turns, hp = len(ai.requests), state.player_turns, state.pc().hp
    history = len(state.dialog_history)
    after = _turn(engine, state.session_id, InputEvent.say("Is anyone there?"))
    assert after.ended and after.node_id == "end"
    assert after.resolution is None and after.segments == [] and after.path == []
    assert (len(ai.requests), state.player_turns, state.pc().hp) == (calls, turns, hp)
    assert len(state.dialog_history) == history


def test_written_opening_is_read_verbatim_even_with_a_forbidden_word():
    """The output guard checks generated text only; an author's opening is
    read as written, on the start signal and on a move."""
    scenario = _scripted_scene_scenario()
    scenario.fallback_line = "The signal breaks up."
    scenario.nodes["dock"].forbidden_topics = ["creaks"]
    scenario.nodes["hold"].forbidden_topics = ["dark"]
    engine, ai = _engine(scenario)
    state = engine.create_session(rng_seed=1)
    start = _turn(engine, state.session_id, InputEvent.start())
    moved = _turn(engine, state.session_id, InputEvent.say("walk_in"))
    assert [s.text for s in start.segments] == ["The dock creaks."]
    assert [s.text for s in moved.segments] == ["The hold is dark."]
    assert start.guard_events == [] and moved.guard_events == []
    assert ai.requests == []
