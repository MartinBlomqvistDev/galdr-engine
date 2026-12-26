"""How a fight leaves the player characters, for a game whose scenes ask about it.

The walk plays no encounter, so it cannot know who is down or dead after one.
A game where nothing outside its fights reads ``hp`` or ``has()`` goes on in the
same way whoever fell, and there the walk leaves it out. In any other game each
way out of an encounter is taken once for every way the player characters can
stand after it: at each of the hit points a condition can tell apart, and with
each condition that lasts. Which of them happen is for random play to say, as
with the exits. A game whose options keep everyone alive is walked as if they
could die. In a game without fights, the hit points its scenes take and give are
followed as they are.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import combinations, product
from typing import Any

from galdr.core.state import GameState
from galdr.expr.typecheck import TBinary, TCall, TConst, TExpr, TField, nodes_of, parts_of
from galdr.pkg.compiler import CheckedPackage, CompiledPackage
from galdr.pkg.expressions import NUMBERS, Site
from galdr.pkg.schemas import Effect, RuleSpec, nested
from galdr.rules.rulesets import Ruleset

__all__ = ["EVERYWHERE", "Standing", "Stood", "asks", "called_outside", "minded", "names_in",
           "rests", "standing"]

# The most ways a party is taken to come out of a fight; a larger one is tried in fewer.
MOST_STANDINGS = 100
# What stands for the hooks of ``state.yaml``, which run in every scene.
EVERYWHERE = ""
_COMPARED = ("==", "!=", "<", "<=", ">", ">=")
# The parts of an encounter's file that are read outside the fight.
_OUTSIDE = ("exits",)
# Those that are read as an encounter begins: who is in it, where they stand and who is surprised.
_BEGINS = ("combatants", "surprised", "start_positions")
# The files whose expressions are read in a fight alone.
_FIGHTS = ("content/", "rules.yaml")

# How each player character came out of a fight: the hit points, and the conditions that last.
Stood = Mapping[str, tuple[int, tuple[str, ...]]]


def asks(tree: TExpr) -> tuple[bool, bool]:
    """Whether an expression reads someone's hit points, and someone's conditions."""
    nodes = list(nodes_of(tree))
    return (any(isinstance(node, TField) and node.name == "hp" for node in nodes),
            any(isinstance(node, TCall) and node.func == "has" for node in nodes))


def _outside(sites: Iterable[Site]) -> Iterator[Site]:
    """The expressions that are read outside the fights."""
    for site in sites:
        if not site.file.startswith(_FIGHTS) and (
                not site.file.startswith("encounters/")
                or site.path[0] in (*_OUTSIDE, *_BEGINS)):
            yield site


def minded(checked: CheckedPackage) -> dict[str, tuple[bool, bool]]:
    """Where a game asks how the player characters are, outside its fights.

    Returns:
        Whether hit points and whether conditions are read, by scene, by
        ``encounters/<id>/<exit>`` and for ``EVERYWHERE``. What is read as an
        encounter begins is taken to be read everywhere.
    """
    found: dict[str, tuple[bool, bool]] = {}
    for site in _outside(checked.sites):
        place = EVERYWHERE
        if site.file.startswith("scenes/"):
            place = site.file.removeprefix("scenes/").removesuffix(".yaml")
        elif site.file.startswith("encounters/") and site.path[0] in _OUTSIDE:
            place = f"{site.file.removesuffix('.yaml')}/{site.path[1]}"
        elif site.file != "state.yaml" and not site.file.startswith("encounters/"):
            continue
        hp, has = asks(site.checked.tree)
        before = found.get(place, (False, False))
        if hp or has:
            found[place] = (hp or before[0], has or before[1])
    return found


@dataclass(frozen=True)
class Standing:
    """What a game reads outside its fights of how the player characters are.

    Attributes:
        hp: Whether their hit points are read.
        marks: The numbers hit points are compared with, lowest first.
        conditions: The conditions that last and are asked about, or that
            keep someone from being healed where hit points are read.
        partial: Not every number of hit points that could matter is tried.
        loose: They are also read in another way than by comparing them with
            a number, so each number of them counts.
        exits: What is read of it after each way out of an encounter, by
            ``encounter/exit``, where that is known; None for nothing.
    """

    hp: bool
    marks: tuple[int, ...]
    conditions: tuple[str, ...]
    partial: bool
    loose: bool = False
    exits: Mapping[str, Standing | None] = field(default_factory=dict)

    def after(self, encounter: str, name: str) -> Standing | None:
        """What is read of it after an encounter has ended by an exit."""
        return self.exits.get(f"{encounter}/{name}", self)

    def crowded(self, checked: CheckedPackage, ruleset: Ruleset) -> bool:
        """Whether the party can stand in more ways after a fight than are tried."""
        party = checked.package.party
        above = max(self.marks, default=0) + 1
        return _number_of(self._options(ruleset, pc.hp_max or above, 0) for pc in (
            party.pcs.values() if party is not None else ())) > MOST_STANDINGS

    def told(self, state: GameState, *, hp: bool = True, exact: bool = True) -> list[Any]:
        """What tells two sessions apart by how the player characters are.

        Args:
            state: The session.
            hp: Their hit points are told apart, where they are read.
            exact: Each number of hit points counts; otherwise those that
                every comparison takes for the same are one.
        """
        return [part for pc in state.party.values() for part in (
            (pc.hp if exact else self._highest(pc.hp, pc.max_hp)) if self.hp and hp else None,
            tuple(name for name in self.conditions if name in pc.conditions))]

    def ways(self, ruleset: Ruleset, state: GameState) -> dict[str, Stood]:
        """Every way the player characters can stand after a fight, by its name."""
        each = {actor: self._options(ruleset, pc.max_hp, pc.hp)
                for actor, pc in state.party.items()}
        up = {actor: options[0] for actor, options in each.items()}
        found: Iterable[Stood]
        if _number_of(each.values()) <= MOST_STANDINGS:
            found = [dict(zip(each, one, strict=True)) for one in product(*each.values())]
        else:  # one of them alone, and all of them alike
            found = [up, *({**up, actor: option} for actor, options in each.items()
                           for option in options[1:]),
                     *({actor: options[min(index, len(options) - 1)]
                        for actor, options in each.items()}
                       for index in range(1, max(map(len, each.values()))))]
        return {self.name(ruleset, state, stood): stood for stood in found}

    def name(self, ruleset: Ruleset, state: GameState, stood: Stood) -> str:
        """What a way to stand is called; the same for those no condition tells apart."""
        said = []
        for actor, (hp, conditions) in stood.items():
            most = state.party[actor].max_hp
            asked = [name for name in self.conditions if name in conditions]
            said += [f"{actor} {name}" for name in asked]
            highest = self._highest(hp, most)
            if self.hp and highest != most and not _barred(ruleset, asked):
                said.append(f"{actor} at {highest} hit points")
        return " and ".join(said) or "everyone up"

    def put(self, state: GameState, stood: Stood) -> None:
        """Let the player characters stand so."""
        for actor, (hp, conditions) in stood.items():
            pc = state.party[actor]
            pc.hp = hp
            pc.conditions = [*(name for name in pc.conditions if name not in self.conditions),
                             *conditions]

    def _options(self, ruleset: Ruleset, most: int, now: int,
                 ) -> list[tuple[int, tuple[str, ...]]]:
        """How one of them can stand, the one who is up first."""
        points = sorted({self._highest(hp, most) for hp in range(most + 1)}, reverse=True) \
            if self.hp else [now]
        lasting = [held for number in range(len(self.conditions) + 1)
                   for held in combinations(self.conditions, number)]
        # Nobody has hit points with a condition that keeps them from getting any.
        return [(0 if self.hp and _barred(ruleset, held) else hp, held)
                for held in lasting
                for hp in (points[:1] if _barred(ruleset, held) else points)]

    def _highest(self, hp: int, most: int) -> int:
        """The highest of the hit points that every condition takes for the same."""
        after = [mark for mark in self.marks if mark > hp]
        return hp if hp in self.marks else min(after[0] - 1 if after else most, most)


def _barred(ruleset: Ruleset, conditions: Iterable[str]) -> bool:
    return any(ruleset.conditions[name].bars_healing for name in conditions)


def _number_of(each: Iterable[list[Any]]) -> int:
    number = 1
    for options in each:
        number *= len(options)
    return number


def _marks(trees: Iterable[TExpr]) -> tuple[set[int], bool]:
    """The numbers hit points are compared with, and whether they are read in any other way."""
    marks: set[int] = set()
    otherwise = False

    def visit(tree: TExpr) -> None:
        nonlocal otherwise
        if isinstance(tree, TBinary) and tree.op in _COMPARED:
            for one, other in ((tree.left, tree.right), (tree.right, tree.left)):
                if isinstance(one, TField) and one.name == "hp" and isinstance(other, TConst) \
                        and isinstance(other.value, int):
                    marks.add(other.value)
                    return
        otherwise = otherwise or (isinstance(tree, TField) and tree.name == "hp")
        for part in parts_of(tree):
            visit(part)

    for tree in trees:
        visit(tree)
    return marks, otherwise


def effects_outside(package: CompiledPackage) -> list[Effect]:
    """Every effect outside the fights: those of the hooks, the scenes and the ways out of a fight."""
    hooks = package.state.hooks
    listed = [hooks.on_session_start, hooks.on_scene_enter, hooks.after_turn]
    for scene in package.scenes.values():
        listed += [scene.on_enter, *(trigger.do for trigger in scene.triggers),
                   *(one for action in scene.actions
                     for one in (action.do, *action.outcomes.values()))]
    for encounter in (package.encounters or {}).values():
        listed += [way.do for way in encounter.exits.values()]
    return [effect for one in listed for effect in nested(one)]


def _moves(package: CompiledPackage) -> tuple[bool, bool]:
    """Whether anything outside the fights takes hit points, and whether anything gives them."""
    effects = effects_outside(package)
    return (any(effect.damage is not None for effect in effects),
            any(effect.heal is not None for effect in effects))


def rests(effects: Iterable[Effect], ruleset: Ruleset) -> bool:
    """Whether any effect raises a level, or calls a rule that sets hit points or a number.

    How it goes is then decided by more than the hit points someone has: the
    most they can have, and the numbers they have left to spend.
    """
    effects = list(effects)
    return any(effect.level_up is not None for effect in effects) or any(
        effect.spend is not None or effect.restore is not None or any(
            target.endswith(".hp") or f".{NUMBERS}" in target for target in effect.set or ())
        for rule in _called(effects, ruleset) for effect in nested(rule.do))


def called_outside(package: CompiledPackage, ruleset: Ruleset) -> list[RuleSpec]:
    """Every rule that is called outside the fights, and those it calls."""
    return _called(effects_outside(package), ruleset)


def _called(effects: Iterable[Effect], ruleset: Ruleset) -> list[RuleSpec]:
    """The rules some effects call, and those they call."""
    found: dict[str, RuleSpec] = {}
    left = list(effects)
    while left:
        call = left.pop().call
        if call is not None and call.rule not in found:
            found[call.rule] = ruleset.rules[call.rule]
            left += nested(found[call.rule].do)
    return list(found.values())


def names_in(rule: RuleSpec, *names: str) -> bool:
    """Whether a rule may read any of some names; one that writes one counts too."""
    written = rule.model_dump_json(exclude_none=True)
    return any(name in written for name in names)


def standing(checked: CheckedPackage, ruleset: Ruleset,
             fields: Iterable[str] = ()) -> Standing | None:
    """What a game reads outside its fights of how the player characters are.

    A rule that a scene calls is no expression of the package. One that may
    ask how someone is counts as reading all of it when it sets a field that
    is read.

    Args:
        checked: The package with its expressions and proofs.
        ruleset: The ruleset it is played by.
        fields: The fields of the player characters that are read.

    Returns:
        None when it reads nothing of it, or has nothing it follows that
        changes it.
    """
    package = checked.package
    trees = [site.checked.tree for site in (*_outside(checked.sites), *checked.checks.sites)]
    read = [asks(tree) for tree in trees]
    asking = any(ruleset.fields_in(rule.do).intersection(fields)
                 and names_in(rule, "hp", "has", "mod", "numbers")
                 for rule in called_outside(package, ruleset))
    hp, has = (asking or any(one) for one in (
        [one for one, _ in read], [one for _, one in read]))
    hurts, heals = _moves(package)
    resting = rests(effects_outside(package), ruleset)
    heals |= resting
    # Outside the fights hit points change, but nobody gets or loses a condition.
    if not (hp or has) or not (package.encounters or (hp and (hurts or heals))):
        return None
    marks, otherwise = _marks(trees)
    marks |= {0} if hp else set()
    found = Standing(
        hp=hp, marks=tuple(sorted(marks)),
        conditions=tuple(name for name, one in ruleset.conditions.items()
                         if one.lasting and (has or (hp and heals and one.bars_healing))),
        # A blow in a scene can fell someone the walk only tried unhurt.
        partial=hp and bool(package.encounters) and (
            asking or otherwise or hurts or resting or (heals and max(marks) > 0)),
        loose=asking or otherwise)
    if not package.encounters:
        return found
    return replace(found, partial=found.partial or found.crowded(checked, ruleset))
