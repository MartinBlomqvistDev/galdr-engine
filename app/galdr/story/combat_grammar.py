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

from collections.abc import Collection, Iterable, Mapping, Sequence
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
    """

    id: str
    kind: str
    names: tuple[str, ...]
    zone: str = ""
    marks: frozenset[str] = frozenset()
    ranks: Mapping[str, int] = field(default_factory=dict)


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
    """

    id: str
    lines: tuple[str, ...]
    verbs: tuple[str, ...] = ()
    slots: Mapping[str, str] = field(default_factory=dict)
    item: str = ""
    instead_of: str = ""
    when_said: tuple[str, ...] = ()
    label: str = ""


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
class Fight:
    """An encounter as the player whose turn it is can speak of it."""

    speaker: str
    things: tuple[Thing, ...]
    actions: tuple[Known, ...]
    options: tuple[Option, ...]

    def thing(self, kind: str, ident: str) -> Thing | None:
        """Someone or something by kind and id."""
        return next((one for one in self.things if (one.kind, one.id) == (kind, ident)), None)

    def option(self, ident: str) -> Option | None:
        """A choice by id."""
        return next((one for one in self.options if one.id == ident), None)


@dataclass
class Memory:
    """Whom a player last aimed at, and the item it was last done with."""

    target: str = ""
    item: str = ""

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
    """

    outcome: Outcome
    option: str = ""
    among: tuple[str, ...] = ()
    slot: str = ""
    said: str = ""
    rest: str = ""
    target: str = ""


NOTHING = Reading(Outcome.NOTHING)
IMPOSSIBLE = Reading(Outcome.IMPOSSIBLE)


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
        self.myself = _phrases(matcher.self_words)
        self.back = _phrases(matcher.pronouns)
        self.joiners = _all_words(matcher.joiners)
        self.negations = _phrases(matcher.negations)
        self.questions = _phrases(matcher.no_walk)
        self.asking = _all_words(matcher.asking_words)
        self.descriptors = {name: _phrases(said) for name, said in matcher.descriptors.items()}
        # Words that tell nothing of what is done, in a line or in an action's own.
        self.small = self.others | self.doer | self.joiners | self.asking | _all_words(
            [*matcher.stopwords, *matcher.group_words, *matcher.negations, *matcher.no_walk,
             *matcher.self_words, *matcher.pronouns, *matcher.small_words])

    def stem(self, word: str) -> str:
        """A word without its ending, when enough of it is left."""
        return next((word[:-len(end)] for end in self.endings
                     if word.endswith(end) and len(word) - len(end) >= self.shortest), word)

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


def _find(words: Sequence[str], phrases: Iterable[_Phrase]) -> tuple[int, int] | None:
    """Where the first of some phrases stands, as its first place and the one after its last."""
    for phrase in phrases:
        for start in range(len(words) - len(phrase) + 1):
            if tuple(words[start:start + len(phrase)]) == phrase:
                return start, start + len(phrase)
    return None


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
    """

    said: list[_Word]
    asks: bool = False
    opens: bool = False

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
    for one in said:
        if one.word == _BREAK:
            found[-1].asks = "?" in one.mark
            found.append(_Clause([], opens=any(mark in _STOPS for mark in one.mark)))
        elif one.word in words.joiners:
            found.append(_Clause([], opens=found[-1].opens and not found[-1].said))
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


def _mentions(clause: _Clause, fight: Fight, words: Words) -> list[_Mention]:
    """What the clause names, in order; the longest and most exact name wins its words."""
    said, found, start = clause.words, [], 0
    names = [((thing.kind, thing.id), tuple(normalize_phrase(name).split()))
             for thing in fight.things for name in thing.names]
    while start < len(said):
        best: tuple[int, int, bool] = (0, 0, False)
        things: set[_Key] = set()
        for key, name in names:
            for first in range(len(name)):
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
    rank: tuple[int, bool, int, int]


