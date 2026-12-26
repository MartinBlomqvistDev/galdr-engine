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
``next``. An actor without a player acts by its tactics table
(``galdr.rules.tactics``), from what is on its menu; no model ever chooses.

Who is taken by surprise is read once, as the encounter begins, from the state
of the game (``encounter.surprised``); the mode's rules say what it does.

A menu is a list of the ruleset's actions, and what can be chosen from it are
its ``Choice``s: an action once for each combination of what its slots go over,
such as one attack for each weapon and each opponent, and in the place of an
action that expands, what the actor's devices can be used for. Only what the
actor can pay for is offered, and what is chosen is paid before its effects
run. A choice's id names all of it, as in ``attack/rapier/guard``. A choice
that fails its action's ``legal_when``, such as a blow at someone two zones
away, is not on the menu: ``barred`` gives those, each with the reason, so
that a player who asks for one can be told.

An encounter with zones (``galdr.rules.spatial``) places everyone as it
begins, by its ``start_positions`` and each combatant's ``zone``, read once
from the state of the game. After that a rule's ``place`` moves them.

A combatant with a ``when`` is in the encounter only if it held as the
encounter began. The session keeps who is, so nothing reads it again.

A player character whose player is away for the evening (``GameState.away``) is
never waited for. Where its turn would wait, its own tactics table chooses from
the menu a player would have had, a choice at a time (``ByTable``), and gives
the turn on when the row is done.

Passing the turn on ends what lasted until the end of that turn, and then what
lasted until the start of the next one's (``galdr.rules.conditions``).

The order is made when the state ``start`` has run its effects:
by ``key``, then each ``tiebreak``, then a draw between those still equal. With
``group_identical``, creatures on one side with the same stat block share a
place in the order and act after one another.

An encounter always ends. A new round past ``max_rounds`` leaves by
``timeout`` even when the mode's own routes forget to, and a mode passes at
most ``limits.steps_per_turn`` states before it waits or passes the turn on;
the ruleset's check (``galdr.rules.modes``) finds a mode that goes round for
ever before anyone plays it.

An encounter can have a ``clock``, whose effects run as each round begins, and
``extra_actions``, which stand last on the menu a player is given there. An
``exit`` effect in either ends the encounter once the effects beside it have
run.

An exit ends the encounter, then runs its effects, and names the scene it
leads to as a ``goto`` does.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter

from galdr.core.nodes import NodeAction
from galdr.core.state import CombatantState, EncounterState, GameState
from galdr.expr.dice_grammar import Dice
from galdr.expr.evaluator import Value
from galdr.expr.typecheck import INT
from galdr.pkg.expressions import (
    CHARGES,
    MODE,
    PARAM_TYPES,
    ROUND,
    RULE,
    SIDES,
    STATE,
    TURN,
    Param,
)
from galdr.pkg.lang import normalize_phrase
from galdr.pkg.schemas import (
    Combatant,
    EncounterAction,
    GameRuleAction,
    ItemAction,
    ModeChoose,
    ModeSpec,
    ModeState,
    RuleAction,
    RuleActionWords,
    TacticStep,
    TacticTable,
    TurnOrder,
)
from galdr.rules import standing_orders
from galdr.rules.announcer import action_over, announce, fact, tell, tell_so
from galdr.rules.checks import CheckResult
from galdr.rules.conditions import beyond_healing, expire
from galdr.rules.context import Frame, LiveContext, OwnPart, RuleBook
from galdr.rules.effects import (
    EffectError,
    conditions_over,
    outcome_effects,
    report,
    set_number,
)
from galdr.rules.modes import START, always_there
from galdr.rules.spatial import distance, steps
from galdr.rules.tactics import CHOICE, Plan, drawn, fitting, plan
from galdr.story.combat_grammar import (
    ACTOR,
    ITEM,
    ZONE,
    Fight,
    Known,
    Moment,
    Option,
    Thing,
    with_slot_names,
    without_slots,
)

__all__ = ["CHARGES", "CHOICE", "TIMEOUT", "TURN_ORDER", "ByTable", "Choice", "act", "barred",
           "begin", "leave", "left_by_exit", "lost", "menu", "spoken", "stand", "turn_of", "worded"]

# The exit an encounter leaves by when its rounds are spent; every mode has it.
TIMEOUT = "timeout"
# The name of the draws between combatants whose place in the order is equal.
TURN_ORDER = "turn_order"
# The name of the draws between the choices of an actor without a player.


