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

Where a scene asks who is down or dead, each way out is taken for every way the
player characters can stand after it (``galdr.prove.standing``). Where the walk
follows what each of them has or not (``Reads.fields``), whoever had something
to spend comes out both with it and without it, and so does whoever something
there could have given it.

A condition can read the fight too, such as where someone stands. What the
walk cannot know may then be either way (``settled``), so an action is on
offer unless something the walk knows forbids it, and an ``if`` goes both
ways, each noted as ``supposing`` what it takes for so. What one ``if`` took
for so stays so for the next, until something is done in the fight. An ``if``
that only says something, either way, is no fork. A check of an encounter's
own action can also go as the conditions someone can get there make it, noted
the same way. An encounter with neither a clock nor actions of its own has no
rounds here, only its exits.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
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
    TLocal,
    TUnary,
    TVar,
    nodes_of,
)
from galdr.pkg.expressions import (
    GAME_EFFECTS,
    MODE,
    OF_THE_FIGHT,
    ROUND,
    TURN,
    Param,
)
from galdr.pkg.schemas import Effect, EncounterAction, ModeSpec, effect_name, nested
from galdr.rules.checks import CheckResult, Roller
from galdr.rules.context import Frame, RuleBook
from galdr.rules.effects import outcome_effects
from galdr.story import runner

if TYPE_CHECKING:
    from galdr.prove.standing import Standing
    from galdr.prove.table import ChosenContext

__all__ = ["FOUGHT", "SUPPOSED", "WITH", "begin", "burdened", "follows", "given_there",
           "own_action", "reasoned", "settled", "take", "told_apart", "ways"]

