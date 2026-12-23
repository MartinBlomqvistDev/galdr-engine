"""WebSocket handler: a session's turns as JSON messages, for any number of clients at its table.

  Client to server:
    {"type": "auth", "token": "..."}   first, on a server with an ACCESS_TOKEN
    {"type": "enter_node"}
    {"type": "text",   "text": "...", "seat": "...", "action_id": "...", "lat": 55.6, "lon": 13.0}
    {"type": "audio",  "data": "<base64 WAV>", "seat": "...", "lat": ..., "lon": ...}
    {"type": "speech", "number": 3}
    {"type": "state"}

  Server to client:
    {"type": "response", ...}   the fields of ``galdr.api.tables.Reply``
    {"type": "audio",    "number": 3, "format": "wav", "data": "<base64 WAV>"}
    {"type": "state", ...}      the fields of ``galdr.api.routes.SessionStateResponse``
    {"type": "error",    "code": "...", "message": "..."}

Every client at a table gets every ``response``, whichever client it answers,
and only the client that asked gets anything else. When a group opens its
session anew from another screen, the connections to it are closed with code
1012; a client then connects again. Audio in is a WAV file of
16-bit mono samples at 16 kHz, a minute at most, and goes to the runtime
profile's speech recognizer. Speech is sent when a client asks for a line of a
response by its ``number``.

``message`` is in the game's language and is there for the codes a player can
do something about: ``transcription_failed`` and ``audio_failed``. A turn the
engine could not play is an error with the engine's own code, such as
``node_not_found``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import wave
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from galdr.api.routes import PlayerInputRequest, SessionStateResponse
from galdr.api.tables import Refused, Reply, Table

logger = logging.getLogger(__name__)

# What a recognizer is given: the format every one of them takes.
HEARD_RATE = 16000
LONGEST_AUDIO_S = 60
# How long a client has to send the server's token.
TOKEN_WAIT_S = 10


class _Bad(Exception):
    """A message that is answered with an error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _AudioRequest(BaseModel):
    data: str
    seat: str = ""
    lat: float | None = None
    lon: float | None = None


async def admitted(websocket: WebSocket) -> bool:
    """Accept a connection from a client that may use the server, and close any other.

    A client that could not send the server's token with its request, such as
    a browser, sends it as its first message.
    """
    access = getattr(websocket.state, "access", "closed")
    if access == "closed":
        await websocket.close(code=1008, reason="Not allowed")
        return False
    await websocket.accept()
    if access == "open":
        return True
    try:
        first = json.loads(await asyncio.wait_for(websocket.receive_text(), TOKEN_WAIT_S))
        if isinstance(first, dict) and first.get("type") == "auth" \
                and access(str(first.get("token", ""))):
            return True
    except (TimeoutError, json.JSONDecodeError):
        pass
    except WebSocketDisconnect:
        return False
    await websocket.close(code=1008, reason="Not allowed")
    return False


async def handle_websocket(websocket: WebSocket, table: Table) -> None:
    """Take one client's messages until it leaves; the session stays at its table.

    Args:
        websocket: The connection, accepted already.
        table: The session's table.
    """
    async def told(reply: Reply | None) -> None:
        if reply is None:
            await websocket.close(code=1012, reason="The session has moved")
        elif not reply.error:
            await websocket.send_json({"type": "response", **reply.model_dump()})

    table.listeners.add(told)
    try:
        while True:
            try:
                answer = await _answer(table, await websocket.receive_text())
            except _Bad as bad:
                answer = _error(table, bad.code)
            except Refused as refused:
                answer = _error(table, refused.code)
            if isinstance(answer, Reply):
                # A turn has been sent to everybody at the table; this client alone hears the rest.
                if answer.error:
                    answer = {"type": "error", "code": answer.error}
                elif not answer.told:
                    answer = {"type": "response", **answer.model_dump()}
                else:
                    continue
            await websocket.send_json(answer)
    except WebSocketDisconnect:
        pass
    finally:
        table.listeners.discard(told)


async def _answer(table: Table, raw: str) -> Reply | dict[str, Any]:
    """What one message leads to."""
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        raise _Bad("invalid_message") from None
    if not isinstance(message, dict):
        raise _Bad("invalid_message")
    kind = message.pop("type", "text")
    try:
        if kind == "enter_node":
            return await table.enter()
        if kind == "text":
            said = PlayerInputRequest.model_validate(message)
            return await table.hear(said.text, seat=said.seat, action_id=said.action_id,
                                    lat=said.lat, lon=said.lon)
        if kind == "audio":
            audio = _AudioRequest.model_validate(message)
            return await table.hear(await _heard(table, audio.data), seat=audio.seat,
                                    lat=audio.lat, lon=audio.lon)
    except ValidationError:
        raise _Bad("invalid_message") from None
    if kind == "speech" and isinstance(number := message.get("number"), int):
        wav = await table.speech(number)
        return {"type": "audio", "number": number, "format": "wav",
                "data": base64.b64encode(wav).decode()}
    if kind == "state":
        return {"type": "state", **SessionStateResponse.of(table).model_dump()}
    raise _Bad("invalid_message")


async def _heard(table: Table, data: str) -> str:
    """The words in a client's recording, from the runtime profile's recognizer."""
    recognizer = table.recognizer
    if recognizer is None:
        raise _Bad("audio_failed")
    try:
        text = await recognizer.transcribe(samples(base64.b64decode(data, validate=True)))
    except (ValueError, binascii.Error) as exc:
        logger.warning("[STT] The recording cannot be used: %s", exc)
        raise _Bad("audio_failed") from exc
    except Exception as exc:  # the evening goes on without this line
        logger.error("[STT] Nothing could be heard: %s", exc)
        raise _Bad("audio_failed") from exc
    if not text.strip():
        raise _Bad("transcription_failed")
    return text


def samples(recording: bytes) -> bytes:
    """The samples of a WAV file, as a recognizer takes them.

    Raises:
        ValueError: It is not a WAV file of 16-bit mono samples at 16 kHz, or is too long.
    """
    try:
        with wave.open(io.BytesIO(recording), "rb") as file:
            kind = file.getnchannels(), file.getsampwidth(), file.getframerate()
            if kind != (1, 2, HEARD_RATE):
                raise ValueError(f"channels, bytes and rate are {kind}, not (1, 2, {HEARD_RATE})")
            if file.getnframes() > HEARD_RATE * LONGEST_AUDIO_S:
                raise ValueError(f"it is longer than {LONGEST_AUDIO_S} s")
            return file.readframes(file.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError(str(exc)) from exc


def _error(table: Table, code: str) -> dict[str, str]:
    """An error message, with its text in the game's language where there is one."""
    answer = {"type": "error", "code": code}
    if code in ("transcription_failed", "audio_failed"):
        answer["message"] = table.engine.lang.text(f"errors.{code}")
    return answer
