"""GALDR Engine: FastAPI application entry point.

Run from ``app/`` with ``SCENARIO_PATH`` and ``RUNTIME_PROFILE`` set in
``app/.env`` or the environment:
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
from galdr.config import load_settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.providers import build_services

# The server is an entry point: it reads app/.env once, here, and passes on
# what each part needs. A key that no setting reads stops the start.
settings = load_settings()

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
            "environment, e.g. SCENARIO_PATH=scenarios/<scenario>.json"
        )
    scenario_path = settings.scenario_path.expanduser().resolve()
    logger.info(f"Loading scenario: {scenario_path}")
    return Scenario.load_from_file(scenario_path)


def load_runtime_profile() -> RuntimeProfile:
    """Load the runtime profile named by the ``RUNTIME_PROFILE`` setting.

    Returns:
        The loaded profile.

    Raises:
        RuntimeError: If ``RUNTIME_PROFILE`` is not set.
        PackageError: If the profile cannot be loaded.
    """
    if settings.runtime_profile is None:
        raise RuntimeError(
            "RUNTIME_PROFILE is not set. Name a profile in config/runtime or give the path "
            "to one in app/.env or the environment, e.g. RUNTIME_PROFILE=mock"
        )
    return load_profile(settings.runtime_profile)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    logger.info("=== GALDR Engine starting ===")
    scenario = load_scenario()

    profile = load_runtime_profile()
    services = build_services(profile, settings)
    engine = GaldrEngine(
        scenario=scenario,
        llm=services.narrate,
        tts=services.tts,
        intent_llm=services.intent,
        **services.engine_options(),
    )
    set_engine(engine)

    logger.info(f"Scenario loaded: {scenario.title} ({len(scenario.nodes)} nodes)")
    logger.info("Runtime profile: %s", settings.runtime_profile)
    logger.info(f"API: http://{settings.host}:{settings.port}")
    logger.info(f"Docs: http://{settings.host}:{settings.port}/docs")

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