@dataclass(frozen=True)
class Choice:
    """One thing the actor whose turn it is can do.

    Attributes:
        id: The action, then what each of its slots holds, as in
            ``attack/rapier/guard``; a device's begins with the device.
        action: What the ruleset, the device or the encounter says it does.
        name: The action's own id. The language package has the words of one
            of the ruleset's; any other has its own.
        item: The device; empty for one of the ruleset's actions.
        slots: What each slot holds, by its name.
        frame: The names its effects read.
        reason: Why it cannot be done now, a key of the language package's
            ``reason_words``; empty for one that can.
    """

    id: str
    action: RuleAction | ItemAction | EncounterAction
    name: str
    item: str
    slots: dict[str, str]
    frame: Frame
    reason: str = ""


class ByTable:
    """Plays a player character's turns by a tactics table, from the menu a player has.

    The table is read once a turn. Each time the encounter waits, the next
    step of the row that can be done is taken, and when none is left the turn
    is given on.
    """

    def __init__(self, table: TacticTable) -> None:
        self._table = table
        self._turn: tuple[int, int] | None = None
        self._plan: Plan | None = None
        self._steps: list[TacticStep] = []

    def choice(self, ctx: LiveContext) -> Choice:
        """What the one the encounter waits for does now."""
        fight = ctx.state.mode
        assert fight is not None
        actor, choices = fight.seat, menu(ctx)
        with facing(ctx, actor):
            if self._turn != (fight.round, fight.turn):
                self._turn = fight.round, fight.turn
                self._plan = plan(ctx, actor, self._table, None, choices)
                self._steps = list(self._plan.row.do) if self._plan is not None else []
            while self._plan is not None and self._steps:
                fit = fitting(ctx, actor, self._steps.pop(0), self._plan.frame, choices)
                if fit:
                    return drawn(ctx, fit)
        rules = ctx.book.ruleset.actions
        return next(one for one in choices if one.name in rules and always_there(rules[one.name]))


def begin(ctx: LiveContext, encounter_id: str) -> None:
    """Begin an encounter and play it until a player is waited for or it ends.

    Args:
        ctx: The rules context of the turn that began it.
        encounter_id: The encounter.

    Raises:
        EffectError: Another encounter is being played, or the mode breaks off.
    """
    stand(ctx, encounter_id)
    action_over(ctx)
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
    there = [one for one in ctx.book.encounter(encounter_id).combatants
             if ctx.holds(one.when, Frame(STATE))]
    state.mode = EncounterState(
        id=encounter_id, combatants=_combatants(ctx.book, state, there),
        surprised=_surprised(ctx, encounter_id))
    for ident, where in _positions(ctx.book, state, encounter_id, there).items():
        zone = ctx.evaluate(where, Frame(STATE), PARAM_TYPES["zone"])
        assert isinstance(zone, str)
        state.mode.combatants[ident].zone = zone


def turn_of(ctx: LiveContext, encounter_id: str, actor: str,
            placed: Callable[[EncounterState], None]) -> None:
    """Put an encounter up at the first turn of a player character, whoever would act before them.

    For a package's tests of what is said there (``galdr.prove.playtest``).

    Args:
        ctx: A rules context of the session.
        encounter_id: The encounter.
        actor: The player character.
        placed: Changes how those in it stand, before the turn begins.

    Raises:
        EffectError: The encounter does not wait for them then.
    """
    stand(ctx, encounter_id)
    fight = ctx.state.mode
    assert fight is not None
    start = _mode(ctx, fight).states[START]
    ctx.apply(start.do, Frame(RULE))
    fight.order = [actor, *(ident for ident in fight.combatants if ident != actor)]
    placed(fight)
    _play(ctx, _onward(ctx, start))
    if ctx.state.mode is None or fight.seat != actor:
        raise EffectError(f"the encounter {encounter_id} does not wait for {actor} at their turn")


def menu(ctx: LiveContext) -> list[Choice]:
    """What the player who is waited for can choose, in the menu's order."""
    return [one for one in _awaited(ctx) if not one.reason]


def barred(ctx: LiveContext) -> list[Choice]:
    """What the player who is waited for could choose if it were possible now, with the reasons."""
    return [one for one in _awaited(ctx) if one.reason]


