"""What of a session a game's rules can read: the slice the walker tells states apart by.

Two sessions in the same scene go on in the same way when everything some
condition, choice of way or proof can read is the same. ``reads`` finds that
from the package's checked expressions:

- every condition (``when``, ``available_when``, ``enter_when``, ``if``,
  ``advantage_when``, a ``for_each``'s list, a counter band's ``when``) and
  every proof puts the variables it reads in the slice, and so does a roll's
  ``plus``;
- a ``set`` or ``add`` whose value is an expression puts what it reads in the
  slice when the variable it writes is there;
- a player text flag that a written line inserts is in the slice, since its
  words decide whether the line or its fallback is said;
- a counter whose ``overflow`` is ``error`` is in the slice, since its value
  decides whether a turn can be played at all.

Everything else can differ between two sessions the walker counts as one:
what the narrator is told, a counter nobody reads, hit points.

A counter that is only compared with fixed numbers and only ever goes up (or
is set to a fixed number) needs no telling apart above the highest of those
numbers, and one that only goes down none below the lowest. ``Bounds`` holds
that; the turns in the scene are bounded the same way. Without it a visit
counter would give a new state every turn, for ever.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from galdr.expr.typecheck import TBinary, TCall, TConst, TExpr, TUnary, TVar
from galdr.pkg.compiler import CheckedPackage, CompiledPackage
from galdr.pkg.expressions import Site
from galdr.pkg.schemas import Effect, nested
from galdr.rules.store import VISIT_PREFIX, WEIGHT_PREFIX

__all__ = ["TURNS", "Bounds", "Reads", "all_effects", "reads"]

TURNS = "scene.player_turns"
_COMPARED = ("==", "!=", "<", "<=", ">", ">=")
# The last step of the path of every expression that is a condition or, like a
# roll's plus and a for_each's list, decides what the effects after it do.
_DECIDES = ("when", "available_when", "enter_when", "if", "advantage_when", "disadvantage_when",
            "in", "plus")


@dataclass(frozen=True)
class Bounds:
    """The values of a counter the walker tells apart; None is no bound."""

    low: int | None = None
    high: int | None = None

    def of(self, value: int) -> int:
        """The value the walker counts a value as."""
        if self.low is not None and value < self.low:
            return self.low
        if self.high is not None and value > self.high:
            return self.high
        return value


@dataclass
class Reads:
    """What a game's conditions, choices and proofs read.

    Attributes:
        variables: The flags and counters, in ``state.yaml``'s order.
        weights: The ability weights among them, which are each player
            character's own.
        bounds: The counters and ``scene.player_turns`` that need no telling
            apart past a value.
        turns: The scenes where ``scene.player_turns`` is read.
        visited: The scenes ``visited()`` asks about.
        speaker: Something reads who spoke, so the seats are not alike.
        addressee: Something reads whom the line talks to.
        odds: Some condition reads ``check.odds_permille`` or ``check.band``.
        crystallizes: Some effect gives a player character new scores.
        constants: The numbers each variable is compared with.
    """

    variables: list[str] = field(default_factory=list)
    weights: list[str] = field(default_factory=list)
    bounds: dict[str, Bounds] = field(default_factory=dict)
    turns: list[str] = field(default_factory=list)
    visited: list[str] = field(default_factory=list)
    speaker: bool = False
    addressee: bool = False
    odds: bool = False
    crystallizes: bool = False
    constants: dict[str, list[int]] = field(default_factory=dict)


def all_effects(package: CompiledPackage) -> Iterator[tuple[str, Effect]]:
    """Every effect of a package with its scene, nested ones included.

    Yields:
        The scene, as ``evening/scene``, or empty for the hooks of
        ``state.yaml``, and the effect.
    """
    hooks = package.state.hooks
    for listed in (hooks.on_session_start, hooks.on_scene_enter, hooks.after_turn):
        for effect in nested(listed):
            yield "", effect
    for ref, scene in package.scenes.items():
        actions = [listed for action in scene.actions
                   for listed in (action.do, *action.outcomes.values())]
        for listed in (scene.on_enter, *actions, *(trigger.do for trigger in scene.triggers)):
            for effect in nested(listed):
                yield ref, effect


def _nodes(tree: TExpr) -> Iterator[TExpr]:
    """Every node of a typed tree, the tree itself first."""
    yield tree
    for name in type(tree).model_fields:
        value = getattr(tree, name)
        for part in value if isinstance(value, tuple) else (value,):
            if hasattr(part, "node"):
                yield from _nodes(part)


def _names(trees: Iterable[TExpr]) -> set[str]:
    return {node.path for tree in trees for node in _nodes(tree) if isinstance(node, TVar)}


def _number(tree: TExpr) -> int | None:
    """A whole number written as such, or None."""
    if isinstance(tree, TUnary) and tree.op == "-":
        inner = _number(tree.operand)
        return None if inner is None else -inner
    if isinstance(tree, TConst) and isinstance(tree.value, int) \
            and not isinstance(tree.value, bool):
        return tree.value
    return None


def _constants(trees: Iterable[TExpr]) -> tuple[dict[str, list[int]], set[str]]:
    """The numbers each variable is compared with, and the variables read in any other way."""
    compared: dict[str, set[int]] = {}
    otherwise: set[str] = set()

    def visit(tree: TExpr) -> None:
        if isinstance(tree, TBinary) and tree.op in _COMPARED:
            for var, other in ((tree.left, tree.right), (tree.right, tree.left)):
                number = _number(other)
                if isinstance(var, TVar) and number is not None:
                    compared.setdefault(var.path, set()).add(number)
                    return
        if isinstance(tree, TVar):
            otherwise.add(tree.path)
        for name in type(tree).model_fields:
            value = getattr(tree, name)
            for part in value if isinstance(value, tuple) else (value,):
                if hasattr(part, "node"):
                    visit(part)

    for tree in trees:
        visit(tree)
    return {path: sorted(numbers) for path, numbers in compared.items()}, otherwise


def _directions(package: CompiledPackage) -> dict[str, set[str]]:
    """Which ways each counter moves by ``add`` or by an expression: ``up``, ``down``.

    A ``set`` to a fixed number moves a counter to the same value from
    everywhere, so it is no direction.
    """
    ways: dict[str, set[str]] = {}
    for _, effect in all_effects(package):
        for path, amount in (effect.add or {}).items():
            if isinstance(amount, str):
                ways.setdefault(path, set()).update(("up", "down"))
            elif amount:
                ways.setdefault(path, set()).add("up" if amount > 0 else "down")
        for path, value in (effect.set or {}).items():
            if path.startswith("counter.") and isinstance(value, str):
                ways.setdefault(path, set()).update(("up", "down"))
    return ways


def _bounds(package: CompiledPackage, trees: list[TExpr], variables: Iterable[str],
            turns: bool) -> tuple[dict[str, Bounds], dict[str, list[int]]]:
    constants, otherwise = _constants(trees)
    ways = _directions(package)
    bounds: dict[str, Bounds] = {}
    for path in variables:
        counter = package.state.counters.get(path.removeprefix("counter."))
        if counter is None or path in otherwise or path not in constants \
                or counter.overflow == "error":
            continue
        moves = set(ways.get(path, ()))
        if path.startswith(f"counter.{VISIT_PREFIX}"):
            moves.add("up")  # each entry counts a visit
        low, high = constants[path][0] - 1, constants[path][-1] + 1
        if "down" not in moves and high < counter.max:
            bounds[path] = Bounds(high=high)
        elif "up" not in moves and low > counter.min:
            bounds[path] = Bounds(low=low)
    if turns and TURNS not in otherwise:
        bounds[TURNS] = Bounds(high=constants[TURNS][-1] + 1)
    return bounds, constants


def _values_that_count(sites: list[Site], conditions: list[TExpr], names: set[str],
                       ) -> tuple[list[TExpr], set[str]]:
    """The conditions with every assignment whose value reaches one, and what they all read."""
    assigned = [(str(site.path[-1]), site.checked.tree) for site in sites
                if len(site.path) > 1 and site.path[-2] in ("set", "add")]
    trees = list(conditions)
    while True:
        more = [(target, tree) for target, tree in assigned if target in names]
        if not more:
            return trees, names
        assigned = [pair for pair in assigned if pair not in more]
        trees += [tree for _, tree in more]
        names = names | _names(tree for _, tree in more)


def _turns_read_in(checked: CheckedPackage) -> list[str]:
    """The scenes whose own rules read the turns taken there; all, when a shared rule does."""
    scenes = checked.package.scenes
    files = {f"scenes/{ref}.yaml": ref for ref in scenes}
    sites = [site for site in [*checked.sites, *checked.checks.sites]
             if TURNS in _names([site.checked.tree])]
    if any(site.file not in files or site.path[-1] == "enter_when" for site in sites):
        return list(scenes)
    return [ref for file, ref in files.items() if any(site.file == file for site in sites)]


def _scores_differ(package: CompiledPackage) -> bool:
    """Whether two player characters start with different scores."""
    pcs = package.party.pcs.values() if package.party is not None else ()
    return len({tuple(sorted(pc.abilities.items())) for pc in pcs}) > 1


def reads(checked: CheckedPackage) -> Reads:
    """Find what a package's conditions, choices of way and proofs read.

    Args:
        checked: The package with its expressions and proofs.

    Returns:
        What two sessions must have in common to go on alike.
    """
    package = checked.package
    conditions = [site.checked.tree for site in checked.sites if site.path[-1] in _DECIDES]
    conditions += [site.checked.tree for site in checked.checks.sites]
    effects = [effect for _, effect in all_effects(package)]
    said = [name for site in checked.sites
            if len(site.path) > 1 and site.path[-2] == "line" and site.checked.player_text
            for name in _names([site.checked.tree])]
    strict = [f"counter.{name}" for name, counter in package.state.counters.items()
              if counter.overflow == "error"]
    trees, names = _values_that_count(checked.sites, conditions,
                                      _names(conditions).union(said, strict))

    declared = [f"flag.{name}" for name in package.state.flags]
    declared += [f"counter.{name}" for name in package.state.counters]
    variables = [path for path in declared if path in names]
    kept_by = {effect.keep_line.speaker for effect in effects if effect.keep_line is not None}
    rolled = any(action.check is not None
                 for scene in package.scenes.values() for action in scene.actions)
    checks = rolled or any(effect.check is not None for effect in effects)
    crystallizes = any(effect.crystallize is not None for effect in effects)
    several = package.party is not None and len(package.party.pcs) > 1
    weights = [path for path in variables if path.startswith(f"counter.{WEIGHT_PREFIX}")]
    asked = [node.args[0] for tree in trees for node in _nodes(tree)
             if isinstance(node, TCall) and node.func == "visited"]
    named = [arg.value for arg in asked if isinstance(arg, TConst)]
    bounds, constants = _bounds(package, trees, variables, TURNS in names)
    return Reads(
        variables=variables,
        weights=weights,
        bounds=bounds,
        turns=_turns_read_in(checked),
        visited=sorted(package.scenes if len(named) < len(asked) else {str(ref) for ref in named}),
        speaker=several and (
            bool({"speaker", "actor"} & names or weights or kept_by & names)
            or (checks and (crystallizes or _scores_differ(package)))),
        addressee="addressee" in names,
        odds=bool({"check.odds_permille", "check.band"} & names),
        crystallizes=checks and crystallizes,
        constants=constants,
    )
