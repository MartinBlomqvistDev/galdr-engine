"""What a line asks for in an encounter, read without a model.

In a fight a line has to name an action and what each of its slots holds: who
is struck, with what, or where to go. ``read`` finds that in the words of the
line and gives one of five answers: a choice, a question about what is still
open, that no choice fits what was named, that the line declares nothing, or
nothing but a rest that follows. It never picks one of several that fit.

It works on what ``Fight`` says of the encounter as it stands: everyone and
everything with a name, the actions the player knows of, and every choice, also
those that are not possible now. The words come from the language package and
the game's own files; none stand here.

An action is recognised by its ``verbs`` in the language package or by one of
its written lines: all its content words, or two of them. A line can hold words
of several actions, and the one that accounts for most of the line is meant,
possible or not, so that a line about a lever out of reach never becomes a blow
at somebody. Some phrases turn one action into another, such as ``not to kill``;
where that other action is not on offer nothing is done, and the blow never
falls the harder way.

A slot is filled by a name, narrowed by a descriptor (the wounded one, the
nearest), then by a word that refers back to whom the player last aimed at,
then by there being only one that is possible. What is left open is asked.

A line can hold several declarations. The first is read here, and the line from
the second on comes back as ``rest``, to be read when the first has been
played, since what is possible then is another matter.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from itertools import pairwise

from galdr.pkg.lang import normalize_phrase
from galdr.pkg.schemas import Matcher

__all__ = ["ACTOR", "ITEM", "ZONE", "Fight", "Known", "Memory", "Option", "Outcome", "Reading",
           "Thing", "Words", "answer", "read", "settle", "with_slot_names", "without_slots"]

ACTOR, ITEM, ZONE = "actor", "item", "zone"

# What is asked about first when more than one slot is open.
_ASKED_FIRST = (ACTOR, ZONE, ITEM)

# Marks that end a clause, and those of them that end a sentence; the words that do are the
# language's.
_BREAKS = ".,;:!?"
_STOPS = ".!?"
_BREAK = "\n"

# Two words are the same with different endings when they differ by at most so many letters.
_MOST_ENDING = 3

type _Phrase = tuple[str, ...]
# A kind and an id: a zone and a weapon may have the same id.
type _Key = tuple[str, str]

_NONE: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Thing:
    """Someone or something a player can name.

    Attributes:
        id: Its id.
        kind: ``actor``, ``item`` or ``zone``.
        names: Its name and what else a player may call it, the name first.
        zone: Where someone stands; empty in an encounter without zones.
        marks: The descriptors that fit it, such as ``hurt``.
        ranks: The descriptors of which the highest fits, such as ``worst_hurt``.
        pronouns: The words that point back to someone, such as ``her``, of which only those
            fit this one; empty when any does.
    """

    id: str
    kind: str
    names: tuple[str, ...]
    zone: str = ""
    marks: frozenset[str] = frozenset()
    ranks: Mapping[str, int] = field(default_factory=dict)
    pronouns: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Known:
    """An action the player knows of, whether or not it can be done now.

    Attributes:
        id: What the id of each of its choices begins with.
        lines: Its label and its written lines, without what fills their slots.
        verbs: Words that name it on their own.
        slots: What each of its slots holds, by name.
        item: The device it is a use of; empty for any other.
        instead_of: The action it takes the place of when a line says so.
        when_said: The phrases that say so.
        label: Its label with the name of each slot in place of what fills it.
        fixed: It belongs to a place in this encounter, such as a lever, and may take a walk there.
    """

    id: str
    lines: tuple[str, ...]
    verbs: tuple[str, ...] = ()
    slots: Mapping[str, str] = field(default_factory=dict)
    item: str = ""
    instead_of: str = ""
    when_said: tuple[str, ...] = ()
    label: str = ""
    fixed: bool = False

    def of(self, kind: str) -> list[str]:
        """Its slots for one kind of thing, in the order its label names them.

        Two of a kind are said in that order too: "I push Bo at the guard".
        """
        return sorted((name for name, held in self.slots.items() if held == kind),
                      key=lambda name: self.label.find(f"<{name}>"))


@dataclass(frozen=True)
class Option:
    """A choice: an action with what each of its slots holds.

    Attributes:
        id: The choice's id.
        action: The id of its action.
        slots: What each slot holds, by name.
        reason: Why it is not possible now; empty for one that is.
    """

    id: str
    action: str
    slots: Mapping[str, str]
    reason: str = ""


@dataclass(frozen=True)
class Moment:
    """Something a player can say in advance what they do at.

    Attributes:
        id: Its id.
        verbs: What a line calls it.
        whom: The slot that whoever sets it off fills.
        actions: What can be ordered.
        options: The orders on offer; one for whoever it is lacks ``whom`` among its slots.
    """

    id: str
    verbs: tuple[str, ...]
    whom: str
    actions: tuple[Known, ...]
    options: tuple[Option, ...]


@dataclass(frozen=True)
class Fight:
    """An encounter as the player whose turn it is can speak of it.

    Attributes:
        speaker: The one who speaks.
        things: Everyone and everything that can be named.
        actions: What can be done, whether or not it can be chosen now.
        options: The choices.
        moments: What the speaker can say in advance that they do something at.
    """

    speaker: str
    things: tuple[Thing, ...]
    actions: tuple[Known, ...]
    options: tuple[Option, ...]
    moments: tuple[Moment, ...] = ()

    def about(self, among: Collection[str]) -> Fight:
        """The fight with some moment's orders in place of its choices, when they are asked about."""
        return next((ordering(self, moment, None if moment.whom in option.slots else ())
                     for moment in self.moments for option in moment.options
                     if option.id in among), self)

    def thing(self, kind: str, ident: str) -> Thing | None:
        """Someone or something by kind and id."""
        return next((one for one in self.things if (one.kind, one.id) == (kind, ident)), None)

    def option(self, ident: str) -> Option | None:
        """A choice by id."""
        return next((one for one in self.options if one.id == ident), None)


@dataclass
class Memory:
    """Whom a player last aimed at, with what, and whom they have just walked up to.

    ``near`` holds until they do anything else: "I run up to the guard", and then "I hit".
    ``rest`` is what is left to read of a line whose first part has been played.
    """

    target: str = ""
    item: str = ""
    near: str = ""
    rest: str = ""

    def keep(self, fight: Fight, option: Option, target: str = "") -> None:
        """Remember what a choice held.

        Args:
            fight: The encounter the choice was made in.
            option: The choice.
            target: Whom the line named beside it, such as the one it walked to.
        """
        action = next((one for one in fight.actions if one.id == option.action), None)
        if action is None:
            return
        self.near = target
        for name, kind in action.slots.items():
            if kind == ACTOR and option.slots[name] != fight.speaker:
                target = option.slots[name]
            elif kind == ITEM:
                self.item = option.slots[name]
        self.target = target or self.target


class Outcome(StrEnum):
    """What came of reading a line."""

    TAKEN = "taken"  # one choice, which may be one that is not possible now
    ASK = "ask"  # several fit, and the player has to say which
    IMPOSSIBLE = "impossible"  # an action, but nothing that fits what the line names
    NO_ORDER = "no_order"  # something done on a condition, and no moment the game knows
    NOTHING = "nothing"  # no declaration that these words can tell


@dataclass(frozen=True)
class Reading:
    """What a line was read as.

    Attributes:
        outcome: What came of it.
        option: The choice, when one was taken.
        among: The choices that are left, when the player has to say which.
        slot: The slot that is open; empty when it is the action.
        said: The part of the line that holds the first declaration, when it holds more.
        rest: The part of the line that holds the others.
        target: Someone the line named without aiming at, such as whom it walks to.
        other: The choice that could take this one's place, when the line says more of how it is
            done than these words can tell: "I hit him, but gently".
    """

    outcome: Outcome
    option: str = ""
    among: tuple[str, ...] = ()
    slot: str = ""
    said: str = ""
    rest: str = ""
    target: str = ""
    other: str = ""


NOTHING = Reading(Outcome.NOTHING)
IMPOSSIBLE = Reading(Outcome.IMPOSSIBLE)
NO_ORDER = Reading(Outcome.NO_ORDER)


