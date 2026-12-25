"""The output guards: every generated sentence passes them before it is spoken.

The narrator's answer is checked sentence by sentence, in this order:

1. ``safety_floor``: a stem of the language package's safety floor
   (``guards.safety_floor_stems``, plus the stems a game adds);
2. ``forbidden_topic``: every content word of one of the scene's
   ``forbidden_topics`` (both through ``galdr.guardrails.filter``);
3. ``never_reveal``: words in a row from a cast member's ``never_reveal``,
   which never reaches a model: as many words as the language package's
   ``guards.overlap_words``, or the whole secret when it is shorter;
4. ``direction_overlap``: ``guards.direction_overlap_words`` words in a row
   from the narrator's system message, which is the prompt leaking. The run
   is longer than for a secret, because a direction may give the narrator a
   short line to read out, such as the text on a screen;
5. ``numbers``: a number, unless the game lets the narrator say numbers or
   the author wrote that very number in the game's own text, such as a ship
   called 418/1 in the direction (dice totals and difficulties are never
   written there, and a number after ``=``, ``<`` or ``>`` is a mechanic
   value that does not count);
6. ``language``: a sentence of at least ``guards.language_check.min_words``
   words whose share of the language's marker words is below
   ``min_share_permille``, or one of any length with two or more different
   ``foreign_words`` and fewer marker words, which is the answer in another
   language;
7. ``unresolved_outcome``: when the player's input resolved no action, a
   sentence that holds both a word starting with a content word of one of
   the scene's action labels, shortened as a forbidden topic's words are,
   and a stem of ``guards.contradiction.resolved``, which tells an outcome
   nobody decided (plan section 4.6);
8. ``contradiction``, in a game with an announcer: a sentence with one of
   the whole words the turn's outcome rules out, from
   ``guards.contradiction``: ``hit`` when a roll that was read out failed
   and nothing else that was read out was a success or did anybody harm, and
   ``death`` in an encounter where nobody is dead. A word is let through when
   a negation of the matcher's, or one of ``guards.contradiction.otherwise``,
   stands right before or after it with no punctuation in between;
9. ``repeated``: words in a row, ``guards.overlap_words`` of them, from a line
   that has been said aloud in the same turn, or a whole sentence of one when
   it is shorter;
10. ``word_cap``: a sentence that begins once the scene's word cap is reached,
   or that would take the answer more than a quarter over it. The answer ends
   at the sentence boundary before it. The last sentence may go a little over,
   since it is often the one that says what the players asked.

An answer whose speakers are tagged (``[torga] Ni kommer sent.``) is read as
it is heard: the tags are taken out first, so a tag neither breaks a run of
words nor counts towards the word cap.

A sentence stopped by guards 1 to 8 is left out, and the word cap ends the
answer. The fallback line is said only when nothing of the answer was. Every
stop is journalled as a guard event with its kind.

The engine journals three more kinds when the model did not end its answer
itself, as the adapter reports it: ``token_cap`` (the token limit cut it),
``refusal`` (the model or the provider's filter refused) and ``model_stop``
(any other reason). The sentence such a stop cut mid-way is never said; it
is the event's sentence, empty when there was none. When nothing was said
yet, the fallback line is said instead.

``intent_miss`` is no sentence: it is the intent model's answer when it
named no available action or broke the answer's schema. The event's
sentence is the answer as it came, and the word matcher decides the turn.

The guards match word choice, not meaning, and can give false alarms: an
overlap is caught only word for word, which is why ``never_reveal`` is kept
out of the prompt. Guards run on generated text only, never on written
openings or lines. The one exception is a written line whose template
inserts player text: the safety floor and the forbidden topics try the
rendered line, and a breach says the line's written fallback instead
(``galdr.expr.templates.render_line``, decision 34).
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from galdr.expr.templates import written
from galdr.guardrails.filter import (
    ContentFilter,
    stem_pattern,
    topic_stems,
    whole_words_pattern,
    words_of,
)
from galdr.pkg.lang import Lang
from galdr.regi.tagstream import without_tags

if TYPE_CHECKING:
    from galdr.pkg.compiler import CompiledPackage


# A number as written: digits, with points, commas, slashes or colons between
# groups of digits, such as 12, 50,000, 418/1 or 21:30.
_NUMBER = re.compile(r"\d+(?:[.,/:]\d+)*")
# Where a sentence pauses, so that a word on the other side stands beside nothing.
_PAUSE = re.compile(r"[,;:.!?()\u2013\u2014]")


# Signs before a number that make it a mechanic value, such as "lo_trust = 0".
_MECHANIC_SIGNS = frozenset("=<>")
# The last sentence of an answer may take it this part of the word cap over it: a quarter.
_OVER_CAP = 4
# Fewer words than this are said again without being heard as the same line.
_SHORTEST_REPEAT = 4


def number_tokens(texts: Iterable[str]) -> list[str]:
    """Every number written in some texts, as written, without repeats.

    A number written after ``=``, ``<`` or ``>`` is a mechanic value the
    direction states, such as ``lo_trust = 0``, and is left out.

    Args:
        texts: The texts, such as the author's direction.

    Returns:
        The numbers in the order they first appear.
    """
    tokens: dict[str, None] = {}
    for text in texts:
        for match in _NUMBER.finditer(text):
            before = text[:match.start()].rstrip()
            if before and before[-1] in _MECHANIC_SIGNS:
                continue
            tokens[match.group()] = None
    return list(tokens)


class GuardKind(StrEnum):
    """Which guard stopped a sentence; the kind a guard event is journalled with."""

    SAFETY_FLOOR = "safety_floor"
    FORBIDDEN_TOPIC = "forbidden_topic"
    NEVER_REVEAL = "never_reveal"
    DIRECTION_OVERLAP = "direction_overlap"
    NUMBERS = "numbers"
    LANGUAGE = "language"
    UNRESOLVED_OUTCOME = "unresolved_outcome"
    CONTRADICTION = "contradiction"
    REPEATED = "repeated"
    # Words about the task before the answer's first tag, which gives the word to the narrator.
    BEFORE_TAG = "before_tag"
    WORD_CAP = "word_cap"
    TOKEN_CAP = "token_cap"
    REFUSAL = "refusal"
    MODEL_STOP = "model_stop"
    PLAYER_TEXT_MARKER = "player_text_marker"
    # A speaker tag for a cast member who is not present: a direction breach.
    OFF_STAGE = "off_stage"
    INTENT_MISS = "intent_miss"
    # More triggers were due in one turn than the game's limits.trigger_chain.
    TRIGGER_CHAIN = "trigger_chain"


class GuardSpec(BaseModel):
    """What the guards check in one generated answer.

    Attributes:
        max_words: The scene's word cap.
        forbidden_topics: The scene's forbidden topics.
        never_reveal: Secret texts that must not be said.
        marker: The history's marker for a player's words; a generated
            sentence that repeats it is stopped (decision 34).
        tags: Whether the answer hands stretches to its speakers with tags.
        direction: Texts the narrator was given and must not read out,
            such as its system message.
        numbers_aloud: Whether the game lets the narrator say numbers.
        allowed_numbers: Numbers the author wrote in the game's own text,
            which the narrator may repeat as written.
        action_labels: The labels of the scene's actions.
        unresolved: True when the answer follows player input that resolved
            no action.
        ruled_out: What the turn's outcome rules out, ``hit`` or ``death``,
            each the name of a list under ``guards.contradiction``.
        said: What has been said aloud in this turn before the answer.
    """

    model_config = ConfigDict(extra="forbid")

    max_words: int = Field(ge=1)
    forbidden_topics: list[str] = Field(default_factory=list)
    never_reveal: list[str] = Field(default_factory=list)
    marker: str = ""
    tags: bool = False
    direction: list[str] = Field(default_factory=list)
    numbers_aloud: bool = False
    allowed_numbers: list[str] = Field(default_factory=list)
    action_labels: list[str] = Field(default_factory=list)
    unresolved: bool = False
    ruled_out: list[str] = Field(default_factory=list)
    said: list[str] = Field(default_factory=list)


def _grams(words: Sequence[str], size: int) -> set[tuple[str, ...]]:
    """Every run of ``size`` words in a row."""
    return {tuple(words[i:i + size]) for i in range(len(words) - size + 1)}


class ReplyGuard:
    """The guards of one generated answer; ``check`` is called per sentence, in order.

    Args:
        lang: The game's language package: the safety floor, the matcher
            words, ``guards.overlap_words``, ``guards.direction_overlap_words``,
            ``guards.language_check`` and ``guards.contradiction``.
        spec: What this answer is checked against.

    Attributes:
        words_said: Words of the sentences that passed so far.
        capped: Whether the word cap has ended the answer.
        elapsed_ms: Time spent in ``check``, in ms.
    """

    def __init__(self, lang: Lang, spec: GuardSpec) -> None:
        pack = lang.pack
        guards = pack.guards
        matcher = pack.matcher
        self.spec = spec
        self.words_said = 0
        self.capped = False
        self.elapsed_ms = 0.0
        self._filter = ContentFilter(guards.safety_floor_stems, spec.forbidden_topics, matcher)
        size = guards.overlap_words
        self._secrets: list[tuple[int, set[tuple[str, ...]]]] = []
        for secret in spec.never_reveal:
            words = words_of(secret)
            if words:
                run = min(size, len(words))
                self._secrets.append((run, _grams(words, run)))
        self._overlap_size = guards.direction_overlap_words
        self._direction_grams: set[tuple[str, ...]] = set()
        for text in spec.direction:
            self._direction_grams |= _grams(words_of(text), self._overlap_size)
        self._said = [words_of(text) for text in spec.said]
        self._repeat_size = size
        check = guards.language_check
        self._markers = {word.lower() for word in check.marker_words}
        self._foreign = {word.lower() for word in check.foreign_words}
        self._min_share = check.min_share_permille
        self._min_words = check.min_words
        self._label_stems = {
            stem for label in spec.action_labels for stem in topic_stems(label, matcher)
        }
        self._resolved = [
            pattern for pattern in map(stem_pattern, guards.contradiction.resolved)
            if pattern is not None
        ]
        self._otherwise = [words_of(said) for said in (
            *matcher.negations, *guards.contradiction.otherwise)]
        self._ruled_out = [
            pattern for name in spec.ruled_out
            for pattern in map(whole_words_pattern, getattr(guards.contradiction, name))
            if pattern is not None
        ]

    def check(self, sentence: str) -> GuardKind | None:
        """Check the next sentence of the answer.

        A sentence that passes counts towards the word cap. Once the cap is
        reached every later sentence is stopped as ``word_cap``.

        Args:
            sentence: One generated sentence.

        Returns:
            The guard that stops the sentence, or None when it may be said.
        """
        t0 = time.perf_counter()
        try:
            return self._check(sentence)
        finally:
            self.elapsed_ms += (time.perf_counter() - t0) * 1000

    def _check(self, sentence: str) -> GuardKind | None:
        """The body of ``check``."""
        if self.capped:
            return GuardKind.WORD_CAP
        written = sentence
        if self.spec.tags:
            sentence = without_tags(sentence)
        filtered = self._filter.check(sentence)
        if not filtered.passed:
            return GuardKind(filtered.reason)
        # The marker is written in brackets itself, so it is looked for in the sentence as it came.
        marker = words_of(self.spec.marker)
        if marker and _grams(marker, len(marker)) & _grams(words_of(written), len(marker)):
            return GuardKind.PLAYER_TEXT_MARKER
        words = words_of(sentence)
        if any(grams & _grams(words, run) for run, grams in self._secrets):
            return GuardKind.NEVER_REVEAL
        if self._direction_grams & _grams(words, self._overlap_size):
            return GuardKind.DIRECTION_OVERLAP
        if not self.spec.numbers_aloud and self._unwritten_number(sentence):
            return GuardKind.NUMBERS
        if self._wrong_language(sentence):
            return GuardKind.LANGUAGE
        if self.spec.unresolved and self._tells_an_outcome(sentence, words):
            return GuardKind.UNRESOLVED_OUTCOME
        if self._contradicts(sentence):
            return GuardKind.CONTRADICTION
        if self._repeats(words):
            return GuardKind.REPEATED
        count, cap = len(sentence.split()), self.spec.max_words
        if self.words_said >= cap or self.words_said + count > cap + cap // _OVER_CAP:
            self.capped = True
            return GuardKind.WORD_CAP
        self.words_said += count
        return None

    def _repeats(self, words: Sequence[str]) -> bool:
        """True when a sentence says again what has been said aloud in this turn."""
        run = min(self._repeat_size, len(words))
        if run < _SHORTEST_REPEAT:
            return False
        grams = _grams(words, run)
        return any(grams & _grams(said, run) for said in self._said)

    def _unwritten_number(self, sentence: str) -> bool:
        """True when a sentence holds a number the author did not write."""
        allowed = self.spec.allowed_numbers
        return any(token not in allowed for token in _NUMBER.findall(sentence))

    def _wrong_language(self, sentence: str) -> bool:
        """True when too few of a sentence's words are the language's, or too many another's."""
        words = [word for word in words_of(sentence) if not word.isdigit()]
        markers = sum(1 for word in words if word in self._markers)
        if len(self._foreign.intersection(words)) > max(markers, 1):
            return True
        if len(words) < self._min_words:
            return False
        return markers * 1000 < self._min_share * len(words)

    def _tells_an_outcome(self, sentence: str, words: Sequence[str]) -> bool:
        """True when a sentence names an action's matter and a resolving verb."""
        names_action = any(
            word.startswith(stem) for word in words for stem in self._label_stems
        )
        return names_action and any(pattern.search(sentence) for pattern in self._resolved)

    def _contradicts(self, sentence: str) -> bool:
        """True when a sentence says what the turn's outcome rules out.

        It does not when what stands beside it, with no punctuation in between, negates it
        or makes it something else ("nobody dies", "hits only air").
        """
        for pattern in self._ruled_out:
            for match in pattern.finditer(sentence):
                before = words_of(_PAUSE.split(sentence[:match.start()])[-1])
                after = words_of(_PAUSE.split(sentence[match.end():])[0])
                if not any(before[-len(said):] == said or after[:len(said)] == said
                           for said in self._otherwise):
                    return True
        return False


