"""The state store: a package's declared variables behind one write gate.

Every flag and counter a package declares in ``state.yaml`` lives here, and
every write goes through ``StateStore.write``: a name that is not declared,
a value of the wrong type and a value outside the declared bounds raise a
``StoreError``, so ``pressure = 99`` or an undeclared flag can no longer go
through unnoticed (plan, section 4.4). The bounds of a counter are its
``min`` and ``max``, the bounds of a ``player_text`` flag its ``max_words``,
and an actor flag holds a player character's id or ``none``. ``write_hp``
is the gate for the one character's hit points, between 0 and their most.

The gate never clamps. An effect that may go past a bound, such as ``add``,
asks ``bounded`` first, which clamps or raises as the counter's
``overflow`` says, and then writes.

Where a value is kept. Until the ruleset becomes a package (step 6), the
store keeps a few names where today's state already keeps them, so the
frozen prompt and the goldens read the same values (decision 18):

- ``counter.vikt_<ability>``, an ability weight in tenths, in the
  character's weight accumulator, which holds today's floats (3 is 0.3);
- ``counter.besok_<location>``, a visit count, in the world's locations,
  under the counter's ``label`` as the place's name;
- ``flag.time_of_day`` as the world's time of day;
- every other true-or-false and enum flag in the session's narrative flags.

Every other variable, text and actor flags and every other counter, is
kept in the session's ``variables``, where format 1 keeps its two counters,
``counter.pressure`` and ``counter.lo_trust``, too.

Start values. ``start`` writes each counter's ``start`` and each flag's
``default``. With ``flag_start: legacy_unset`` a true-or-false or enum flag
starts unset instead, as a format 1 flag does: ``read`` gives ``UNSET`` for
it, and a condition that reads it does not hold.

Renderings. ``renderings`` gives what the narrator is told about the state:
the text for each flag's value and the first band of each counter whose
``when`` holds. Secret and hidden variables are left out. The composer reads
them once the prompt is composed from data (step 7).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from galdr.core.state import GameState
from galdr.pkg.schemas import Counter, Flag, PartyFile, StateFile

__all__ = [
    "TIME_FLAG",
    "UNSET",
    "VISIT_PREFIX",
    "WEIGHT_PREFIX",
    "WEIGHT_SCALE",
    "StateStore",
    "StoreError",
    "checked_hp",
]

# Counter prefixes kept where today's state keeps them: ability weights in
# tenths, and visits.
WEIGHT_PREFIX = "vikt_"
VISIT_PREFIX = "besok_"
# The weights are written in tenths: 3 is today's 0.3.
WEIGHT_SCALE = 10
# The flag that holds the world's time of day.
TIME_FLAG = "time_of_day"


class _Unset:
    """The value of a true-or-false or enum flag that nothing has set yet; one instance."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Any = _Unset()


class StoreError(Exception):
    """A write the gate refuses.

    Attributes:
        code: ``store.undeclared``, ``store.type`` or ``store.bounds``.
        name: The variable, such as ``counter.pressure``.
    """

    def __init__(self, code: str, name: str, message: str) -> None:
        super().__init__(f"{name}: {message}")
        self.code = code
        self.name = name


@dataclass(frozen=True)
class _Slot:
    """Where one variable is kept: how it is read and written on a session."""

    read: Callable[[GameState, str | None], Any]
    write: Callable[[GameState, Any, str | None], None]


def _flag_slot(name: str) -> _Slot:
    def read(state: GameState, actor: str | None) -> Any:
        return state.narrative_flags.flags.get(name, UNSET)

    def write(state: GameState, value: Any, actor: str | None) -> None:
        state.narrative_flags.set_flag(name, value)

    return _Slot(read, write)


def _variable_slot(path: str) -> _Slot:
    def read(state: GameState, actor: str | None) -> Any:
        return state.variables.get(path, UNSET)

    def write(state: GameState, value: Any, actor: str | None) -> None:
        state.variables[path] = value

    return _Slot(read, write)


def _time_slot() -> _Slot:
    def write(state: GameState, value: Any, actor: str | None) -> None:
        state.world.time_of_day = value

    return _Slot(lambda state, actor: state.world.time_of_day, write)


def _weight_slot(ability: str) -> _Slot:
    # A weight is the acting player character's: the one who spoke.
    def read(state: GameState, actor: str | None) -> int:
        return round(state.pc(actor).stat_accumulator.get(ability, 0.0) * WEIGHT_SCALE)

    def write(state: GameState, value: Any, actor: str | None) -> None:
        # Added as today's float, so the accumulator holds what format 1 adds;
        # nothing is written when nothing changes, as format 1 adds no key.
        change = value - read(state, actor)
        if change:
            accumulator = state.pc(actor).stat_accumulator
            accumulator[ability] = accumulator.get(ability, 0.0) + change / WEIGHT_SCALE

    return _Slot(read, write)


