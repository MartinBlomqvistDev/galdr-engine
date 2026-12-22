"""The map's server: one page and its data, for this machine alone.

It listens on the loopback address, answers only requests that name it as their host, and takes a
change only from its own page, so that no other site open in the browser can read a game or move
its boxes. It never writes a package file and calls no model.
"""

from __future__ import annotations

import socket
import threading
import webbrowser
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from galdr.edit.asking import Asker, Turn
from galdr.edit.layout import Layout, Point
from galdr.edit.reading import (
    Finding,
    Link,
    Reader,
    SceneCard,
    Sources,
    Stamp,
    draw,
    look,
    scene_of,
    stamps,
)
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError

HOST = "127.0.0.1"
STATIC = Path(__file__).parent / "static"
_PAGE = {"/": "index.html", "/map.css": "map.css", "/map.js": "map.js", "/words.js": "words.js"}


class Part(BaseModel):
    """An evening: its folder, its first scene and how many scenes it holds."""

    id: str
    start: str = ""
    scenes: int = 0


class Issue(BaseModel):
    """Something the compiler refuses; the game cannot be played until it is put right."""

    file: str
    line: int | None = None
    message: str
    suggestion: str = ""
    scene: str = ""


class Map(BaseModel):
    """Everything the page draws.

    Attributes:
        revision: Goes up each time something in the map has changed.
        checking: The scenes and ways are new, and what follows about whether the package plays
            is from before; the next request gives the rest.
        title: The game's title.
        package: The package folder's name.
        plays: The package compiles, so its turns can be shown.
        parts: The evenings, in order.
        scenes: The scenes.
        links: The ways.
        places: Where each scene's box stands.
        issues: What stops the package from compiling.
        warnings: What ``galdr validate`` warns of.
        findings: What the map itself has found.
    """

    revision: int = 0
    checking: bool = False
    title: str = ""
    package: str = ""
    plays: bool = False
    parts: list[Part] = []
    scenes: list[SceneCard] = []
    links: list[Link] = []
    places: dict[str, Point] = {}
    issues: list[Issue] = []
    warnings: list[str] = []
    findings: list[Finding] = []


class Unchanged(BaseModel):
    """The page already has the latest map."""

    revision: int


class Moved(BaseModel):
    """Scenes a person has dragged, by reference."""

    part: str
    places: dict[str, Point]


class Arrange(BaseModel):
    """An evening to lay out anew."""

    part: str


class Desk:
    """A package on the map: what its files hold now, and what play makes of them.

    Args:
        package_dir: The package folder.
    """

    def __init__(self, package_dir: Path) -> None:
        self.package_dir = package_dir.resolve()
        self.reader = Reader(self.package_dir)
        self.layout = Layout(self.package_dir)
        self.asker: Asker | None = None
        self.lock = threading.Lock()  # the page's requests are answered in threads
        self._stamps: dict[str, Stamp] | None = None
        self._map = Map()

    def map(self) -> Map:
        """The map of the files as they are now.

        When a file has changed, the scenes and ways are read at once and the check, which plays
        every turn and takes longer, is left to the next call.
        """
        found = stamps(self.package_dir)
        if found != self._stamps:
            self._stamps = found
            self._map = self._draw(self.reader.read(found))
        elif self._map.checking:
            self._map = self._check(self._map)
        return self._map

    def checked(self) -> Map:
        """The map with its check done."""
        while (drawn := self.map()).checking:
            pass
        return drawn

    def _check(self, drawn: Map) -> Map:
        findings = look(self.reader.sources(), drawn.scenes, drawn.links)
        issues: list[Issue] = []
        warnings: list[str] = []
        self.asker = None
        try:
            asker = Asker(self.package_dir)
            findings += asker.look()
            warnings = lint(asker.package)
            self.asker = asker
        except PackageError as exc:
            issues = [Issue(file=i.file, line=i.line, message=i.message,
                            suggestion=i.suggestion or "", scene=scene_of(i.file))
                      for i in exc.issues]
        except OSError as exc:  # a file went away while it was read; the next look is anew
            issues = [Issue(file=Path(exc.filename or "").name, message=str(exc))]
        return drawn.model_copy(update={
            "revision": drawn.revision + 1, "checking": False, "plays": self.asker is not None,
            "issues": issues, "warnings": warnings, "findings": findings,
        })

    def _draw(self, sources: Sources) -> Map:
        scenes, links = draw(sources)
        game = sources.game
        starts = {evening.id: _full(evening.start, evening.id) for evening in game.evenings} \
            if game else {}
        folders = dict.fromkeys([*starts, *sorted({scene.part for scene in scenes})])
        parts = [Part(id=part, scenes=sum(scene.part == part for scene in scenes),
                      start=starts.get(part, game.start if game else "")) for part in folders]
        drawn = self._map.model_copy(update={
            "revision": self._map.revision + 1, "checking": True, "package": self.package_dir.name,
            "title": game.title if game else self.package_dir.name, "parts": parts,
            "scenes": scenes, "links": links, "places": {},
        })
        for part in parts:
            drawn.places |= self.layout.places(part.id, _boxes(drawn, part.id), links, part.start)
        return drawn

    def turn(self, scene: str, action: str, outcome: str, how: str, to: str) -> Turn:
        """A turn as the engine would play it.

        Raises:
            KeyError: The package has no such scene, action or outcome.
            RuntimeError: The package does not compile.
        """
        self.checked()
        if self.asker is None:
            raise RuntimeError("the package does not compile")
        written = self.asker.package.scenes[scene]
        if action:
            outcomes = {a.id: set(a.outcomes) if a.check else {""} for a in written.actions}
            if outcome not in outcomes[action]:
                raise KeyError(outcome)
        if to:
            self.asker.package.scenes[to]
        return self.asker.turn(scene, action, outcome, enter=how == "enter", walk=to)

    def move(self, moved: Moved) -> None:
        """Keep where a person has put some scenes.

        Raises:
            KeyError: The package has no such evening.
        """
        part = self._part(moved.part).id
        known = {ref: place for ref, place in moved.places.items()
                 if ref in self._map.places and ref.rpartition("/")[0] == moved.part}
        self.layout.move(part, known)
        self._map.places |= known

    def arrange(self, part: str) -> dict[str, Point]:
        """Lay an evening out anew and give the places of its scenes.

        Raises:
            KeyError: The package has no such evening.
        """
        start = self._part(part).start
        boxes = _boxes(self._map, part)
        self.layout.arrange_again(part, boxes, self._map.links, start)
        places = self.layout.places(part, boxes, self._map.links, start)
        self._map.places |= places
        return places

    def _part(self, part: str) -> Part:
        """The evening by its folder; a name that is no evening's never reaches a file path."""
        for one in self.map().parts:
            if one.id == part:
                return one
        raise KeyError(part)


