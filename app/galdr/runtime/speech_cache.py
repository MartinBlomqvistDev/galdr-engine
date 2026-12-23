"""Written lines kept on disk once they have been spoken.

An opening, an announcer's line and the engine's own questions are the same
words every evening, so their audio is made once: the next time the line
starts at once and costs nothing. A line's file is named after everything
that decides how it sounds, which the synthesizer itself lists
(``recipe``), so a changed word, voice or model makes a new file.

What the narrator model writes is never kept, nor a written line that
inserts a player's words; the client sends those to the synthesizer itself.
The folder can be emptied at any time. An hour of speech takes about 170 MB
at 24 kHz.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol

from galdr.services.interfaces import TTSService, VoiceParams, audio_pieces, billed_characters

logger = logging.getLogger(__name__)

SPEECH_DIR = Path(__file__).parent.parent.parent / "speech"


class DescribedTTS(TTSService, Protocol):
    """A synthesizer that says what decides how a line sounds."""

    reverb: bool
    sample_rate: int

    def recipe(self, text: str, params: VoiceParams) -> str:
        """The text and everything else that shapes its audio, such as the voice and the format."""
        ...


class KeptSpeech:
    """A synthesizer for written lines, which makes each of them once.

    Args:
        tts: The synthesizer that makes the lines.
        folder: Where the audio is kept; None is ``app/speech``.
    """

    def __init__(self, tts: DescribedTTS, folder: Path | None = None) -> None:
        self._tts = tts
        self._folder = folder or SPEECH_DIR
        self.reverb = tts.reverb
        self.sample_rate = tts.sample_rate

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        """The whole audio of a line, from its file or newly made."""
        return b"".join([piece async for piece in self.synthesize_stream(text, params)])

    async def synthesize_stream(self, text: str, params: VoiceParams) -> AsyncIterator[bytes]:
        """The audio of a line: whole from its file, or in pieces as it is made.

        A line is kept when all of it has been made. One that failed or was
        cut short is made again the next time.

        Args:
            text: The written line.
            params: The voice.

        Yields:
            Raw PCM at ``sample_rate``, in order.
        """
        path = self._path(text, params)
        try:
            audio = path.read_bytes()
        except OSError:
            audio = b""
        if audio:
            logger.info("[TTS KEPT] chars=%d file=%s", len(text), path.name)
            yield audio
            return
        made: list[bytes] = []
        async for piece in audio_pieces(self._tts, text, params):
            made.append(piece)
            yield piece
        self._keep(path, b"".join(made))

    def billed_characters(self, text: str, params: VoiceParams) -> int:
        """Nothing for a line that is on disk."""
        if self._path(text, params).exists():
            return 0
        return billed_characters(self._tts, text, params)

    def _path(self, text: str, params: VoiceParams) -> Path:
        name = hashlib.sha256(self._tts.recipe(text, params).encode()).hexdigest()
        return self._folder / f"{name}.pcm"

    def _keep(self, path: Path, audio: bytes) -> None:
        if not audio:
            return
        half = path.with_suffix(".part")
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            half.write_bytes(audio)
            os.replace(half, path)
        except OSError as exc:  # a full disk does not stop the evening
            logger.warning("[TTS KEPT] could not keep a line: %s", exc)