# What the ids of a round and of an encounter's own action begin with; no
# exit's id holds a slash.
FOUGHT = "encounters/"
# What the walk notes on a turn where it went both ways on something in the fight.
SUPPOSED = "supposing "
# What stands between an exit and how the player characters come out by it.
WITH = " with "
# What a condition can read that the walk knows during an encounter; ``current``
# too, while someone is taken to act.
_KNOWN = ("flag", "counter", "scene", "memory", "ruleset", "encounter")
_KNOWN_NAMES = ("mode.round", "mode.active")
# What was taken for so of the fight, by the expression that says it.
_Facts = dict[TExpr, bool]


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
        next round, as ``encounters/<id>``, and the exits by their names, with
        how the player characters come out of it where a scene asks.
    """
    fight = ctx.state.mode
    assert fight is not None
    encounter, place = ctx.book.encounter(fight.id), f"{FOUGHT}{fight.id}"
    if not follows(ctx.book, fight.id):
        return [way for name in encounter.exits for way in _out(ctx, name)]
    last = fight.round == encounter.max_rounds
    own = [f"{place}/{action.id}" for action in ctx.book.extra_actions[fight.id]
           if _possible(ctx, action)]
    ctx.current = None  # the way to an exit can go by anyone's turn
    leads = {name for name in encounter.exits if _leads(ctx, encounter.mode, name)}
    if last:
        leads.add(runner.TIMEOUT)
    return [*own, *([] if last else [place]),
            *(way for name in encounter.exits if name in leads for way in _out(ctx, name))]


def _out(ctx: ChosenContext, name: str) -> list[str]:
    """The ways out by an exit, one for each way the player characters can stand after it."""
    standing = _standing(ctx, name)
    if standing is None:
        return [name]
    return [f"{name}{WITH}{how}" for how in standing.ways(ctx.book.ruleset, ctx.state)]


def _standing(ctx: ChosenContext, name: str) -> Standing | None:
    """What the game asks of how the player characters stand after an exit; None for nothing."""
    fight = ctx.state.mode
    assert fight is not None
    return ctx.standing.after(fight.id, name) if ctx.standing is not None else None


def _leave(ctx: ChosenContext) -> None:
    """End the encounter if an ``exit`` effect says so, however the player characters stand."""
    leaving = ctx.output.leaving
    standing = _standing(ctx, leaving) if leaving is not None else None
    if standing is not None:
        assert ctx.chooser is not None
        found = standing.ways(ctx.book.ruleset, ctx.state)
        first, *others = found
        picked = ctx.chooser.pick("how they stand", [
            first, *(f"{SUPPOSED}it leaves {how}" for how in others)])
        standing.put(ctx.state, found[list(found)[picked or 0]])
    if leaving is not None:
        _come_out(ctx)
    runner.left_by_exit(ctx)


def given_there(ctx: ChosenContext, name: str) -> bool:
    """Whether something in the encounter that is on can give a yes or no field."""
    fight = ctx.state.mode
    if fight is None or name not in ctx.fields:
        return False
    ruleset = ctx.book.ruleset
    states = ruleset.modes[ctx.book.encounter(fight.id).mode].states
    return name in ruleset.fields_in(_happens(ctx.book, fight.id, states), given=True)


def _come_out(ctx: ChosenContext) -> None:
    """Let each player character come out of the fight with and without what the walk follows."""
    for name in ctx.fields:
        given = given_there(ctx, name)
        for actor, pc in ctx.state.party.items():
            has = ctx.mark(actor, name)
            if not (given or (has and name == ctx.spends)):
                continue
            assert ctx.chooser is not None
            now, other = ("with", "without") if has else ("without", "with")
            if ctx.chooser.pick(f"{name} of {actor}", [
                    f"{actor} {now} {name}",
                    f"{SUPPOSED}{actor} comes out {other} {name}"]):
                pc.marks[name] = not has


def take(ctx: ChosenContext, name: str) -> CheckResult | None:
    """Go one of the ways ``ways`` gives.

    Returns:
        The check of an encounter's own action; None for any other way.
    """
    fight = ctx.state.mode
    assert fight is not None
    if not name.startswith(FOUGHT):
        name, _, how = name.partition(WITH)
        standing = _standing(ctx, name)
        if standing is not None:
            standing.put(ctx.state, standing.ways(ctx.book.ruleset, ctx.state)[how])
        _come_out(ctx)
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
    _leave(ctx)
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
        _leave(ctx)


def _possible(ctx: ChosenContext, action: EncounterAction) -> bool:
    """Whether nothing the walk knows forbids an encounter's own action."""
    ctx.current = ctx.speaker
    frame = _aimed(ctx, action)
    asked = [action.available_when, *(slot.where for slot in action.slots.values()),
             *action.legal_when.values()]
    return all(settled(ctx, source, frame) is not False for source in asked) \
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

    The walk plays none of what is done, so it does not count these. What the
    mode gives as a turn begins is counted: that is the one turn a round.
    The game's own numbers are all among them. The walk does not follow what
    one comes to, here or between encounters, and takes it to be enough for
    whatever costs it; random play shows what can be paid for.
    """
    mode = book.ruleset.modes[book.encounter(ident).mode]
    given: set[str] = set(book.ruleset.numbers)
    for effect in _happens(book, ident, _within_turns(mode)):
        if effect.restore is not None and effect.restore.recharge is None:
            given |= {effect.restore.resource} if effect.restore.resource is not None \
                else set(book.ruleset.info.actor.budget)
    return given


def _happens(book: RuleBook, ident: str, states: Iterable[str]) -> Iterator[Effect]:
    """Every effect of what can be done in an encounter, and of some of its mode's states."""
    encounter, rules = book.encounter(ident), book.ruleset.rules
    mode = book.ruleset.modes[encounter.mode]
    left: list[Effect] = [
        *(one for action in book.ruleset.actions.values() for one in action.do),
        *(one for item in book.items.values() for action in item.actions for one in action.do),
        *(one for action in encounter.extra_actions or () for one in action.effects),
        *(encounter.clock.on_round_start if encounter.clock is not None else ()),
        *(one for state in states for one in mode.states[state].do),
    ]
    called: set[str] = set()
    while left:
        for effect in nested([left.pop()]):
            yield effect
            if effect.call is not None and effect.call.rule not in called:
                called.add(effect.call.rule)
                left += rules[effect.call.rule].do