class Words:
    """The language's words, ready to compare with a line's.

    Args:
        matcher: The language package's matcher words.
    """

    def __init__(self, matcher: Matcher) -> None:
        self.shortest = matcher.min_prefix
        self.endings = tuple(sorted(map(str.lower, matcher.suffixes), key=len, reverse=True))
        self.others = _all_words(matcher.other_words)
        self.doer = _all_words(matcher.doer_words)
        self.me = normalize_phrase(matcher.doer_words[0])
        self.named = tuple(matcher.name_endings)
        self.myself = _phrases(matcher.self_words)
        self.back = _phrases(matcher.pronouns)
        self.joiners = _all_words(matcher.joiners)
        self.negations = _phrases(matcher.negations)
        self.questions = _phrases(matcher.no_walk)
        self.asking = _phrases(matcher.asking_words)
        self.maybe = _phrases(matcher.maybe_words)
        self.supposing = _phrases(matcher.supposing_words)
        self.sayings = _phrases(matcher.sayings)
        self.no = _phrases(matcher.taking_back)
        self.either = _all_words(matcher.or_words)
        self.tools = _all_words(matcher.with_words)
        self.leaving = _phrases(matcher.from_words)
        self.whenever = _phrases(matcher.order_words)
        self.anyone = _phrases(matcher.anyone_words)
        self.ready = _phrases(matcher.ready_words)
        # Someone else, as the one who does it; "her" and "it" can be whom it is done to.
        self.persons = self.others - {word for phrase in self.back for word in phrase}
        self.descriptors = {name: _phrases(said) for name, said in matcher.descriptors.items()}
        # Words that tell nothing of what is done, in a line or in an action's own.
        self.small = self.others | self.doer | self.joiners | _all_words(
            [*matcher.asking_words, *matcher.stopwords, *matcher.group_words, *matcher.negations,
             *matcher.no_walk, *matcher.self_words, *matcher.pronouns, *matcher.taking_back,
             *matcher.or_words, *matcher.with_words, *matcher.from_words, *matcher.small_words])

    def stem(self, word: str) -> str:
        """A word without its ending, when enough of it is left."""
        return next((word[:-len(end)] for end in self.endings
                     if word.endswith(end) and len(word) - len(end) >= self.shortest), word)

    def asks(self, said: Sequence[str]) -> bool:
        """Whether some words begin as a question does."""
        return any(tuple(said[:len(phrase)]) == phrase for phrase in self.asking)

    def same(self, one: str, other: str) -> bool:
        """Whether two words are the same, their endings aside."""
        if one == other:
            return True
        if min(len(one), len(other)) < self.shortest:
            return False
        short, long = sorted((self.stem(one), self.stem(other)), key=len)
        return long.startswith(short) and len(long) - len(short) <= _MOST_ENDING

    def telling(self, text: str) -> tuple[str, ...]:
        """The words of a text that tell what is done."""
        return tuple(word for word in normalize_phrase(text).split() if word not in self.small)


def _phrases(said: Iterable[str]) -> tuple[_Phrase, ...]:
    """Phrases as words, the longest first."""
    return tuple(sorted({tuple(normalize_phrase(one).split()) for one in said} - {()},
                        key=lambda phrase: (-len(phrase), phrase)))


def _all_words(said: Iterable[str]) -> frozenset[str]:
    return frozenset(word for one in said for word in normalize_phrase(one).split())


def without_slots(texts: Iterable[str]) -> tuple[str, ...]:
    """An action's written lines without the holes for what its slots hold."""
    lines = []
    for text in texts:
        first, *holes = text.split("{{")
        lines.append(" ".join([first, *(hole.partition("}}")[2] for hole in holes)]))
    return tuple(lines)


def with_slot_names(text: str) -> str:
    """An action's written line with each slot's name in place of what it holds, as in ``<to>``."""
    first, *holes = text.split("{{")
    return first + "".join(f"<{name.strip().removeprefix('slot.')}>{after}"
                           for name, _, after in (hole.partition("}}") for hole in holes))


# The line


@dataclass(frozen=True)
class _Word:
    """A word as it is compared, or ``_BREAK`` where a clause ends.

    Attributes:
        word: The word.
        at: Which of the line's words it was, as they were written.
        mark: For a break: the marks that made it.
    """

    word: str
    at: int
    mark: str = ""


def _words_of(line: str) -> list[_Word]:
    """A line's words in order, with a break where its punctuation ends a clause."""
    found: list[_Word] = []
    for at, written in enumerate(line.split()):
        found += [_Word(word, at) for word in normalize_phrase(written).split()]
        end = written[len(written.rstrip(_BREAKS + "\"'”’)")):]
        if any(mark in _BREAKS for mark in end):
            found.append(_Word(_BREAK, at, end))
    return found


def _written(line: str, first: int, last: int | None, words: Words) -> str:
    """A line's words between two places as they were written, without what only joins them on."""
    said = line.split()[first:last]
    while said and set(normalize_phrase(said[-1]).split()) <= words.joiners:
        said.pop()
    return " ".join(said).rstrip(",;: ")


def _all(words: Sequence[str], phrases: Iterable[_Phrase]) -> Iterator[range]:
    """Where some phrases stand, a phrase at a time."""
    for phrase in phrases:
        for start in range(len(words) - len(phrase) + 1):
            if tuple(words[start:start + len(phrase)]) == phrase:
                yield range(start, start + len(phrase))


def _find(words: Sequence[str], phrases: Iterable[_Phrase]) -> range | None:
    """Where the first of some phrases stands."""
    return next(_all(words, phrases), None)


def _spread(words: Sequence[str], phrase: _Phrase, small: Collection[str]) -> range | None:
    """Where a phrase stands when small words may stand between its words."""
    for start, word in enumerate(words):
        if word != phrase[0]:
            continue
        place = start
        for wanted in phrase[1:]:
            place += 1
            while place < len(words) and words[place] != wanted and words[place] in small:
                place += 1
            if place >= len(words) or words[place] != wanted:
                break
        else:
            return range(start, place + 1)
    return None


@dataclass
class _Clause:
    """The words between two breaks, or several such that belong together.

    Attributes:
        said: The words.
        asks: It ends as a question.
        opens: It is the first of a sentence.
        unsays: It takes back what was said before it: "no, I dodge".
        either: It is another way than the one before it: "or I dodge".
        joined: It goes on from the one before it: "and I dodge".
        before: Its words before those of a later clause were added to it.
    """

    said: list[_Word]
    asks: bool = False
    opens: bool = False
    unsays: bool = False
    either: bool = False
    joined: bool = False
    before: _Clause | None = None

    @property
    def words(self) -> list[str]:
        return [one.word for one in self.said]

    @property
    def begins(self) -> int:
        """Which of the line's words it begins with."""
        return min(one.at for one in self.said)


def _clauses(said: Sequence[_Word], words: Words) -> list[_Clause]:
    """A line's clauses; a word such as ``and`` begins one as a comma does."""
    found = [_Clause([], opens=True)]
    back = {at.start for at in _all([one.word for one in said], words.no)
            if at.stop == len(said) or len(at) > 1 or said[at.stop].word == _BREAK
            or said[at.stop].word in words.small}  # "no, I dodge", and not "no mercy"
    for place, one in enumerate(said):
        if one.word == _BREAK:
            found[-1].asks = "?" in one.mark
            found.append(_Clause([], opens=any(mark in _STOPS for mark in one.mark)))
        elif place in back:
            found.append(_Clause([one], opens=True, unsays=True))
        elif one.word in words.joiners or one.word in words.either:
            found.append(_Clause([], opens=found[-1].opens and not found[-1].said,
                                 either=one.word in words.either, joined=one.word in words.joiners))
        else:
            found[-1].said.append(one)
    return [clause for clause in found if clause.said]


# What a clause names


@dataclass(frozen=True)
class _Mention:
    """Words that name something; several when they fit more than one."""

    places: range
    things: frozenset[_Key]

    def of(self, kind: str) -> frozenset[str]:
        """The ids of what it can name of one kind."""
        return frozenset(ident for of, ident in self.things if of == kind)


def _mentions(said: Sequence[str], names: Sequence[tuple[_Key, _Phrase]], words: Words,
              verbs: Collection[_Phrase]) -> list[_Mention]:
    """What some words name, in order; the longest and most exact name wins its words.

    A verb is no name that it only looks like: "klubbar" is not "klubban".
    """
    found, start = [], 0
    while start < len(said):
        best: tuple[int, int, bool] = (0, 0, False)
        things: set[_Key] = set()
        verb = (said[start],) in verbs
        for key, name in names:
            for first in range(len(name)):
                if verb and said[start] != name[first]:
                    continue
                run = 0
                while (first + run < len(name) and start + run < len(said)
                       and words.same(said[start + run], name[first + run])):
                    run += 1
                if not run:
                    continue
                exact = sum(said[start + at] == name[first + at] for at in range(run))
                rank = (run, exact, run == len(name))
                if all(said[start + at] in words.small for at in range(run)) \
                        and not (exact == run == len(name)):
                    continue
                if rank > best:
                    best, things = rank, {key}
                elif rank == best:
                    things.add(key)
        if things:
            found.append(_Mention(range(start, start + best[0]), frozenset(things)))
        start += max(best[0], 1)
    return found


# Which action


@dataclass(frozen=True)
class _Meant:
    """How well an action fits a clause; the highest ``rank`` is meant."""

    action: Known
    first: int  # the first of its own words in the clause
    rank: tuple[int, bool, int, int, int]


def _whole(line: str, told: Sequence[str], action: Known, words: Words) -> _Phrase:
    """What has to be said of a written line that only one word tells anything of.

    It is all of the line but who does it, since "I cut myself" is not "I cut
    the power"; nothing more than that word when it is a verb of the action's.
    """
    if len(set(told)) != 1 or (told[0],) in _phrases(action.verbs):
        return tuple(told[:1])
    return tuple(word for word in normalize_phrase(line).split() if word not in words.doer)


