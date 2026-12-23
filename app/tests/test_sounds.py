"""A game's sounds: its files, and when they are heard among the lines."""

from __future__ import annotations

import asyncio
import shutil
import threading
import time
import wave
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core.engine import GaldrEngine
from galdr.core.turn import TurnResult
from galdr.pkg.compiler import compile_package, write_compiled
from galdr.pkg.game import load_game, package_folder
from galdr.pkg.loader import PackageError
from galdr.pkg.sounds import sound_files
from galdr.runtime.sounds import Sounds
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService

from tests.test_buttons import _play
from tests.test_voice_packages import (  # noqa: F401
    SHIP,
    Microphone,
    Speaker,
    _evening,
    saves_dir,
)

TO_ARMS = "Vi ställer oss vid relingen mot tullarna"
CREAK = ["Jag bänder upp luckan", "", "Vi går till däcket"]


def _wav(path: Path, *, width: int = 2, frames: int = 400) -> Path:
    path.parent.mkdir(exist_ok=True)
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(width)
        file.setframerate(8000)
        file.writeframes(bytes(width * frames))
    return path


def _ship(tmp_path: Path, *names: str) -> Path:
    """The ship with sound files."""
    target = tmp_path / "fixture_ship"
    shutil.copytree(SHIP, target, ignore=shutil.ignore_patterns("build"))
    for name in names:
        _wav(target / "sounds" / f"{name}.wav")
    return target


class Room(Speaker):
    """A speaker that keeps the sounds and the lines in the order they are heard."""

    def __init__(self) -> None:
        super().__init__()
        self.heard: list[str] = []
        self.seconds = 0.02

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        await super().synthesize(text, params)
        return text.encode("utf-8")

    def play(self, path: Path, stop: threading.Event) -> None:
        self.heard.append(f"<{path.stem}")
        stop.wait(self.seconds)
        self.heard.append(f"{'cut' if stop.is_set() else path.stem}>")


@pytest.fixture
def room(monkeypatch) -> Room:
    room = Room()
    monkeypatch.setattr(voice_play, "_player", lambda tts, voice: lambda pieces: room.heard.append(
        b"".join(pieces).decode("utf-8")))
    return room


def _play_ship(path: Path, room: Room, lines: list[str], **options: Any) -> Sounds:
    cues = load_game(path).package.compiled.voices.system.cues
    sounds = Sounds(cues, sound_files(path), play=room.play)
    asyncio.run(voice_play.voice_loop(
        path, MockAIService(), Microphone(lines), room, rng_seed=7, sounds=sounds, **options))
    return sounds


def test_a_sound_is_heard_where_the_turn_says_it_stands(tmp_path, room, monkeypatch):
    results: list[TurnResult] = []
    process = GaldrEngine.process_turn

    async def kept(self: GaldrEngine, *args: Any, **options: Any) -> TurnResult:
        results.append(await process(self, *args, **options))
        return results[-1]

    monkeypatch.setattr(GaldrEngine, "process_turn", kept)
    path = _ship(tmp_path, "dice", "turn")
    sounds = _play_ship(path, room, [*CREAK, TO_ARMS, "Jag slår tullaren Holm"])
    placed = [cue.id for result in results for cue in result.cues]
    assert set(placed) == {"dice", "turn"} and sounds.begun == placed
    evening: list[str] = []
    for result in results:
        for at in range(len(result.segments) + 1):
            evening += [f"<{cue.id} {cue.id}>" for cue in result.cues if cue.before == at]
            evening += [segment.text for segment in result.segments[at:at + 1]]
    assert " ".join(evening) in " ".join(room.heard)


def test_the_sound_begins_while_the_synthesis_of_what_follows_is_under_way(room):
    began: dict[str, float] = {}

    class Slow(Room):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            began["synthesis"] = time.perf_counter()
            return text.encode("utf-8")

    def play(path: Path, stop: threading.Event) -> None:
        began["sound"] = time.perf_counter()
        time.sleep(0.2)
        began["silence"] = time.perf_counter()

    async def run() -> None:
        sounds = Sounds({"dice": "En tärning."}, {"dice": Path("dice.wav")}, play=play)
        sounds.begin("dice")
        await voice_play.narrate_sentences(
            Slow(), "Den visar sjutton.", VoiceParams(character_name="Keeper"),
            play=lambda pieces: began.setdefault("speech", time.perf_counter()) and None,
            after=sounds.heard)

    asyncio.run(run())
    assert began["synthesis"] < began["silence"] <= began["speech"]


