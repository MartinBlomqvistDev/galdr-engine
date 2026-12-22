"""The random number port: every die the engine rolls is drawn here.

``draw(sides)`` gives one face from 1 to ``sides``. Three ports implement it:

- ``KeyedRng`` derives each face from a hash of the session's seed and the
  draw's key index, so a face depends only on where in the session it was
  drawn. A check with advantage draws its first die at the same index as the
  same check without, so the first die shows the same face; the second die
  takes the next index. A resumed session goes on from its saved index.
- ``StreamRng`` draws from the session's ``random.Random``, as format 1
  always has, for games whose goldens were recorded that way. Python promises
  the sequence of ``random()`` between versions but not of ``randint``
  (https://docs.python.org/3/library/random.html), so a replay reads the
  journal's faces and never re-rolls.
- ``ForcedRng`` gives faces from a list, for tests, the walker and replays.

Both session ports count their draws in ``GameState.draw_index``; a save
carries the index, and for ``StreamRng`` the generator's state, so a resumed
session does not roll its first dice again (MODELL-24).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from typing import Literal, Protocol

from galdr.core.state import GameState

__all__ = ["DiceMode", "ForcedRng", "KeyedRng", "Rng", "RngError", "StreamRng", "session_rng"]

DiceMode = Literal["keyed", "stream"]

# Bytes of hash per attempt: a face is drawn without bias by rejecting the
# few values above the largest multiple of the die's sides.
_WIDTH = 8
_SPACE = 1 << (8 * _WIDTH)


class RngError(Exception):
    """A forced face is missing or does not fit the die."""


class Rng(Protocol):
    """Where dice come from.

    A turn that waits for a player is taken back and played again on the same
    dice. ``take_back`` tells the port how many of its faces were drawn; one
    that reads the session needs nothing, since the session was taken back.
    """

    def take_back(self, count: int) -> None:
        """Give the last faces again."""
        ...

    def draw(self, sides: int) -> int:
        """One face of a die with ``sides`` sides, from 1 to ``sides``."""
        ...


def keyed_face(seed: int, index: int, sides: int) -> int:
    """The face a keyed draw shows: a hash of seed and key index, without bias.

    Args:
        seed: The session's seed.
        index: The draw's key index.
        sides: The die's sides.

    Returns:
        A face from 1 to ``sides``.
    """
    limit = _SPACE - _SPACE % sides
    attempt = 0
    while True:
        digest = hashlib.sha256(f"{seed}:{index}:{attempt}".encode()).digest()
        value = int.from_bytes(digest[:_WIDTH], "big")
        if value < limit:
            return value % sides + 1
        attempt += 1


class KeyedRng:
    """Faces from a hash of the seed and the session's next key index.

    A session without a seed gets one here, kept in ``rng_seed``, so its
    dice can be resumed and replayed.
    """

    def __init__(self, state: GameState) -> None:
        if state.rng_seed is None:
            state.rng_seed = secrets.randbits(63)
        self.state = state

    def draw(self, sides: int) -> int:
        """Draw at the next key index and move the index on."""
        assert self.state.rng_seed is not None
        face = keyed_face(self.state.rng_seed, self.state.draw_index, sides)
        self.state.draw_index += 1
        return face

    def take_back(self, count: int) -> None:
        """Nothing: the faces come from the session."""


class StreamRng:
    """Faces from the session's ``random.Random``, as format 1 rolls them."""

    def __init__(self, state: GameState) -> None:
        self.state = state

    def draw(self, sides: int) -> int:
        """Draw the stream's next face and count it."""
        face = self.state.rng.randint(1, sides)
        self.state.draw_index += 1
        return face

    def take_back(self, count: int) -> None:
        """Nothing: the faces come from the session."""


class ForcedRng:
    """Faces from a list, in order."""

    def __init__(self, faces: Iterable[int]) -> None:
        self.faces = list(faces)
        self.drawn: list[int] = []

    def draw(self, sides: int) -> int:
        """The next listed face.

        Raises:
            RngError: The list is used up, or the face does not fit the die.
        """
        if not self.faces:
            raise RngError(f"no forced face is left for a d{sides}")
        face = self.faces.pop(0)
        if not 1 <= face <= sides:
            raise RngError(f"the forced face {face} does not fit a d{sides}")
        self.drawn.append(face)
        return face

    def take_back(self, count: int) -> None:
        """Put the last faces first in the list again."""
        if count:
            self.faces[:0] = self.drawn[-count:]
            del self.drawn[-count:]


def session_rng(state: GameState, mode: DiceMode) -> Rng:
    """The port a session's dice come from.

    Args:
        state: The session.
        mode: ``keyed`` for new games, ``stream`` for format 1 and games
            migrated with goldens (``game.yaml``'s ``dice``).

    Returns:
        The port.
    """
    return KeyedRng(state) if mode == "keyed" else StreamRng(state)