class _Reader:
    """Reads the clauses of one line against an encounter."""

    def __init__(self, fight: Fight, words: Words, memory: Memory) -> None:
        self.fight, self.words, self.memory = fight, words, memory
        self.things = {(thing.kind, thing.id): thing for thing in fight.things}
        self.actions = {action.id: action for action in fight.actions}
        self.pronouns = {thing.id: thing.pronouns for thing in fight.things if thing.pronouns}
        self.offered = {option.action for option in fight.options if not option.reason}
        self.barred = {option.action for option in fight.options} - self.offered
        # An action that takes another's place is told by its own verbs, not by its lines.
        self.lines = {action.id: [] if action.instead_of in self.actions else [
            told for line in action.lines if (told := words.telling(line))]
                      for action in fight.actions}
        self.whole = {action.id: [_whole(line, told, action, words) for line, told in (
            (line, words.telling(line)) for line in action.lines) if told]
                      for action in fight.actions if self.lines[action.id]}
        self.verbs: dict[_Phrase, frozenset[str]] = {}
        for action in fight.actions:
            for verb in _phrases(action.verbs):
                self.verbs[verb] = self.verbs.get(verb, frozenset()) | {action.id}
        self.longest = max(map(len, self.verbs), default=1)
        self.called = [((thing.kind, thing.id), tuple(normalize_phrase(name).split()))
                       for thing in fight.things for name in thing.names]
        self.named: dict[_Phrase, list[_Mention]] = {}
        self.undone = (*words.maybe, *words.supposing)
        self.said: list[_Word] = []  # the line, without what only sounds like something done
        self.after = 0  # where a declaration begins that something untold comes before
        # By what the line said: an action, what it becomes, and the words that said so.
        self.turned: dict[str, tuple[str, range]] = {}

    def mentions(self, clause: _Clause) -> list[_Mention]:
        """What a clause names, in order."""
        said = tuple(clause.words)
        if said not in self.named:
            self.named[said] = _mentions(said, self.called, self.words, self.verbs)
        return self.named[said]

    # An action's own words

    def verbs_in(self, said: Sequence[str]) -> list[tuple[range, frozenset[str]]]:
        """The verbs among some words, with whose they are; the longest wins its words.

        Who does it can stand inside one of several words, as in the Swedish
        "nu slår jag till".
        """
        found, start = [], 0
        while start < len(said):
            places = [start]
            for place in range(start + 1, len(said)):
                if len(places) == self.longest:
                    break
                if said[place] not in self.words.doer:
                    places.append(place)
            many = next((many for many in range(len(places), 0, -1)
                         if tuple(said[place] for place in places[:many]) in self.verbs), 0)
            if many and not any(len(phrase) > many and tuple(said[start:start + len(phrase)])
                                == phrase for phrase in self.words.maybe):
                found.append((range(start, places[many - 1] + 1),
                              self.verbs[tuple(said[place] for place in places[:many])]))
            start = places[many - 1] + 1 if many else start + 1
        return found

    def clauses(self, line: str) -> list[_Clause]:
        """A line's clauses, a new one for another action's verb that is said of something.

        "I run up hit the guard" is two; in "I hit him in one move" the
        second verb tells how. The new one begins with who does it, or with
        what makes it something not done: "I run up so you can hit him".
        """
        found = []
        self.said = self.turn(self.by_name(_words_of(line)))
        for clause in _clauses(self.said, self.words):
            said, cuts, whose = clause.words, [0], frozenset[str]()
            before = 0
            for places, ids in self.verbs_in(said) if not self.words.asks(said) else ():
                if not whose:
                    whom = self.anew(said, 0, places) or 0
                    undone = _find(said[:whom], self.undone)
                    if whom and said[whom] in self.words.persons or undone is not None and any(
                            word not in self.words.small for word in said[undone.stop:whom]):
                        cuts.append(whom)  # "instead of a blow I dodge", "she gets it so she can"
                elif not whose & ids:
                    anew = self.anew(said, before, places)
                    if anew is None and not self.names(clause.said[places.start:]):
                        continue
                    cuts.append(places.start if anew is None else anew)
                whose, before = whose & ids or ids, places.stop
            found += [clause if last - first == len(said) else replace(
                clause, said=clause.said[first:last], opens=clause.opens and not first,
                unsays=clause.unsays and not first, either=clause.either and not first,
                joined=clause.joined and not first)
                      for first, last in pairwise([*cuts, len(said)])]
        return found

    def by_name(self, said: list[_Word]) -> list[_Word]:
        """A line with "I hit" in place of "Bo hits" where Bo is the one who speaks."""
        words, heard = self.words, [one.word for one in said]
        me = [name for key, name in self.called if key == (ACTOR, self.fight.speaker)]
        for at in sorted(_all(heard, me), key=lambda at: -at.start):
            if at.stop == len(said) or at.start and heard[at.start - 1] != _BREAK \
                    and heard[at.start - 1] not in words.joiners | words.either:
                continue
            said_so = heard[at.stop]
            forms = [form for end in words.named if said_so.endswith(end) and said_so != end
                     for form in (said_so, said_so.removesuffix(end))]
            does = next((form for form in forms if any(verb[0] == form for verb in self.verbs)),
                        next((form for form in forms if form in words.small - words.doer), None))
            if does is not None:
                said[at.start:at.stop + 1] = [replace(said[at.start], word=words.me),
                                              replace(said[at.stop], word=does)]
        return said

    def anew(self, said: Sequence[str], first: int, verb: range) -> int | None:
        """Where something begins that a verb after another one is part of; None for the verb."""
        words = self.words
        if any(word in words.doer for word in said[verb.start:verb.stop + 1]):
            return verb.start  # "instead of a blow dodge I"
        who = next((place for place in range(verb.start - 1, first - 1, -1)
                    if said[place] in words.doer | words.persons), None)
        undone = _find(said[first:verb.start], self.undone) if first else None
        return min((place for place in (who, None if undone is None else first + undone.start)
                    if place is not None), default=None)

    def names(self, said: list[_Word]) -> bool:
        """Whether some words name anyone or anything, or point back to somebody."""
        clause = _Clause(said)
        return _find(clause.words, self.words.back) is not None \
            or bool(self.mentions(clause))

    def alike(self, one: str, other: str) -> bool:
        """Whether two words are the same, or two forms of one verb."""
        return self.words.same(one, other) or bool(
            self.verbs.get((one,), frozenset()) & self.verbs.get((other,), frozenset()))

    def by_verb(self, action: Known, said: Sequence[str]) -> bool:
        """Whether the first verb of some words is one of an action's."""
        verbs = self.verbs_in(said)
        return bool(verbs) and action.id in verbs[0][1]

    def own(self, action: Known, clause: _Clause, mentions: list[_Mention]) -> set[int]:
        """The places of a clause's words that name an action; none when they do not suffice."""
        said, words = clause.words, self.words
        items = {ident for one in mentions for ident in one.of(ITEM)}
        if action.item and items and action.item not in items:
            return set()  # another thing is used
        verbs = self.verbs_in(said)
        first = verbs[0][1] if verbs else frozenset()
        # A verb of another action after the first only tells how that one is done.
        beside = {place for at, ids in verbs if not ids & first for place in at}
        places = {place for at, ids in verbs if action.id in ids & first for place in at}
        device = {place for one in mentions if (ITEM, action.item) in one.things
                  for place in one.places}
        hits = [{place: word for place, spoken in enumerate(said)
                 if spoken not in words.small and place not in beside
                 for word in line if self.alike(spoken, word)} for line in self.lines[action.id]]
        named = {place for one in mentions for place in one.places}
        between = words.small | {said[place] for place in named}  # "I give Bo the gel"
        # A line of one word is not enough about somebody when the action is aimed at nobody.
        alone = bool(action.slots) or not any(one.of(ACTOR) or one.of(ZONE) for one in mentions)
        enough = bool(places) or any(
            len(set(hit.values())) > 1 or hit and alone and len(set(line)) == 1
            and _spread(said, whole, between) is not None
            for hit, line, whole in zip(hits, self.lines[action.id], self.whole.get(action.id, ()),
                                        strict=True))
        if not enough and action.fixed:
            # What belongs to a place is one deed, whichever of its lines the words are from.
            whom = {place for one in mentions if one.of(ACTOR) for place in one.places}
            enough = len({place for hit in hits for place in hit} - whom) > 1
        if not enough:
            told = all(word in words.small or place in named for place, word in enumerate(said))
            enough = bool(device) and told
            if not enough and told and not verbs and (tool := self.wielded(action, clause)):
                return tool
        return places | device | {place for hit in hits for place in hit} if enough else set()

    def wielded(self, action: Known, clause: _Clause) -> set[int]:
        """The places of what a clause without a verb aims at somebody: "the hammer at the guard"."""
        said, words, mentions = clause.words, self.words, self.mentions(clause)
        if action.instead_of or {ITEM, ACTOR} - set(action.slots.values()) or any(
                (word,) in (*words.asking, *words.no) for word in said):
            return set()
        held = {ident for option in self.fight.options if option.action == action.id
                for ident in option.slots.values()}
        tool = next((one for one in mentions if one.of(ITEM) & held), None)
        whom = [one for one in mentions if one.of(ACTOR)]
        if tool is None or len(whom) != 1 or not whom[0].of(ACTOR) & held \
                or whom[0].places.start < tool.places.stop:
            return set()
        return set(tool.places)

    def meant(self, clause: _Clause) -> list[_Meant]:
        """The actions a clause can mean, those that fit it best; more than one when they tie."""
        mentions = self.mentions(clause)
        found = []
        for action in self.fight.actions:
            own = self.own(action, clause, mentions)
            if not own:
                continue
            kinds = set(action.slots.values())
            fits = kinds | ({ACTOR} if ZONE in kinds else {ZONE} if ACTOR in kinds else set())
            told = own | {place for one in mentions for place in one.places
                          if any(kind in fits for kind, _ in one.things)}
            offer = 2 if action.id in self.offered else int(action.id in self.barred)
            whole = max((sum(any(self.words.same(word, clause.words[place]) for place in own)
                             for word in line) * 100 // len(line)
                         for line in self.lines[action.id]), default=0)
            # Of two that share a verb, the one with fewer of them is the more exact.
            rank = (len(told), self.by_verb(action, clause.words), offer, whole,
                    -len(action.verbs))
            found.append(_Meant(action, min(own), rank))
        best = max((one.rank for one in found), default=None)
        return [one for one in found if one.rank == best]

    def still(self, clause: _Clause, before: list[_Meant]) -> list[_Meant]:
        """The actions a clause can mean once it holds the words of another one too.

        A verb goes before what the added words only hint at: "I kick it! Take
        your order and go" is no way to sign the order.
        """
        meant = self.meant(clause)
        by_verb = [any(self.by_verb(one.action, clause.words) for one in some)
                   for some in (before, meant)]
        return before if not meant or by_verb == [True, False] else meant

    def picks(self, clause: _Clause, actions: Iterable[str]) -> list[str]:
        """Which of some actions the words of a clause fit best, when any of them do."""
        said = [(place, word) for place, word in enumerate(clause.words)
                if word not in self.words.small]
        verbs = self.verbs_in(clause.words)
        hits = {name: len({place for at, ids in verbs if name in ids for place in at} | {
            place for place, word in said
            if any(self.words.same(word, own) for line in self.lines[name] for own in line)})
                for name in dict.fromkeys(actions)}
        most = max(hits.values())
        return [name for name, many in hits.items() if many == most] if most else []

    def declares(self, clause: _Clause, meant: list[_Meant], goes_on: bool = False) -> bool:
        """Whether a clause says that the speaker does it now.

        A question, a refusal, something only thought of and what somebody
        else does are none. The words round the verb tell: "I hit the guard",
        "the guard I hit" and "hit the guard", but neither "the guard hits me",
        "you hit the guard" nor "I wonder what to hit".

        Args:
            clause: The clause.
            meant: The actions it can mean.
            goes_on: Whether it goes on from something the speaker does.
        """
        said, words, ids = clause.words, self.words, {one.action.id for one in meant}
        verb = next((at for at, whose in self.verbs_in(said) if whose & ids), None)
        first = min(one.first for one in meant)
        start, stop = (verb.start, verb.stop) if verb is not None else (first, first + 1)
        before, after = said[:start], said[stop:stop + 1]
        own = set() if verb is None else set(verb)  # "I do nothing" is something to do
        if clause.asks or words.asks(said) \
                or any(not own >= set(at) for at in _all(said, words.negations)) \
                or _find(before, words.questions) is not None \
                or _find(before, words.maybe) is not None:
            return False
        if any(word in words.doer for word in said[start:stop + 1]):
            return True  # "him I hit" in the languages that put the verb first
        if verb is None and after and any(phrase == (after[0],) for phrase in words.asking):
            return False  # "the lever is there"
        mentions = self.mentions(clause)
        others = {place for one in mentions if one.of(ACTOR) - {self.fight.speaker}
                  for place in one.places}
        known = {place for one in mentions for place in one.places} - others
        # Without a verb of the action's own what it is done to may come first: "give her the gel".
        whom = others if verb is not None else others - {place for place in others if place}
        doers = [place for place, word in enumerate(before) if word in words.doer]
        if doers:
            return all(place in known or verb is None and place in others
                       or word in words.small - words.persons
                       for place, word in enumerate(before) if place > doers[-1])
        back = {word for phrase in words.back if len(phrase) == 1 for word in phrase}
        if any(word in words.persons for word in (*before, *after)) \
                or any(place in whom for place in range(start)) \
                or any(word in back for word in (before if verb is not None else before[:1])):
            return False
        aimed = {one.things for one in mentions if one.of(ACTOR)}
        if verb is not None and aimed and _find(said, words.back) is not None \
                and self.told_to(meant[0].action, mentions):
            return False  # "hit him Bo"
        if len(aimed) > max(1, list(meant[0].action.slots.values()).count(ACTOR)):
            return False  # "Bo hits the guard" where the verb comes first, or "hit him, Bo"
        if verb is not None and stop in others and self.goes(meant[0].action):
            return False  # "go Bo"
        if goes_on and verb is None and meant[0].action.item:
            known |= others  # "I run up and give Bo the gel"
        # A verb needs only the word before it to fit; without one, all that comes before does.
        return all(place in known or word in words.small
                   for place, word in enumerate(before) if verb is None or place == start - 1)

    def told_to(self, action: Known, mentions: list[_Mention]) -> bool:
        """Whether an action cannot be done to somebody whom a clause names all the same."""
        held = {self.fight.speaker, *(ident for option in self.fight.options
                                      if option.action == action.id
                                      for ident in option.slots.values())}
        return ACTOR in action.slots.values() and any(
            one.of(ACTOR) and not one.of(ACTOR) & held for one in mentions)

    def supposes(self, clause: _Clause) -> bool:
        """Whether a clause says when or whether something is done: "if he moves"."""
        said, words = clause.words, self.words
        verbs = {at.stop for at, _ in self.verbs_in(said)}
        whom = {one.places.start for one in self.mentions(clause) if one.of(ACTOR)}
        back = {phrase[0] for phrase in words.back}
        return any(at.start not in verbs or len(at) > 1 or at.stop in whom
                   or said[at.start] in words.others or (
            at.stop < len(said) and said[at.stop] in words.doer | words.others | back)
                   for at in _all(said, words.supposing))

    # What fills its slots

    def sets(self, action: Known, clause: _Clause) -> dict[str, list[frozenset[str]]]:
        """What a clause names for each kind of slot an action has, in order."""
        kinds = set(action.slots.values())
        found: dict[str, list[frozenset[str]]] = {ACTOR: [], ITEM: [], ZONE: []}
        held = {(action.slots[name], ident) for option in self.fight.options
                if option.action == action.id for name, ident in option.slots.items()}
        left = self.left(clause) if self.goes(action) else []
        for one in self.mentions(clause):
            if one in left:
                continue
            if self.goes(action) and self.passing(one, clause):
                continue
            # A word for two kinds of things means the one that can be chosen.
            one = replace(one, things=one.things & held or one.things)
            if one.of(ZONE) and not self.goes(action) and all(
                    clause.words[place] in self.words.small for place in one.places):
                continue  # "I shoot down the drone" says nothing of where it is
            for kind, listed in found.items():
                ids = one.of(kind)
                if ids and not (kind == ITEM and ids == {action.item}):
                    listed.append(ids)
        if ACTOR in kinds and _find(clause.words, self.words.myself) is not None and any(
                self.fight.speaker in option.slots.values() for option in self.fight.options
                if option.action == action.id):
            found[ACTOR].append(frozenset({self.fight.speaker}))
        if ZONE in kinds and ACTOR not in kinds and not found[ZONE]:
            found[ZONE] = [where for ids in found[ACTOR] if (where := self.where(ids))]
        return found

    def goes(self, action: Known) -> bool:
        """Whether an action only takes the speaker somewhere."""
        kinds = set(action.slots.values())
        return ZONE in kinds and ACTOR not in kinds

    def passing(self, one: _Mention, clause: _Clause) -> bool:
        """Whether a zone is named by a part of its name only, after somebody to go to.

        "I go to Bo, step by step with my boots on the hull" is no way to the
        zone that is called the gap in the hull.
        """
        if not one.of(ZONE) or one.of(ACTOR):
            return False
        said = clause.words[one.places.start:one.places.stop]
        whole = any(len(name) == len(said) and all(map(self.words.same, said, name))
                    for (kind, ident), name in self.called if kind == ZONE and ident in one.of(ZONE))
        left = self.left(clause)
        return not whole and any(
            other.of(ACTOR) - {self.fight.speaker} and other not in left
            and other.places.start < one.places.start for other in self.mentions(clause))

    def left(self, clause: _Clause) -> list[_Mention]:
        """What a clause says that somebody goes away from."""
        said, small = clause.words, self.words.small
        starts = set()
        for at in _all(said, self.words.leaving):
            place = at.stop
            while place < len(said) and said[place] in small:
                place += 1
            starts.add(place)
        return [one for one in self.mentions(clause) if one.places.start in starts]

    def where(self, ids: Iterable[str]) -> frozenset[str]:
        """The zones some of the combatants stand in."""
        return frozenset(zone for ident in ids if (zone := self.things[ACTOR, ident].zone))

    def fitting(self, ids: Collection[str], said: Collection[str]) -> frozenset[str]:
        """Those of some that a word such as "her" can mean; all of them when it tells nothing.

        Whoever has the word for theirs goes before one who has none.
        """
        ids = frozenset(ids)
        theirs = frozenset(one for one in ids if self.pronouns.get(one, _NONE) & {*said})
        return theirs or ids

    def pointed(self, ids: frozenset[str], clause: _Clause) -> frozenset[str]:
        """Those of some whom a clause can point back to with "him" or "her".

        The first such word after the verb counts: "I hit so that he lets go
        of her", "before he shoots I hit her". It tells nothing when it means
        somebody who is not among them, and one that nobody has, such as "it"
        among people, is passed over.
        """
        verb = next((at.stop for at, _ in self.verbs_in(clause.words)), 0)
        for word in (*clause.words[verb:], *clause.words[:verb]):
            if word in self.words.persons or any(word in own for own in self.pronouns.values()):
                return self.fitting(ids, [word])
        return ids

    def narrowed(self, ids: frozenset[str], clause: _Clause, kind: str) -> frozenset[str]:
        """Those of some that a clause's descriptors fit; all of them when they fit none."""
        for name, phrases in self.words.descriptors.items():
            things = [self.things[kind, ident] for ident in ids]
            if (name == "ranged") != (kind == ITEM) or _find(clause.words, phrases) is None:
                continue
            if name == "other":
                ids = ids - {self.memory.target} or ids
                continue
            most = max((thing.ranks[name] for thing in things if name in thing.ranks), default=None)
            fits = frozenset(thing.id for thing in things if name in thing.marks or (
                most is not None and thing.ranks.get(name) == most))
            if kind == ITEM and not fits:
                return frozenset()  # what is said of a tool is how it is used
            ids = fits or ids
        return ids

    def fill(self, action: Known, clause: _Clause, sets: Mapping[str, Sequence[frozenset[str]]],
             said: Known | None = None) -> Reading:
        """The choice of an action that a clause means, or what is still open.

        Args:
            action: The action.
            clause: The clause.
            sets: What it names for each kind of slot.
            said: The action its words name, where the line turned that into this one.
        """
        options = [one for one in self.fight.options if one.action == action.id]
        again, vague = self.points(said or action, clause)
        if ITEM in action.slots.values() and not sets[ITEM] and self.odd_tool(clause):
            return NOTHING
        if self.goes(action):
            zones = [ident for one in self.left(clause)
                     for ident in one.of(ZONE) or self.where(one.of(ACTOR))]
            options = [one for one in options if not set(one.slots.values()) & set(zones)]
        for kind in _ASKED_FIRST:
            slots, left = action.of(kind), list(sets[kind])
            for name in slots:
                held = frozenset(option.slots[name] for option in options)
                named = [ids & held for ids in left if ids & held]
                if left and not named:
                    # What is said of a tool they do not have is for the model to make out.
                    return NOTHING if kind == ITEM else IMPOSSIBLE
                if named and len(slots) > 1:
                    left.remove(next(ids for ids in left if ids & held))
                    named = named[:1]
                there = held
                if kind == ACTOR and ZONE not in action.slots.values() and sets[ZONE]:
                    there = self.standing(held, sets[ZONE]) or held
                if kind == ACTOR and not named:
                    there = self.pointed(there, clause)
                if not named and kind == ACTOR and again and self.memory.target in there \
                        and not self.described(clause):
                    named = [frozenset({self.memory.target})]
                if not named and kind == ACTOR and self.memory.near in there and not vague \
                        and not self.described(clause) \
                        and not self.unexplained(said or action, clause):
                    named = [frozenset({self.memory.near})]  # "I run up to him and hit"
                if not named and kind != ITEM \
                        and (self.goes(action) or not again and not vague) \
                        and not self.described(clause) \
                        and self.unexplained(said or action, clause):
                    return NOTHING  # "I go mad" is no way to anywhere, "I hit the table" no blow
                fits = self.narrowed(frozenset().union(*named) if named else there, clause, kind)
                fits = fits & there or fits
                options = [option for option in options if option.slots[name] in fits]
        return self.settled(action, options)

    def strange(self, action: Known, clause: _Clause) -> list[int]:
        """The places of words that neither name the action nor anything in the fight."""
        mentions = self.mentions(clause)
        known = self.own(action, clause, mentions) | {
            place for one in mentions for place in one.places}
        if self.goes(action):  # one way can be told in the words of two actions
            known |= {place for at, ids in self.verbs_in(clause.words)
                      if any(self.goes(self.actions[ident]) for ident in ids) for place in at}
        return [place for place, word in enumerate(clause.words)
                if word not in self.words.small and place not in known]

    def unexplained(self, action: Known, clause: _Clause) -> bool:
        """Whether a clause holds such words."""
        return bool(self.strange(action, clause))

    def points(self, action: Known, clause: _Clause) -> tuple[bool, bool]:
        """Whether a clause points back to somebody, and whether to one these words cannot tell.

        "Him" does the first, and "the big one" the second in the languages
        where "the" is a word that points back too.
        """
        strange = self.strange(action, clause)
        back = list(_all(clause.words, self.words.back))
        vague = any(at.stop in strange or at.stop + 1 in strange for at in back)
        return bool(back) and not vague, vague

    def odd_tool(self, clause: _Clause) -> bool:
        """Whether a clause says that it is done with something the fight knows nothing of."""
        said, words = clause.words, self.words
        if _find(said, words.descriptors.get("ranged", ())) is not None:
            return False
        for at, word in enumerate(said):
            if word in words.tools and not any(
                    one.places.start > at for one in self.mentions(clause)):
                told = next((one for one in said[at + 1:] if one not in words.small), None)
                return told is not None and (told,) not in self.verbs
        return False

    def standing(self, ids: Iterable[str], zones: Sequence[frozenset[str]]) -> frozenset[str]:
        """Those of some combatants who stand in one of the zones that were named."""
        return frozenset(ident for ident in ids
                         if any(self.things[ACTOR, ident].zone in ids_ for ids_ in zones))

    def described(self, clause: _Clause) -> bool:
        """Whether a clause says which by what they are like."""
        return any(name != "ranged" and _find(clause.words, phrases) is not None
                   for name, phrases in self.words.descriptors.items())

    def settled(self, action: Known, options: list[Option]) -> Reading:
        """The one choice left of an action's, or what has to be asked to tell them apart."""
        possible = [option for option in options if not option.reason]
        if not possible:
            return Reading(Outcome.TAKEN, options[0].id) if options else IMPOSSIBLE
        for kind in _ASKED_FIRST:
            for name in action.of(kind):
                held = list(dict.fromkeys(option.slots[name] for option in possible))
                if len(held) > 1 and kind == ITEM and self.memory.item in held:
                    held = [self.memory.item]
                if len(held) > 1:
                    return Reading(Outcome.ASK, among=tuple(one.id for one in possible), slot=name)
                possible = [option for option in possible if option.slots[name] in held]
        return Reading(Outcome.TAKEN, possible[0].id)

    # The line

    def turn(self, said: list[_Word]) -> list[_Word]:
        """Take out of a line what only sounds like something done, and what turns an action.

        "It's my go" is no way to go anywhere. The phrases that turn an action
        into another are remembered.
        """
        while (at := _find([one.word for one in said], self.words.sayings)) is not None:
            del said[at.start:at.stop]
        for action in self.fight.actions:
            if action.instead_of not in self.actions:
                continue
            for phrase in _phrases(action.when_said):
                while (at := _spread([one.word for one in said], phrase,
                                     self.words.small)) is not None:
                    denied = self.denied(said, at.start)
                    if denied is None:
                        self.turned[action.instead_of] = (
                            action.id, range(said[at.start].at, said[at.stop - 1].at + 1))
                    del said[at.start if denied is None else denied:at.stop]
        return said

    def denied(self, said: Sequence[_Word], place: int) -> int | None:
        """Where a no stands that a phrase at some place belongs to: "do not leave him alive"."""
        first = place
        while first and said[first - 1].word in self.words.small:
            first -= 1
        words = self.words
        no = _find([one.word for one in said[first:place]], (*words.negations, *words.questions))
        return None if no is None else first + no.start

    def declared(self, line: str) -> list[tuple[_Clause, list[_Meant]]]:
        """The clauses that declare something, each with what belongs to it.

        A clause without an action of its own belongs to the one before it, or
        the first to the one after: "I take the hammer and hit him". One that
        refuses or asks something, or tells of somebody else, is left out,
        and so are those after it in the sentence that do not say anew who
        does it: "Bo runs up and hits him".
        """
        found: list[tuple[_Clause, list[_Meant]]] = []
        ahead: list[_Word] = []
        taken: list[tuple[_Clause, list[_Meant]]] = []  # back, by "no, the other one"
        begun, shut, unsure = 0, False, False  # the sentence: its first, and what shuts out the rest
        hangs = 0  # how many were found when a condition was said that nothing has followed yet
        clauses = self.clauses(line)
        for before, clause, after in zip([None, *clauses], clauses, [*clauses[1:], None],
                                         strict=False):
            meant, supposed = self.meant(clause), self.supposes(clause)
            if clause.opens:
                if hangs > begun:
                    del found[hangs - 1:hangs]  # "I hit him, if he moves"
                begun, shut, unsure, hangs = len(found), False, False, 0
            if clause.unsays:
                taken, found, ahead, begun = found[-1:], [], [], 0
            if found and self.wonders(clause):
                del found[-1]
                begun, shut = min(begun, len(found)), True
                continue
            if not meant:
                if supposed:
                    unsure, hangs = True, len(found)
                elif not (unsure or clause.asks or self.apart(clause)):
                    if found and self.calls(clause, found[-1]):
                        del found[-1]  # "hit him, Bo"
                        shut = True
                    elif found and self.spoken_to(clause, after):
                        pass  # "I throw the net. Bo, you don't have to do this"
                    elif found:
                        told = found[-1][0]
                        longer = _Clause([*told.said, *clause.said], before=told.before or told)
                        found[-1] = longer, self.still(longer, found[-1][1])
                    else:
                        ahead += clause.said
                continue
            hangs = 0
            if supposed or unsure:
                shut = unsure = True  # "if he moves, I hit him"
                continue
            anew = any(word in self.words.doer for word in clause.words)
            called = bool(ahead) and self.calls(_Clause(ahead), (clause, meant)) \
                or before is not None and not clause.opens and not clause.joined \
                and self.calls(before, (clause, meant))  # "Bo, hit him", "easy, Bo, hit him"
            goes_on = not shut and (len(found) > begun or self.memory.rest == line)
            if called or not self.declares(clause, meant, goes_on) or (shut and not anew):
                shut, ahead = True, [] if called else ahead
                if clause.asks and not anew:
                    del found[begun:]  # the whole sentence asks: "do I run up and hit him?"
                continue
            shut = False
            if found and self.more(found, clause, meant):
                continue
            if clause.either and clause.begins:
                del found[max(begun, len(found) - 1):]  # "I hit him or I dodge"
                shut = unsure = True
                continue
            if ahead and not found and self.untold(_Clause(ahead), clause, meant):
                self.after = clause.begins
                return []
            if ahead and not self.beside_the_point(_Clause(ahead), clause, meant):
                clause = _Clause([*ahead, *clause.said])
                meant = self.still(clause, meant)
            ahead = []
            found.append((clause, meant))
        if hangs > begun:
            del found[hangs - 1:hangs]
        if taken and ahead and not found:
            found = self.instead(taken[0][0], _Clause(ahead))
        return found

    def untold(self, first: _Clause, then: _Clause, meant: list[_Meant]) -> bool:
        """Whether the speaker does something first that these words cannot tell.

        It holds a word that is no name. Either it also says who does it and
        that word is one of another action's, or what follows goes on from it
        and is not aimed at whom it names: "I bandage Bo and hit the guard". Or
        it only says where to: "Up on the walkway, and then I hit the guard".
        """
        ids, mentions = {one.action.id for one in meant}, self.mentions(first)
        if then.joined and mentions and not any(self.goes(one.action) for one in meant) \
                and all(one.of(ZONE) - self.where({self.fight.speaker}) for one in mentions) \
                and not self.unexplained(meant[0].action, first):
            return True
        strange = [first.words[place] for place in self.strange(meant[0].action, first)]
        if not strange:
            return False
        others = [own for ident, lines in self.lines.items() if ident not in ids
                  for line in lines for own in line]
        if any(word in self.words.doer for word in first.words) \
                and any(self.words.same(word, own) for word in strange for own in others):
            return True
        whom = {ident for one in mentions for ident in one.of(ACTOR)} - {self.fight.speaker}
        if _find(first.words, self.words.myself) is not None:
            whom.add(self.fight.speaker)
        aimed = {ident for one in self.mentions(then) for ident in one.of(ACTOR)}
        takes = any(ACTOR in one.action.slots.values() for one in meant)
        return then.joined and bool(whom) and not whom & aimed \
            and (bool(aimed) or not takes)

    def wonders(self, clause: _Clause) -> bool:
        """Whether a clause only asks if what was said can be done: "I hit him, can I do that"."""
        said, words = clause.words, self.words
        return words.asks(said) and any((word,) in words.back for word in said) and all(
            word in words.small - words.persons for word in said if (word,) not in self.verbs)

    def instead(self, last: _Clause, named: _Clause) -> list[tuple[_Clause, list[_Meant]]]:
        """What was taken back with what was named after it: "I hit Bo, no, the guard"."""
        mentions = self.mentions(named)
        kinds = {kind for one in mentions for kind, _ in one.things}
        known = {place for one in mentions for place in one.places}
        if not mentions or any(place not in known and word not in self.words.small
                               for place, word in enumerate(named.words)):
            return []
        gone = {place for one in self.mentions(last) if any(kind in kinds for kind, _ in one.things)
                for place in one.places}
        clause = _Clause([word for place, word in enumerate(last.said) if place not in gone]
                         + named.said)
        meant = self.meant(clause)
        return [(clause, meant)] if meant else []

    def calls(self, clause: _Clause, told: tuple[_Clause, list[_Meant]]) -> bool:
        """Whether a clause only says who is told to do what another one says.

        That is somebody it cannot be done to, beside words that do not say
        that the speaker does it: "Bo, hit the guard".
        """
        other, meant = told
        mentions = self.mentions(clause)
        if len(mentions) != 1 or any(word in self.words.doer for word in other.words) or any(
                word not in self.words.small and place not in mentions[0].places
                for place, word in enumerate(clause.words)):
            return False
        whom = mentions[0].of(ACTOR)
        return bool(whom) and not whom & {self.fight.speaker, *self.aimable(meant)}

    def spoken_to(self, clause: _Clause, after: _Clause | None) -> bool:
        """Whether a clause only says whom what follows is said to: "Bo, you look tired"."""
        mentions = self.mentions(clause)
        return clause.opens and after is not None and after.words[0] in self.words.persons \
            and len(mentions) == 1 and bool(mentions[0].of(ACTOR)) and all(
                word in self.words.small or place in mentions[0].places
                for place, word in enumerate(clause.words))

    def beside_the_point(self, first: _Clause, then: _Clause, meant: list[_Meant]) -> bool:
        """Whether the sentence before one that declares something only tells of others.

        It names somebody the action cannot be done to or somebody else than
        the action is aimed at: "Good, Bo is awake! I hit him again", "The
        guard is mad! I hit the dog". Where it says what the speaker does too,
        the next one has to say so as well: "Bo, I swear. Go away from the
        guard" is said to Bo.
        """
        whom, aimed = ({ident for one in self.mentions(clause) for ident in one.of(ACTOR)}
                       for clause in (first, then))
        other = bool(aimed) and not whom & aimed
        first_does, then_does = (any(word in self.words.doer for word in clause.words)
                                 for clause in (first, then))
        return then.opens and bool(whom) and (
            other or not whom & self.aimable(meant)) and (not first_does or other and then_does)

    def aimable(self, meant: list[_Meant]) -> set[str]:
        """Everything that a slot of some actions can hold, possible now or not."""
        ids = {one.action.id for one in meant}
        return {ident for option in self.fight.options if option.action in ids
                for ident in option.slots.values()}

    def apart(self, clause: _Clause) -> bool:
        """Whether a clause that names no action says nothing of the one beside it either."""
        said, words = clause.words, self.words
        return _find(said, (*words.negations, *words.maybe)) is not None or (
            any(word in words.persons for word in said)
            and not any(word in words.doer for word in said))

    def more(self, found: list[tuple[_Clause, list[_Meant]]], clause: _Clause,
             meant: list[_Meant]) -> bool:
        """Whether a clause only says more of the last thing found, which then holds it too."""
        last, before = found[-1]
        ids = [one.action.id for one in meant]
        if self.same_way(last, before, clause, meant):
            last.said.extend(clause.said)  # "I back away and go up on the walkway"
            return True
        aimed = {one.things for one in self.mentions(last) if one.of(ACTOR)}
        same = not aimed or aimed >= {
            one.things for one in self.mentions(clause) if one.of(ACTOR)}
        if [one.action.id for one in before] == ids:
            if self.says_whom(last, clause, meant):
                own, tools = last.before or last, {
                    place for one in self.mentions(clause) if one.of(ITEM)
                    for one in self.mentions(last.before or last) if one.of(ITEM)
                    for place in one.places}
                last.said[:] = [*(one for place, one in enumerate(own.said) if place not in tools),
                                *clause.said]
                last.before = None
                return True
            if not self.mentions(last) and not clause.either:
                found.pop()  # begun again: "I hit, I hit the guard"
                return False
            if clause.either or {one.things for one in self.mentions(clause)} <= {
                    one.things for one in self.mentions(last)}:
                last.said.extend(clause.said)  # the same again: "and kill him"
                return True
            return False
        turns = len(ids) == 1 and same and [meant[0].action.instead_of] == [
            one.action.id for one in before]
        if turns:  # "I hit the guard to knock him out"
            self.turned[meant[0].action.instead_of] = (
                ids[0], range(clause.begins, max(one.at for one in clause.said) + 1))
            last.said.extend(clause.said)
        return turns

    def says_whom(self, last: _Clause, clause: _Clause, meant: list[_Meant]) -> bool:
        """Whether a clause says whom something is done to that was said without it.

        "The hammer now! I hit the guard" is one blow, and so is "I take the
        hammer again, it worked on Bo. I hit the guard".
        """
        return not clause.joined and not clause.either \
            and any(ACTOR in one.action.slots.values() for one in meant) \
            and any(one.of(ACTOR) for one in self.mentions(clause)) \
            and not any(one.of(ACTOR) for one in self.mentions(last.before or last))

    def same_way(self, last: _Clause, before: list[_Meant], clause: _Clause,
                 meant: list[_Meant]) -> bool:
        """Whether two clauses that only take the speaker somewhere tell of one way.

        They do when one of them does not say where to.
        """
        if len(meant) != 1 or len(before) != 1 or not self.goes(meant[0].action) \
                or not self.goes(before[0].action):
            return False
        return not self.to(last) or not self.to(clause)

    def to(self, clause: _Clause) -> list[_Mention]:
        """What a clause says that somebody goes to."""
        left = self.left(clause)
        return [one for one in self.mentions(clause)
                if one not in left and (one.of(ZONE) or one.of(ACTOR))]

    def parted(self, line: str, others: list[tuple[_Clause, list[_Meant]]]) -> tuple[str, str]:
        """The part of a line before the second declaration, and the part from it on.

        What turns an action of the later part into another goes with it,
        also when it was said first.
        """
        if not others:
            return "", ""
        cut = others[0][0].begins
        rest = _written(line, cut, None, self.words)
        for _, meant in others:
            _, said = self.turned.get(meant[0].action.id, ("", None))
            if said is not None and said.stop <= cut:
                rest = f"{_written(line, said.start, said.stop, self.words)}, {rest}"
                break
        return _written(line, 0, cut, self.words), rest

    def read(self, line: str) -> Reading:
        """What a line declares."""
        declared = self.declared(line)
        if self.after:
            return replace(NOTHING, said=_written(line, 0, self.after, self.words),
                           rest=_written(line, self.after, None, self.words))
        while declared:
            (clause, meant), *others = declared
            said, rest = self.parted(line, others)
            if len(meant) > 1:
                among = tuple(option.id for option in self.fight.options if not option.reason
                              and option.action in {one.action.id for one in meant})
                return Reading(Outcome.ASK, among=among, said=said, rest=rest) if among \
                    else IMPOSSIBLE
            action = meant[0].action
            sets = self.sets(action, clause)
            near = self.beside(action, clause, sets, others)
            here = self.where({self.fight.speaker})
            if near is None and set(action.slots.values()) == {ZONE} \
                    and others and self.possible(others) \
                    and (sets[ZONE] == [here] or not sets[ZONE] and not self.left(clause)):
                declared = others  # "I run up and pull the lever", which is here
                continue
            if near is not None:
                sets[ZONE] = [self.where({near})]
                if others and sets[ZONE] == [here]:
                    declared = others  # the one it goes to stands here already
                    self.memory = replace(self.memory, target=near, near=near)
                    continue
            until = others[0][0].begins if others else len(line.split())
            whole = [one for one in self.said if clause.begins <= one.at < until]
            becomes = self.becomes(action.id, whole)
            found = self.fill(self.actions[becomes], clause, sets, action)
            if self.stays(self.actions[becomes], found):
                if others:
                    declared = others  # "I go over to Bo and pull the lever", and stands beside him
                    continue
                if self.unexplained(action, clause):
                    return NOTHING  # "I crawl over to Bo and mend his suit"
            other = self.other(found, _Clause([one for one in whole if one.word != _BREAK])) \
                if becomes == action.id else ""
            return replace(found, said=said, rest=rest, target=near or "", other=other)
        return NOTHING

    def stays(self, action: Known, found: Reading) -> bool:
        """Whether what was read only takes the speaker to where they already stand."""
        option = self.fight.option(found.option)
        return option is not None and bool(option.reason) and self.goes(action) \
            and set(option.slots.values()) == self.where({self.fight.speaker})

    def becomes(self, action: str, said: Sequence[_Word]) -> str:
        """The action that one is with what is said of how it is to end; often the same one.

        A verb of the action that takes its place says so whoever does it
        there: "I hit him so he drops".
        """
        if action in self.turned:
            return self.turned[action][0]
        for places, ids in self.verbs_in([one.word for one in said]):
            found = next((one for one in sorted(ids) if self.actions[one].instead_of == action), None)
            if found is not None and action not in ids \
                    and self.denied(said, places.start) is None:
                return found
        return action

    def other(self, found: Reading, whole: _Clause) -> str:
        """The choice that takes another's place, when what is said may be meant for it.

        It may when a word is left that names nothing in the fight and does
        not say who somebody is, as "the wounded one" does.
        """
        taken = self.fight.option(found.option)
        told = {place for phrases in self.words.descriptors.values()
                for at in _all(whole.words, phrases) for place in range(at.start, at.stop)}
        if taken is None or told.issuperset(self.strange(self.actions[taken.action], whole)):
            return ""
        return next((option.id for option in self.fight.options if not option.reason
                     and self.actions[option.action].instead_of == taken.action
                     and option.slots == taken.slots), "")

    def possible(self, declared: list[tuple[_Clause, list[_Meant]]]) -> bool:
        """Whether the first of some declarations is what the speaker went to do, and stands by."""
        clause, meant = declared[0]
        found = [self.fill(one.action, clause, self.sets(one.action, clause)) for one in meant]
        return any(one.outcome == Outcome.ASK or (
            (option := self.fight.option(one.option)) is not None and not option.reason)
                   for one in found) and any(
            one.action.fixed or ACTOR in one.action.slots.values() for one in meant)

    def beside(self, action: Known, clause: _Clause, sets: dict[str, list[frozenset[str]]],
               others: list[tuple[_Clause, list[_Meant]]]) -> str | None:
        """Whom an action that takes the speaker somewhere takes them to, if a line says whom.

        It is whom the clause names in place of a zone, or whom the next one
        aims at: "I run up and hit the guard".
        """
        kinds = set(action.slots.values())
        if ZONE not in kinds or ACTOR in kinds:
            return None
        left = self.left(clause)
        mentions = [one for one in self.mentions(clause) if not self.passing(one, clause)]
        if any(one.of(ZONE) for one in mentions if one not in left):
            return None
        named = [ids for one in mentions if one not in left and (ids := one.of(ACTOR))]
        if left and not named:
            return None  # "I back away from the guard"
        if not named and others and len(others[0][1]) == 1:
            named = self.sets(others[0][1][0].action, others[0][0])[ACTOR]
        ids = named[0] if named else frozenset()
        if not ids and self.memory.target and self.points(action, clause)[0]:
            ids = frozenset({self.memory.target})
        only = [ident for ident in ids if self.where({ident})]
        return only[0] if len(only) == 1 else None

    # An answer

    def instead_of(self, found: Reading, then: _Clause) -> bool:
        """Whether what follows an answer says what is done to the one it names.

        "The guard! I throw the net at him" is no blow with the hammer that
        the question was about, while "the guard, and then I throw the net" is.
        """
        meant, option = self.meant(then), self.fight.option(found.option)
        if then.joined or option is None or not any(
                ACTOR in one.action.slots.values() for one in meant):
            return False
        return all(ids & {*option.slots.values()} for one in self.mentions(then)
                   if (ids := one.of(ACTOR)))

    def answered(self, clauses: Sequence[_Clause], asked: Reading,
                 among: Sequence[Option]) -> Reading | None:
        """Which of those asked about some clauses mean; None when they tell nothing of it."""
        words = self.words
        no = [one for one in clauses if _find(one.words, words.negations) is not None]
        yes = [one for one in clauses if one not in no]
        clause = _Clause([word for one in yes for word in one.said])
        if not asked.slot:
            picked = self.picks(clause, [one.action for one in among])
            if len(picked) != 1:
                return None
            action = self.actions[picked[0]]
            return self.fill(action, clause, self.sets(action, clause))
        action = self.actions[among[0].action]
        kind, held = action.slots[asked.slot], frozenset(one.slots[asked.slot] for one in among)
        there = {self.fight.speaker, *(ident for one in among for ident in one.slots.values())}
        # In "the guard, so he drops" he is the guard.
        others = any(word in words.persons for one in yes if self.names(one.said)
                     for word in one.words)
        if others or any(ids and not ids & there
                         for ids in (one.of(ACTOR) for one in self.mentions(clause))):
            return None  # "Bo takes the guard"
        out = {ident for one in no for ids in self.sets(action, one)[kind] for ident in ids}
        held -= out  # "not the guard"
        sets = self.sets(action, clause)
        named = frozenset().union(*sets[kind]) & held if sets[kind] else held
        if sets[kind] and not named:
            return None
        if kind == ACTOR and sets[ZONE]:
            named = self.standing(named, sets[ZONE]) or named
        if kind == ACTOR and not sets[kind]:
            named = self.pointed(named, clause)
        named = self.narrowed(named, clause, kind)
        if not named or (named == held and not out):
            return None
        options = [one for one in among if one.slots[asked.slot] in named]
        for name, other in action.slots.items():  # "the guard, with the bow"
            also = frozenset().union(*sets[other]) if other != kind else frozenset()
            options = [one for one in options if one.slots[name] in also] or options
        return self.settled(action, options)


