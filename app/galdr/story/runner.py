"""The mode runner: plays an encounter through the states of its mode.

A ruleset's mode (``modes/<mode>.yaml``) is a small state machine, and an
encounter names the mode, the combatants, a cap on the rounds and where each
exit leads. ``begin`` puts the combatants in it and makes the turn order;
``act`` resolves what the player whose turn it is chose. Both then go from
state to state, in one go, until a player is waited for or an exit is reached,
so everything the creatures do between two players' turns belongs to the
player's turn before it.

A state runs its ``do``, then waits (``await``), lets the actor act
(``choose``) or passes the turn on (``advance``), then goes on by ``route`` or
``next``. The order is made when the state ``start`` has run its effects:
by ``key``, then each ``tiebreak``, then a draw between those still equal. With
``group_identical``, creatures on one side with the same stat block share a
place in the order and act after one another.

An encounter always ends. A new round past ``max_rounds`` leaves by
``timeout`` even when the mode's own routes forget to, and a mode passes at
most ``limits.steps_per_turn`` states before it waits or passes the turn on;
the ruleset's check (``galdr.rules.modes``) finds a mode that goes round for
ever before anyone plays it.

An exit runs its effects while the encounter still stands, ends the
encounter, and names the scene it leads to as a ``goto`` does.
"""

from __future__ import annotations

from itertools import groupby
from operator import itemgetter

from galdr.core.state import CombatantState, EncounterState, GameState
from galdr.expr.dice_grammar import Dice
from galdr.expr.evaluator import Value
from galdr.expr.typecheck import INT
from galdr.pkg.expressions import MODE, PARAM_TYPES, RULE, STATE
from galdr.pkg.schemas import ModeFile, ModeState, TurnOrder
from galdr.rules.context import Frame, LiveContext, RuleBook
from galdr.rules.effects import EffectError
from galdr.rules.modes import START

__all__ = ["TIMEOUT", "TURN_ORDER", "act", "begin", "leave", "lost", "menu", "stand"]

# The exit an encounter leaves by when its rounds are spent; every mode has it.
TIMEOUT = "timeout"
# The name of the draws between combatants whose place in the order is equal.
TURN_ORDER = "turn_order"


def begin(ctx: LiveContext, encounter_id: str) -> None:
    """Begin an encounter and play it until a player is waited for or it ends.

    Args:
        ctx: The rules context of the turn that began it.
        encounter_id: The encounter.

    Raises:
        EffectError: Another encounter is being played, or the mode breaks off.
    """
    stand(ctx, encounter_id)
    _play(ctx, START)


def stand(ctx: LiveContext, encounter_id: str) -> None:
    """Put an encounter up with its combatants, none of its states entered yet.

    Args:
        ctx: The rules context of the turn that began it.
        encounter_id: The encounter.

    Raises:
        EffectError: Another encounter is being played.
    """
    state = ctx.state
    if state.mode is not None:
        raise EffectError(f"the encounter {encounter_id} cannot begin during {state.mode.id}")
    state.mode = EncounterState(
        id=encounter_id, combatants=_combatants(ctx.book, state, encounter_id))


def menu(ctx: LiveContext) -> list[str]:
    """The ids of the actions the player who is waited for can choose, in the menu's order."""
    fight, state = _standing(ctx)
    waiting = state.await_
    if waiting is None:
        raise EffectError(f"the encounter {fight.id} waits for nobody in its state '{fight.at}'")
    return _open(ctx, waiting.menu)


def act(ctx: LiveContext, action_id: str) -> None:
    """Resolve the action of the player who is waited for, and play on.

    Args:
        ctx: The rules context of the turn.
        action_id: The action, one that ``menu`` gives.

    Raises:
        EffectError: The action is not on offer, or the mode breaks off.
    """
    if action_id not in menu(ctx):
        raise EffectError(f"the action {action_id} is not on offer in this encounter")
    _, state = _standing(ctx)
    ctx.apply(ctx.book.ruleset.actions[action_id].do, Frame(MODE))
    _play(ctx, _onward(ctx, state))


def lost(book: RuleBook, state: GameState) -> str:
    """Why a saved session's encounter cannot go on after the game has changed.

    Args:
        book: The package's rule book.
        state: The loaded session.

    Returns:
        The reason; empty when the encounter can go on, or there is none.
    """
    fight = state.mode
    if fight is None:
        return ""
    if fight.id not in (book.compiled.encounters or {}):
        return f"the encounter {fight.id}, which the game no longer has"
    states = book.ruleset.modes[book.encounter(fight.id).mode].states
    if fight.at not in states or states[fight.at].await_ is None:
        return f"the encounter {fight.id} in a state its mode no longer has"
    now = _combatants(book, state, fight.id)
    if {ident: (c.side, c.block) for ident, c in now.items()} \
            != {ident: (c.side, c.block) for ident, c in fight.combatants.items()} \
            or sorted(fight.order) != sorted(now) or fight.turn >= len(fight.order):
        return f"the encounter {fight.id} with other combatants than it now has"
    return ""