def giving_up(ctx: LiveContext) -> str:
    """The choice that only gives the turn up, by its id; empty when the menu has none."""
    return next((one.id for one in menu(ctx)
                 if isinstance(one.action, RuleAction) and one.action.gives_up_turn), "")


def closer(ctx: LiveContext, choice_id: str) -> str:
    """The zone to go to first for a choice that is not possible from here, by its id.

    It is one the player can go to now, and where the choice is possible or,
    failing that, from where the way there is shorter. Empty when no way
    helps, or when nothing about where they stand is what stops it.
    """
    fight, listed = ctx.state.mode, list(_awaited(ctx))
    assert fight is not None
    wanted = next((one for one in listed if one.id == choice_id and one.reason), None)
    me, zones = fight.combatants[_acting(ctx)], ctx.book.zones(fight.id)
    here = me.zone
    if wanted is None or here is None or here in wanted.slots.values():
        return ""  # going somewhere else first is no way to go where one stands

    def possible(zone: str) -> bool:
        me.zone = zone
        try:
            return all(ctx.holds(source, wanted.frame)
                       for source in wanted.action.legal_when.values())
        finally:
            me.zone = here

    ways = [zone for one in listed if not one.reason and one.id != choice_id
            and [one.frame.kind(name) for name in one.slots] == ["zone"]
            for zone in one.slots.values()]
    there = [zone for zone in zones if zone != here and possible(zone)]
    if not ways or not there:
        return ""

    def left(zone: str) -> int:
        return min((many for goal in there
                    if (many := steps(zones, zone, goal)) is not None), default=len(zones))

    best = min(ways, key=left)
    return best if left(best) < left(here) else ""


def worded(ctx: LiveContext, choice: Choice) -> NodeAction:
    """A choice in its own words or, for one of the ruleset's, the language package's."""
    lang, words = ctx.book.lang, choice.action
    if isinstance(words, RuleAction):
        words = lang.action(choice.name)
    slots, others = _slot_words(ctx, choice)
    ways = [slots, *({**slots, name: alias} for name, said in others.items() for alias in said)]
    return NodeAction(
        id=choice.id, label=lang.fill(words.label, slots),
        description=lang.fill(words.narration, slots),
        examples=list(dict.fromkeys(
            lang.fill(example, way) for way in ways for example in words.examples)),
    )


def spoken(ctx: LiveContext) -> Fight:
    """The encounter as the player who is waited for can speak of it (``combat_grammar``)."""
    fight, state = _standing(ctx)
    assert state.await_ is not None
    known: list[Known] = []
    actions, lang = ctx.book.ruleset.actions, ctx.book.lang
    menu = ctx.book.ruleset.menus[state.await_.menu]
    # One that takes another's place is known of when it cannot be chosen, so that a line that
    # says so never becomes the other.
    for name in (*menu, *(one for one in actions
                          if one not in menu and lang.action(one).instead_of in menu)):
        action, words = actions[name], lang.action(name)
        if action.expand is None:
            known.append(_known(ctx, name, menu))
            continue
        for item in _carried(ctx):
            known += [Known(id=f"{item}/{one.id}", lines=_lines(one),
                            label=with_slot_names(one.label),
                            verbs=(*(one.verbs or ()), *(words.verbs or ())),
                            slots=_slot_kinds(ctx, one, MODE), item=item)
                      for one in ctx.book.items[item].actions]
    known += [Known(id=one.id, lines=_lines(one), label=with_slot_names(one.label),
                    verbs=tuple(one.verbs or ()), slots=_slot_kinds(ctx, one, TURN), fixed=True)
              for one in ctx.book.extra_actions[fight.id]]
    orders = standing_orders.offered(ctx)
    return Fight(
        speaker=_acting(ctx), things=tuple(_things(ctx, fight)), actions=tuple(known),
        moments=tuple(Moment(
            id=moment, verbs=tuple(lang.order(moment).verbs), whom=spec.whom,
            actions=tuple(_known(ctx, name, ctx.book.ruleset.menus[spec.menu])
                          for name in ctx.book.ruleset.menus[spec.menu]),
            options=tuple(Option(id=one.id, action=one.order.action, slots=one.slots)
                          for one in orders if one.order.moment == moment))
            for moment, spec in ctx.book.ruleset.orders.items()
            if any(one.order.moment == moment for one in orders)),
        options=tuple(Option(id=one.id, slots=one.slots, reason=one.reason,
                             action=f"{one.item}/{one.name}" if one.item else one.name)
                      for one in _awaited(ctx)))


