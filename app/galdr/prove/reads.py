"""What of a session a game's rules can read: the slice the walker tells states apart by.

Two sessions in the same scene go on in the same way when everything some
condition, choice of way or proof can read is the same. ``reads`` finds that
from the package's checked expressions:

- every condition (``when``, ``available_when``, ``enter_when``, ``if``,
  ``advantage_when``, a ``for_each``'s list, a counter band's ``when``) and
  every proof puts the variables it reads in the slice, and so do a roll's
  ``plus`` and the ``amount`` of a ``damage`` or a ``heal``;
- a ``set`` or ``add`` whose value is an expression puts what it reads in the
  slice when the variable it writes is there;
- a player text flag that a written line inserts is in the slice, since its
  words decide whether the line or its fallback is said;
- a counter whose value decides whether a turn can be played at all is in the
  slice (``Reads.strict``), and so is what decides whether an expression gives
  a value: a divisor compared with 0, the actor flag whose name is read, a
  flag nothing has set. A walk of one condition's own follows a little more
  (``reads``).

Everything else can differ between two sessions the walker counts as one:
what the narrator is told, a counter nobody reads, a device's charges. So can
hit points and the conditions someone has, unless something outside the fights
reads them (``galdr.prove.standing``): those of an encounter are gone before
its exit's effects run, and one that lasts does nothing to a roll. What the
ruleset lets a player character have or not (``actor.fields``) is told apart
only where something reads it, or where what a player spends of it changes the
odds that something reads (``Reads.fields``).

A counter that is only compared with fixed numbers and only ever goes up (or
is set to a fixed number) needs no telling apart above the highest of those
numbers, and one that only goes down none below the lowest. ``Bounds`` holds
that; the turns in the scene are bounded the same way. Without it a visit
counter would give a new state every turn, for ever.

A flag with a player's own words can hold anything. Where it is only compared
with written texts the walker says each of them and lines that are none of
them, which is every case there is; where it is read in any other way
(``Reads.free``) nothing the walk did not meet is called impossible.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from galdr.expr.typecheck import (
    BOOL,
    INT,
    TBinary,
    TCall,
    TConst,
    TDerived,
    TExpr,
    TField,
    TIf,
    TLocal,
    TQuant,
    TUnary,
    TVar,
    nodes_of,
    parts_of,
)
from galdr.pkg.compiler import CheckedPackage, CompiledPackage, all_effects
from galdr.pkg.expressions import Site
from galdr.pkg.schemas import RuleSpec
from galdr.prove.standing import called_outside, names_in
from galdr.rules.rulesets import Ruleset, fields_set, game_ruleset, spent_in
from galdr.rules.store import VISIT_PREFIX, WEIGHT_PREFIX

__all__ = ["TURNS", "Bounds", "Reads", "deciding", "reads", "unset_flags", "variables_in"]

TURNS = "scene.player_turns"
# Who acts is never nobody: the walker plays the player characters' lines.
_SOMEBODY = ("speaker", "actor")
_COMPARED = ("==", "!=", "<", "<=", ">", ">=")
# The last step of the path of every expression that is a condition or, like a
# roll's plus, a for_each's list and how much is lost or healed, decides what
# the effects after it do.
_DECIDES = ("when", "available_when", "enter_when", "if", "advantage_when", "disadvantage_when",
            "in", "plus", "amount")
_TACTICS = "content/tactics.yaml"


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
        strict: The counters a write to which can stop the turn: those that
            may not leave their bounds, and the visit counters that something
            writes without being sure to visit the place.
        speaker: Something reads who spoke or whom they talk to, so the seats
            are not alike.
        addressee: Something reads whom the line talks to.
        odds: Some condition reads ``check.odds_permille`` or ``check.band``.
        spends: What a player can spend in the game to roll with advantage,
            by its name in the ruleset's ``actor.fields``; empty when nobody
            ever has it, or when no roll waits for its player.
        fields: The player characters' yes or no fields that two sessions
            are told apart by.
        crystallizes: Some effect gives a player character new scores.
        constants: The numbers each variable is compared with.
        words: The texts a flag with a player's words is compared with.
        free: The flags with a player's words that something reads in any
            other way, so that no list of lines covers what a player can say.
    """

    variables: list[str] = field(default_factory=list)
    weights: list[str] = field(default_factory=list)
    bounds: dict[str, Bounds] = field(default_factory=dict)
    turns: list[str] = field(default_factory=list)
    visited: list[str] = field(default_factory=list)
    strict: list[str] = field(default_factory=list)
    speaker: bool = False
    addressee: bool = False
    odds: bool = False
    spends: str = ""
    fields: list[str] = field(default_factory=list)
    crystallizes: bool = False
    constants: dict[str, list[int]] = field(default_factory=dict)
    words: list[str] = field(default_factory=list)
    free: list[str] = field(default_factory=list)


