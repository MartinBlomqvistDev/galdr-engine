"""The speaker tags in a generated answer, read as the text streams in (gap 8).

The narrator model may hand a stretch of its answer to a cast member with a
tag, ``[styrman] Ni kommer sent.``. ``TagStream`` reads the text piece by
piece and gives each stretch with the tag in force, so a tag split between
two pieces, ``[sty`` and ``rman]``, is still read. Text before any tag, and
text after a tag that names no cast member, is said by the first member in
the scene's ``present`` (decision 35). A tag for a cast member who is not
present, ``[narrator]`` included where the narrator is not, ends in a
direction breach: its text is not said.

``without_tags`` gives a text as it is heard, which is what the guards read.
``from_first_tag`` leaves out what a model writes about its task before it
begins to tell.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Collection
from dataclasses import dataclass, field

__all__ = ["Piece", "TagStream", "from_first_tag", "without_tags"]

# The longest a tag may be before an open bracket is read as plain text.
MAX_TAG = 40
# A whole tag, as ``TagStream.feed`` reads one.
_TAG = re.compile(r"\[[^\]]*\]")


async def from_first_tag(
    chunks: AsyncIterator[str], narrator: str, dropped: Callable[[str], None]
) -> AsyncIterator[str]:
    """Pass an answer on from its first tag, when words before it are about the task.

    An answer begins with a tag, as the prompt asks. When it begins with words
    of its own and then gives the word to the narrator, who would have said
    them without a tag, they are a remark to whoever wrote the prompt. Before
    another member's tag they are the narrator's, and are kept. An answer
    without any tag is passed on when it has ended.

    Args:
        chunks: The answer as the model streams it; closed when this stream is closed.
        narrator: The tag of the member who says untagged text.
        dropped: Called with the words that are left out.

    Yields:
        The answer's text.
    """
    held: str | None = ""
    try:
        async for chunk in chunks:
            if held is None:
                yield chunk
                continue
            held += chunk
            start = held.find("[")
            if start < 0:
                continue
            before, end = held[:start].strip(), held.find("]", start)
            if before and end < 0 and len(held) - start <= MAX_TAG:
                continue
            if before and held[start + 1:end].strip().lower() == narrator:
                dropped(before)
                held = held[start:]
            yield held
            held = None
        if held:
            yield held
    finally:
        await chunks.aclose()


def without_tags(text: str) -> str:
    """A generated text without its speaker tags, known or not."""
    return _TAG.sub(" ", text)


@dataclass(frozen=True)
class Piece:
    """A stretch of an answer and who says it.

    Attributes:
        member: The cast member who says it, or None for text that is not
            said because its tag names a member who is not present.
        text: The words.
        tag: The tag that named a member who is not present, else empty.
        waiting: The wait line, which is said before the answer and is no
            part of it.
    """

    member: str | None
    text: str
    tag: str = ""
    waiting: bool = False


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

    def pass_over(self, text: str) -> None:
        """Read the tags of a sentence that is not said; the text after it goes to the last one."""
        self.feed(text)
        self._buffer = ""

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
