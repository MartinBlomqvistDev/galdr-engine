"""What can still be read from where a session stands; the walker forgets the rest.

``galdr.prove.reads`` finds what a game reads at all. Two sessions in the same
scene also go on alike when they differ in something that only a scene behind
them reads: whether the harbour's keeper has been asked is of no use in an
engine room nobody comes back from. ``Ahead`` follows every ``goto``, route,
exit and encounter from a scene, and goes on from the end of an evening into
the next one. It keeps what is read somewhere on the way, with what is read
everywhere: ``state.yaml``, a ``never`` and every file that is no scene and no
encounter. A proof that reads nothing which can still change has said what it
has to say.

What a scene sets anew every time it is entered is forgotten on the way there,
unless something reads it first. A journey that can begin again would otherwise
keep every question asked on it, since the scene that asked lies ahead once more.

Hit points and lasting conditions are kept the same way, but not past the
start of a fight: the walk lets everyone come out of it in some way of their
own (``galdr.prove.standing``), as far as something after it asks. Where
nothing ahead takes hit points or gives them, only which side they are on of
the numbers they are compared with is told apart. What a rest is reckoned from
beside them, such as the hit dice left, does outlast a fight.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace

from galdr.expr.evaluator import PURE
from galdr.expr.typecheck import TCall, TDerived, TExpr, TField, TVar, nodes_of
from galdr.pkg.compiler import CheckedPackage, all_effects
from galdr.pkg.evenings import next_starts
from galdr.pkg.expressions import Site
from galdr.pkg.schemas import effect_name, nested
from galdr.prove.reads import reads, variables_in
from galdr.prove.standing import EVERYWHERE, Standing, asks, minded, rests
from galdr.rules.rulesets import Ruleset
from galdr.rules.store import VISIT_PREFIX, WEIGHT_PREFIX

__all__ = ["Ahead", "Kept"]

_ENCOUNTERS = "encounters/"
_SPEAKER = ("speaker", "actor", "addressee")
# The effects that do the same whoever speaks, but for what their expressions read.
_NOBODYS = frozenset({"set", "add", "if", "for_each", "roll", "call", "goto", "start", "exit",
                      "line", "direct", "announce", "cue", "save", "apply", "remove"})


@dataclass(frozen=True)
class Kept:
    """What two sessions in the same place must have in common to go on alike.

    Attributes:
        scenes: The scenes that can still be played, so whose triggers can
            still run.
        variables: The flags and counters that can still be read as they are now.
        visited: The scenes ``visited()`` can still ask about.
        turns: ``scene.player_turns`` of the scene can still be read.
        hp: The player characters' hit points can still be read before a
            fight decides them anew.
        conditions: So can their conditions.
        exact: Something ahead takes or gives hit points before that, so each
            number of them counts.
        speaker: Something ahead can do something with who speaks, so a way
            out of a fight is not the same whoever's turn it was.
        rests: There is a rest or a new level ahead, before a fight or after
            it, so the most hit points they can have and the numbers they
            have left count.
    """

    scenes: frozenset[str]
    variables: frozenset[str]
    visited: frozenset[str]
    turns: bool
    hp: bool
    conditions: bool
    exact: bool
    speaker: bool
    rests: bool = False


class Ahead:
    """What lies ahead of each scene of a package, and of each encounter played in it.

    Attributes:
        standing: What the game reads of how the player characters are, with
            what is read after each way out of an encounter; None for nothing.
    """

    def __init__(self, checked: CheckedPackage, ruleset: Ruleset,
                 standing: Standing | None) -> None:
        self.checked, self.ruleset = checked, ruleset
        package = checked.package
        self.scenes, self.encounters = package.scenes, package.encounters or {}
        everywhere: set[str] = set()
        self._next: dict[str, set[str]] = {}
        self._hurts: set[str] = set()
        self._heals: set[str] = set()
        self._rests: set[str] = set()
        self._writes: dict[str, set[str]] = {}
        self._whose: set[str] = set()
        for place, effect in all_effects(package):
            leads = {effect.goto} if effect.goto is not None else set()
            if effect.start is not None:
                leads.add(f"{_ENCOUNTERS}{effect.start.encounter}")
            (self._next.setdefault(place, set()) if place else everywhere).update(leads)
            if effect.damage is not None:
                self._hurts.add(place)
            if effect.heal is not None:
                self._heals.add(place)
            # What an encounter calls while it is on is not walked; its ways out are below.
            if not place.startswith(_ENCOUNTERS) and rests([effect], ruleset):
                self._heals.add(place)
                self._rests.add(place)
            if effect_name(effect) not in _NOBODYS:
                self._whose.add(place)
            written = {*(effect.set or {}), *(effect.add or {})}
            if effect.keep_line is not None:
                written |= {name for name in (effect.keep_line.text, effect.keep_line.speaker)
                            if name is not None}
            self._writes.setdefault(place, set()).update(written)
        for ref, scene in self.scenes.items():
            leads = self._next.setdefault(ref, set())
            leads |= everywhere | set(scene.exits.values())
            if scene.route is not None:
                leads.add(scene.route.goto)
        for ref, starts in next_starts(package).items():
            self._next[ref] |= starts
        for ident, encounter in self.encounters.items():
            self._next.setdefault(f"{_ENCOUNTERS}{ident}", set()).update(
                way.goto for way in encounter.exits.values())
            if any(rests(nested(way.do), ruleset) for way in encounter.exits.values()):
                self._rests.add(f"{_ENCOUNTERS}{ident}")
        self._read, self._anew = self._reads_and_sets()
        self._minded = minded(checked)
        for site in checked.sites:
            if any(isinstance(node, TVar) and node.path in _SPEAKER
                   for node in nodes_of(site.checked.tree)):
                self._whose.add(_place(site))
        self._kept: dict[tuple[str, str], Kept] = {}
        self.standing = standing
        if standing is not None and self.encounters:
            exits = {f"{ident}/{name}": self._after(standing, ident, name)
                     for ident, encounter in self.encounters.items() for name in encounter.exits}
            self.standing = replace(standing, exits=exits, partial=any(
                one is not None and one.partial for one in exits.values()))

    def of(self, scene: str, encounter: str = "") -> Kept:
        """What is kept of a session.

        Args:
            scene: The scene the group stands in, as ``evening/scene``.
            encounter: The encounter that is on there; empty for none.
        """
        known = self._kept.get((scene, encounter))
        if known is None:
            known = self._kept[scene, encounter] = self._found(scene, encounter)
        return known

    def _found(self, scene: str, encounter: str) -> Kept:
        starts = [scene]
        if encounter:
            fight = f"{_ENCOUNTERS}{encounter}"
            starts = [fight]
            places = self._from([fight])
            # The group stays where it is when the scene an exit leads to does not let it in.
            if any(self.scenes[place].enter_when is not None
                   for place in self._next[fight] if place in self.scenes):
                places |= self._from([scene])
                starts.append(scene)
        else:
            places = self._from([scene])
        written = {name for place in (EVERYWHERE, *places) for name in self._writes.get(place, ())}
        checks = self.checked.checks
        found = reads(replace(
            self.checked,
            sites=[site for site in self.checked.sites if _place(site) in (EVERYWHERE, *places)],
            checks=replace(checks, sites=[
                site for site in checks.sites if _where(site) in (EVERYWHERE, scene, *places)
                and _can_change(site.checked.tree, written)])))
        hp = conditions = exact = self.standing is not None
        if encounter:
            # A proof about them is judged when no fight is on (``ProofEngine.breaks``).
            hp = conditions = hp and EVERYWHERE in self._minded
        elif self.standing is not None:
            hp, conditions, exact = self._asked(self.standing, scene)
        return Kept(
            scenes=frozenset(self.scenes.keys() & places),
            variables=frozenset(path for path in found.variables if self._matters(path, scene, starts)),
            visited=frozenset(found.visited),
            turns=scene in found.turns,
            hp=hp, conditions=conditions, exact=exact,
            speaker=bool(found.weights or found.addressee) or not self._whose.isdisjoint(
                (EVERYWHERE, *places)),
            rests=self.standing is not None and self.standing.hp and not self._rests.isdisjoint(
                (EVERYWHERE, *places)),
        )

    def _reads_and_sets(self) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
        """What each place reads, and what each scene always sets anew as it is entered.

        A scene sets a variable anew when its ``on_enter`` has a ``set`` for it
        that stands under no ``if``, and neither ``enter_when`` nor an effect up
        to that one reads it. What it was before is then of no use from there on.
        The ability weights, the visit counters, the counters that may not leave
        their bounds and the flags with a player's own words are never counted so.
        """
        read: dict[str, set[str]] = {}
        for site in [*self.checked.sites, *self.checked.checks.sites]:
            place = _where(site) if site in self.checked.checks.sites else _place(site)
            read.setdefault(place, set()).update(variables_in([site.checked.tree]))
        state = self.checked.package.state
        never = {f"counter.{name}" for name, counter in state.counters.items()
                 if counter.overflow == "error" or name.startswith((VISIT_PREFIX, WEIGHT_PREFIX))}
        never |= {f"flag.{name}" for name, flag in state.flags.items() if flag.player_text}
        anew: dict[str, set[str]] = {}
        for ref, scene in self.scenes.items():
            before = {name for site in self.checked.sites
                      if _place(site) == ref and site.path[0] == "enter_when"
                      for name in variables_in([site.checked.tree])}
            sets = anew.setdefault(ref, set())
            for index, effect in enumerate(scene.on_enter):
                before |= {name for site in self.checked.sites
                           if _place(site) == ref and site.path[:2] == ("on_enter", index)
                           for name in variables_in([site.checked.tree])}
                inside = list(nested([effect]))
                if any(one.start is not None for one in inside):
                    break  # the fight may read what is set after it as it was
                before |= {name for one in inside for name in one.add or {}}
                sets |= set(effect.set or {}) - before - never
        return read, anew

    def _matters(self, path: str, scene: str, starts: Iterable[str]) -> bool:
        """Whether what a variable is now can matter before a scene sets it anew.

        One that no scene sets anew always can, also when nothing but its bounds asks for it.
        """
        if not any(path in sets for sets in self._anew.values()) \
                or any(path in self._read.get(place, ()) for place in (EVERYWHERE, scene)):
            return True
        found: set[str] = set()
        left = list(starts)
        while left:
            place = left.pop()
            if place in found:
                continue
            found.add(place)
            if path in self._read.get(place, ()):
                return True
            left += [to for to in self._next[place] if path not in self._anew.get(to, ())]
        return False

    def _from(self, starts: Iterable[str], *, fights: bool = True) -> set[str]:
        """The places some places can lead to, those themselves included."""
        found: set[str] = set()
        left = list(starts)
        while left:
            place = left.pop()
            if place not in found and (fights or not place.startswith(_ENCOUNTERS)):
                found.add(place)
                left += self._next[place]
        return found

    def _asked(self, standing: Standing, scene: str, *also: str) -> tuple[bool, bool, bool]:
        """Whether hit points and conditions are read from a scene on, before a fight.

        Args:
            standing: What the game reads of them at all.
            scene: The scene.
            *also: What is read on the way there, as ``minded`` has it.

        Returns:
            Whether hit points are, whether conditions are, and whether each
            number of hit points counts.
        """
        places = {*also} | self._before(scene)
        read = [self._minded.get(place, (False, False)) for place in places]
        read += [asks(site.checked.tree) for site in self.checked.checks.sites
                 if _where(site) in places]
        hp = standing.loose or any(one for one, _ in read)
        # What keeps someone from being healed matters where the healing does.
        return hp, hp or any(one for _, one in read), \
            standing.loose or not (self._hurts | self._heals).isdisjoint(places)

    def _before(self, scene: str) -> set[str]:
        """The scenes that can come after one before a fight does, and what goes for them all."""
        return {EVERYWHERE} | self._from([scene], fights=False)

    def _after(self, standing: Standing, encounter: str, name: str) -> Standing | None:
        """What is read of how the player characters came out of an encounter by an exit."""
        target = self.encounters[encounter].exits[name].goto
        if self.scenes[target].enter_when is not None:
            return standing
        hp, conditions, _ = self._asked(standing, target, f"{_ENCOUNTERS}{encounter}/{name}")
        if not (hp or conditions):
            return None
        after, found = self._before(target), replace(standing, hp=hp)
        way = list(nested(self.encounters[encounter].exits[name].do))
        # A blow after the fight can fell someone the walk only tried unhurt.
        hurts = any(one.damage is not None for one in way) or not self._hurts.isdisjoint(after)
        heals = any(one.heal is not None for one in way) or not self._heals.isdisjoint(after)
        resting = rests(way, self.ruleset) or not self._rests.isdisjoint(after)
        return replace(found, partial=found.crowded(self.checked, self.ruleset) or (hp and (
            standing.loose or hurts or resting
            or (heals and max(standing.marks, default=0) > 0))))


def _can_change(tree: TExpr, written: AbstractSet[str]) -> bool:
    """Whether a proof can come to say something else, by the variables that can be written."""
    for node in nodes_of(tree):
        if isinstance(node, TVar):
            path = node.path
            if path in written or path.startswith(f"counter.{VISIT_PREFIX}") \
                    or not path.startswith(("flag.", "counter.", "party")):
                return True
        elif isinstance(node, TField | TDerived) or (
                isinstance(node, TCall) and node.func not in PURE):
            return True
    return False


def _place(site: Site) -> str:
    """The scene or the encounter whose file an expression stands in; ``EVERYWHERE`` for others."""
    file = site.file.removesuffix(".yaml")
    return file if file.startswith(_ENCOUNTERS) else \
        file.removeprefix("scenes/") if file.startswith("scenes/") else EVERYWHERE


def _where(site: Site) -> str:
    """The scene an expression of ``proofs.yaml`` must hold in; ``EVERYWHERE`` for a ``never``."""
    return str(site.path[1]) if site.path[0] == "at" else EVERYWHERE
