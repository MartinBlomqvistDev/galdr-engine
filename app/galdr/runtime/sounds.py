"""A game's sounds, played among what is said.

A sound begins as soon as the engine comes to it, so the die is heard while
the narrator is still being asked for its reply. What is said next waits
until the sound has been heard.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import wave
from collections.abc import Callable, Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

# How much is handed to the speaker at a time: a press stops the sound within this.
BLOCK_MS = 50

SoundPlayer = Callable[[Path, threading.Event], None]


def play_wav(path: Path, stop: threading.Event) -> None:
    """Play a WAV file on the speaker until its end, or until ``stop`` is set."""
    import numpy as np
    import sounddevice as sd

    with wave.open(str(path), "rb") as file:
        channels, rate = file.getnchannels(), file.getframerate()
        with sd.OutputStream(samplerate=rate, channels=channels, dtype="int16") as out:
            while not stop.is_set() and (block := file.readframes(rate * BLOCK_MS // 1000)):
                out.write(np.frombuffer(block, dtype=np.int16).reshape(-1, channels))


class Sounds:
    """Plays a game's sounds one after another.

    Attributes:
        begun: The sounds of the evening, in order, whether or not they have a file.
    """

    def __init__(self, described: Mapping[str, str], files: Mapping[str, Path],
                 play: SoundPlayer = play_wav) -> None:
        """Take in the game's sounds.

        Args:
            described: What each sound sounds like, by its name (``system.cues``).
            files: The sound files, by the sound's name.
            play: Plays one file; it blocks, and runs off the event loop.
        """
        self.begun: list[str] = []
        self._described = described
        self._files = files
        self._play = play
        self._stop = threading.Event()
        self._last: asyncio.Task[None] | None = None

    def begin(self, name: str) -> None:
        """Begin a sound once the one before it has been heard, and return at once."""
        self.begun.append(name)
        print(f"[sound: {self._described.get(name, name)}]")
        if (path := self._files.get(name)) is not None:
            self._last = asyncio.create_task(self._after(self._last, path, self._stop))

    async def heard(self) -> None:
        """Wait until every sound that has begun has been heard."""
        if self._last is not None:
            await asyncio.shield(self._last)

    def cut(self) -> None:
        """Stop the sound that plays and those that wait for it."""
        self._stop.set()
        self._stop = threading.Event()  # for those that begin after this

    async def _after(self, before: asyncio.Task[None] | None, path: Path,
                     stop: threading.Event) -> None:
        if before is not None:
            await before
        if stop.is_set():
            return
        try:
            await asyncio.get_running_loop().run_in_executor(None, self._play, path, stop)
        except Exception as exc:  # noqa: BLE001  an evening goes on without its sounds
            logger.error("The sound %s could not be played: %s", path.name, exc)