def _known(ctx: LiveContext, name: str, menu: Collection[str]) -> Known:
    """An action of the rules that a menu offers, as a line can name it."""
    actions, lang = ctx.book.ruleset.actions, ctx.book.lang
    words = lang.action(name)
    # Where it is alone on the menu, the other's words mean it too.
    other = lang.action(words.instead_of) if words.instead_of in actions \
        and words.instead_of not in menu else None
    return Known(
        id=name, lines=(*_lines(words), *(_lines(other) if other is not None else ())),
        label=with_slot_names(words.label),
        verbs=(*(words.verbs or ()), *(other.verbs or () if other is not None else ())),
        slots=_slot_kinds(ctx, actions[name], MODE), instead_of=words.instead_of or "",
        when_said=tuple(words.when_said or ()))


def _lines(words: RuleActionWords | ItemAction | EncounterAction) -> tuple[str, ...]:
    """What names an action: its label and its written lines."""
    return without_slots((words.label, *words.examples))


def _slot_kinds(ctx: LiveContext, action: RuleAction | ItemAction | EncounterAction,
                place: str) -> dict[str, str]:
    """What each of an action's slots holds the id of, by the slot's name."""
    frame, kinds = Frame(place), {}
    for name, slot in action.slots.items():
        decl = ctx.book.item_decl(ctx.book.expression(slot.from_, frame, None))
        frame = frame.bind(Param(name, decl), "")
        kinds[name] = frame.kind(name)
    return kinds


def _things(ctx: LiveContext, fight: EncounterState) -> Iterator[Thing]:
    """Everyone in an encounter, its zones and the game's items, as a player can name them."""
    book, zones, me = ctx.book, ctx.book.zones(fight.id), _acting(ctx)
    for ident, one in fight.combatants.items():
        hp, most = ctx.field("actor", ident, "hp"), ctx.field("actor", ident, "hp_max")
        assert isinstance(hp, int) and isinstance(most, int)
        ranks = {"nearest": -distance(zones, fight, me, ident)} if zones else {}
        if 0 < hp < most:
            ranks["worst_hurt"] = (most - hp) * 1000 // most
        yield Thing(id=ident, kind=ACTOR, zone=one.zone or "", ranks=ranks,
                    pronouns=_pronouns(ctx, ident),
                    names=(str(ctx.field("actor", ident, "name")), *_called(ctx, ident)),
                    marks=frozenset({"unhurt"} if hp >= most else {"hurt"} if hp > 0 else ()))
    for ident, zone in zones.items():
        yield Thing(id=ident, kind=ZONE, names=(zone.name, *zone.spoken_aliases))
    for ident, item in book.items.items():
        yield Thing(id=ident, kind=ITEM, names=(item.name, *item.spoken_aliases),
                    marks=frozenset({"ranged"} if item.ranged else ()))


def _called(ctx: LiveContext, ident: str) -> list[str]:
    """What else a player may call someone."""
    book, fight = ctx.book, ctx.state.mode
    assert fight is not None
    party, cast = book.compiled.party, book.compiled.cast.members
    if party is not None and ident in party.pcs:
        return party.pcs[ident].spoken_aliases
    listed = next(one for one in book.encounter(fight.id).combatants
                  if (one.id or one.ref) == ident)
    member = cast.get(listed.ref)
    block = book.creatures.blocks[member.statblock if member is not None else listed.ref]
    return [*(member.spoken_aliases if member is not None else ()),
            *(block.spoken_aliases or ()), *(listed.spoken_aliases or ())]


def _pronouns(ctx: LiveContext, ident: str) -> frozenset[str]:
    """The words such as "her" that mean someone, when their game gives them."""
    book, fight = ctx.book, ctx.state.mode
    assert fight is not None
    party, cast = book.compiled.party, book.compiled.cast.members
    if party is not None and ident in party.pcs:
        said = party.pcs[ident].pronouns
    else:
        listed = next(one for one in book.encounter(fight.id).combatants
                      if (one.id or one.ref) == ident)
        member = cast.get(listed.ref)
        block = book.creatures.blocks[member.statblock if member is not None else listed.ref]
        said = listed.pronouns or (member.pronouns if member is not None else None) \
            or block.pronouns or []
    return frozenset(map(normalize_phrase, said))


