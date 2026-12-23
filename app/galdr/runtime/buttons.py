"""One button for each player at the table.

A button is any key: on a keyboard, a pedal or a USB button that sends one.
A press opens the microphone for the player whose button it is and silence
closes it, so the engine always knows who spoke (decision 24). A press while
the narrator speaks cuts the speech short (decision 30); the client that
plays the speech decides what may be cut.

The keyboard says when a key goes down and never when it is let go. A key
that is held down repeats itself, so a button that is already waiting is not
counted twice, and one that was held while its player spoke is forgotten
when the line is in.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

# How often the keyboard is looked at, in seconds.
_LOOK_EVERY = 0.02

ReadKey = Callable[[], str | None]

_KEY = re.compile(r"\x1b(?:\[\[?[0-9;]*[@-~]|O.)|.", re.DOTALL)


def split_keys(typed: str) -> list[str]:
    """The keys in what a terminal sent; a function key is one, though it is several characters."""
    return _KEY.findall(typed)


def keyboard() -> tuple[ReadKey, Callable[[], None]]:
    """The keyboard of the terminal the program runs in.

    Returns:
        A function that waits a moment for a key and returns it, or None,
        and one that gives the terminal back as it was.

    Raises:
        OSError: The program does not run in a terminal.
    """
    if not sys.stdin.isatty():
        raise OSError("buttons need a terminal with a keyboard")
    if sys.platform == "win32":
        import msvcrt

        def read() -> str | None:
            if not msvcrt.kbhit():
                time.sleep(_LOOK_EVERY)
                return None
            key = msvcrt.getwch()
            # A function key, and a pedal that sends one, comes as two characters.
            return key + msvcrt.getwch() if key in ("\x00", "\xe0") else key

        return read, lambda: None

    import select
    import termios
    import tty

    terminal = sys.stdin.fileno()
    before = termios.tcgetattr(terminal)
    tty.setcbreak(terminal)
    keys: deque[str] = deque()

    def read_terminal() -> str | None:
        # Read past Python's own buffer, which select does not see.
        if not keys and select.select([terminal], [], [], _LOOK_EVERY)[0]:
            keys.extend(split_keys(os.read(terminal, 32).decode(errors="ignore")))
        return keys.popleft() if keys else None

    return read_terminal, lambda: termios.tcsetattr(terminal, termios.TCSADRAIN, before)


class Buttons:
    """The players' buttons, whose they are and which of them wait to be answered.

    Attributes:
        settled: Every player has a button; other keys are then ignored.
    """

    def __init__(self) -> None:
        self.settled = False
        self._seats: dict[str, str] = {}
        self._waiting: deque[str] = deque()
        self._pressed = asyncio.Event()
        self._away = threading.Event()
        self._closed = threading.Event()

    def watch(self, read_key: ReadKey) -> None:
        """Take the keys a function reads as presses, on a thread of its own, until ``close``."""
        loop = asyncio.get_running_loop()

        def look() -> None:
            while not self._closed.is_set():
                if self._away.is_set():
                    time.sleep(_LOOK_EVERY)
                elif key := read_key():
                    loop.call_soon_threadsafe(self.press, key)

        threading.Thread(target=look, name="buttons", daemon=True).start()

    def close(self) -> None:
        """Stop looking for keys."""
        self._closed.set()

    @contextmanager
    def looking_away(self) -> Iterator[None]:
        """Leave the keyboard to somebody who types on it."""
        self._away.set()
        try:
            yield
        finally:
            self._away.clear()

    def bind(self, key: str, seat: str) -> None:
        """Give a button to a player character, by id."""
        self._seats[key] = seat

    def seat(self, key: str) -> str:
        """Whose button it is; empty when it is nobody's, as with one player and every key."""
        return self._seats.get(key, "")

    def press(self, key: str) -> None:
        """A button was pressed. Called on the event loop's thread."""
        if (self.settled and self._seats and key not in self._seats) or key in self._waiting:
            return
        self._waiting.append(key)
        self._pressed.set()

    @property
    def waiting(self) -> bool:
        """Whether a press waits to be answered."""
        return bool(self._waiting)

    async def pressed(self) -> None:
        """Return once a press waits to be answered, and leave it waiting."""
        await self._pressed.wait()

    async def next(self, within_ms: int = 0) -> str | None:
        """The button that was pressed first and has not been answered.

        Args:
            within_ms: How long to wait for a press; 0 waits until one comes.

        Returns:
            The key, or None when nobody pressed in time.
        """
        try:
            await asyncio.wait_for(self.pressed(), within_ms / 1000 if within_ms else None)
        except TimeoutError:
            return None
        key = self._waiting.popleft()
        if not self._waiting:
            self._pressed.clear()
        return key

    def forget(self, key: str | None = None) -> None:
        """Drop the presses that wait to be answered: one button's, or all."""
        if key is None:
            self._waiting.clear()
        elif key in self._waiting:
            self._waiting.remove(key)
        if not self._waiting:
            self._pressed.clear()
