"""Server defaults and REST behaviour."""

from __future__ import annotations

from fastapi.middleware.cors import CORSMiddleware

from galdr.config import Settings


def test_server_listens_on_loopback_by_default():
    assert Settings(_env_file=None).host == "127.0.0.1"


def test_cors_allows_no_origin_by_default():
    assert Settings(_env_file=None).cors_origins == []


def test_cors_origins_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5173"]')
    assert Settings(_env_file=None).cors_origins == ["http://localhost:5173"]


def test_cors_middleware_uses_the_configured_origins():
    from galdr.main import app, settings

    cors = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors) == 1
    assert cors[0].kwargs["allow_origins"] == settings.cors_origins
    assert "*" not in cors[0].kwargs["allow_origins"]


def test_server_refuses_to_start_without_a_scenario_path(monkeypatch):
    import pytest

    from galdr import main

    monkeypatch.setattr(main.settings, "scenario_path", None)
    with pytest.raises(RuntimeError, match="SCENARIO_PATH is not set"):
        main.load_scenario()


def test_scenario_path_resolves_against_the_working_directory(monkeypatch):
    from pathlib import Path

    from galdr import main

    app_dir = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(app_dir)
    monkeypatch.setattr(main.settings, "scenario_path", Path("scenarios/calloused_prologue.json"))
    assert main.load_scenario().id == "calloused_prologue"


def test_the_demo_scenario_is_gone():
    from galdr import main

    assert not hasattr(main, "_create_minimal_scenario")


def _client(scenario=None):
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from galdr.api import routes
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.services.mock_service import MockAIService

    scenario = scenario or Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    routes.set_engine(engine)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app), engine


def test_unknown_session_gives_404_on_every_session_route():
    client, _ = _client()
    unknown_uuid = "00000000-0000-4000-8000-000000000000"
    for session_id in ["nope", "..%5Csaves%5Cx", unknown_uuid]:
        for method, route, body in [
            ("post", "enter", None),
            ("post", "input", {"text": "hello"}),
            ("get", "state", None),
        ]:
            path = f"/api/v1/sessions/{session_id}/{route}"
            call = getattr(client, method)
            response = call(path, json=body) if body else call(path)
            assert response.status_code == 404, path
            assert response.json() == {"detail": "Session not found"}


def test_only_a_canonical_uuid_is_a_session_id():
    from galdr.api.routes import is_session_id

    assert is_session_id("3f2b8c1e-5d4a-4b6f-9e7d-1a2b3c4d5e6f")
    for text in ["nope", "../saves/x", "", "3F2B8C1E-5D4A-4B6F-9E7D-1A2B3C4D5E6F",
                 "3f2b8c1e5d4a4b6f9e7d1a2b3c4d5e6f", "{3f2b8c1e-5d4a-4b6f-9e7d-1a2b3c4d5e6f}"]:
        assert not is_session_id(text), text


def test_websocket_refuses_a_session_id_that_is_not_a_uuid(monkeypatch):
    import pytest
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from galdr import main

    _, engine = _client()
    monkeypatch.setattr(main, "engine", engine)
    client = TestClient(main.app)
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws/nope"):
            pass
    assert refused.value.code == 1008


def test_known_session_still_plays():
    client, _ = _client()
    session = client.post("/api/v1/sessions", json={"character_name": "Tester"}).json()
    response = client.post(f"/api/v1/sessions/{session['session_id']}/enter")
    assert response.status_code == 200
    assert response.json()["node_id"] == "crater_investigation"


def test_rest_follows_auto_next_and_enters_the_first_scene_once_over_http():
    from tests.test_turn_rules import _chain_scenario

    client, engine = _client(_chain_scenario())
    sid = client.post("/api/v1/sessions", json={"character_name": "Tester"}).json()["session_id"]
    entered = client.post(f"/api/v1/sessions/{sid}/enter").json()
    assert entered["text"] == "You stand at the start."
    assert client.get(f"/api/v1/sessions/{sid}/state").json()["hp"] == 19
    again = client.post(f"/api/v1/sessions/{sid}/enter").json()
    assert again["text"] == "" and again["state_changes"] == []
    assert client.get(f"/api/v1/sessions/{sid}/state").json()["hp"] == 19
    moved = client.post(f"/api/v1/sessions/{sid}/input", json={"text": "go"}).json()
    assert moved["node_id"] == "end"
    assert moved["text"] == "The bridge sways.\n\nA long hall.\n\nThe end."
    assert moved["checkpoint"] is True and moved["ended"] is True
    assert client.get(f"/api/v1/sessions/{sid}/state").json()["hp"] == 17
    assert engine.get_session(sid).player_turns == 1


