"""The browser client, run in Node against the server as it is served."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from galdr import main
from galdr.config import Settings

from tests.test_away import THREE, _game
from tests.test_tables import KEYS, STATION, _saves_of_its_own, eu, served, speaking, token  # noqa: F401

NODE = shutil.which("node")
PAGE = Path(__file__).with_name("page.mjs")

pytestmark = [
    pytest.mark.skipif(NODE is None, reason="Node plays the page"),
    pytest.mark.filterwarnings("ignore::DeprecationWarning"),  # uvicorn's own, of websockets
]


@contextlib.contextmanager
def _listening() -> Iterator[str]:
    """The application on a port of its own, by its address."""
    server = uvicorn.Server(uvicorn.Config(main.app, port=0, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "the server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(5)


def _plays(script: str, **environment: str) -> None:
    with _listening() as origin:
        done = subprocess.run([NODE, str(PAGE), script, origin], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, env={**os.environ, **environment}, check=False)
    assert done.returncode == 0, done.stderr


def test_an_evening_on_two_screens():
    served(STATION)
    _plays("evening")


def test_the_page_asks_whose_player_is_away(tmp_path):
    served(_game(tmp_path, party=THREE))
    _plays("away")


def test_only_what_is_said_after_the_switch_is_read_aloud(speaking):  # noqa: F811
    _plays("aloud")


def test_the_token_is_asked_for_and_sent(token):  # noqa: F811
    served(STATION)
    _plays("token", TOKEN=token)


def test_a_group_types_its_own_keys(eu):  # noqa: F811
    served(STATION, "eu", settings=Settings(_env_file=None))
    _plays("keys", KEYS=json.dumps(KEYS))