def read(line: str, fight: Fight, words: Words, memory: Memory) -> Reading:
    """What a line asks for in an encounter.

    Args:
        line: The player's line.
        fight: The encounter as it stands for them.
        words: The language's words.
        memory: Whom they last aimed at, and with what.

    Returns:
        What it was read as.
    """
    ordered = _InAdvance(line, fight, words, memory).read() if fight.moments else None
    if ordered is not None:
        return ordered
    return _Reader(fight, words, memory).read(line)


def ordering(fight: Fight, moment: Moment, ids: Collection[str] | None) -> Fight:
    """The fight with a moment's orders in place of its choices.

    Args:
        fight: The fight.
        moment: The moment.
        ids: Who can set it off; None for the orders about somebody in particular, whoever it is,
            and empty for those about whoever it is.
    """
    whoever = ids is not None and not ids
    options = tuple(one for one in moment.options if (moment.whom not in one.slots) == whoever
                    and (not ids or one.slots[moment.whom] in ids))
    actions = tuple(replace(one, slots={
        name: kind for name, kind in one.slots.items() if name != moment.whom}) if whoever else one
        for one in moment.actions)
    return Fight(fight.speaker, fight.things, actions, options)


@dataclass(frozen=True)
class _Condition:
    """When something that is said in advance is to be done.

    Attributes:
        begins: Which word begins it.
        ends: Where what is done then begins, if that is said after it.
        moment: The moment; None for one the game knows nothing of.
        who: Who can set it off; empty for whoever it is.
        back: It is somebody whom a word like "he" points back to.
        alone: Nothing that tells anything is said after it.
    """

    begins: int
    ends: int
    moment: Moment | None = None
    who: frozenset[str] = frozenset()
    back: bool = False
    alone: bool = False


