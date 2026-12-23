"""WebSocket handler: a session's turns as JSON messages, for any number of clients at its table.

  Client to server:
    {"type": "auth", "token": "..."}   first, on a server with an ACCESS_TOKEN
    {"type": "enter_node"}
    {"type": "text",   "text": "...", "seat": "...", "action_id": "...", "lat": 55.6, "lon": 13.0}
    {"type": "audio",  "data": "<base64 WAV>", "seat": "...", "lat": ..., "lon": ...}
    {"type": "speech", "number": 3}
    {"type": "state",  "after": 17}    the number of the last response it has, if any

  Server to client:
    {"type": "response", ...}   the fields of ``galdr.api.tables.Reply``
    {"type": "audio",    "number": 3, "format": "wav", "data": "<base64 WAV>"}
    {"type": "state", ...}      the fields of ``galdr.api.routes.SessionStateResponse``
    {"type": "error",    "code": "...", "message": "..."}   with ``number`` for a line that has no speech

Every client at a table gets every ``response``, whichever client it answers,
and only the client that asked gets anything else. A client that comes to the
table asks for the ``state`` first: a response that reaches it before the
answer is in the answer too. The connections to a session that is no longer
held are closed with code 1012. Audio in is a WAV file of 16-bit mono samples
at 16 kHz, a minute at most, and goes to the runtime profile's speech
recognizer. Speech is sent when a client asks for a line of a response by its
``number``. A client that sends a line or a recording gets no more of the
speech it has asked for. One that does not take what it is sent within
``galdr.api.tables.LISTENER_WAIT_S`` is closed with 1012 too: it connects again
and asks for the state.

``message`` is in the game's language and is there for the codes a player can
do something about: ``transcription_failed`` and ``audio_failed``. A turn the
engine could not play is an error with the engine's own code, such as
``node_not_found``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import io
import json
import logging
import wave
from collections.abc import Coroutine
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, StrictInt, ValidationError
from starlette.websockets import WebSocketState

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


class _StateRequest(BaseModel):
    after: int | None = None


class _SpeechRequest(BaseModel):
    number: StrictInt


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
        first = _read(await asyncio.wait_for(_text(websocket), TOKEN_WAIT_S))
        if first.get("type") == "auth" and access(str(first.get("token", ""))):
            return True
    except (TimeoutError, _Bad, UnicodeError):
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
    client = _Client(websocket, table)
    table.listeners.add(client.told)
    try:
        while websocket.application_state == WebSocketState.CONNECTED:
            await client.take(await _text(websocket))
    except WebSocketDisconnect:
        pass
    finally:
        table.listeners.discard(client.told)
        client.hush()


class _Client:
    """One connection to a table.

    Speech is made beside the messages, so that a player who has read the line
    already does not wait for it. An input gives up the speech that this
    client has asked for and not got.
    """

    def __init__(self, websocket: WebSocket, table: Table) -> None:
        self.websocket = websocket
        self.table = table
        self._sending = asyncio.Lock()
        self._speech: set[asyncio.Task[None]] = set()
        self._hanging_up: asyncio.Task[None] | None = None

    async def take(self, raw: str) -> None:
        """Do what one message asks for."""
        try:
            answer = await self._answer(raw)
        except _Bad as bad:
            await self._send(_error(self.table, bad.code))
            return
        if isinstance(answer, dict):
            await self._send(answer)
        elif answer is not None and answer.error:
            await self._send({"type": "error", "code": answer.error})
        elif answer is not None and not answer.told:  # this client alone gets it
            await self._send({"type": "response", **answer.model_dump()})

    async def told(self, reply: Reply | None) -> None:
        """Pass on what everybody at the table gets, or hang up when the table is gone."""
        if reply is None:
            await self.websocket.close(code=1012, reason="The session is closed")
            return
        try:
            await self._send({"type": "response", **reply.model_dump()})
        except BaseException:
            # The table goes on without a client that is too slow. It is hung up on, so that it
            # connects again and asks for what it has missed.
            self._hanging_up = asyncio.create_task(_unless_gone(
                self.websocket.close(code=1012, reason="Too slow")))
            raise

    def hush(self) -> None:
        """Give up the speech that is being made for this client."""
        for task in self._speech:
            task.cancel()

    async def _send(self, message: dict[str, Any]) -> None:
        async with self._sending:
            if self.websocket.application_state == WebSocketState.CONNECTED:
                await self.websocket.send_json(message)

    async def _answer(self, raw: str) -> Reply | dict[str, Any] | None:
        table, message = self.table, _read(raw)
        kind = message.pop("type", "text")
        try:
            if kind == "enter_node":
                return await table.enter()
            if kind == "text":
                said = PlayerInputRequest.model_validate(message)
                self.hush()
                return await table.hear(said.text, seat=said.seat, action_id=said.action_id,
                                        lat=said.lat, lon=said.lon)
            if kind == "audio":
                audio = _AudioRequest.model_validate(message)
                self.hush()
                return await table.hear(await _heard(table, audio), seat=audio.seat,
                                        lat=audio.lat, lon=audio.lon)
            if kind == "state":
                after = _StateRequest.model_validate(message).after
                return {"type": "state", **SessionStateResponse.of(table, after).model_dump()}
            if kind == "speech":
                task = asyncio.create_task(_unless_gone(
                    self._speak(_SpeechRequest.model_validate(message).number)))
                self._speech.add(task)
                task.add_done_callback(self._speech.discard)
                return None
        except ValidationError:
            pass
        raise _Bad("invalid_message")

    async def _speak(self, number: int) -> None:
        try:
            spoken = base64.b64encode(await self.table.speech(number)).decode()
        except Refused as refused:
            await self._send({**_error(self.table, refused.code), "number": number})
        else:
            await self._send({"type": "audio", "number": number, "format": "wav", "data": spoken})


async def _unless_gone(work: Coroutine[Any, Any, None]) -> None:
    """Do something beside the messages, for a client that can go before it is done."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        await work


async def _text(websocket: WebSocket) -> str:
    """The next message; one that is not text is empty."""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    return message.get("text") or ""


def _read(raw: str) -> dict[str, Any]:
    """A message as the object it has to be."""
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        raise _Bad("invalid_message") from None
    if not isinstance(message, dict):
        raise _Bad("invalid_message")
    return message


async def _heard(table: Table, audio: _AudioRequest) -> str:
    """The words in a client's recording, from the runtime profile's recognizer."""
    recognizer = table.recognizer
    if recognizer is None:
        raise _Bad("audio_failed")
    try:
        said = samples(base64.b64decode(audio.data, validate=True))
        table.listened += len(said) / 2 / HEARD_RATE
        likely = table.engine.expects(table.state, audio.seat).phrases
        text = await recognizer.transcribe(said, likely)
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


def _error(table: Table, code: str) -> dict[str, Any]:
    """An error message, with its text in the game's language where there is one."""
    answer: dict[str, Any] = {"type": "error", "code": code}
    if code in ("transcription_failed", "audio_failed"):
        answer["message"] = table.engine.lang.text(f"errors.{code}")
    return answer
