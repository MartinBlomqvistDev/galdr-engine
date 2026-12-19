"""The speaker tags in a generated answer, read as the text streams in (gap 8).

The narrator model may hand a stretch of its answer to a cast member with a
tag, ``[styrman] Ni kommer sent.``. ``TagStream`` reads the text piece by
piece and gives each stretch with the tag in force, so a tag split between
two pieces, ``[sty`` and ``rman]``, is still read. Text before any tag, and
text after a tag that names no cast member, is said by the first member in
the scene's ``present`` (decision 35). A tag for a cast member who is not
present, ``[narrator]`` included where the narrator is not, ends in a
direction breach: its text is not said.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field

__all__ = ["Piece", "TagStream"]

# The longest a tag may be before an open bracket is read as plain text.
MAX_TAG = 40


@dataclass(frozen=True)
class Piece:
    """A stretch of an answer and who says it.

    Attributes:
        member: The cast member who says it, or None for text that is not
            said because its tag names a member who is not present.
        text: The words.
        tag: The tag that named a member who is not present, else empty.
    """

    member: str | None
    text: str
    tag: str = ""


@dataclass
class TagStream:
    """Reads the speaker tags of one answer.

    Args:
        present: The cast members present, the first speaking untagged text.
        cast: Every cast member's id, present or not.
    """

    present: list[str]
    cast: Collection[str]
    _buffer: str = ""
    _member: str | None = None
    _off_tag: str = ""
    breaches: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._member = self.present[0]

    def feed(self, text: str) -> list[Piece]:
        """Read the next piece of text.

        Args:
            text: The piece, as the model streamed it.

        Returns:
            The stretches it completes; text after an unclosed ``[`` waits
            for the next piece.
        """
        self._buffer += text
        pieces: list[Piece] = []
        while self._buffer:
            start = self._buffer.find("[")
            if start < 0:
                self._say(pieces, self._buffer)
                self._buffer = ""
                break
            end = self._buffer.find("]", start)
            if end < 0:
                if len(self._buffer) - start > MAX_TAG:
                    self._say(pieces, self._buffer)
                    self._buffer = ""
                else:
                    self._say(pieces, self._buffer[:start])
                    self._buffer = self._buffer[start:]
                break
            self._say(pieces, self._buffer[:start])
            self._tag(self._buffer[start + 1:end].strip())
            self._buffer = self._buffer[end + 1:]
        return pieces

    def flush(self) -> list[Piece]:
        """The text still waiting at the end of the answer."""
        pieces: list[Piece] = []
        self._say(pieces, self._buffer)
        self._buffer = ""
        return pieces

    def _tag(self, tag: str) -> None:
        member = tag.lower()
        if member in self.present:
            self._member, self._off_tag = member, ""
        elif member in self.cast:
            self._member, self._off_tag = None, member
            self.breaches.append(member)
        else:
            self._member, self._off_tag = self.present[0], ""

    def _say(self, pieces: list[Piece], text: str) -> None:
        if not text.strip():
            return
        if pieces and pieces[-1].member == self._member and pieces[-1].tag == self._off_tag:
            last = pieces.pop()
            text = last.text + text
        pieces.append(Piece(member=self._member, text=text, tag=self._off_tag))
