"""app/.env: only keys and server settings, unknown keys stop, the example is generated."""

from __future__ import annotations

import logging

import pytest

from galdr import config
from galdr.config import RETIRED_KEYS, Settings, SettingsError, load_settings, render_env_example


def test_there_is_no_module_level_settings_instance():
    assert not hasattr(config, "settings")


def test_settings_hold_keys_and_the_server_and_nothing_a_profile_holds():
    assert set(Settings.model_fields) == {
        "azure_openai_api_key", "azure_openai_endpoint", "azure_speech_key", "openai_api_key",
        "anthropic_api_key", "anthropic_vertex_project_id", "elevenlabs_api_key", "host", "port",
        "debug", "cors_origins", "scenario_path", "runtime_profile", "access_token",
        "max_concurrent_sessions", "session_idle_minutes",
    }
    for key in RETIRED_KEYS:
        assert key.lower() not in Settings.model_fields


def test_an_unknown_key_stops_the_load_with_the_closest_known_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=k\nAZURE_SPEACH_KEY=s\nFOO_BAR=1\n", encoding="utf-8")
    with pytest.raises(SettingsError) as raised:
        load_settings(env)
    message = str(raised.value)
    assert "unknown key AZURE_SPEACH_KEY. Did you mean AZURE_SPEECH_KEY?" in message
    assert "unknown key FOO_BAR." in message


def test_a_retired_key_is_a_warning_that_says_where_the_value_went(tmp_path, caplog):
    env = tmp_path / ".env"
    env.write_text(
        "AZURE_OPENAI_API_KEY=k\nAZURE_OPENAI_DEPLOYMENT=gpt-4o\nREDIS_URL=redis://x\n",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="galdr.config"):
        settings = load_settings(env)
    assert settings.azure_openai_api_key == "k"
    assert "AZURE_OPENAI_DEPLOYMENT" in caplog.text
    assert "roles.<role>.model in the runtime profile" in caplog.text
    assert "REDIS_URL" in caplog.text and "nothing read it" in caplog.text


def test_a_retired_key_in_the_environment_is_a_warning(monkeypatch, caplog):
    monkeypatch.setenv("WAIT_LINE_AFTER_SECONDS", "4")
    with caplog.at_level(logging.WARNING, logger="galdr.config"):
        load_settings(None)
    assert "narration.wait_line_after_seconds in the runtime profile" in caplog.text


def test_a_missing_file_reads_the_environment_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_PROFILE", "mock")
    assert load_settings(tmp_path / "absent.env").runtime_profile == "mock"


def test_the_generated_example_loads_without_an_error_or_a_warning(tmp_path, caplog):
    env = tmp_path / ".env"
    env.write_text(render_env_example(), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="galdr.config"):
        settings = load_settings(env)
    assert not caplog.records
    assert (settings.runtime_profile, settings.scenario_path) == (None, None)
    assert settings == Settings(_env_file=None)


def test_env_example_is_generated_from_the_settings():
    written = config.ENV_EXAMPLE.read_text(encoding="utf-8")
    assert written == render_env_example(), "run python -m galdr.config --write from app/"
    for name in Settings.model_fields:
        assert f"\n{name.upper()}=" in written or f"\n# {name.upper()}=" in written


def test_load_settings_reads_the_env_file_named_at_the_call(tmp_path, monkeypatch):
    assert config.ENV_FILE is None
    env = tmp_path / ".env"
    env.write_text("RUNTIME_PROFILE=local\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    assert load_settings().runtime_profile == "local"