def _slot_words(ctx: LiveContext, choice: Choice) -> tuple[dict[str, Value], dict[str, list[str]]]:
    """The name of what each of a choice's slots holds, and what else a player may call it."""
    book, fight = ctx.book, ctx.state.mode
    assert fight is not None
    zones = book.zones(fight.id)
    slots: dict[str, Value] = {}
    others: dict[str, list[str]] = {}
    for name, held in choice.slots.items():
        if (kind := choice.frame.kind(name)) in ("item", "zone"):
            spec = book.items[held] if kind == "item" else zones[held]
            slots[name], others[name] = spec.name, spec.spoken_aliases
        else:
            slots[name] = ctx.field("actor", held, "name")
            others[name] = _called(ctx, held)
    return slots, others


def _awaited(ctx: LiveContext) -> Iterator[Choice]:
    """Every choice on the menu the encounter waits with, those that are barred included."""
    fight, state = _standing(ctx)
    waiting = state.await_
    if waiting is None:
        raise EffectError(f"the encounter {fight.id} waits for nobody in its state '{fight.at}'")
    yield from _open(ctx, waiting.menu)
    for action in ctx.book.extra_actions[fight.id]:
        yield from _choices(ctx, action, action.id)


def act(ctx: LiveContext, action_id: str) -> CheckResult | None:
    """Resolve the action of the player who is waited for, and play on.

    Args:
        ctx: The rules context of the turn.
        action_id: The id of a choice that ``menu`` gives.

    Returns:
        The check of an encounter's own action; None for any other.

    Raises:
        EffectError: The action is not on offer, or the mode breaks off.
    """
    choice = next((one for one in menu(ctx) if one.id == action_id), None)
    if choice is None:
        raise EffectError(f"the action {action_id} is not on offer in this encounter")
    _, state = _standing(ctx)
    before = len(ctx.output.said)
    dice = _take(ctx, choice)
    action_over(ctx, silent=not any(line.text for line in ctx.output.said[before:]))
    _play(ctx, None if left_by_exit(ctx) else _onward(ctx, state))
    return dice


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
    # Who is in it was decided as it began, and is not read again.
    now = _combatants(book, state, [
        one for one in book.encounter(fight.id).combatants
        if one.when is None or (one.id or one.ref) in fight.combatants])
    if {ident: (c.side, c.block) for ident, c in now.items()} \
            != {ident: (c.side, c.block) for ident, c in fight.combatants.items()} \
            or sorted(fight.order) != sorted(now) or fight.turn >= len(fight.order):
        return f"the encounter {fight.id} with other combatants than it now has"
    ruleset = book.ruleset
    if set(fight.combatants[fight.seat].budget) != set(ruleset.info.actor.budget):
        return f"the encounter {fight.id} with other parts of a turn than its ruleset now has"
    zones = book.zones(fight.id)
    if any(one.zone not in zones if zones else one.zone is not None
           for one in fight.combatants.values()):
        return f"the encounter {fight.id} with other zones than it now has"
    for one in fight.combatants.values():
        for held in one.conditions:
            if held.id not in ruleset.conditions:
                return (f"the encounter {fight.id} with the condition {held.id}, which its "
                        "ruleset no longer has")
        if (order := one.order) is not None and (
                (spec := ruleset.orders.get(order.moment)) is None
                or order.action not in ruleset.menus[spec.menu]
                or {*order.slots, spec.whom} != set(ruleset.actions[order.action].slots)):
            return f"the encounter {fight.id} with a standing order its rules no longer have"
    return ""


def _combatants(book: RuleBook, state: GameState,
                there: Iterable[Combatant]) -> dict[str, CombatantState]:
    """Everyone in an encounter as it begins, the player characters first, then who is there."""
    creatures = book.creatures
    spent = dict.fromkeys(book.ruleset.info.actor.budget, 0)  # until the turn begins
    combatants = {actor: CombatantState(side="party", budget={**spent}) for actor in state.party}
    for listed in there:
        lasting = listed.ref in creatures.lasting
        ref = creatures.lasting[listed.ref] if lasting else listed.ref
        block = creatures.blocks[ref]
        combatants[listed.id or listed.ref] = CombatantState(
            side=listed.side or block.side,
            block=None if lasting else ref,
            hp=None if lasting else block.hp.fixed,
            budget={**spent},
        )
    return combatants


