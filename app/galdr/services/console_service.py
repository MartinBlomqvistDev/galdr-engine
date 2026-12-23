"""Speech on the terminal: the console stands in for the speaker and the microphone.

A runtime profile with ``provider: console`` for its speech makes the voice
loop print what it would say and read each player line from the keyboard.
Nothing is synthesized, recorded or sent anywhere, so the mock profile plays
the voice loop with no keys, no network and no cost.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from galdr.services.interfaces import VoiceParams


class ConsoleTTS:
    """Prints each text with the voice's name instead of synthesizing it."""

    def __init__(self, out: TextIO | None = None) -> None:
        """Print to ``out``, or to standard output when it is None.

        Args:
            out: The stream to print to.
        """
        self._out = out

    def _print(self, text: str, params: VoiceParams) -> None:
        print(f"{params.character_name}: {text}", file=self._out or sys.stdout, flush=True)

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        """Print the text; there is no audio.

        Args:
            text: The text to say.
            params: The voice; its name heads the line.

        Returns:
            Empty bytes, so nothing is played.
        """
        self._print(text, params)
        return b""

    async def speak(self, text: str, params: VoiceParams) -> None:
        """Print the text, as a synthesizer that plays it would say it.

        Args:
            text: The text to say.
            params: The voice; its name heads the line.
        """
        self._print(text, params)


def _read_line() -> str:
    line = sys.stdin.readline()
    if not line:
        raise EOFError("standard input ended")
    return line


class ConsoleSTT:
    """Reads each player line from the keyboard instead of the microphone."""

    def __init__(self, read: Callable[[], str] | None = None, out: TextIO | None = None) -> None:
        """Read with ``read``, or from standard input when it is None.

        Args:
            read: Returns one line, newline included, and raises
                ``EOFError`` when the input has ended.
            out: The stream the prompt is printed to; None is standard output.
        """
        self._read = read or _read_line
        # The player types on the keyboard, where the buttons may be too.
        self.reads_keyboard = read is None
        self._out = out

    async def listen_from_mic(self, within_ms: int = 0, phrases: Sequence[str] = (),
                              free_line: bool = False) -> str:
        """Read one typed line.

        Args:
            within_ms: Not used: nobody hears how long a typist waits, so
                Enter alone says that nothing was said.
            phrases: Not used; typed words need no help.
            free_line: Not used; Enter ends the line.

        Returns:
            The line without surrounding whitespace; empty when the player
            pressed Enter alone.

        Raises:
            EOFError: The input has ended, so no more lines will come.
        """
        print("> ", end="", file=self._out or sys.stdout, flush=True)
        line = await asyncio.get_running_loop().run_in_executor(None, self._read)
        return line.strip()