def _combatants(book: RuleBook, state: GameState, encounter_id: str) -> dict[str, CombatantState]:
    """Everyone in an encounter as it begins, the player characters first."""
    creatures = book.creatures
    combatants = {actor: CombatantState(side="party") for actor in state.party}
    for listed in book.encounter(encounter_id).combatants:
        lasting = listed.ref in creatures.lasting
        ref = creatures.lasting[listed.ref] if lasting else listed.ref
        block = creatures.blocks[ref]
        combatants[listed.id or listed.ref] = CombatantState(
            side=listed.side or block.side,
            block=None if lasting else ref,
            hp=None if lasting else block.hp.fixed,
        )
    return combatants


def _standing(ctx: LiveContext) -> tuple[EncounterState, ModeState]:
    """The encounter being played, and the state of its mode that waits."""
    fight = ctx.state.mode
    if fight is None:
        raise EffectError("no encounter is being played")
    return fight, _mode(ctx, fight).states[fight.at]


def _mode(ctx: LiveContext, fight: EncounterState) -> ModeFile:
    return ctx.book.ruleset.modes[ctx.book.encounter(fight.id).mode]


def _open(ctx: LiveContext, name: str) -> list[str]:
    """The actions of a menu that the one whose turn it is can take."""
    ruleset = ctx.book.ruleset
    return [action for action in ruleset.menus[name]
            if ctx.holds(ruleset.actions[action].available_when, Frame(MODE))]


def _play(ctx: LiveContext, name: str | None) -> None:
    """Go from a state to the next until a player is waited for or the encounter ends.

    Args:
        ctx: The rules context of the turn.
        name: The state to enter; None when the encounter has ended already.
    """
    fight = ctx.state.mode
    if fight is None or name is None:
        return
    mode, encounter = _mode(ctx, fight), ctx.book.encounter(fight.id)
    most = ctx.book.compiled.game.limits.steps_per_turn
    trail: list[str] = []
    while name is not None:
        trail.append(name)
        if len(trail) > most:
            raise EffectError(f"the encounter {fight.id} passed {most} states without waiting "
                              f"or passing the turn on: {' -> '.join(trail[-8:])}")
        state = mode.states[name]
        ctx.apply(state.do, Frame(RULE if name == START else MODE))
        if name == START:
            fight.order = _order(ctx, fight, mode.turn_order)
        if state.await_ is not None:
            seat = ctx.evaluate(state.await_.seat, Frame(MODE), PARAM_TYPES["actor"])
            if not isinstance(seat, str) or seat not in ctx.state.party:
                raise EffectError(f"the encounter {fight.id} waits for {seat}, whom no player plays")
            fight.at, fight.seat = name, seat
            return
        if state.choose is not None:
            for action in _open(ctx, state.choose.menu)[:1]:
                ctx.apply(ctx.book.ruleset.actions[action].do, Frame(MODE))
        if state.advance is not None:
            trail.clear()
            fight.turn += 1
            if fight.turn == len(fight.order):
                fight.turn, fight.round = 0, fight.round + 1
        name = _onward(ctx, state)
        if name is not None and fight.round > encounter.max_rounds:
            leave(ctx, TIMEOUT)
            name = None


def _onward(ctx: LiveContext, state: ModeState) -> str | None:
    """The state a state leads to; None when its way on ended the encounter."""
    if state.next is not None:
        return state.next
    for way in state.route:
        if way.else_ is None and not ctx.holds(way.when, Frame(MODE)):
            continue
        if way.exit is not None:
            leave(ctx, way.exit)
            return None
        return way.goto or way.else_
    raise AssertionError("a route ends with else")


def leave(ctx: LiveContext, name: str) -> None:
    """End the encounter by an exit: its effects, then the scene it leads to.

    Args:
        ctx: The rules context of the turn that ended it.
        name: The exit.
    """
    fight = ctx.state.mode
    assert fight is not None
    way = ctx.book.encounter(fight.id).exits[name]
    ctx.apply(way.do, Frame(STATE))
    ctx.state.mode = None
    ctx.output.left = (fight.id, name)
    ctx.output.goto = way.goto


def _order(ctx: LiveContext, fight: EncounterState, turns: TurnOrder) -> list[str]:
    """The combatants in the order they act, highest place first."""
    places: list[list[str]] = []

    def kind(ident: str) -> tuple[str | None, str]:
        """The stat block, a cast member's own among them, and the side."""
        one = fight.combatants[ident]
        return one.block or ctx.book.creatures.lasting.get(ident), one.side

    for ident in fight.combatants:
        alike = None
        if turns.group_identical and ident not in ctx.state.party:
            alike = next((place for place in places if kind(place[0]) == kind(ident)), None)
        if alike is not None:
            alike.append(ident)
        else:
            places.append([ident])

    def height(place: list[str]) -> tuple[Value, ...]:
        ctx.current = place[0]
        try:
            return tuple(ctx.evaluate(source, Frame(MODE), INT)
                         for source in (turns.key, *turns.tiebreak))
        finally:
            ctx.current = None

    ranked = sorted(((height(place), place) for place in places), key=itemgetter(0), reverse=True)
    order: list[str] = []
    for _, equals in groupby(ranked, key=itemgetter(0)):
        pool = [place for _, place in equals]
        while pool:
            drawn = 1 if len(pool) == 1 else ctx.roll(Dice(1, len(pool)), TURN_ORDER)[0]
            order += pool.pop(drawn - 1)
    return order
