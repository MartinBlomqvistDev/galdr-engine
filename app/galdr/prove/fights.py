"""An encounter as the exhaustive walk goes through it: put up, and not played.

Who hits whom depends on dice the walk does not follow, so it takes every exit
of the mode as possible. What a game itself adds to an encounter reaches out
of the fight, into flags and counters, and that it follows:

- the ``clock`` runs as the encounter begins and again for each round until
  ``max_rounds``, and the way on to the next round is one of the ways to go;
- each of the ``extra_actions`` can be taken, with every tier of its check, as
  often as its cost leaves room for: each player character has the parts of
  one turn a round;
- an ``exit`` effect ends the encounter there, and an exit that only such an
  effect names is not taken as possible without it.

A condition can read the fight too, such as where someone stands. What the
walk cannot know may then be either way (``settled``), so an action is on
offer unless something the walk knows forbids it, and an ``if`` goes both
ways, each noted as ``supposing`` what it takes for so. One that only says
something, either way, is no fork. An encounter with neither a clock nor
actions of its own has no rounds here, only its exits.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from galdr.core.state import GameState
from galdr.expr import ExprError
from galdr.expr.evaluator import evaluate
from galdr.expr.typecheck import (
    BOOL,
    TBinary,
    TCall,
    TDerived,
    TExpr,
    TField,
    TUnary,
    TVar,
    nodes_of,
)
from galdr.pkg.expressions import (
    GAME_EFFECTS,
    MODE,
    PLAYED,
    PLAYED_IN_MODE,
    ROUND,
    TURN,
    Param,
)
from galdr.pkg.schemas import Effect, EncounterAction, effect_name, nested
from galdr.rules.checks import CheckResult
from galdr.rules.context import Frame, RuleBook
from galdr.rules.effects import outcome_effects
from galdr.story import runner

if TYPE_CHECKING:
    from galdr.prove.table import ChosenContext

__all__ = ["FOUGHT", "SUPPOSED", "begin", "follows", "own_action", "settled", "take", "told_apart", "ways"]

# What the ids of a round and of an encounter's own action begin with; no
# exit's id holds a slash.
FOUGHT = "encounters/"
# What the walk notes on a turn where it went both ways on something in the fight.
SUPPOSED = "supposing "
# What a condition can read that the walk knows during an encounter.
_KNOWN = ("flag", "counter", "scene", "memory", "ruleset", "encounter")
_KNOWN_NAMES = ("mode.round", "mode.active", "current")


def follows(book: RuleBook, ident: str) -> bool:
    """Whether the walk goes through an encounter round by round."""
    encounter = book.encounter(ident)
    return encounter.clock is not None or bool(encounter.extra_actions)


def own_action(name: str) -> tuple[str, str] | None:
    """The encounter, as ``encounters/<id>``, and the action an id names; None for any other."""
    place, _, action = name.rpartition("/")
    return (place, action) if place.startswith(FOUGHT) else None


def begin(ctx: ChosenContext, ident: str) -> None:
    """Put an encounter up, and let its first round begin."""
    runner.stand(ctx, ident)
    if follows(ctx.book, ident):
        _new_round(ctx)


def ways(ctx: ChosenContext) -> list[str]:
    """What can come next in the encounter that is put up.

    Returns:
        The encounter's own actions, as ``encounters/<id>/<action>``, the
        next round, as ``encounters/<id>``, and the exits by their names.
    """
    fight = ctx.state.mode
    assert fight is not None
    encounter, place = ctx.book.encounter(fight.id), f"{FOUGHT}{fight.id}"
    if not follows(ctx.book, fight.id):
        return list(encounter.exits)
    last = fight.round == encounter.max_rounds
    own = [f"{place}/{action.id}" for action in ctx.book.extra_actions[fight.id]
           if _possible(ctx, action)]
    leads = {name for name in encounter.exits if _leads(ctx, encounter.mode, name)}
    if last:
        leads.add(runner.TIMEOUT)
    return [*own, *([] if last else [place]),
            *(name for name in encounter.exits if name in leads)]


def take(ctx: ChosenContext, name: str) -> CheckResult | None:
    """Go one of the ways ``ways`` gives.

    Returns:
        The check of an encounter's own action; None for any other way.
    """
    fight = ctx.state.mode
    assert fight is not None
    if not name.startswith(FOUGHT):
        runner.leave(ctx, name)
        return None
    if name == f"{FOUGHT}{fight.id}":
        fight.round += 1
        _new_round(ctx)
        return None
    action = next(one for one in ctx.book.extra_actions[fight.id]
                  if name == f"{FOUGHT}{fight.id}/{one.id}")
    _pay(ctx, action)
    frame, dice = _aimed(ctx, action), None
    effects = action.do
    if action.check is not None:
        # Every tier is taken as possible, so advantage only the fight knows of is left out.
        dice = ctx.check(action.check.model_copy(update={
            key: None for key in ("advantage_when", "disadvantage_when")
            if settled(ctx, getattr(action.check, key), frame) is None}), frame)
        effects = outcome_effects(action.outcomes, dice.tier, dice.success)
    _follow(ctx, effects, frame)
    runner.left_by_exit(ctx)
    return dice


def told_apart(book: RuleBook, state: GameState) -> tuple[Any, ...]:
    """What tells two sessions in the same encounter apart, beside flags and counters."""
    fight = state.mode
    assert fight is not None
    if not follows(book, fight.id):
        return ()
    return (fight.round, *(tuple(sorted(fight.combatants[actor].budget.items()))
                           for actor in state.party))


def _new_round(ctx: ChosenContext) -> None:
    """Give every player character a turn's parts, and run the clock."""
    fight = ctx.state.mode
    assert fight is not None
    for actor in ctx.state.party:
        fight.combatants[actor].budget = dict(ctx.book.ruleset.info.actor.budget)
    clock = ctx.book.encounter(fight.id).clock
    if clock is not None:
        _follow(ctx, clock.on_round_start, Frame(ROUND))
        runner.left_by_exit(ctx)