def _positions(book: RuleBook, state: GameState, encounter_id: str,
               there: Iterable[Combatant]) -> dict[str, str]:
    """The expression that says where each combatant begins; none without zones."""
    encounter = book.encounter(encounter_id)
    if encounter.zones is None:
        return {}
    party = encounter.start_positions
    assert party is not None and all(one.zone for one in encounter.combatants)
    return {**dict.fromkeys(state.party, party.party),
            **{one.id or one.ref: one.zone for one in there if one.zone}}


def _surprised(ctx: LiveContext, encounter_id: str) -> list[str]:
    """The sides an encounter takes by surprise as things stand."""
    surprised = ctx.book.encounter(encounter_id).surprised
    if surprised is None:
        return []
    when = {side: getattr(surprised, side) for side in SIDES}
    return [side for side, source in when.items()
            if source is not None and ctx.holds(source, Frame(STATE))]


def _standing(ctx: LiveContext) -> tuple[EncounterState, ModeState]:
    """The encounter being played, and the state of its mode that waits."""
    fight = ctx.state.mode
    if fight is None:
        raise EffectError("no encounter is being played")
    return fight, _mode(ctx, fight).states[fight.at]


def _mode(ctx: LiveContext, fight: EncounterState) -> ModeSpec:
    return ctx.book.ruleset.modes[ctx.book.encounter(fight.id).mode]


def _acting(ctx: LiveContext) -> str:
    """The one whose turn it is."""
    fight = ctx.state.mode
    assert fight is not None
    return fight.order[fight.turn]


def _open(ctx: LiveContext, name: str) -> Iterator[Choice]:
    """What stands on a menu for the one whose turn it is, in the menu's order."""
    ruleset = ctx.book.ruleset
    for action_id in ruleset.menus[name]:
        action = ruleset.actions[action_id]
        if action.expand is None:
            yield from _choices(ctx, action, action_id)
        elif ctx.holds(action.available_when, Frame(MODE)):
            for item in _carried(ctx):
                for one in ctx.book.items[item].actions:
                    yield from _choices(ctx, one, one.id, item)


def _carried(ctx: LiveContext) -> list[str]:
    """What the one whose turn it is carries."""
    carried = ctx.field("actor", _acting(ctx), "items")
    assert isinstance(carried, tuple)
    return list(map(str, carried))


def _choices(ctx: LiveContext, action: RuleAction | ItemAction | EncounterAction, name: str,
             item: str = "") -> Iterator[Choice]:
    """An action once for each combination of what its slots go over.

    One that is not possible now has its reason. One that is, and that the
    actor cannot pay for, is no choice at all.
    """
    place = TURN if isinstance(action, EncounterAction) else MODE
    if not ctx.holds(action.available_when, Frame(place)):
        return
    paid = all(_left(ctx, part, item) >= cost for part, cost in action.cost.items())
    for held, frame in ctx.slot_ways(action.slots, Frame(place)):
        path = [item, name] if item else [name]
        reason = next((reason for reason, source in action.legal_when.items()
                       if not ctx.holds(source, frame)), "")
        if not reason and not paid:
            continue
        yield Choice("/".join([*path, *held.values()]), action, name, item, held, frame, reason)


def _others_begin(ctx: LiveContext, fight: EncounterState) -> None:
    """Keep where the player's part of a turn ended, for a game that tells the two parts apart."""
    if ctx.narration is None or ctx.output.own is not None:
        return
    ctx.output.own = OwnPart(
        facts=len(ctx.output.facts), directions=len(ctx.output.directions),
        line=len(ctx.output.said), dead=_anybody_dead(ctx, fight),
        state=ctx.state.model_copy(deep=True))


def _by_table(ctx: LiveContext, how: ModeChoose) -> None:
    """Act for the one whose turn it is by its tactics table (``galdr.rules.tactics``)."""
    actor, book = _acting(ctx), ctx.book
    assert ctx.state.mode is not None
    _others_begin(ctx, ctx.state.mode)
    block = book.creatures.block(ctx.state, actor)
    table = book.tactics[block.tactics if block is not None and block.tactics else how.tactics]

    def possible() -> list[Choice]:
        return [one for one in _open(ctx, how.menu) if not one.reason]

    with facing(ctx, actor):
        planned = plan(ctx, actor, table, how.among, possible())
        for step in planned.row.do if planned is not None else ():
            if not ctx.holds(how.while_, Frame(MODE)):
                return
            fit = fitting(ctx, actor, step, planned.frame, possible())
            if fit:
                _take(ctx, drawn(ctx, fit))


