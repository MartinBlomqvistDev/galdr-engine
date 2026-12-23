"""Settings from ``app/.env``: the keys and the server. Everything else is in the runtime profile.

Which provider and model play each role, the speech services, sampling, time
limits and prices are in a runtime profile under ``config/runtime/``
(``galdr.runtime.profiles``). ``app/.env`` holds only what must stay off the
repository, the keys and the Azure OpenAI endpoint, and the server's own
settings.

``load_settings`` reads the file. A key it does not know stops the load with
the closest known key; a key that used to be read and now lives in the
runtime profile, or is no longer read at all, is a warning that says where
the value went. There is no module-level instance: an entry point loads the
settings and passes on what each part needs.

``app/.env.example`` is generated from ``Settings``; run
``python -m galdr.config --write`` from ``app/`` after a change, and the test
``test_env_example_is_generated_from_the_settings`` fails until it is done.
"""

from __future__ import annotations

import argparse
import difflib
import json
import logging
import os
import sys
import textwrap
from pathlib import Path

from dotenv import dotenv_values
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

ENV_FILE: Path | None = Path(__file__).parent.parent / ".env"
ENV_EXAMPLE = Path(__file__).parent.parent / ".env.example"

# Keys that ``app/.env`` held before the runtime profile, and where each value is now.
RETIRED_KEYS: dict[str, str] = {
    "AZURE_OPENAI_DEPLOYMENT": "roles.<role>.model in the runtime profile",
    "AZURE_OPENAI_API_VERSION": "roles.<role>.api_version in the runtime profile",
    "AZURE_OPENAI_MAX_TOKENS": "roles.<role>.sampling.max_tokens in the runtime profile",
    "OPENAI_MODEL": "roles.<role>.model in the runtime profile",
    "LLM_TIMEOUT_SECONDS": "roles.<role>.timeout_seconds in the runtime profile",
    "LLM_MAX_RETRIES": "roles.<role>.max_retries in the runtime profile",
    "WAIT_LINE_AFTER_SECONDS": "narration.wait_line_after_seconds in the runtime profile",
    "AZURE_SPEECH_REGION": "speech.synthesis.region and speech.recognition.region "
    "in the runtime profile",
    "ELEVENLABS_VOICE_ID": "speech.synthesis.voice in the runtime profile",
    "ELEVENLABS_OUTPUT_FORMAT": "speech.synthesis.output_format in the runtime profile",
    "REVERB_PROCESSING_ENABLED": "audio.reverb in the runtime profile",
    "TTS_MODEL_PATH": "nowhere: nothing read it",
    "STT_MODEL": "nowhere: only an unused module read it",
    "MAX_RESPONSE_LATENCY_MS": "nowhere: nothing read it",
    "DATABASE_URL": "nowhere: nothing read it",
    "REDIS_URL": "nowhere: nothing read it",
}


class SettingsError(ValueError):
    """``app/.env`` holds a key that no setting reads."""


