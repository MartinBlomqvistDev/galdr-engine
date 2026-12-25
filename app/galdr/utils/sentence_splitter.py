"""Async sentence splitter for the streaming TTS pipeline.

Buffers LLM token chunks and yields complete sentences so TTS can start
on the first sentence while the LLM continues generating the rest.

A sentence ends where ``.``, ``!``, ``?`` or an ellipsis, with any closing
quotes or brackets after it, is followed by whitespace, except:

- a word in the language package's abbreviations, such as ``t.ex.`` or
  ``Dr.``, never ends a sentence;
- an ellipsis (``...`` or ``…``) ends one only when the next word starts
  with a capital letter, so "The unit... it stops." stays whole while
  "It waits... Then it moves." is two sentences.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Collection

# Sentence punctuation, then closing marks, then the whitespace after them.
_CANDIDATE = re.compile(r'[.!?…]+["\'”’)\]]*\s+')

# Strip markdown that TTS reads literally: **bold**, *italic*, __under__, `code`, # headings
_MD_NOISE = re.compile(r'\*{1,3}|_{1,2}|`|^#{1,6}\s*', re.MULTILINE)

# Closing marks that may follow a sentence's final punctuation.
_CLOSERS = "\"'”’)]"
# Opening marks that may come before a word.
_OPENERS = "\"'“‘(["


def quotes_closed(text: str) -> str:
    """A text with the quotation mark it leaves open, as an answer cut inside a quotation does.

    Args:
        text: Whole sentences, the last of which may stand inside a quotation.

    Returns:
        The text, with the closing mark added when one is missing.
    """
    if text.count('"') % 2:
        return f'{text}"'
    opened, closed = text.count("“"), text.count("”")
    return f"{text}”" if opened > closed or not opened and closed % 2 else text


def _clean(text: str) -> str:
    return _MD_NOISE.sub('', text).strip()


def _is_complete(sentence: str) -> bool:
    """True when the text ends with ., !, ? or an ellipsis, closing quotes aside."""
    return sentence.rstrip(_CLOSERS)[-1:] in (".", "!", "?", "…")


def _ends_for_certain(sentence: str, abbreviations: frozenset[str]) -> bool:
    """True when text at the end of a stream surely ends a sentence.

    It must be complete, and its last word must be neither an abbreviation
    nor end in an ellipsis: with no next word to read, either could be a
    sentence cut mid-way.
    """
    if not _is_complete(sentence):
        return False
    core = sentence.rsplit(None, 1)[-1].rstrip(_CLOSERS)
    if core.endswith(("..", "…")):
        return False
    return core.lstrip(_OPENERS).lower() not in abbreviations


def _ends_sentence(
    buf: str, match: re.Match[str], abbreviations: frozenset[str]
) -> bool | None:
    """Decide whether a candidate boundary in the buffer ends a sentence.

    Args:
        buf: The buffered text.
        match: A ``_CANDIDATE`` match in it.
        abbreviations: Lower-case abbreviations that never end a sentence.

    Returns:
        True or False, or None when the text after an ellipsis has not
        arrived yet and the decision must wait.
    """
    end = match.end()
    punct_end = len(match.group().rstrip())
    word = buf[: match.start() + punct_end].rsplit(None, 1)[-1]
    core = word.rstrip(_CLOSERS)
    if core.endswith(("!", "?")):
        return True
    if core.endswith(("..", "…")):
        rest = buf[end:].lstrip(_OPENERS)
        if not rest:
            return None
        return rest[0].isupper()
    return core.lstrip(_OPENERS).lower() not in abbreviations


async def split_sentences(
    tokens: AsyncIterator[str],
    abbreviations: Collection[str] = (),
    unfinished: Callable[[str], bool] | None = None,
) -> AsyncIterator[str]:
    """Buffer async token stream and yield complete sentences.

    Strips markdown formatting before yielding so TTS never reads asterisks.

    When the token stream raises, the buffered text is yielded first if it is
    a complete sentence (it ends with ., !, ? or an ellipsis), and the
    exception is then raised again. An unfinished sentence is never yielded.

    When the stream ends, text after the last sentence boundary is yielded
    as the last sentence. If it may be unfinished (no ., !, ? or ellipsis at
    its end, or it ends in an abbreviation or an ellipsis, which need the
    next word to decide), ``unfinished`` decides: it gets the text and
    returns False to drop it, which is how a sentence the token cap cut
    stays unspoken.

    Args:
        tokens: The model's text chunks.
        abbreviations: Words with points that never end a sentence, from
            the language package's ``sentence_split.abbreviations``.
        unfinished: Called with a last sentence that may be unfinished when
            the stream ends; True says it. None always says it.

    Yields:
        Sentences, cleaned of markdown, without empty ones.
    """
    known = frozenset(word.lower() for word in abbreviations)
    buf = ""
    try:
        async for chunk in tokens:
            buf += chunk
            pos = 0
            while True:
                m = _CANDIDATE.search(buf, pos)
                if not m:
                    break
                verdict = _ends_sentence(buf, m, known)
                if verdict is None:
                    break
                if not verdict:
                    pos = m.end()
                    continue
                sentence = _clean(buf[: m.end()])
                buf = buf[m.end():]
                pos = 0
                if sentence:
                    yield sentence
    except Exception:
        remainder = _clean(buf)
        if remainder and _is_complete(remainder):
            yield remainder
        raise
    remainder = _clean(buf)
    if not remainder:
        return
    if _ends_for_certain(remainder, known) or unfinished is None or unfinished(remainder):
        yield remainder