@contextmanager
def facing(ctx: LiveContext, actor: str) -> Iterator[None]:
    """Read ``enemies`` from an actor's side while it acts by its table."""
    ctx.facing = actor
    try:
        yield
    finally:
        ctx.facing = None


@contextmanager
def _speaking(ctx: LiveContext, actor: str) -> Iterator[None]:
    """Let an actor be the ``speaker``, whose checks the turn makes, while it plays on its own."""
    speaker, ctx.speaker = ctx.speaker, actor
    try:
        yield
    finally:
        ctx.speaker = speaker


def _left(ctx: LiveContext, part: str, item: str) -> int:
    """What the one whose turn it is can pay of a part of the turn, a number or a device's charges."""
    actor = _acting(ctx)
    if item and part == CHARGES:
        return ctx.charges(actor, item)
    if part in ctx.book.ruleset.numbers:
        return ctx.number(actor, part) - ctx.book.ruleset.numbers[part].min
    assert ctx.state.mode is not None
    return ctx.state.mode.combatants[actor].budget.get(part, 0)


def _tell_of(ctx: LiveContext, actor: str, choice: Choice) -> None:
    """Tell what someone no player plays does, when the words for it are the game's own.

    What one of the ruleset's own actions does is told by what comes of it.
    """
    action = choice.action
    if isinstance(action, RuleAction) \
            and (not isinstance(action, GameRuleAction) or action.label is None):
        return
    slots, name = _slot_words(ctx, choice)[0], ctx.field("actor", actor, "name")
    if isinstance(action, GameRuleAction) and action.told is not None:
        tell_so(ctx, ctx.book.lang.fill(action.told, {**slots, "name": name}))
    else:
        tell(ctx, "does", of=actor, name=name, action=ctx.book.lang.fill(action.label, slots))


def _take(ctx: LiveContext, choice: Choice) -> CheckResult | None:
    """Pay for a choice, make its check if it has one, and run its effects."""
    actor = _acting(ctx)
    if actor not in ctx.state.seated:
        _tell_of(ctx, actor, choice)
    assert ctx.state.mode is not None
    for part, cost in choice.action.cost.items():
        left = _left(ctx, part, choice.item) - cost
        if choice.item and part == CHARGES:
            ctx.state.party[actor].charges[choice.item] = left
            report(ctx, "charge_spent", item=ctx.book.items[choice.item].name, now=left)
        elif part in ctx.book.ruleset.numbers:
            set_number(ctx, actor, part, ctx.number(actor, part) - cost)
        else:
            ctx.state.mode.combatants[actor].budget[part] = left
    action = choice.action
    if not isinstance(action, EncounterAction) or action.check is None:
        ctx.apply(action.do, choice.frame)
        return None
    dice = ctx.check(action.check, choice.frame)
    if actor not in ctx.state.seated:  # what a player's check comes to is told as the turn's outcome
        fact(ctx, "check_made" if dice.success else "check_failed",
             name=ctx.field("actor", actor, "name"))
    ctx.apply(outcome_effects(action.outcomes, dice.tier, dice.success), choice.frame)
    return dice


def left_by_exit(ctx: LiveContext) -> bool:
    """End the encounter by the exit an ``exit`` effect has named, if one has."""
    name = ctx.output.leaving
    if name is None:
        return False
    ctx.output.leaving = None
    fight = ctx.state.mode
    assert fight is not None
    over = ctx.book.ruleset.modes[ctx.book.encounter(fight.id).mode].over
    if over is not None:
        announce(ctx, over, Frame(MODE))
    leave(ctx, name)
    return True


def _new_round(ctx: LiveContext, fight: EncounterState) -> bool:
    """Run an encounter's clock as a round begins; whether that ended the encounter.

    Its lines are said after the narrator has told what was done before it.
    """
    ctx.output.rounds.append((fight.id, fight.round))
    clock = ctx.book.encounter(fight.id).clock
    if clock is None:
        return False
    _others_begin(ctx, fight)
    said = len(ctx.output.lines)
    ctx.between = True
    try:
        ctx.apply(clock.on_round_start, Frame(ROUND))
    finally:
        ctx.between = False
    _say_last(ctx, said)
    return left_by_exit(ctx)


