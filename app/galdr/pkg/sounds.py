"""The sound files of a game package: ``sounds/<name>.wav``.

``voices.yaml: system.cues`` names a game's sounds and says what each sounds
like. A file with the same name is what is played. A sound without a file is
still placed among the lines, so a game can be written before its sounds are
recorded.
"""

from __future__ import annotations

import wave
from pathlib import Path

SOUNDS_DIR = "sounds"


def sound_files(package_dir: Path) -> dict[str, Path]:
    """A package's sound files by the sound's name."""
    return {path.stem: path for path in sorted((package_dir / SOUNDS_DIR).glob("*.wav"))}


def fault_in(path: Path) -> str:
    """What stops a sound file from being played, or an empty text."""
    try:
        with wave.open(str(path), "rb") as file:
            if file.getsampwidth() != 2 or file.getnchannels() not in (1, 2):
                return "a sound is a WAV file with 16-bit samples in one or two channels."
            if not file.getnframes():
                return "the sound is empty."
    except (wave.Error, EOFError) as exc:
        return f"not a WAV file with plain PCM audio: {exc}."
    return ""