class _InAdvance:
    """Reads a line that says what somebody does at a moment to come."""

    def __init__(self, line: str, fight: Fight, words: Words, memory: Memory) -> None:
        self.line, self.fight, self.words, self.memory = line, fight, words, memory
        self.reader = _Reader(fight, words, memory)
        self.said = _words_of(line)
        self.plain = [one.word for one in self.said]
        while (at := _find(self.plain, words.sayings)) is not None:
            del self.said[at.start:at.stop], self.plain[at.start:at.stop]

    def read(self) -> Reading | None:
        """The order a line gives; None when it says nothing on a condition."""
        start, end = 0, len(self.said)
        for stop in [*(place for place, one in enumerate(self.said)
                       if any(mark in _STOPS for mark in one.mark)), end]:
            asks = stop < end and "?" in self.said[stop].mark
            condition = self.condition(start, stop) if not asks else None
            found = self.order(start, stop, condition) if condition is not None else None
            if found is not None:
                return found
            start = stop + 1
        return None

    def condition(self, start: int, stop: int) -> _Condition | None:
        """The first condition in a sentence that is about somebody or something else."""
        said = self.plain[start:stop]
        place = 0
        for when in sorted(_all(said, self.words.whenever), key=lambda at: (at.start, -at.stop)):
            if when.start < place:
                continue  # "so soon as" is one, and no "as" after it
            place = when.stop
            found = self.condition_at(start, said, when)
            # "The one who lies there" tells who it is, where nothing the game knows happens.
            if found is None or found.moment is not None \
                    or tuple(said[when.start:when.stop]) not in self.words.anyone:
                return found
        return None

    def condition_at(self, start: int, said: Sequence[str], when: range) -> _Condition | None:
        """The condition that a word such as "if" begins, if it is one."""
        if when.start and (self.words.asks(said) or (said[0],) in self.words.questions):
            return None
        begins, ends, after = start + when.start, start + when.stop, said[when.stop:]
        for moment in self.fight.moments:
            verbs = _phrases(moment.verbs)
            verb = min(_all(after, verbs), key=lambda at: (at.start, -at.stop), default=None)
            if verb is None or _find(after[:verb.stop + 2], (
                    *self.words.negations, *self.words.questions)) is not None:
                continue
            who = self.who(said[when.start:when.stop], after[:verb.start])
            if who is not None:
                left = after[verb.stop:]
                return _Condition(
                    begins, ends + verb.stop + self.deed_in(left, verbs), moment, *who,
                    alone=all(word in self.words.small or word == _BREAK for word in left))
        about = after[:after.index(_BREAK)] if _BREAK in after else after
        if len(about) < 2 or about[0] in self.words.doer or about[0] in self.words.joiners:
            return None  # "if I can", "I turn round and hit him" in a language where "round" is "if"
        return _Condition(begins, ends + self.deed_in(after, ()))

    def who(self, when: Sequence[str],
            subject: Sequence[str]) -> tuple[frozenset[str], bool] | None:
        """``who`` and ``back`` of a condition; None when it does not tell whom it is about."""
        words = self.words
        if _BREAK in subject or any(word in words.doer for word in subject):
            return None
        for one in self.reader.mentions(_Clause([_Word(word, 0) for word in subject])):
            if ids := one.of(ACTOR):
                return ids, False
        if _find([*when, *subject], words.anyone) is not None:
            return frozenset(), False
        back = any(word in words.others or (word,) in words.back for word in subject)
        return (frozenset(), True) if back else None

    def deed_in(self, said: Sequence[str], but: Collection[_Phrase]) -> int:
        """Where the words after a condition begin to say what the speaker does."""
        verbs = [places.start for places, _ in self.reader.verbs_in(said)
                 if tuple(said[places.start:places.stop]) not in but]
        doers = [place for place, word in enumerate(said) if word in self.words.doer]
        return min([*verbs, *doers], default=len(said))

    def declared(self, line: str) -> list[tuple[_Clause, list[_Meant]]]:
        """What some of the line declares when it stands alone."""
        return _Reader(self.fight, self.words, self.memory).declared(line) if line else []

    def readied(self, line: str) -> str:
        """Some of the line without what only says that the speaker is ready for it."""
        said = [one.word for one in _words_of(line)]
        while (at := _find(said, self.words.ready)) is not None:
            del said[at.start:at.stop]
        return " ".join("," if word == _BREAK else word for word in said)

    def deed(self, start: int, last: int, condition: _Condition) -> tuple[str, int]:
        """What is to be done, and which of the line's words the order begins with.

        It is said after the condition, or as the last thing before it: "I go
        up and hit him if he leaves".
        """
        begins = self.said[condition.begins].at
        after = _written(self.line, self.said[condition.ends].at, last, self.words) \
            if condition.ends < len(self.said) and self.said[condition.ends].at < last else ""
        if self.declared(after):
            return after, begins
        first = self.said[start].at
        before = _written(self.line, first, begins, self.words)
        declared = self.declared(before)
        if len(declared) > 1:
            first += declared[-1][0].begins
            before = _written(self.line, first, begins, self.words)
        elif not declared and not self.declared(before := self.readied(before)):
            return "", begins
        return before, first

    def order(self, start: int, stop: int, condition: _Condition) -> Reading | None:
        """What a sentence with a condition orders; None when nothing is said to be done at it."""
        last = self.said[stop - 1].at + 1
        deed, own = self.deed(start, last, condition)
        if not deed and (condition.alone or condition.moment is None):
            return None  # "if he leaves", "imagine if he sneezes"
        front = _written(self.line, 0, own, self.words)
        ids = self.set_off(condition, deed, front) if condition.moment is not None else None
        if not deed or ids is None:
            return NO_ORDER
        assert condition.moment is not None
        found = _Reader(ordering(self.fight, condition.moment, ids), self.words,
                        self.memory).read(deed)
        if found.outcome in (Outcome.NOTHING, Outcome.IMPOSSIBLE):
            return NO_ORDER
        # An order takes nothing of the turn, and what is done can end it, so the order goes first.
        written = self.line.split()
        rest = " ".join([*([front] if self.declared(front) else ()), *written[last:]])
        return replace(found, said=" ".join(written[own:last]) if rest else self.line, rest=rest)

    def aimed(self, line: str) -> list[frozenset[str]]:
        """Whom some of the line names, in order."""
        return [ids for one in self.reader.mentions(_Clause(_words_of(line)))
                if (ids := one.of(ACTOR))]

    def set_off(self, condition: _Condition, deed: str, front: str) -> frozenset[str] | None:
        """Who sets the order off, empty for whoever it is; None when it can be nobody."""
        moment, who = condition.moment, condition.who
        assert moment is not None
        there = {one.slots[moment.whom] for one in moment.options if moment.whom in one.slots}
        aimed = frozenset().union(*self.aimed(deed))
        if condition.back:
            # "He" is the one it is done to, the last one named or aimed at, or the only one there.
            before = self.aimed(front)[-1:] or [frozenset({self.memory.target})]
            fits = self.reader.fitting(there, self.plain[condition.begins:condition.ends])
            return frozenset(aimed & there or before[0] & fits or fits)
        if aimed and not aimed & who or who and not who & there:
            return None  # "if Ek leaves I hit Holm"
        return who & there