def _possible(ctx: ChosenContext, action: EncounterAction) -> bool:
    """Whether nothing the walk knows forbids an encounter's own action."""
    ctx.current = ctx.speaker
    frame = _aimed(ctx, action)
    return settled(ctx, action.available_when, Frame(TURN)) is not False \
        and all(settled(ctx, source, frame) is not False
                for source in action.legal_when.values()) \
        and bool(_payers(ctx, action))


def _aimed(ctx: ChosenContext, action: EncounterAction) -> Frame:
    """A frame where an action's slots have names and no value: what they hold is the fight's."""
    ctx.current = ctx.speaker
    frame = Frame(TURN)
    for name, slot in action.slots.items():
        over = ctx.book.expression(slot.from_, frame, None)
        frame = frame.bind(Param(name, ctx.book.item_decl(over)), None)
    return frame


def _payers(ctx: ChosenContext, action: EncounterAction) -> list[str]:
    """The player characters who have an action's cost left, one of those alike.

    When no rule tells them apart, the walk lets one of them speak for all.
    """
    fight = ctx.state.mode
    assert fight is not None
    given = _given_back(ctx.book, fight.id)
    cost = {part: number for part, number in action.cost.items() if part not in given}
    actors = [ctx.speaker] if ctx.apart and ctx.speaker is not None else list(ctx.state.party)
    left: dict[tuple[tuple[str, int], ...], str] = {}
    for actor in actors:
        budget = fight.combatants[actor].budget
        if all(budget.get(part, 0) >= number for part, number in cost.items()):
            left.setdefault(tuple(sorted(budget.items())), actor)
    return list(left.values())


def _pay(ctx: ChosenContext, action: EncounterAction) -> None:
    """Take an action's cost from someone who has it, in every way that differs."""
    fight, payers = ctx.state.mode, _payers(ctx, action)
    assert fight is not None and ctx.chooser is not None
    picked = ctx.chooser.pick("who acts", payers) if len(payers) > 1 else 0
    budget = fight.combatants[payers[picked or 0]].budget
    given = _given_back(ctx.book, fight.id)
    for part, number in action.cost.items():
        if part not in given:
            budget[part] -= number


