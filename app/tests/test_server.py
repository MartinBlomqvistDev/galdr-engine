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