class Settings(BaseSettings):
    """The settings in ``app/.env``. Each field's description is its comment in ``.env.example``."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        # Unknown keys are checked by load_settings, which stops or warns.
        extra="ignore",
    )

    azure_openai_api_key: str = Field(
        default="",
        description="Azure OpenAI key, for a runtime profile with the provider azure_openai.",
    )
    azure_openai_endpoint: str = Field(
        default="",
        description="Azure OpenAI endpoint, https://<resource>.openai.azure.com. It names your "
        "resource, so it stays here and out of the runtime profile.",
    )
    azure_speech_key: str = Field(
        default="",
        description="Azure AI Speech key, for a runtime profile with azure_speech.",
    )
    openai_api_key: str = Field(
        default="",
        description="OpenAI key, for a runtime profile with the provider openai. With a base_url "
        "it is the key sent to that server, and a server on this machine gets none.",
    )
    anthropic_api_key: str = Field(
        default="",
        description="Anthropic key, for a runtime profile with the provider anthropic and no "
        "region. A role with a region runs on Vertex AI, which signs in with Google Cloud's "
        "application default credentials instead.",
    )
    anthropic_vertex_project_id: str = Field(
        default="",
        description="Google Cloud project for Claude on Vertex AI, for a runtime profile with "
        "the provider anthropic and a region. It names your project, so it stays here and "
        "out of the runtime profile.",
    )
    elevenlabs_api_key: str = Field(
        default="",
        description="ElevenLabs key, for a runtime profile whose speech synthesis is elevenlabs.",
    )
    host: str = Field(
        default="127.0.0.1",
        description="Server address for python -m galdr.main. Loopback only by default. "
        "Another address also needs ACCESS_TOKEN. uvicorn takes --host instead.",
    )
    access_token: str = Field(
        default="",
        description="What every request has to carry, since each can spend money on the APIs. "
        "Without it, only this computer is answered. A server behind a proxy needs it too. "
        "Make one with: python -c \"import secrets; print(secrets.token_hex())\"",
    )
    port: int = Field(default=8000, description="Server port for python -m galdr.main.")
    debug: bool = Field(
        default=False, description="Debug logging and reload for python -m galdr.main."
    )
    cors_origins: list[str] = Field(
        default_factory=list,
        description="Browser origins allowed to call the API from another origin, as a JSON "
        'list such as ["http://localhost:5173"]. Empty allows none; the bundled web client '
        "is served from the same origin.",
    )
    scenario_path: Path | None = Field(
        default=None,
        description="The game the server plays: a game package's folder or a scenario file. "
        "Required by the server; a relative path is resolved against the working directory it "
        "starts from.",
        examples=["../packages/games/<game>"],
    )
    runtime_profile: str | None = Field(
        default=None,
        description="The runtime profile the server runs on: mock, azure, eu, local, or the path "
        "to a profile file. Required by the server. The voice loop and galdr play take "
        "--profile instead.",
        examples=["mock"],
    )
    max_concurrent_sessions: int = Field(
        default=50,
        ge=1,
        description="The most sessions the server holds at once; one more is refused.",
    )
    session_idle_minutes: int = Field(
        default=240,
        ge=1,
        description="How long the server holds a session that nobody plays. A group's evening is "
        "saved after every turn, so nothing of it is lost.",
    )


def _env_name(field: str) -> str:
    return field.upper()


class _AppEnvFile:
    """Stands for ``ENV_FILE`` as it is when ``load_settings`` is called."""


_APP_ENV_FILE = _AppEnvFile()


def load_settings(env_file: Path | None | _AppEnvFile = _APP_ENV_FILE) -> Settings:
    """Read the settings from ``app/.env`` and the environment.

    Args:
        env_file: The file to read; by default ``ENV_FILE`` as it is at the
            call, which the tests point away from ``app/.env``. None or a
            missing file reads the environment alone.

    Returns:
        The settings.

    Raises:
        SettingsError: The file holds a key that no setting reads and that
            was never read before. The message names the closest known key.
    """
    if isinstance(env_file, _AppEnvFile):
        env_file = ENV_FILE
    known = {_env_name(name) for name in Settings.model_fields}
    present = env_file is not None and env_file.is_file()
    in_file = [key.upper() for key in dotenv_values(env_file)] if present else []
    unknown: list[str] = []
    for key in in_file:
        if key in known:
            continue
        if key in RETIRED_KEYS:
            logger.warning("%s in %s is no longer read; it is %s", key, env_file, RETIRED_KEYS[key])
        else:
            unknown.append(key)
    for key in RETIRED_KEYS:
        if key in os.environ and key not in in_file:
            logger.warning(
                "%s in the environment is no longer read; it is %s", key, RETIRED_KEYS[key]
            )
    if unknown:
        lines = []
        for key in unknown:
            close = difflib.get_close_matches(key, sorted(known), n=1, cutoff=0.6)
            hint = f" Did you mean {close[0]}?" if close else ""
            lines.append(f"{env_file}: unknown key {key}.{hint}")
        raise SettingsError("\n".join(lines))
    return Settings(_env_file=env_file if present else None)


def _example_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return json.dumps(value)
    return str(value)


def render_env_example() -> str:
    """Render ``app/.env.example`` from the ``Settings`` fields.

    Returns:
        One commented ``KEY=default`` line per setting, in field order.
    """
    lines = [
        "# GALDR Engine settings, read by app/galdr/config.py. Generated from Settings by",
        "# python -m galdr.config --write; do not edit by hand.",
        "# Copy to app/.env and fill in the keys you have. A value left out takes the",
        "# default shown. A setting without a default is commented out with an",
        "# example; the server needs both. Providers, models, regions, time limits and",
        "# prices are in the runtime profiles in config/runtime.",
    ]
    for name, field in Settings.model_fields.items():
        lines.append("")
        lines += textwrap.wrap(field.description or "", width=78, initial_indent="# ",
                               subsequent_indent="# ")
        value = field.get_default(call_default_factory=True)
        if value is None and field.examples:
            lines.append(f"# {_env_name(name)}={_example_value(field.examples[0])}")
        else:
            lines.append(f"{_env_name(name)}={_example_value(value)}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Print ``.env.example`` as generated, or write it with ``--write``.

    Args:
        argv: The arguments; None reads the command line.

    Returns:
        The exit code.
    """
    parser = argparse.ArgumentParser(description="Generate app/.env.example from Settings.")
    parser.add_argument("--write", action="store_true", help=f"write {ENV_EXAMPLE}")
    args = parser.parse_args(argv)
    text = render_env_example()
    if args.write:
        ENV_EXAMPLE.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
