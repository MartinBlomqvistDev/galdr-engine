"""Who may use the server, and the keys a group brings with it.

A server without an ``ACCESS_TOKEN`` answers this computer alone, and one with
a token answers whoever has it: every request can spend money on the model and
speech APIs. Only the browser client's files and what it needs to show its
first page are open, since the token is typed in there. A server behind a
proxy needs a token: one that does not say it is a proxy looks like this
computer.

A group's keys are held by its table and nowhere else. While they are, they
are taken out of everything that is logged, whichever library logs it.
"""

from __future__ import annotations

import hmac
import logging
import traceback
from collections import Counter
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from galdr.config import Settings

_HERE = ("127.0.0.1", "::1")
_NAMES_OF_HERE = (*_HERE, "localhost")


# The browser client's page and the files it loads, by path, each with its file and what it is.
PAGE = {
    "/": ("index.html", "text/html"),
    "/static/client.css": ("client.css", "text/css"),
    "/static/client.js": ("client.js", "text/javascript"),
    "/static/recorder.js": ("recorder.js", "text/javascript"),
}
# What it reads before anybody has given it a token.
_OPEN = (*PAGE, "/api/v1/scenario")
# What a proxy adds to a request it passes on.
_PASSED_ON = ("forwarded", "via", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
              "x-real-ip", "cf-connecting-ip")


class Access:
    """Middleware that lets in this computer, or whoever has the server's token.

    A browser cannot send the token before a WebSocket is open. A WebSocket is
    therefore let through with ``access`` in its state, and its endpoint waits
    for the token as the first message (``galdr.api.websocket.admitted``).
    """

    def __init__(self, app: ASGIApp, token: str = "", origins: Sequence[str] = ()) -> None:
        """
        Args:
            app: The application.
            token: The server's token, or empty for this computer alone.
            origins: The sites whose pages may use the server from this computer.
        """
        self.app = app
        self.token = token
        self.origins = tuple(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            scope.setdefault("state", {})["access"] = "open" if self._admits(scope) \
                else self.is_token if self.token else "closed"
        elif scope["type"] == "http" and not _is_open(scope) and not self._admits(scope):
            refusal = JSONResponse({"detail": "access_token"}, 401,
                                   {"WWW-Authenticate": "Bearer"}) if self.token \
                else JSONResponse({"detail": "only_this_computer"}, 403)
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def is_token(self, given: str) -> bool:
        """Whether a text is the server's token."""
        return bool(self.token) and hmac.compare_digest(given.encode(), self.token.encode())

    def _admits(self, scope: Scope) -> bool:
        headers = Headers(scope=scope)
        if self.token:
            scheme, _, given = headers.get("authorization", "").partition(" ")
            return scheme.lower() == "bearer" and self.is_token(given)
        return _is_here(scope, headers) and self._is_own_page(headers)

    def _is_own_page(self, headers: Headers) -> bool:
        """Whether a request is from the server's own page, a site it allows or no page at all."""
        origin = headers.get("origin", "")
        return not origin or origin in self.origins \
            or origin.partition("://")[2] == headers.get("host", "")


def _is_open(scope: Scope) -> bool:
    """The browser client: its page, the files it loads and what the game is called."""
    return scope["method"] in ("GET", "HEAD") and scope["path"] in _OPEN


def _is_here(scope: Scope, headers: Headers) -> bool:
    """Whether a request comes from this computer, and names it.

    One that was passed on by a proxy does not, whoever runs the proxy. Nor
    does one for another host's name: a page on the web can have its own name
    point here.
    """
    client = scope.get("client")
    if client is None or client[0] not in _HERE:
        return False
    if any(name in headers for name in _PASSED_ON):
        return False
    host = headers.get("host", "")
    name = host[1:host.find("]")] if host.startswith("[") else host.partition(":")[0]
    return name in _NAMES_OF_HERE


SHORTEST_KEY = 16


class GroupKeys(BaseModel):
    """The keys a group plays its evening with, by the names they have in ``app/.env``."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    azure_openai_api_key: SecretStr = SecretStr("")
    # The server calls this address, so it can only be one of Azure's own.
    azure_openai_endpoint: str = Field(
        default="", pattern=r"^$|^https://[A-Za-z0-9-]+\.openai\.azure\.com/?$")
    azure_speech_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    elevenlabs_api_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _look_like_keys(self) -> GroupKeys:
        # Each is taken out of the log wherever it stands, so it cannot be an ordinary word.
        if any(len(secret) < SHORTEST_KEY or not secret.isprintable() or " " in secret
               for secret in self.secrets()):
            raise ValueError(f"a key has at least {SHORTEST_KEY} characters and no spaces")
        return self

    def secrets(self) -> list[str]:
        """Every key that was given."""
        values = (getattr(self, name) for name in type(self).model_fields)
        return [value.get_secret_value() for value in values
                if isinstance(value, SecretStr) and value.get_secret_value()]

    def settings(self) -> Settings:
        """Settings that hold these keys and none of the server's."""
        given: dict[str, Any] = {
            name: value.get_secret_value() if isinstance(value, SecretStr) else value
            for name in type(self).model_fields for value in (getattr(self, name),)}
        return Settings.model_construct(**given, anthropic_vertex_project_id="")


class _Unlogged:
    """Texts that are taken out of every log record as it is made."""

    def __init__(self) -> None:
        self._texts: Counter[str] = Counter()
        self._make = logging.getLogRecordFactory()

    def hide(self, texts: list[str]) -> None:
        """Take the texts out of every record from now on."""
        if logging.getLogRecordFactory() != self._record:
            self._make = logging.getLogRecordFactory()
            logging.setLogRecordFactory(self._record)
        self._texts.update(texts)

    def forget(self, texts: list[str]) -> None:
        """Stop looking for the texts, once for each time they were hidden."""
        self._texts -= Counter(texts)

    def _record(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record = self._make(*args, **kwargs)
        if not self._texts:
            return record
        said = record.getMessage()
        if (clean := self._clean(said)) != said:
            record.msg, record.args = clean, ()
        if record.exc_info and record.exc_info[0] is not None:
            # A formatter takes the text that is there instead of making it from the error.
            record.exc_text = self._clean("".join(
                traceback.format_exception(*record.exc_info)).rstrip("\n"))
        return record

    def _clean(self, text: str) -> str:
        for secret in list(self._texts):
            text = text.replace(secret, "[key]")
        return text


unlogged = _Unlogged()