def _within_turns(mode: ModeSpec) -> set[str]:
    """The states a mode can pass between two things done in the same turn."""

    def after(name: str) -> set[str]:
        found: set[str] = set()
        left = list(mode.states[name].ways)
        while left:
            state = left.pop()
            if state not in found and mode.states[state].advance is None:
                found.add(state)
                left += mode.states[state].ways
        return found

    waits = {name for name, state in mode.states.items() if state.await_ is not None}
    acts = waits | {name for name, state in mode.states.items() if state.choose is not None}
    return {state for name in acts for state in after(name)
            if state in waits or waits & after(state)}


def burdened(ctx: ChosenContext, use: str, ability: str, roller: Roller) -> list[Roller]:
    """The roller as conditions can have made them by the time an own action is taken.

    The walk gives nobody a condition in an encounter, so what those that
    something there can give do to a check is tried here: what they take from
    it or add to it, or that it fails.

    Returns:
        The rollers who can get another tier than the one the walk knows; none
        outside an encounter.
    """
    fight, book = ctx.state.mode, ctx.book
    if fight is None:
        return []
    conditions = book.ruleset.conditions
    mode = book.ruleset.modes[book.encounter(fight.id).mode]
    left = [effect.apply.condition for effect in _happens(book, fight.id, mode.states)
            if effect.apply is not None]
    given: set[str] = set()
    while left:
        name = left.pop()
        if name not in given:
            given.add(name)
            levels = conditions[name].levels
            left += [*conditions[name].implies,
                     *([levels.at_max] if levels is not None and levels.at_max else [])]
    changes = [-levels.d20_penalty * levels.max for name in given
               if (levels := conditions[name].levels) is not None]
    fails = False
    for spec in map(conditions.__getitem__, given):
        for one in spec.modifiers:
            if one.seen == "by_self" and use in one.rolls \
                    and (not one.abilities or ability in one.abilities):
                fails |= one.gives == "failure"
                changes.append((one.amount or 0) * (spec.levels.max if spec.levels else 1))
    lowest = sum(change for change in changes if change < 0)
    highest = sum(change for change in changes if change > 0)
    # A die's width apart, they leave no tier between them out.
    die = book.ruleset.checks.die
    return [*(roller.model_copy(update={"plus": roller.plus + change})
              for change in (*range(lowest, 0, die), *range(highest, 0, -die))),
            *([roller.model_copy(update={"fails": True})] if fails else [])]


def _follow(ctx: ChosenContext, effects: Iterable[Effect], frame: Frame,
            facts: _Facts | None = None) -> None:
    """Run what some effects do to the game, and leave out what they do in the fight.

    Args:
        ctx: The session's rules context.
        effects: The effects.
        frame: Where they stand.
        facts: What has been taken for so of the fight since something was
            last done in it.
    """
    facts = {} if facts is None else facts
    for effect in effects:
        name = effect_name(effect)
        if effect.if_ is not None:
            holds = settled(ctx, effect.if_, frame, facts)
            branches = [effect.then or [], effect.else_ or []]
            if holds is None and not any(
                    one.set is not None or one.add is not None or one.exit is not None
                    for one in nested([*branches[0], *branches[1]])):
                for said in branches:
                    _follow(ctx, said, frame, facts)
                continue
            if holds is None:
                assert ctx.chooser is not None
                holds = ctx.chooser.pick(effect.if_, [
                    f"{SUPPOSED}{effect.if_}", f"{SUPPOSED}not ({effect.if_})"]) == 0
                _learn(ctx, ctx.book.expression(effect.if_, frame, BOOL).tree, holds, frame.names,
                       facts)
            _follow(ctx, branches[0 if holds else 1], frame, facts)
        elif name in GAME_EFFECTS:
            ctx.apply([effect], frame)
            if effect.set is not None or effect.add is not None:
                for tree in [tree for tree in facts if any(map(_of_the_game, nodes_of(tree)))]:
                    del facts[tree]
        else:
            ctx.output.called += [one.call.rule for one in nested([effect]) if one.call is not None]
            if effect.roll is not None:
                frame = frame.bind(effect.roll.name, None)
            facts.clear()


