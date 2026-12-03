"""GALDR Engine: FastAPI application entry point.

Run from ``app/`` with ``SCENARIO_PATH`` set in ``app/.env`` or the environment:
    uvicorn galdr.main:app --reload

Or, with HOST, PORT and DEBUG from the settings:
    python -m galdr.main
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from galdr.api.middleware import TelemetryMiddleware
from galdr.api.routes import is_session_id, router, set_engine
from galdr.api.websocket import handle_websocket
from galdr.config import settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.services.openai_service import OpenAIService
from galdr.services.azure_service import AzureOpenAIService, AzureSpeechTTSService

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

engine: GaldrEngine | None = None


def load_scenario() -> Scenario:
    """Load the scenario named by the ``SCENARIO_PATH`` setting.

    A relative path is resolved against the working directory the server was
    started from.

    Returns:
        The loaded scenario.

    Raises:
        RuntimeError: If ``SCENARIO_PATH`` is not set.
    """
    if settings.scenario_path is None:
        raise RuntimeError(
            "SCENARIO_PATH is not set. Point it at a scenario JSON in app/.env or the "
            "environment, e.g. SCENARIO_PATH=scenarios/calloused_prologue.json"
        )
    scenario_path = settings.scenario_path.expanduser().resolve()
    logger.info(f"Loading scenario: {scenario_path}")
    return Scenario.load_from_file(scenario_path)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    logger.info("=== GALDR Engine starting ===")
    scenario = load_scenario()

    # Service initialization (Dependency Injection)
    if settings.use_azure:
        logger.info("Azure mode: using AzureOpenAIService + AzureSpeechTTSService")
        llm_service = AzureOpenAIService(
            api_key=settings.azure_openai_api_key,
            endpoint=settings.azure_openai_endpoint,
            deployment=settings.azure_openai_deployment,
            api_version=settings.azure_openai_api_version,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
        tts_service = AzureSpeechTTSService(
            key=settings.azure_speech_key,
            region=settings.azure_speech_region,
        )
    else:
        logger.info("OpenAI mode: using OpenAIService")
        ai_service = OpenAIService(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
        llm_service = ai_service
        tts_service = ai_service

    has_model = settings.use_azure or bool(settings.openai_api_key)
    engine = GaldrEngine(
        scenario=scenario,
        llm=llm_service,
        tts=tts_service,
        intent_llm=llm_service if has_model else None,
    )
    set_engine(engine)

    logger.info(f"Scenario loaded: {scenario.title} ({len(scenario.nodes)} nodes)")
    logger.info(f"API: http://{settings.host}:{settings.port}")
    logger.info(f"Docs: http://{settings.host}:{settings.port}/docs")

    if not settings.use_azure and not settings.openai_api_key:
        logger.warning("No API keys found — running in offline mode (scripted responses, no TTS)")

    yield

    logger.info("=== GALDR Engine shutting down ===")


app = FastAPI(
    title="GALDR Engine",
    description="Voice-based narrative engine for interactive storytelling",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TelemetryMiddleware)

app.include_router(router)

# Serve the browser client from /static if the directory exists
static_dir = Path(__file__).parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    async def serve_index():
        return FileResponse(str(static_dir / "index.html"))


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """Run one game session over a WebSocket.

    A session id that is not a UUID is refused with close code 1008 before
    the engine is asked about it.

    Args:
        websocket: The incoming connection.
        session_id: The id taken from the path.
    """
    if not is_session_id(session_id):
        await websocket.close(code=1008, reason="Session not found")
        return
    if engine is None:
        await websocket.close(code=1011, reason="Engine not ready")
        return
    await handle_websocket(websocket, session_id, engine)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "galdr.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