def _full(ref: str, part: str) -> str:
    return ref if "/" in ref else f"{part}/{ref}"


def _boxes(drawn: Map, part: str) -> list[str]:
    """The scenes of an evening that are boxes: also one that a way leads to and nobody has
    written yet, so that it stands where it will stand once it is there."""
    known = {scene.ref for scene in drawn.scenes}
    written = [scene.ref for scene in drawn.scenes if scene.part == part and not scene.folded]
    missing = dict.fromkeys(link.target for link in drawn.links if link.target not in known)
    return written + [ref for ref in missing if ref.rpartition("/")[0] == part]


def _own_page(request: Request) -> None:
    """Refuse a change that another site's page asks for."""
    if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "only the map's own page can change it")


def create_app(package_dir: Path) -> FastAPI:
    """The map's page and data for a package.

    Args:
        package_dir: The package folder.

    Returns:
        The app.
    """
    app = FastAPI(title="GALDR map", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])
    desk = Desk(package_dir)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = \
            "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def _page(name: str):
        return lambda: FileResponse(STATIC / name)

    for path, name in _PAGE.items():
        app.get(path, response_class=FileResponse)(_page(name))

    @app.get("/api/map")
    def _map(seen: int = 0) -> Map | Unchanged:
        with desk.lock:
            drawn = desk.map()
            return Unchanged(revision=seen) if drawn.revision == seen else drawn

    @app.get("/api/turn")
    def _turn(scene: str, action: str = "", outcome: str = "",
              how: Literal["say", "enter"] = "say", to: str = "") -> Turn:
        with desk.lock:
            try:
                return desk.turn(scene, action, outcome, how, to)
            except KeyError:
                raise HTTPException(404, "no such scene, action or outcome") from None
            except RuntimeError as exc:
                raise HTTPException(409, str(exc)) from None

    @app.post("/api/places", dependencies=[Depends(_own_page)], status_code=204,
              response_class=Response)
    def _places(moved: Moved) -> None:
        with desk.lock:
            try:
                desk.move(moved)
            except KeyError:
                raise HTTPException(404, "no such evening") from None

    @app.post("/api/arrange", dependencies=[Depends(_own_page)])
    def _arrange(evening: Arrange) -> dict[str, Point]:
        with desk.lock:
            try:
                return desk.arrange(evening.part)
            except KeyError:
                raise HTTPException(404, "no such evening") from None

    return app


def serve(package_dir: Path, port: int, *, browser: bool = True) -> None:
    """Serve the map until it is stopped with Ctrl+C.

    Args:
        package_dir: The package folder.
        port: The port to listen on; another free one is taken when it is in use.
        browser: Open the map in the browser.
    """
    import uvicorn

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind((HOST, port))
    except OSError:
        listener.bind((HOST, 0))
    listener.listen()
    address = f"http://{HOST}:{listener.getsockname()[1]}/"
    print(f"The map of {package_dir} is at {address}\nStop it with Ctrl+C.", flush=True)
    if browser:
        webbrowser.open(address)  # the socket is open, so the page waits for the server
    uvicorn.Server(uvicorn.Config(create_app(package_dir), log_level="warning")).run([listener])