def test_a_press_stops_the_sound_and_what_waits_for_it():
    heard: list[str] = []

    def play(path: Path, stop: threading.Event) -> None:
        heard.append(path.stem)
        stop.wait(5)

    async def run() -> float:
        sounds = Sounds({}, {name: Path(f"{name}.wav") for name in ("dice", "turn")}, play=play)
        sounds.begin("dice")
        sounds.begin("turn")
        await asyncio.sleep(0.05)
        begun = time.perf_counter()
        sounds.cut()
        await sounds.heard()
        sounds.begin("turn")  # a new turn has its sounds again
        await asyncio.sleep(0.05)
        sounds.cut()
        await sounds.heard()
        return time.perf_counter() - begun

    assert asyncio.run(run()) < 1
    assert heard == ["dice", "turn"]


def test_a_sound_that_cannot_be_played_does_not_stop_the_evening(caplog):
    def broken(path: Path, stop: threading.Event) -> None:
        raise OSError("no speaker")

    async def run() -> None:
        sounds = Sounds({}, {"dice": Path("dice.wav")}, play=broken)
        sounds.begin("dice")
        await sounds.heard()

    asyncio.run(run())
    assert "dice.wav could not be played: no speaker" in caplog.text


def test_a_sound_without_a_file_is_printed_and_nothing_else_changes(tmp_path, room, capsys):
    speaker, _ = _evening(SHIP, [*CREAK, TO_ARMS])
    capsys.readouterr()
    _play_ship(_ship(tmp_path), room, [*CREAK, TO_ARMS])
    assert "[sound: Ett slag på skeppsklockan.]" in capsys.readouterr().out
    assert room.texts == speaker.texts
    assert not [one for one in room.heard if one.startswith("<")]


def test_the_files_do_not_change_the_package(tmp_path):
    plain = compile_package(SHIP)
    path = _ship(tmp_path, "dice")
    assert compile_package(path).content_hash == plain.content_hash
    compiled = write_compiled(compile_package(path), path)
    assert package_folder(compiled) == package_folder(path) == path
    assert sound_files(package_folder(compiled)) == {"dice": path / "sounds" / "dice.wav"}


@pytest.mark.parametrize(("name", "width", "frames", "code", "said"), [
    ("dise", 2, 400, "err.unknown_ref", "no sound 'dise'"),
    ("dice", 1, 400, "err.invalid_sound", "16-bit"),
    ("dice", 2, 0, "err.invalid_sound", "empty"),
])
def test_a_file_that_cannot_be_heard_stops_the_load(tmp_path, name, width, frames, code, said):
    path = _ship(tmp_path)
    _wav(path / "sounds" / f"{name}.wav", width=width, frames=frames)
    with pytest.raises(PackageError) as caught:
        compile_package(path)
    (issue,) = caught.value.issues
    assert (issue.code, issue.file) == (code, f"sounds/{name}.wav") and said in issue.message


def test_a_file_that_is_no_wav_stops_the_load(tmp_path):
    path = _ship(tmp_path, "dice")
    (path / "sounds" / "dice.wav").write_bytes(b"not audio")
    with pytest.raises(PackageError, match="not a WAV file"):
        compile_package(path)


def test_a_press_that_waits_leaves_the_sounds_out():
    class Eager(Speaker):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            if self.table.steps == [("1", "Vi går")] and params.bind.get("mock") == "narrator":
                self.table.press("1")
            return await super().synthesize(text, params)

    def begun(speaker: Speaker) -> list[str]:
        sounds = Sounds({}, {})
        _play(SHIP, [("1", "Vi går till däcket"), ("1", TO_ARMS), ("1", "Vi går")], speaker,
              sounds=sounds)
        return sounds.begun

    assert begun(Speaker()) == ["dice", "dice", "dice", "turn"]
    assert begun(Eager()) == ["dice", "dice", "dice"]