def variables_in(trees: Iterable[TExpr]) -> set[str]:
    """The names some expressions read, such as ``counter.kod`` or ``speaker``."""
    return {node.path for tree in trees for node in nodes_of(tree) if isinstance(node, TVar)}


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
        for part in parts_of(tree):
            visit(part)

    for tree in trees:
        visit(tree)
    return {path: sorted(numbers) for path, numbers in compared.items()}, otherwise


def _players_words(trees: Iterable[TExpr], flags: set[str]) -> tuple[list[str], list[str]]:
    """The texts some flags are compared with, and those of them read in any other way."""
    words: set[str] = set()
    free: set[str] = set()

    def visit(tree: TExpr) -> None:
        if isinstance(tree, TBinary) and tree.op in ("==", "!="):
            for var, other in ((tree.left, tree.right), (tree.right, tree.left)):
                if isinstance(var, TVar) and var.path in flags and isinstance(other, TConst):
                    words.add(str(other.value))
                    return
        if isinstance(tree, TVar) and tree.path in flags:
            free.add(tree.path)
        for part in parts_of(tree):
            visit(part)

    for tree in trees:
        visit(tree)
    return sorted(words - {""}), sorted(free)


def unset_flags(package: CompiledPackage) -> set[str]:
    """The flags that start without a value."""
    return {f"flag.{name}" for name, flag in package.state.flags.items()
            if package.state.flag_start == "legacy_unset" and flag.type in ("bool", "enum")}


def deciding(tree: TExpr, unset: set[str]) -> list[TExpr]:
    """What decides whether an expression can be worked out at all.

    A field or a condition of nobody, a division by zero, a ``clamp`` whose
    limits have changed places and a flag nothing has set stop the turn, also
    where the value itself decides nothing.

    Args:
        tree: The expression.
        unset: The flags that start without a value.

    Returns:
        Its divisors compared with 0, whose fields and conditions it reads,
        the limits of its clamps and the flags among ``unset``; all of it when
        it also chooses what to work out. Empty when it always gives a value.
    """
    found: list[TExpr] = []
    chooses = False
    for node in nodes_of(tree):
        if isinstance(node, TBinary) and node.op in ("//", "%") and _number(node.right) is None:
            found.append(TBinary(type=BOOL, op="==", left=node.right,
                                 right=TConst(type=INT, value=0)))
        elif isinstance(node, TField | TDerived):
            if not (isinstance(node.obj, TVar) and node.obj.path in _SOMEBODY):
                found.append(node.obj)
        elif isinstance(node, TCall) and node.func == "clamp" \
                and any(_number(limit) is None for limit in node.args[1:]):
            found += node.args[1:]
        elif isinstance(node, TCall) and node.func == "has":
            # One a quantifier or a rule names, or the game by its id, is always somebody.
            found += [who for who in node.args[:1] if not (
                isinstance(who, TLocal) or (isinstance(who, TConst) and who.value is not None)
                or (isinstance(who, TVar) and who.path in _SOMEBODY))]
        elif isinstance(node, TVar) and node.path in unset:
            found.append(node)
        chooses = chooses or isinstance(node, TIf | TQuant) \
            or (isinstance(node, TBinary) and node.op in ("and", "or"))
    return [tree] if found and chooses else found


def _written_unvisited(package: CompiledPackage) -> list[str]:
    """The visit counters that something writes without being sure to visit the place.

    Such a write stops the turn as long as nobody has come there: what it did
    is told by the place's name, and the session does not have one yet.
    """
    return sorted({
        path for _, effect in all_effects(package)
        for path, value in [*(effect.set or {}).items(), *(effect.add or {}).items()]
        if path.startswith(f"counter.{VISIT_PREFIX}") and not (isinstance(value, int) and min(
            value, package.state.counters[path.removeprefix("counter.")].max) > 0)})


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
        visits = path.startswith(f"counter.{VISIT_PREFIX}")
        if visits:
            moves.add("up")  # each entry counts a visit, also past the counter's max
        low, high = constants[path][0] - 1, constants[path][-1] + 1
        if "down" not in moves and (visits or high < counter.max):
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
        names = names | variables_in(tree for _, tree in more)


def _turns_read_in(checked: CheckedPackage) -> list[str]:
    """The scenes whose own rules read the turns taken there; all, when a shared rule does."""
    scenes = checked.package.scenes
    files = {f"scenes/{ref}.yaml": ref for ref in scenes}
    sites = [site for site in [*checked.sites, *checked.checks.sites]
             if TURNS in variables_in([site.checked.tree])]
    if any(site.file not in files or site.path[-1] == "enter_when" for site in sites):
        return list(scenes)
    return [ref for file, ref in files.items() if any(site.file == file for site in sites)]


