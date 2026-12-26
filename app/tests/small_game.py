"""A small game package built for one test, and a session that plays it on mock services."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from galdr.core.engine import GaldrEngine
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, SegmentSink, TurnResult
from galdr.pkg.game import load_game
from galdr.services.interfaces import LLMService
from galdr.services.mock_service import MockAIService

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
torga: {name: Torga, voice: narrator}
ileja: {name: Ileja, voice: narrator}
olle: {name: Olle, voice: narrator}
"""


def package(tmp_path: Path, scenes: dict[str, str], *, state: str = "", cast: str = CAST,
            players: tuple[str, ...] = (), game: str = "", game_id: str = "skeleton",
            later: dict[str, dict[str, str]] | None = None) -> Path:
    """Write a package from the skeleton.

    Args:
        tmp_path: The test's folder.
        scenes: The scenes of evening 1 by id, without ``schema`` and ``id``.
        state: ``state.yaml`` without its ``schema`` line.
        cast: The whole ``cast.yaml``.
        players: The player characters' names, 10 hit points each; none
            leaves the game without ``party.yaml``.
        game: Lines added to ``game.yaml``.
        game_id: The package's id.
        later: The scenes of each later evening by its id, the one it starts in first.

    Returns:
        The package folder.
    """
    target = tmp_path / game_id
    shutil.copytree(SKELETON, target)
    (target / "cast.yaml").write_text(cast, encoding="utf-8")
    if state:
        (target / "state.yaml").write_text(f"schema: galdr/state@2\n{state}", encoding="utf-8")
    if players:
        pcs = "".join(f"  {name.lower()}: {{name: {name}, hp_max: 10}}\n" for name in players)
        (target / "party.yaml").write_text(
            f"schema: galdr/party@2\ncreation: standard_array\npcs:\n{pcs}", encoding="utf-8")
    later = later or {}
    first = "  - {id: kvall1, start: kvall1/start}\n"
    evenings = first + "".join(
        f"  - {{id: {evening}, start: {evening}/{next(iter(its))}}}\n" for evening, its in later.items())
    yaml = (target / "game.yaml").read_text(encoding="utf-8")
    (target / "game.yaml").write_text(
        yaml.replace("id: skeleton", f"id: {game_id}").replace(first, evenings) + game,
        encoding="utf-8")
    for evening, its in {"kvall1": scenes, **later}.items():
        folder = target / "scenes" / evening
        folder.mkdir(exist_ok=True)
        for name, text in its.items():
            (folder / f"{name}.yaml").write_text(
                f"schema: galdr/scene@2\nid: {name}\n{text}", encoding="utf-8")
    return target


class Table:
    """A started session of a package, with the narrator's requests at hand.

    Attributes:
        engine: The engine.
        ai: The mock narrator; ``ai.replies`` holds its next answers.
        state: The session.
        opening: The result of the start signal.
    """

    def __init__(self, path: Path, intent: LLMService | None = None, seed: int = 1, **options):
        game = load_game(path)
        self.ai = MockAIService()
        self.engine = GaldrEngine(
            game.scenario, self.ai, self.ai, intent_llm=intent, package=game.package, **options)
        self.state: GameState = self.engine.create_session(rng_seed=seed)
        self.opening = self.play(InputEvent.start())

    def play(self, event: InputEvent, sink: SegmentSink | None = None) -> TurnResult:
        """Run one turn."""
        return asyncio.run(self.engine.process_turn(self.state.session_id, event, sink=sink))

    def say(self, text: str, seat: str = "") -> TurnResult:
        """A spoken line."""
        return self.play(InputEvent(kind=InputKind.SAY, text=text, seat=seat))

    def choose(self, action: str, text: str = "", seat: str = "") -> TurnResult:
        """An action picked by id."""
        return self.play(InputEvent(kind=InputKind.CHOOSE, action_id=action, text=text, seat=seat))

    @property
    def prompt(self) -> str:
        """The user message of the narrator's last request."""
        return self.ai.requests[-1][-1]["content"]


def spoken(result: TurnResult) -> list[tuple[str, str]]:
    """What a turn said, as speaker and words."""
    return [(segment.speaker, segment.text) for segment in result.segments]