def _visit_slot(location: str, label: str) -> _Slot:
    def read(state: GameState, actor: str | None) -> int:
        place = state.world.locations.get(location)
        return place.visit_count if place is not None else 0

    def write(state: GameState, value: Any, actor: str | None) -> None:
        for _ in range(value - read(state, actor)):
            state.visit_location(location, label)

    return _Slot(read, write)


def checked_hp(value: Any, most: int) -> int:
    """Hit points an actor can have.

    Raises:
        StoreError: The value is not a whole number from 0 to ``most``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError("store.type", "actor.hp", f"takes a whole number, not {value!r}")
    if not 0 <= value <= most:
        raise StoreError("store.bounds", "actor.hp", f"{value} is outside 0 to {most}")
    return value


class StateStore:
    """The declared variables of one package; methods take the session they act on.

    Args:
        state: The package's ``state.yaml``.
        party: Its ``party.yaml``, if it has one; actor flags hold its ids.
        abilities: The ruleset's abilities, which a weight must name;
            ``galdr-classic``'s when None.

    Raises:
        StoreError: A weight names no ability (``store.undeclared``).
    """

    def __init__(self, state: StateFile, party: PartyFile | None = None,
                 abilities: Sequence[str] | None = None) -> None:
        if abilities is None:
            from galdr.rules.rulesets import CLASSIC, load_ruleset
            abilities = load_ruleset(CLASSIC).abilities
        self.declared = state
        self.actors: tuple[str, ...] = tuple(party.pcs) if party is not None else ()
        self._flags: dict[str, Flag] = {f"flag.{n}": f for n, f in state.flags.items()}
        self._counters: dict[str, Counter] = {f"counter.{n}": c for n, c in state.counters.items()}
        self._slots: dict[str, _Slot] = {}
        self._weights: set[str] = set()
        for name, flag in state.flags.items():
            path = f"flag.{name}"
            if name == TIME_FLAG and flag.type == "enum":
                self._slots[path] = _time_slot()
            elif flag.type in ("bool", "enum"):
                self._slots[path] = _flag_slot(name)
            else:
                self._slots[path] = _variable_slot(path)
        for name, counter in state.counters.items():
            path = f"counter.{name}"
            if name.startswith(WEIGHT_PREFIX):
                ability = name.removeprefix(WEIGHT_PREFIX)
                if ability not in abilities:
                    raise StoreError("store.undeclared", path, "names no ability of the ruleset")
                self._slots[path] = _weight_slot(ability)
                self._weights.add(path)
            elif name.startswith(VISIT_PREFIX):
                location = name.removeprefix(VISIT_PREFIX)
                self._slots[path] = _visit_slot(location, counter.label or "")
            else:
                self._slots[path] = _variable_slot(path)

    def names(self) -> list[str]:
        """Every declared variable, flags first, in declaration order."""
        return list(self._slots)

    def flag(self, name: str) -> Flag | None:
        """The declaration of a flag, such as ``flag.door``."""
        return self._flags.get(name)

    def counter(self, name: str) -> Counter | None:
        """The declaration of a counter, such as ``counter.pressure``."""
        return self._counters.get(name)

    def start(self, state: GameState, known: Collection[str] = ()) -> None:
        """Write every start value into a new session.

        A counter starts at its ``start``, a weight on every player
        character, and a flag at its ``default``, an
        actor flag at ``none``. Under ``flag_start: legacy_unset`` a
        true-or-false or enum flag stays unset.

        Args:
            state: The new session.
            known: The player characters who have played before and keep
                their weights.
        """
        for path, value, actor in self._starts([one for one in state.party if one not in known]):
            self.write(state, path, value, actor)

    def fill(self, state: GameState) -> None:
        """Give what the game has come to declare since a session was saved its start value."""
        for path, value, actor in self._starts(state.party):
            if self.read(state, path, actor) is UNSET:
                self.write(state, path, value, actor)

    def _starts(self, actors: Iterable[str]) -> Iterator[tuple[str, Any, str | None]]:
        """Every variable that has a start value, with it and with whose it is."""
        actors = list(actors)
        for path, counter in self._counters.items():
            # A weight is each player character's own.
            for actor in actors if path in self._weights else [None]:
                yield path, counter.start, actor
        unset = self.declared.flag_start == "legacy_unset"
        for path, flag in self._flags.items():
            if flag.type == "actor":
                yield path, None, None
            elif flag.type == "text" or not unset:
                yield path, flag.default, None

    def read(self, state: GameState, name: str, actor: str | None = None) -> Any:
        """The value of a declared variable, or ``UNSET`` for a flag nothing has set.

        Args:
            state: The session.
            name: The variable, such as ``flag.door``.
            actor: The acting player character, which a weight belongs to;
                None for a party of one.

        Returns:
            The value.

        Raises:
            StoreError: The name is not declared.
        """
        slot = self._slots.get(name)
        if slot is None:
            raise StoreError("store.undeclared", name, "is not declared in state.yaml")
        return slot.read(state, actor)

    def bounded(self, name: str, value: int) -> int:
        """A counter value after its ``overflow``: clamped, or refused.

        Args:
            name: The counter.
            value: The value an effect would write.

        Returns:
            The value to write.

        Raises:
            StoreError: The counter is not declared, or its ``overflow`` is
                ``error`` and the value is outside its bounds.
        """
        counter = self._counters.get(name)
        if counter is None:
            raise StoreError("store.undeclared", name, "is not a declared counter")
        if counter.min <= value <= counter.max:
            return value
        if counter.overflow == "error":
            raise StoreError("store.bounds", name, (
                f"{value} is outside {counter.min} to {counter.max}, and its overflow is error"
            ))
        return max(counter.min, min(counter.max, value))

    def write(self, state: GameState, name: str, value: Any, actor: str | None = None) -> None:
        """Write a value through the gate.

        Args:
            state: The session.
            name: The variable.
            value: The new value.

        Raises:
            StoreError: The name is not declared (``store.undeclared``), the
                value has the wrong type (``store.type``) or lies outside the
                declared bounds (``store.bounds``).
        """
        slot = self._slots.get(name)
        if slot is None:
            raise StoreError("store.undeclared", name, "is not declared in state.yaml")
        if name in self._counters:
            self._check_counter(name, value)
        else:
            self._check_flag(name, self._flags[name], value)
        slot.write(state, value, actor)

    def write_hp(self, state: GameState, value: int, actor: str | None = None) -> None:
        """Set a player character's hit points through the gate.

        Args:
            state: The session.
            value: The new hit points.
            actor: The player character; None for a party of one.

        Raises:
            StoreError: The value is not a whole number from 0 to the most.
        """
        character = state.pc(actor)
        character.hp = checked_hp(value, character.max_hp)

    def rendering(self, path: str, value: Any) -> str:
        """A flag's value in the words its declaration gives it; empty without any."""
        flag = self._flags[path]
        if flag.secret or not isinstance(flag.narrator, dict):
            return ""
        key = ("true" if value else "false") if isinstance(value, bool) else str(value)
        return flag.narrator.get(key, "")

    def renderings(self, state: GameState, holds: Callable[[str], bool]) -> list[str]:
        """What the narrator is told about the state, in declaration order.

        Args:
            state: The session.
            holds: Whether a band's ``when`` holds on the session.

        Returns:
            The text of each flag's value that has one, and the first band
            of each counter whose ``when`` holds, with their holes unfilled.
            Secret and hidden variables, and unset flags, give nothing.
        """
        texts: list[str] = []
        for path in self._flags:
            value = self.read(state, path)
            if value is not UNSET and (text := self.rendering(path, value)):
                texts.append(text)
        for counter in self._counters.values():
            if counter.secret or counter.narrator == "hidden":
                continue
            for band in counter.narrator.bands:
                if holds(band.when):
                    texts.append(band.text)
                    break
        return texts

    def _check_counter(self, name: str, value: Any) -> None:
        counter = self._counters[name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise StoreError("store.type", name, f"takes a whole number, not {value!r}")
        if not counter.min <= value <= counter.max:
            raise StoreError("store.bounds", name, (
                f"{value} is outside {counter.min} to {counter.max}"
            ))

    def _check_flag(self, name: str, flag: Flag, value: Any) -> None:
        if flag.type == "bool":
            ok = isinstance(value, bool)
            wanted = "true or false"
        elif flag.type == "enum":
            ok = isinstance(value, str) and value in flag.values
            wanted = f"one of {', '.join(flag.values)}"
        elif flag.type == "text":
            ok = isinstance(value, str)
            wanted = "text"
        else:
            ok = value is None or value in self.actors
            wanted = f"none or one of {', '.join(self.actors) or 'no player characters'}"
        if not ok:
            raise StoreError("store.type", name, f"takes {wanted}, not {value!r}")
        if flag.player_text and flag.max_words is not None:
            words = len(str(value).split())
            if words > flag.max_words:
                raise StoreError("store.bounds", name, (
                    f"keeps at most {flag.max_words} words, not {words}"
                ))