def _say_last(ctx: LiveContext, said: int) -> None:
    """Move the written lines said after the first ``said`` to those that close the turn.

    What the announcer said of it stays where it was said, before the narrator
    tells the same, and so does what a creature's stat block has written for
    that. A line written before one of those stays before it: what tears loose
    is heard of before whom it hits. A sound goes with the line after it, or
    with the one before when it is the last.
    """
    lines = ctx.output.lines[said:]
    del ctx.output.lines[said:]
    told = max((place for place, line in enumerate(lines) if line.announced or line.outcome),
               default=-1)
    words = max((place for place, line in enumerate(lines) if not line.cue), default=-1)
    for place, line in enumerate(lines):
        stays = place <= told or place > words == told >= 0
        (ctx.output.lines if stays else ctx.output.closing).append(line)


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
    tables: dict[str, ByTable] = {}
    while name is not None:
        trail.append(name)
        if len(trail) > most:
            raise EffectError(f"the encounter {fight.id} passed {most} states without waiting "
                              f"or passing the turn on: {' -> '.join(trail[-8:])}")
        state = mode.states[name]
        ctx.apply(state.do, Frame(RULE if name == START else MODE))
        if name == START:
            fight.order = _order(ctx, fight, mode.turn_order)
            if _new_round(ctx, fight):
                return
        if state.await_ is not None:
            seat = ctx.evaluate(state.await_.seat, Frame(MODE), PARAM_TYPES["actor"])
            if not isinstance(seat, str) or seat not in ctx.state.party:
                raise EffectError(f"the encounter {fight.id} waits for {seat}, whom no player plays")
            fight.at, fight.seat = name, seat
            if seat not in ctx.state.away:
                _count_the_dead(ctx, fight)
                return
            _others_begin(ctx, fight)
            table = tables.setdefault(seat, ByTable(ctx.book.stand_ins[seat]))
            with _speaking(ctx, seat):
                _take(ctx, table.choice(ctx))
            if left_by_exit(ctx):
                return
        if state.choose is not None:
            _by_table(ctx, state.choose)
        if state.advance is not None:
            trail.clear()
            before = fight.round
            _pass_on(ctx, fight)
            if before < fight.round <= encounter.max_rounds and _new_round(ctx, fight):
                return
        name = _onward(ctx, state)
        if name is not None and fight.round > encounter.max_rounds:
            leave(ctx, TIMEOUT)
            name = None


def _count_the_dead(ctx: LiveContext, fight: EncounterState) -> None:
    """Keep whether anybody in the encounter is dead, for the guard on what the narrator says."""
    ctx.output.dead = _anybody_dead(ctx, fight)


def _anybody_dead(ctx: LiveContext, fight: EncounterState) -> bool:
    """Whether anybody in the encounter is beyond healing."""
    return any(beyond_healing(ctx.book.ruleset, ctx.state, ident) for ident in fight.combatants)


def _pass_on(ctx: LiveContext, fight: EncounterState) -> None:
    """Give the turn to the next in the order, and end what lasted until now."""
    ruleset = ctx.book.ruleset
    over = expire(ruleset, ctx.state, _acting(ctx), "turn_end")
    fight.turn += 1
    if fight.turn == len(fight.order):
        fight.turn, fight.round = 0, fight.round + 1
    over += expire(ruleset, ctx.state, _acting(ctx), "turn_start")
    conditions_over(ctx, over)


def _onward(ctx: LiveContext, state: ModeState) -> str | None:
    """The state a state leads to; None when its way on ended the encounter."""
    if state.next is not None:
        return state.next
    for way in state.route:
        if way.else_ is None and not ctx.holds(way.when, Frame(MODE)):
            continue
        if way.exit is not None:
            if way.announce is not None:
                announce(ctx, way.announce, Frame(MODE))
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
    ctx.output.stood = {actor: (pc.hp, tuple(pc.conditions))
                        for actor, pc in ctx.state.party.items()}
    said = len(ctx.output.lines)
    _count_the_dead(ctx, fight)
    # Down first: a check here is one in the scene, with none of the fight's conditions.
    ctx.state.mode = None
    ctx.apply(way.do, Frame(STATE))
    _say_last(ctx, said)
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