class _Reader:
    """Reads the clauses of one line against an encounter."""

    def __init__(self, fight: Fight, words: Words, memory: Memory) -> None:
        self.fight, self.words, self.memory = fight, words, memory
        self.things = {(thing.kind, thing.id): thing for thing in fight.things}
        self.actions = {action.id: action for action in fight.actions}
        self.offered = {option.action for option in fight.options if not option.reason}
        self.barred = {option.action for option in fight.options} - self.offered
        # An action that takes another's place is told by its own verbs, not by its lines.
        self.lines = {action.id: [] if action.instead_of in self.actions else [
            told for line in action.lines if (told := words.telling(line))]
                      for action in fight.actions}
        self.verbs: dict[_Phrase, frozenset[str]] = {}
        for action in fight.actions:
            for verb in _phrases(action.verbs):
                self.verbs[verb] = self.verbs.get(verb, frozenset()) | {action.id}
        # By what the line said: an action, what it becomes, and the words that said so.
        self.turned: dict[str, tuple[str, range]] = {}

    # An action's own words

    def verbs_in(self, said: Sequence[str]) -> list[tuple[range, frozenset[str]]]:
        """The verbs among some words, with whose they are; the longest wins its words."""
        found, start = [], 0
        while start < len(said):
            many = next((many for many in range(len(said) - start, 0, -1)
                         if tuple(said[start:start + many]) in self.verbs), 0)
            if many:
                places = range(start, start + many)
                found.append((places, self.verbs[tuple(said[start:start + many])]))
            start += max(many, 1)
        return found

    def clauses(self, line: str) -> list[_Clause]:
        """A line's clauses, a new one for another action's verb that is said of something.

        "I run up hit the guard" is two; in "I hit him in one move" the
        second verb tells how.
        """
        found = []
        for clause in _clauses(self.turn(_words_of(line)), self.words):
            said, cuts, whose = clause.words, [0], frozenset[str]()
            for places, ids in self.verbs_in(said):
                if whose and not whose & ids:
                    anew = said[places.start - 1] in self.words.doer
                    if not anew and not self.names(clause.said[places.start:]):
                        continue
                    cuts.append(places.start - anew)
                whose = whose & ids or ids
            found += [replace(clause, said=clause.said[first:last], opens=clause.opens and not first)
                      for first, last in pairwise([*cuts, len(said)])]
        return found

    def names(self, said: list[_Word]) -> bool:
        """Whether some words name anyone or anything, or point back to somebody."""
        clause = _Clause(said)
        return _find(clause.words, self.words.back) is not None \
            or bool(_mentions(clause, self.fight, self.words))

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
                 for word in line if words.same(spoken, word)} for line in self.lines[action.id]]
        enough = bool(places) or any(
            len(set(hit.values())) >= min(2, len(set(line)))
            for hit, line in zip(hits, self.lines[action.id], strict=True) if hit)
        if not enough:
            named = {place for one in mentions for place in one.places}
            enough = bool(device) and all(
                word in words.small or place in named for place, word in enumerate(said))
        return places | device | {place for hit in hits for place in hit} if enough else set()

    def meant(self, clause: _Clause) -> list[_Meant]:
        """The actions a clause can mean, those that fit it best; more than one when they tie."""
        mentions = _mentions(clause, self.fight, self.words)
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
            rank = (len(told), self.by_verb(action, clause.words), offer, whole)
            found.append(_Meant(action, min(own), rank))
        best = max((one.rank for one in found), default=None)
        return [one for one in found if one.rank == best]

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

    def declares(self, clause: _Clause, meant: list[_Meant]) -> bool:
        """Whether a clause says that the speaker does it: no question, no refusal, no one else."""
        said, first = clause.words, min(one.first for one in meant)
        if clause.asks or said[0] in self.words.asking \
                or _find(said, self.words.negations) is not None \
                or _find(said[:first], self.words.questions) is not None:
            return False
        if any(word in self.words.doer for word in said[first:]):
            return True  # "him I hit" in the languages that put the verb first
        who = [word for word in said[:first] if word in self.words.doer | self.words.others]
        if who:
            return who[-1] in self.words.doer
        return not any(one.places.stop <= first and one.of(ACTOR) - {self.fight.speaker}
                       for one in _mentions(clause, self.fight, self.words))

    # What fills its slots

    def sets(self, action: Known, clause: _Clause) -> dict[str, list[frozenset[str]]]:
        """What a clause names for each kind of slot an action has, in order."""
        kinds = set(action.slots.values())
        found: dict[str, list[frozenset[str]]] = {ACTOR: [], ITEM: [], ZONE: []}
        held = {(action.slots[name], ident) for option in self.fight.options
                if option.action == action.id for name, ident in option.slots.items()}
        for one in _mentions(clause, self.fight, self.words):
            # A word for two kinds of things means the one that can be chosen.
            one = replace(one, things=one.things & held or one.things)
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

    def where(self, ids: Iterable[str]) -> frozenset[str]:
        """The zones some of the combatants stand in."""
        return frozenset(zone for ident in ids if (zone := self.things[ACTOR, ident].zone))

    def narrowed(self, ids: frozenset[str], clause: _Clause, kind: str) -> frozenset[str]:
        """Those of some that a clause's descriptors fit; all of them when they fit none."""
        for name, phrases in self.words.descriptors.items():
            things = [self.things[kind, ident] for ident in ids]
            if (name == "ranged") != (kind == ITEM) or _find(clause.words, phrases) is None:
                continue
            most = max((thing.ranks[name] for thing in things if name in thing.ranks), default=None)
            fits = frozenset(thing.id for thing in things if name in thing.marks or (
                most is not None and thing.ranks.get(name) == most))
            if kind == ITEM and not fits:
                return frozenset()  # what is said of a tool is how it is used
            ids = fits or ids
        return ids

    def fill(self, action: Known, clause: _Clause,
             sets: Mapping[str, Sequence[frozenset[str]]]) -> Reading:
        """The choice of an action that a clause means, or what is still open."""
        options = [one for one in self.fight.options if one.action == action.id]
        again = _find(clause.words, self.words.back) is not None
        for kind in _ASKED_FIRST:
            slots = [name for name, held in action.slots.items() if held == kind]
            for at, name in enumerate(slots):
                held = frozenset(option.slots[name] for option in options)
                named = [ids & held for ids in sets[kind] if ids & held]
                if sets[kind] and not named:
                    return IMPOSSIBLE
                if named and len(slots) > 1:
                    named = named[at:at + 1]
                if not named and kind == ACTOR and again and self.memory.target in held \
                        and not self.described(clause):
                    named = [frozenset({self.memory.target})]
                if not named and kind != ITEM and not again and not self.described(clause) \
                        and self.unexplained(action, clause):
                    return NOTHING  # "I go mad" is no way to anywhere, "I hit the table" no blow
                fits = self.narrowed(frozenset().union(*named) if named else held, clause, kind)
                if kind == ACTOR and ZONE not in action.slots.values() and sets[ZONE]:
                    fits = self.standing(fits, sets[ZONE]) or fits
                options = [option for option in options if option.slots[name] in fits]
        return self.settled(action, options)

    def unexplained(self, action: Known, clause: _Clause) -> bool:
        """Whether a clause holds words that neither name the action nor anything in the fight."""
        mentions = _mentions(clause, self.fight, self.words)
        known = self.own(action, clause, mentions) | {
            place for one in mentions for place in one.places}
        return any(word not in self.words.small and place not in known
                   for place, word in enumerate(clause.words))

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
            reasons = {option.reason for option in options}
            return Reading(Outcome.TAKEN, options[0].id) if len(reasons) == 1 else IMPOSSIBLE
        for kind in _ASKED_FIRST:
            for name in (name for name, held in action.slots.items() if held == kind):
                held = list(dict.fromkeys(option.slots[name] for option in possible))
                if len(held) > 1 and kind == ITEM and self.memory.item in held:
                    held = [self.memory.item]
                if len(held) > 1:
                    return Reading(Outcome.ASK, among=tuple(one.id for one in possible), slot=name)
                possible = [option for option in possible if option.slots[name] in held]
        return Reading(Outcome.TAKEN, possible[0].id)

    # The line

    def turn(self, said: list[_Word]) -> list[_Word]:
        """Take the phrases that turn an action into another out of a line, and remember them."""
        for action in self.fight.actions:
            if action.instead_of not in self.actions:
                continue
            for phrase in _phrases(action.when_said):
                while (at := _spread([one.word for one in said], phrase,
                                     self.words.small)) is not None:
                    self.turned[action.instead_of] = (
                        action.id, range(said[at.start].at, said[at.stop - 1].at + 1))
                    del said[at.start:at.stop]
        return said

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
        begun, shut = 0, False
        for clause in self.clauses(line):
            meant = self.meant(clause)
            if clause.opens:
                begun, shut = len(found), False
            if not meant:
                if clause.asks or _find(clause.words, self.words.negations) is not None:
                    continue
                if found:
                    longer = _Clause([*found[-1][0].said, *clause.said])
                    found[-1] = longer, self.meant(longer) or found[-1][1]
                else:
                    ahead += clause.said
                continue
            anew = any(word in self.words.doer for word in clause.words)
            if not self.declares(clause, meant) or (shut and not anew):
                shut = True
                if clause.asks and not anew:
                    del found[begun:]  # the whole sentence asks: "do I run up and hit him?"
                continue
            shut = False
            if ahead:
                clause = _Clause([*ahead, *clause.said])
                meant, ahead = self.meant(clause) or meant, []
            if found and [one.action.id for one in found[-1][1]] == [
                    one.action.id for one in meant]:
                before = _mentions(found[-1][0], self.fight, self.words)
                if not before:
                    found.pop()  # begun again: "I hit, I hit the guard"
                elif {one.things for one in _mentions(clause, self.fight, self.words)} <= {
                        one.things for one in before}:
                    found[-1][0].said.extend(clause.said)  # the same again: "and kill him"
                    continue
            found.append((clause, meant))
        return found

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
            if near is None and set(action.slots.values()) == {ZONE} and not sets[ZONE] \
                    and self.possible(others):
                declared = others  # "I run up and pull the lever", which is here
                continue
            if near is not None:
                sets[ZONE] = [self.where({near})]
                if others and sets[ZONE] == [self.where({self.fight.speaker})]:
                    declared = others  # the one it goes to stands here already
                    self.memory = replace(self.memory, target=near)
                    continue
            if action.id in self.turned:
                action = self.actions[self.turned[action.id][0]]
            found = self.fill(action, clause, sets)
            return replace(found, said=said, rest=rest, target=near or "")
        return NOTHING

    def possible(self, declared: list[tuple[_Clause, list[_Meant]]]) -> bool:
        """Whether the first of some declarations can be done where the speaker stands."""
        if not declared:
            return False
        clause, meant = declared[0]
        found = [self.fill(one.action, clause, self.sets(one.action, clause)) for one in meant]
        return any(one.outcome == Outcome.ASK or (
            (option := self.fight.option(one.option)) is not None and not option.reason)
                   for one in found)

    def beside(self, action: Known, clause: _Clause, sets: dict[str, list[frozenset[str]]],
               others: list[tuple[_Clause, list[_Meant]]]) -> str | None:
        """Whom an action that takes the speaker somewhere takes them to, if a line says whom.

        It is whom the clause names in place of a zone, or whom the next one
        aims at: "I run up and hit the guard".
        """
        kinds = set(action.slots.values())
        if ZONE not in kinds or ACTOR in kinds:
            return None
        mentions = _mentions(clause, self.fight, self.words)
        if any(one.of(ZONE) for one in mentions):
            return None
        named = [ids for one in mentions if (ids := one.of(ACTOR))]
        if not named and others and len(others[0][1]) == 1:
            named = self.sets(others[0][1][0].action, others[0][0])[ACTOR]
        ids = named[0] if named else frozenset()
        if not ids and _find(clause.words, self.words.back) is not None and self.memory.target:
            ids = frozenset({self.memory.target})
        only = [ident for ident in ids if self.where({ident})]
        return only[0] if len(only) == 1 else None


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
    return _Reader(fight, words, memory).read(line)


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
    among = tuple(option for option in fight.options if option.id in asked.among)
    if not among:
        return None
    reader = _Reader(replace(fight, options=among), words, memory)
    declared = reader.declared(line)
    clause = _Clause([one for one in _words_of(line) if one.word != _BREAK])
    if not asked.slot:
        picked = reader.picks(clause, [one.action for one in among])
        if len(picked) != 1:
            return None
        action = reader.actions[picked[0]]
        found = reader.fill(action, clause, reader.sets(action, clause))
    else:
        action = reader.actions[among[0].action]
        base = {action.id, action.instead_of}
        if any(one.action.id not in base for _, meant in declared for one in meant):
            return None
        kind, held = action.slots[asked.slot], frozenset(one.slots[asked.slot] for one in among)
        sets = reader.sets(action, clause)
        named = frozenset().union(*sets[kind]) & held if sets[kind] else held
        if sets[kind] and not named:
            return None
        if kind == ACTOR and sets[ZONE]:
            named = reader.standing(named, sets[ZONE]) or named
        named = reader.narrowed(named, clause, kind)
        if not named or named == held:
            return None
        found = reader.settled(action, [one for one in among if one.slots[asked.slot] in named])
    return replace(found, said=asked.said, rest=asked.rest, target=asked.target)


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
    action = reader.actions.get(reader.turned.get(action_id, (action_id,))[0])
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