def answer(line: str, fight: Fight, words: Words, memory: Memory, asked: Reading) -> Reading | None:
    """What a line answers when the player was asked which of several was meant.

    Args:
        line: The line said after the question.
        fight: The encounter as it stands.
        words: The language's words.
        memory: Whom they last aimed at, and with what.
        asked: The reading that led to the question.

    Returns:
        What is meant now, which can be another question; None when the line
        names none of those asked about, or declares something else.
    """
    fight = fight.about(asked.among)
    among = tuple(option for option in fight.options if option.id in asked.among)
    if not among:
        return None
    reader = _Reader(replace(fight, options=among), words, memory)
    turning = _Reader(fight, words, memory)
    clauses = turning.clauses(line)
    ids = {option.action for option in among}
    ids |= {action.instead_of for action in fight.actions if action.id in ids} | {
        action.id for action in fight.actions if action.instead_of in ids}
    # What begins something else is taken up after the answer: "Ek, and then I dodge".
    head: list[_Clause] = []
    for clause in clauses:
        meant = {one.action.id for one in turning.meant(clause)}
        if meant and not meant & ids:
            break
        head.append(clause)
    if not head or any(one.asks or words.asks(one.words) or reader.supposes(one)
                       or _find(one.words, words.questions) is not None for one in head):
        return None
    others = clauses[len(head):]
    rest = _written(line, others[0].begins, None, words) if others else ""
    found = reader.answered(head, asked, among)
    if found is None or others and turning.instead_of(found, others[0]):
        return None
    becomes = turning.becomes(among[0].action, [word for one in head for word in one.said])
    if becomes != among[0].action and asked.slot:  # "Ek, but not to kill him"
        slot, held = asked.slot, {option.slots[asked.slot] for option in among
                                  if option.id in (found.option, *found.among)}
        action = reader.actions[becomes]
        options = [option for option in fight.options
                   if option.action == action.id and option.slots.get(slot) in held]
        found = turning.settled(action, options) if options else IMPOSSIBLE
    return replace(found, said=asked.said, target=asked.target,
                   rest=", ".join(part for part in (rest, asked.rest) if part))


