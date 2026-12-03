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
    from galdr.config import settings
    from galdr.main import app

    cors = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors) == 1
    assert cors[0].kwargs["allow_origins"] == settings.cors_origins
    assert "*" not in cors[0].kwargs["allow_origins"]


def test_server_refuses_to_start_without_a_scenario_path(monkeypatch):
    import pytest

    from galdr import main
    from galdr.config import settings

    monkeypatch.setattr(settings, "scenario_path", None)
    with pytest.raises(RuntimeError, match="SCENARIO_PATH is not set"):
        main.load_scenario()


def test_scenario_path_resolves_against_the_working_directory(monkeypatch):
    from pathlib import Path

    from galdr import main
    from galdr.config import settings

    app_dir = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(app_dir)
    monkeypatch.setattr(settings, "scenario_path", Path("scenarios/calloused_prologue.json"))
    assert main.load_scenario().id == "calloused_prologue"


def test_the_demo_scenario_is_gone():
    from galdr import main

    assert not hasattr(main, "_create_minimal_scenario")


def _client():
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from galdr.api import routes
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.services.mock_service import MockAIService

    scenario = Scenario.load_from_file(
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
    for method, path, body in [
        ("post", "/api/v1/sessions/nope/enter", None),
        ("post", "/api/v1/sessions/nope/input", {"text": "hello"}),
        ("get", "/api/v1/sessions/nope/state", None),
    ]:
        response = getattr(client, method)(path, json=body) if body else getattr(client, method)(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Session not found"}


def test_known_session_still_plays():
    client, _ = _client()
    session = client.post("/api/v1/sessions", json={"character_name": "Tester"}).json()
    response = client.post(f"/api/v1/sessions/{session['session_id']}/enter")
    assert response.status_code == 200
    assert response.json()["node_id"] == "crater_investigation"
