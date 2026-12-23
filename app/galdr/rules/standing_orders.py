"""Standing orders: what a player says in advance that their character does at a moment to come.

A ruleset lists the moments under ``orders`` in ``actions.yaml``, and one of
its rules says when each of them is there with the effect ``moment``. An order
is given in the player's own turn and takes nothing of it. It is kept with the
one who gave it, one for each, until another takes its place or the encounter
ends, and it is paid for each time it is carried out.
"""

from __future__ import annotations

from dataclasses import dataclass

from galdr.core.state import StandingOrder
from galdr.pkg.expressions import MODE
from galdr.rules.announcer import action_over, tell_so
from galdr.rules.context import Frame, LiveContext

PREFIX = "order"  # before the id of an order, so that it is never that of an action


@dataclass(frozen=True)
class Order:
    """An order that can be given.

    Attributes:
        id: ``order/<moment>/<action>`` and what its slots hold, in order.
        order: The order as it is kept.
        slots: What the slots hold; whoever sets it off is among them only when
            it waits for somebody in particular.
    """

    id: str
    order: StandingOrder
    slots: dict[str, str]


def offered(ctx: LiveContext) -> list[Order]:
    """Every order that the one whose turn it is can give now."""
    ruleset, start = ctx.book.ruleset, Frame(MODE)
    found: dict[str, Order] = {}
    for moment, spec in ruleset.orders.items():
        if not ctx.holds(spec.available_when, start):
            continue
        for name in ruleset.menus[spec.menu]:
            action = ruleset.actions[name]
            if not ctx.holds(action.available_when, start):
                continue
            for held, frame in ctx.slot_ways(action.slots, start):
                if not ctx.holds(spec.where, frame):
                    continue
                others = {slot: one for slot, one in held.items() if slot != spec.whom}
                for slots, who in ((held, held[spec.whom]), (others, "")):
                    ident = "/".join([PREFIX, moment, name, *slots.values()])
                    found[ident] = Order(ident, StandingOrder(
                        moment=moment, who=who, action=name, slots=others), slots)
    return list(found.values())


def words(ctx: LiveContext, one: Order) -> str:
    """An order as the player who gives it hears it."""
    lang, order, fight = ctx.book.lang, one.order, ctx.state.mode
    assert fight is not None
    spec, said = ctx.book.ruleset.orders[order.moment], lang.order(order.moment)
    who = str(ctx.field("actor", order.who, "name")) if order.who else said.anyone
    names = {spec.whom: who}
    for slot, held in order.slots.items():
        if held in ctx.book.items:
            names[slot] = ctx.book.items[held].name
        elif held in fight.combatants:
            names[slot] = str(ctx.field("actor", held, "name"))
        else:
            names[slot] = ctx.book.zones(fight.id)[held].name
    does = lang.action(order.action).ordered
    assert does is not None
    return lang.fill(said.given, {"who": who, "does": lang.fill(does, names)})


def occurs(ctx: LiveContext, moment: str, who: str) -> None:
    """A moment is there: everyone with an order for it carries it out, in the order of turns.

    Args:
        ctx: The rules context.
        moment: The moment.
        who: Whoever sets it off.
    """
    fight = ctx.state.mode
    assert fight is not None
    for ident in fight.order[fight.turn:] + fight.order[:fight.turn]:
        order = fight.combatants[ident].order
        if order is not None and order.moment == moment and order.who in ("", who):
            _carry_out(ctx, ident, order, who)


def _carry_out(ctx: LiveContext, ident: str, order: StandingOrder, who: str) -> None:
    """Carry out an order, if whoever gave it can pay for it and it can be done.

    What cannot be done costs nothing, and nobody hears of it.
    """
    ruleset, lang, fight = ctx.book.ruleset, ctx.book.lang, ctx.state.mode
    assert fight is not None
    spec, action = ruleset.orders[order.moment], ruleset.actions[order.action]
    budget, wanted = fight.combatants[ident].budget, {**order.slots, spec.whom: who}
    if any(budget.get(part, 0) < cost for part, cost in spec.cost.items()):
        return
    before, since = (ctx.current, ctx.facing, ctx.ordered), len(ctx.output.facts)
    ctx.current, ctx.facing, ctx.ordered = ident, None, True
    try:
        frame = next((at for held, at in ctx.slot_ways(action.slots, Frame(MODE))
                      if held == wanted), None)
        if frame is None or not all(ctx.holds(source, frame) for source in (
                spec.available_when, action.available_when, spec.where, spec.when,
                *action.legal_when.values())):
            return
        for part, cost in spec.cost.items():
            budget[part] -= cost
        tell_so(ctx, lang.fill(lang.order(order.moment).goes_off, {
            slot: str(ctx.field("actor", one, "name")) for slot, one in (
                ("name", ident), ("who", who))}))
        action_over(ctx)  # nobody chose this roll now, so it is not read back and cannot be stopped
        ctx.apply(action.do, frame)
    finally:
        ctx.current, ctx.facing, ctx.ordered = before
        if not ctx.ordered and len(ctx.output.facts) > since:
            ctx.output.ordered.append((since, len(ctx.output.facts)))