def test_a_check_in_a_scene_has_the_same_fields_over_rest_as_before_there_were_attacks():
    from galdr.core.nodes import NarrativeNode, NodeAction, Scenario

    client, _ = _client(Scenario(id="s", title="S", description="", start_node="a", nodes={
        "a": NarrativeNode(id="a", title="A", description="", actions=[
            NodeAction(id="lift", label="Lift", skill_check="strength", dc=10)])}))
    sid = client.post("/api/v1/sessions", json={"character_name": "T"}).json()["session_id"]
    dice = client.post(f"/api/v1/sessions/{sid}/input", json={"text": "lift"}).json()["dice_result"]
    assert dice["dc"] == 10 and "tier" in dice and "crit" not in dice


def test_websocket_responses_carry_checkpoint_and_end(monkeypatch):
    from fastapi.testclient import TestClient

    from galdr import main
    from tests.test_turn_rules import _chain_scenario

    _, engine = _client(_chain_scenario())
    monkeypatch.setattr(main, "engine", engine)
    sid = engine.create_session().session_id
    client = TestClient(main.app)

    def response(ws) -> dict:
        message = ws.receive_json()
        while message["type"] != "response":  # audio follows as its own message
            message = ws.receive_json()
        return message

    with client.websocket_connect(f"/ws/{sid}") as ws:
        ws.send_json({"type": "enter_node"})
        first = response(ws)
        ws.send_json({"type": "text", "text": "go"})
        last = response(ws)
    assert (first["checkpoint"], first["ended"]) == (False, False)
    assert (last["node_id"], last["checkpoint"], last["ended"]) == ("end", True, True)


def test_websocket_audio_errors_have_a_code_and_the_scenario_language(monkeypatch):
    import base64

    from fastapi.testclient import TestClient

    from galdr import main
    from tests.test_turn_rules import _chain_scenario

    scenario = _chain_scenario()
    scenario.language = "sv-SE"
    _, engine = _client(scenario)
    monkeypatch.setattr(main, "engine", engine)
    sid = engine.create_session().session_id
    client = TestClient(main.app)
    audio = {"type": "audio", "data": base64.b64encode(b"x").decode()}

    async def heard_nothing(audio_bytes: bytes) -> str:
        return ""

    with client.websocket_connect(f"/ws/{sid}") as ws:
        ws.send_json(audio)  # the mock model cannot transcribe at all
        failed = ws.receive_json()
        monkeypatch.setattr(engine.llm, "transcribe", heard_nothing, raising=False)
        ws.send_json(audio)
        empty = ws.receive_json()
    assert failed == {
        "type": "error", "code": "audio_failed", "message": "Ljudbearbetningen misslyckades.",
    }
    assert empty == {
        "type": "error",
        "code": "transcription_failed",
        "message": "Kunde inte transkribera ljudet.",
    }


def test_an_engine_error_is_answered_over_rest_and_websocket(monkeypatch):
    from fastapi.testclient import TestClient

    from galdr import main
    from tests.test_turn_rules import _chain_scenario

    client, engine = _client(_chain_scenario())
    sid = client.post("/api/v1/sessions", json={"character_name": "Tester"}).json()["session_id"]
    engine.get_session(sid).current_node_id = "gone"
    for route, body in [("enter", None), ("input", {"text": "go"})]:
        path = f"/api/v1/sessions/{sid}/{route}"
        response = client.post(path, json=body) if body else client.post(path)
        assert response.status_code == 500, route
        assert response.json() == {"detail": "node_not_found"}
    monkeypatch.setattr(main, "engine", engine)
    with TestClient(main.app).websocket_connect(f"/ws/{sid}") as ws:
        ws.send_json({"type": "enter_node"})
        entered = ws.receive_json()
        ws.send_json({"type": "text", "text": "go"})
        said = ws.receive_json()
    assert entered == said == {"type": "error", "code": "node_not_found"}


def test_server_refuses_to_start_without_a_runtime_profile(monkeypatch):
    import pytest

    from galdr import main

    monkeypatch.setattr(main.settings, "runtime_profile", None)
    with pytest.raises(RuntimeError, match="RUNTIME_PROFILE is not set"):
        main.load_runtime_profile()


def test_the_server_runs_on_the_profile_it_is_given(monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from galdr import main
    from galdr.runtime.providers import SilentTTS
    from galdr.services.mock_service import MockAIService

    app_dir = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(main.settings, "scenario_path", app_dir / "scenarios" / "calloused_prologue.json")
    monkeypatch.setattr(main.settings, "runtime_profile", "mock")
    monkeypatch.setattr(main, "engine", None)
    with TestClient(main.app) as client:
        engine = main.engine
        assert engine is not None
        assert isinstance(engine.llm, MockAIService) and engine.intent_llm is None
        assert isinstance(engine.tts, SilentTTS)
        sid = client.post("/api/v1/sessions", json={"character_name": "T"}).json()["session_id"]
        assert client.post(f"/api/v1/sessions/{sid}/enter").status_code == 200
