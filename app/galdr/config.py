"""Settings loaded from .env via pydantic-settings."""

from __future__ import annotations
from pathlib import Path
from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).parent.parent / ".env"

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Azure OpenAI
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = "gpt-4o"
    azure_openai_api_version: str = "2025-01-01-preview"

    # Azure AI Speech
    azure_speech_key: str = ""
    azure_speech_region: str = "swedencentral"

    # Azure OpenAI constraints
    azure_openai_max_tokens: int = 100

    # Model calls: seconds before a call is given up, and retries after a
    # failure. The SDK defaults (600 s, 2 retries) could leave the table
    # silent for half an hour.
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 1
    # Seconds without a first narrated sentence before the scenario's
    # wait_line is said, in the voice loop and the text runner.
    wait_line_after_seconds: float = 4.0

    # Legacy OpenAI (offline/test fallback)
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"

    # Server. Loopback only by default: the server has no authentication and
    # every request can spend money on the model and speech APIs.
    host: str = "127.0.0.1"
    port: int = 8000
    debug: bool = False
    # Origins allowed to call the API from a browser on another origin, as a
    # JSON list in .env, e.g. CORS_ORIGINS=["http://localhost:5173"]. Empty
    # allows none; the bundled web client is served from the same origin.
    cors_origins: list[str] = Field(default_factory=list)
    # The scenario the server plays. Required to start the server; a relative
    # path is resolved against the working directory.
    scenario_path: Path | None = None
    # The runtime profile the server runs on: a name in config/runtime (mock,
    # azure, eu, local) or the path to a profile file. Required to start the
    # server.
    runtime_profile: str | None = None

    # Database
    database_url: str = ""
    redis_url: str = ""

    # ElevenLabs (optional — higher quality TTS for voice loop)
    # Free tier only works with voices created in your own account (Voice Design / cloning).
    # Premade library voices (Rachel etc.) require a paid plan.
    # ElevenLabs
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    elevenlabs_output_format: str = "pcm_16000"  # pcm_16000 = lowest latency; pcm_22050/pcm_44100 = higher quality

    # Voice
    tts_model_path: str = "./models/galdr_voice"
    stt_model: str = "whisper-1"

    # Performance targets
    max_response_latency_ms: int = 2000
    max_concurrent_sessions: int = 50

    # Reverb post-processing via scipy fftconvolve before sd.play().
    # Measured cost: ~2-8ms per sentence at 16kHz. Disable via REVERB_PROCESSING_ENABLED=false in .env.
    reverb_processing_enabled: bool = True

    @computed_field
    @property
    def use_azure(self) -> bool:
        return bool(self.azure_openai_api_key and self.azure_openai_endpoint)

settings = Settings()