def _given_back(book: RuleBook, ident: str) -> set[str]:
    """The parts of a turn that something done in an encounter can give back.

    The walk plays none of what is done, so it does not count these.
    """
    encounter, rules = book.encounter(ident), book.ruleset.rules
    left: list[Effect] = [
        *(one for action in book.ruleset.actions.values() for one in action.do),
        *(one for item in book.items.values() for action in item.actions for one in action.do),
        *(one for action in encounter.extra_actions or () for one in action.effects),
        *(encounter.clock.on_round_start if encounter.clock is not None else ()),
    ]
    given: set[str] = set()
    called: set[str] = set()
    while left:
        for effect in nested([left.pop()]):
            if effect.restore is not None:
                given |= {effect.restore.resource} if effect.restore.resource is not None \
                    else set(book.ruleset.info.actor.budget)
            if effect.call is not None and effect.call.rule not in called:
                called.add(effect.call.rule)
                left += rules[effect.call.rule].do
    return given


def _follow(ctx: ChosenContext, effects: Iterable[Effect], frame: Frame) -> None:
    """Run what some effects do to the game, and leave out what they do in the fight."""
    for effect in effects:
        name = effect_name(effect)
        if effect.if_ is not None:
            holds = settled(ctx, effect.if_, frame)
            branches = [effect.then or [], effect.else_ or []]
            if holds is None and not any(
                    one.set is not None or one.add is not None or one.exit is not None
                    for one in nested([*branches[0], *branches[1]])):
                for said in branches:
                    _follow(ctx, said, frame)
                continue
            if holds is None:
                assert ctx.chooser is not None
                holds = ctx.chooser.pick(effect.if_, [
                    f"{SUPPOSED}{effect.if_}", f"{SUPPOSED}not ({effect.if_})"]) == 0
            _follow(ctx, branches[0 if holds else 1], frame)
        elif effect.roll is not None:
            frame = frame.bind(effect.roll.name, None)
        elif name in GAME_EFFECTS:
            ctx.apply([effect], frame)


def _leads(ctx: ChosenContext, mode: str, name: str) -> bool:
    """Whether a way in the mode can lead to an exit in the round that is on."""
    return any(way.exit == name and (way.when is None
                                     or settled(ctx, way.when, Frame(MODE)) is not False)
               for state in ctx.book.ruleset.modes[mode].states.values() for way in state.route)


def settled(ctx: ChosenContext, source: str | None, frame: Frame) -> bool | None:
    """Whether a condition holds; None when that is for the fight to say."""
    if source is None:
        return True
    tree = ctx.book.expression(source, frame, BOOL).tree
    if _known(tree):
        return ctx.holds(source, frame)
    try:
        return _worked_out(ctx, tree, frame.names)
    except ExprError:
        return None  # an unset flag: what is read before it may still decide


def _worked_out(ctx: ChosenContext, tree: TExpr, names: Mapping[str, Any]) -> bool | None:
    """The value of a condition, as far as what the walk knows gives one."""
    if _known(tree):
        return evaluate(tree, ctx, names) is True
    if isinstance(tree, TUnary) and tree.op == "not":
        value = _worked_out(ctx, tree.operand, names)
        return None if value is None else not value
    if isinstance(tree, TBinary) and tree.op in ("and", "or"):
        sides = [_worked_out(ctx, side, names) for side in (tree.left, tree.right)]
        alone = tree.op == "or"  # what either side alone makes of the whole
        if alone in sides:
            return alone
        return None if None in sides else not alone
    return None


def _known(tree: TExpr) -> bool:
    """Whether an expression reads nothing of the fight but the round and who acts."""
    for node in nodes_of(tree):
        if isinstance(node, TVar) and node.path.partition(".")[0] not in _KNOWN \
                and node.path not in _KNOWN_NAMES:
            return False
        if isinstance(node, TDerived) or (isinstance(node, TField) and node.name != "name"):
            return False
        if isinstance(node, TCall) and node.func in PLAYED_IN_MODE - PLAYED:
            return False
    return True