def _scores_differ(package: CompiledPackage) -> bool:
    """Whether two player characters start with different scores."""
    pcs = package.party.pcs.values() if package.party is not None else ()
    return len({tuple(sorted(pc.abilities.items())) for pc in pcs}) > 1


def _asked_in_rules(called: Iterable[RuleSpec], ruleset: Ruleset) -> set[str]:
    """The fields that decide in a scene's rules whether another of them is set."""
    return {name for rule in called for name in ruleset.info.actor.fields
            if ruleset.fields_in(rule.do) - {name} and names_in(rule, name)}


def reads(checked: CheckedPackage) -> Reads:
    """Find what a package's conditions, choices of way and proofs read.

    Args:
        checked: The package with its expressions and proofs.

    Returns:
        What two sessions must have in common to go on alike.
    """
    package = checked.package
    # A tactics table decides what is done in a fight, which the walk does not play.
    conditions = [site.checked.tree for site in checked.sites
                  if (site.path[-1] in _DECIDES or site.path[:-1][-1:] == ("legal_when",))
                  and site.file != _TACTICS]
    conditions += [site.checked.tree for site in checked.checks.sites]
    unset = unset_flags(package)
    conditions += [part for site in checked.sites if site.path[-1] not in _DECIDES
                   for part in deciding(site.checked.tree, unset)]
    effects = [effect for _, effect in all_effects(package)]
    said = [name for site in checked.sites
            if len(site.path) > 1 and site.path[-2] == "line" and site.checked.player_text
            for name in variables_in([site.checked.tree])]
    strict = [f"counter.{name}" for name, counter in package.state.counters.items()
              if counter.overflow == "error"]
    unvisited = _written_unvisited(package)
    conditions += [TBinary(type=BOOL, op="==", left=TVar(type=INT, path=path),
                           right=TConst(type=INT, value=0)) for path in unvisited]
    trees, names = _values_that_count(checked.sites, conditions,
                                      variables_in(conditions).union(said, strict))

    declared = [f"flag.{name}" for name in package.state.flags]
    declared += [f"counter.{name}" for name in package.state.counters]
    variables = [path for path in declared if path in names]
    kept_by = {effect.keep_line.speaker for effect in effects if effect.keep_line is not None}
    rolled = any(action.check is not None for place in (
        *(scene.actions for scene in package.scenes.values()),
        *(encounter.extra_actions or () for encounter in (package.encounters or {}).values()),
    ) for action in place)
    checks = rolled or any(effect.check is not None for effect in effects)
    crystallizes = any(effect.crystallize is not None for effect in effects)
    several = package.party is not None and len(package.party.pcs) > 1
    weights = [path for path in variables if path.startswith(f"counter.{WEIGHT_PREFIX}")]
    asked = [node.args[0] for tree in trees for node in nodes_of(tree)
             if isinstance(node, TCall) and node.func == "visited"]
    named = [arg.value for arg in asked if isinstance(arg, TConst)]
    bounds, constants = _bounds(package, trees, variables, TURNS in names)
    odds = bool({"check.odds_permille", "check.band"} & names)
    ruleset, announcer = game_ruleset(package), package.game.announcer
    spends = spent_in(package, ruleset) \
        if announcer is not None and announcer.confirm.mode != "none" else ""
    asked_for = {node.name for tree in trees for node in nodes_of(tree) if isinstance(node, TField)}
    asked_for |= _asked_in_rules(called_outside(package, ruleset), ruleset)
    moves = fields_set(package, ruleset) | {spends}
    fields = [name for name in ruleset.info.actor.fields if name in moves
              and (name in asked_for or (odds and name == spends))]
    words, free = _players_words(trees, {
        f"flag.{name}" for name, flag in package.state.flags.items() if flag.player_text})
    return Reads(
        variables=variables,
        weights=weights,
        bounds=bounds,
        turns=_turns_read_in(checked) if TURNS in names else [],
        visited=sorted(package.scenes if len(named) < len(asked) else {str(ref) for ref in named}),
        strict=[*strict, *unvisited],
        speaker=several and (
            bool({"speaker", "actor", "addressee", "current"} & names or weights
                 or kept_by & names or fields)
            or (checks and (crystallizes or _scores_differ(package)))),
        addressee="addressee" in names,
        odds=odds,
        spends=spends,
        fields=fields,
        crystallizes=(checks or bool(weights)) and crystallizes,
        constants=constants,
        words=words,
        free=free,
    )