async def guard_sentences(
    sentences: AsyncIterator[str],
    guard: ReplyGuard,
    fallback: str,
    on_stop: Callable[[GuardKind, str], None],
) -> AsyncIterator[str]:
    """Pass an answer's sentences through its guards.

    A stopped sentence is reported to ``on_stop`` and dropped. The word cap
    ends the answer: the stream is not read further. The fallback line is
    said at the end, and only when the guards stopped all there was. An empty
    fallback line says nothing, and nothing is said when all there was has
    been said in the turn already.

    Args:
        sentences: The answer's sentences; closed when this stream is closed.
        guard: The answer's guards.
        fallback: The fallback line.
        on_stop: Called with the guard's kind and the sentence it stopped.

    Yields:
        The sentences that may be said, or the fallback line when none may.
    """
    said = stopped = False
    try:
        async for sentence in sentences:
            kind = guard.check(sentence)
            if kind is None:
                said = True
                yield sentence
                continue
            stopped = stopped or kind != GuardKind.REPEATED
            on_stop(kind, sentence)
            if kind == GuardKind.WORD_CAP:
                break
        if stopped and not said and fallback:
            yield fallback
    finally:
        await sentences.aclose()


def package_guard_spec(
    package: CompiledPackage, scene_ref: str, direction: Sequence[str], unresolved: bool = False
) -> GuardSpec:
    """What the guards check in an answer in one scene of a game package.

    Args:
        package: The compiled game.
        scene_ref: The scene, as ``evening/scene``.
        direction: The texts the narrator was given, such as the composed
            system message.
        unresolved: Whether the answer follows input that resolved no action.

    Returns:
        The scene's word cap (its ``max_words`` or the game's
        ``limits.max_words``) and ``forbidden_topics``, every cast member's
        ``never_reveal``, the game's ``turn_policy.numbers_aloud``, the
        numbers written in the game's identity and rules, in the scene's
        title, direction and opening and in the names of those the game has,
        of their items and of the zones they stand in, and the labels of the
        scene's actions, without what their holes say.

    Raises:
        KeyError: The package has no such scene.
    """
    scene = package.scenes[scene_ref]
    game = package.game
    named = [
        *package.cast.members.values(), *(package.party.pcs if package.party else {}).values(),
        *(package.statblocks or {}).values(), *(package.items or {}).values(),
        *(one for encounter in (package.encounters or {}).values()
          for one in (*encounter.combatants, *(encounter.zones or {}).values())),
    ]
    return GuardSpec(
        max_words=scene.max_words or game.limits.max_words,
        forbidden_topics=list(scene.forbidden_topics),
        never_reveal=[text for member in package.cast.members.values() for text in member.never_reveal],
        direction=list(direction),
        numbers_aloud=game.turn_policy.numbers_aloud,
        allowed_numbers=number_tokens([
            game.direction.identity, *game.direction.rules, scene.title, scene.direction,
            *(text for segment in scene.opening for text in segment.values()),
            *(one.name or "" for one in named),
        ]),
        action_labels=[written(action.label) for action in scene.actions],
        unresolved=unresolved,
    )