def settle(line: str, action_id: str, held: Mapping[str, str], fight: Fight, words: Words,
           memory: Memory) -> Reading:
    """The choice that an action and what some of its slots hold come to.

    For an answer that names each part on its own, as the intent model's does:
    it goes through the same checks as a line. What the line says for itself
    still counts: a blow that is not to kill is none that can, and "him" is
    whom the player last aimed at when the answer names nobody.

    Args:
        line: The player's line.
        action_id: The action.
        held: What some of its slots hold, by name.
        fight: The encounter as it stands.
        words: The language's words.
        memory: Whom they last aimed at, and with what.

    Returns:
        The choice, what is still open, or that nothing fits.
    """
    reader = _Reader(fight, words, memory)
    said = _Clause(reader.turn(_words_of(line)))
    action = reader.actions.get(reader.becomes(action_id, said.said))
    if action is None:
        return NOTHING
    options = [option for option in fight.options if option.action == action.id
               and all(option.slots.get(name) == value for name, value in held.items())]
    if _find(said.words, words.back) is not None:
        for name in (name for name, kind in action.slots.items() if kind == ACTOR):
            if name not in held:
                options = [one for one in options
                           if one.slots[name] == memory.target] or options
    return reader.settled(action, options) if options else IMPOSSIBLE