def _leads(ctx: ChosenContext, mode: str, name: str) -> bool:
    """Whether a way in the mode can lead to an exit in the round that is on."""
    return any(way.exit == name and (way.when is None
                                     or settled(ctx, way.when, Frame(MODE)) is not False)
               for state in ctx.book.ruleset.modes[mode].states.values() for way in state.route)


def settled(ctx: ChosenContext, source: str | None, frame: Frame,
            facts: _Facts | None = None) -> bool | None:
    """Whether a condition holds; None when that is for the fight to say.

    Args:
        ctx: The session's rules context.
        source: The condition; None holds.
        frame: Where it stands.
        facts: What has been taken for so of the fight.
    """
    if source is None:
        return True
    tree = ctx.book.expression(source, frame, BOOL).tree
    if _known(ctx, tree):
        return ctx.holds(source, frame)
    return _worked_out(ctx, tree, frame.names, facts or {})


def _worked_out(ctx: ChosenContext, tree: TExpr, names: Mapping[str, Any],
                facts: _Facts) -> bool | None:
    """The value of a condition, as far as what the walk knows gives one."""
    try:
        return _value(ctx, tree, names, facts)
    except ExprError:
        return None  # an unset flag: what is read before it may still decide


def _learn(ctx: ChosenContext, tree: TExpr, value: bool, names: Mapping[str, Any],
           facts: _Facts) -> None:
    """Note a condition as taken for so or not, and what that says of its parts."""
    if _known(ctx, tree):
        return
    if isinstance(tree, TBinary) and tree.op in ("and", "or"):
        alone, sides = tree.op == "or", (tree.left, tree.right)
        for side, other in (sides, sides[::-1]):
            if value is not alone or _worked_out(ctx, other, names, facts) is (not alone):
                _learn(ctx, side, value, names, facts)
    elif isinstance(tree, TUnary) and tree.op == "not":
        _learn(ctx, tree.operand, not value, names, facts)
    facts[tree] = value


def _value(ctx: ChosenContext, tree: TExpr, names: Mapping[str, Any],
           facts: _Facts) -> bool | None:
    return reasoned(tree, lambda part: evaluate(part, ctx, names) is True
                    if _known(ctx, part) else facts.get(part))


def reasoned(tree: TExpr, told: Callable[[TExpr], bool | None]) -> bool | None:
    """The value of a condition some of whose parts are not known; None when they settle it.

    Args:
        tree: The condition.
        told: The value of a part as it stands; None when that is not known
            and what it is put together from has to say.
    """
    value = told(tree)
    if value is not None:
        return value
    if isinstance(tree, TUnary) and tree.op == "not":
        value = reasoned(tree.operand, told)
        return None if value is None else not value
    if isinstance(tree, TBinary) and tree.op in ("and", "or"):
        sides = [reasoned(side, told) for side in (tree.left, tree.right)]
        alone = tree.op == "or"  # what either side alone makes of the whole
        if alone in sides:
            return alone
        return None if None in sides else not alone
    return None


def _of_the_game(node: TExpr) -> bool:
    """Whether a part of an expression reads what the walk follows, such as a flag."""
    return isinstance(node, TVar) and node.path.partition(".")[0] in _KNOWN


def _known(ctx: ChosenContext, tree: TExpr) -> bool:
    """Whether an expression reads nothing of the fight but the round and who acts."""
    for node in nodes_of(tree):
        if isinstance(node, TVar) and not _of_the_game(node) and node.path not in _KNOWN_NAMES \
                and not (node.path == "current" and ctx.current is not None):
            return False
        # A slot, a roll and whoever is asked about in turn are the fight's.
        if isinstance(node, TDerived | TLocal) \
                or (isinstance(node, TField) and node.name != "name"):
            return False
        if isinstance(node, TCall) and node.func in OF_THE_FIGHT:
            return False
    return True
