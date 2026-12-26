"""The effect interpreter: runs a package's effects on a session through the state store.

``run`` takes a list of effects, the session's ``LiveContext`` and the
``Frame`` the effects stand in, and runs each effect with the handler the
registry names for it. A handler runs the effects inside its own through the
context (``LiveContext.apply``). Values that are expressions are evaluated with GEL,
every write goes through the store's gate, and what a run leaves besides
state changes (the reported changes, written lines, guard events and the
scene a ``goto`` names) is collected in the context's ``TurnOutput``.

The effect forms of the plan's section 4.11, point 6:

- ``if`` with ``then`` and ``else``: a condition that reads a flag nothing
  has set does not hold, as format 1 decides;
- ``for_each`` with ``in`` and ``as``: ``do`` runs once for each item, with
  the item bound under ``as``;
- ``roll``: dice from the game's random number port, with ``plus``, named
  for the effects after it as ``<name>.total``;
- ``check``: a check the ruleset resolves (``galdr.rules.checks``), whose
  outcomes run in an outcome frame where ``check.odds_permille`` is the
  chance the check had and ``check.band`` its odds band; the outcome is the
  tier's list, else its group's. An action's own check is resolved by
  ``galdr.rules.play``. A check in a ruleset's rule has a name instead, which
  the effects after it read as ``<name>.success``, ``<name>.crit``,
  ``<name>.natural`` and ``<name>.total``.

The other handlers: ``set`` and ``add`` (a counter's ``overflow`` decides a
value past its bounds), ``grant`` with an item's ``name`` and
``description``, ``damage`` and ``heal`` with an ``amount``, a number or an
expression such as a roll's total, ``crystallize``,
``goto``, ``save`` (a checkpoint; save slots come with the save files of
step 7.2), ``line`` (written words through the template engine, with the
player text guard and its fallback), ``direct`` (words for the narrator
alone, which stand with the turn's outcome) and ``keep_line``.

A ruleset's rules and an item's actions also have ``apply`` and ``remove``,
which give and take a condition (``galdr.rules.conditions``), ``spend`` and
``restore``, which change what is left of an actor's turn, ``place`` and
``engage``, which move an actor between zones and put two in melee
(``galdr.rules.spatial``), ``moment``, which a standing order can wait for
(``galdr.rules.standing_orders``), ``call``, and
``set`` on an actor's hit points, initiative and death saves. What they decide
is reported twice: as the changes a client shows and the journal keeps, with
numbers, and as facts in words for the narrator, without any.

``keep_line`` keeps the words that triggered the action, as heard: the
first words up to the player text flag's ``max_words``, cut at a word
boundary, and the player character who said them in an actor flag
(decision 34). Its reported change names the flag and the speaker and never
the words, so the journal's list of changes holds no player text; the
journal keeps the whole line with the input (decision 20).

The changes are reported as format 1 reports them, so a migrated game says
the same: a flag set, the time of day changed, a counter raised or lowered
(by an ``add`` whose amount is above 0, or a ``set`` above the old value),
a visit, an item, hit points and crystallized ability scores. An ability
weight, a secret variable, an initiative, what a turn has left and who is in
melee report nothing.

An effect the interpreter has no handler for raises ``EffectError``;
``unplayable`` lists them for a package before it is played.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from typing import Any

from galdr.core.nodes import EffectEvent
from galdr.core.state import CombatantState, HeldCondition, InventoryItem
from galdr.expr.dice_grammar import MAX_COUNT, Dice, parse_dice
from galdr.expr.evaluator import evaluate
from galdr.expr.lexer import ExprError
from galdr.expr.templates import render_line
from galdr.expr.typecheck import BOOL, INT, Decl
from galdr.pkg.expressions import (
    CHECK,
    IN_ENCOUNTER,
    MODE,
    NUMBERS,
    OUTCOME,
    PARAM_TYPES,
    RULE,
    SELF,
    STATE,
    Param,
    is_literal_value,
    needs_encounter,
)
from galdr.pkg.schemas import CheckArgs, Effect, RestoreArgs, SpendArgs, effect_name, nested
from galdr.rules.actors import SPEAKER, hp_band
from galdr.rules.announcer import announce, say, sound, tell
from galdr.rules.checks import CheckResult
from galdr.rules.conditions import beyond_healing, effective, give, take
from galdr.rules.context import Frame, LiveContext, NotThereError, SpokenLine
from galdr.rules.rulesets import Ruleset
from galdr.rules.spatial import engage, place
from galdr.rules.standing_orders import occurs
from galdr.rules.store import TIME_FLAG, VISIT_PREFIX, WEIGHT_PREFIX

__all__ = [
    "REGISTRY",
    "EffectError",
    "conditions_over",
    "first_words",
    "for_who_spoke",
    "outcome_effects",
    "report",
    "run",
    "set_number",
    "unplayable",
]


class EffectError(Exception):
    """An effect the interpreter cannot run."""


Handler = Callable[[Effect, LiveContext, Frame], Frame]


def run(effects: Sequence[Effect], ctx: LiveContext, frame: Frame) -> None:
    """Run effects in order; a ``roll`` binds its name for the effects after it.

    One that aims at or reads a combatant who is not in the encounter being
    played, since their ``when`` did not hold as it began, does nothing.

    Args:
        effects: The effects.
        ctx: The session's rules context.
        frame: Where the effects stand.

    Raises:
        EffectError: An effect has no handler.
        StoreError: A write the store's gate refuses.
        ExprError: An expression cannot be evaluated.
    """
    for effect in effects:
        name = effect_name(effect)
        handler = REGISTRY.get(name)
        if handler is None:
            raise EffectError(f"the effect {name} cannot be played yet")
        try:
            frame = handler(effect, ctx, frame)
        except NotThereError:
            continue


def outcome_effects(outcomes: dict[str, list[Effect]], quality: str,
                    success: bool) -> list[Effect]:
    """The effects of a check's outcome: its tier's list, else its group's."""
    if quality in outcomes:
        return outcomes[quality]
    return outcomes.get("success" if success else "failure", [])


def report(ctx: LiveContext, kind: str, **slots: Any) -> None:
    """Report a state change, which ``effects.<kind>`` in the language package words."""
    ctx.output.events.append(EffectEvent(kind=kind, slots=slots))


def _value(ctx: LiveContext, target: str, value: Any, frame: Frame) -> Any:
    decl = ctx.book.decls.variables[target]
    if is_literal_value(decl, value):
        return value
    return evaluate(ctx.book.assignment(target, value, frame).tree, ctx, frame.names)


def _write_counter(ctx: LiveContext, path: str, new: int, raised: bool) -> None:
    store = ctx.book.store
    new = store.bounded(path, new)
    store.write(ctx.state, path, new, ctx.speaker)
    name = path.removeprefix("counter.")
    counter = store.counter(path)
    assert counter is not None
    if name.startswith(WEIGHT_PREFIX) or counter.secret:
        return
    if name.startswith(VISIT_PREFIX):
        place = ctx.state.world.locations[name.removeprefix(VISIT_PREFIX)]
        report(ctx, "location_visited", location=place.name)
        return
    report(ctx, "counter_raised" if raised else "counter_lowered", name=name, now=new)


def _number(ctx: LiveContext, source: int | str, frame: Frame) -> int:
    """A whole number, or the expression that gives one."""
    value = ctx.evaluate(source, frame, INT) if isinstance(source, str) else source
    assert isinstance(value, int)
    return value


def _actor(ctx: LiveContext, source: str, frame: Frame) -> str:
    """The actor an expression in a rule names."""
    ident = ctx.evaluate(source, frame, PARAM_TYPES["actor"])
    if not isinstance(ident, str):
        raise EffectError(f"'{source}' is nobody, and an effect needs someone")
    ctx.there(ident)
    return ident


def _combatant(ctx: LiveContext, ident: str) -> CombatantState:
    """Someone in the encounter being played."""
    assert ctx.state.mode is not None
    return ctx.state.mode.combatants[ident]


def _name(ctx: LiveContext, ident: str) -> str:
    """An actor's name, as a rule reads it."""
    return str(ctx.field("actor", ident, "name"))


def _set_field(ctx: LiveContext, ident: str, name: str, value: Any) -> None:
    """A ruleset's ``set`` on a field of an actor."""
    if name in ctx.book.ruleset.info.actor.fields:
        ctx.set_mark(ident, name, value)
        return
    if name == "hp":
        _set_hp(ctx, ident, value)
        return
    if name.startswith(NUMBERS):
        set_number(ctx, ident, name.removeprefix(NUMBERS), value)
        return
    combatant = _combatant(ctx, ident)
    if name in ("death_s", "death_f"):
        value = max(0, value)
    if name in ("death_s", "death_f") and value > getattr(combatant, name):
        kind = "death_save_made" if name == "death_s" else "death_save_failed"
        report(ctx, kind, name=_name(ctx, ident), now=value)
        tell(ctx, kind, of=ident, name=_name(ctx, ident))
    setattr(combatant, name, value)


def _set_hp(ctx: LiveContext, ident: str, value: int) -> None:
    """Set an actor's hit points where they are kept, and report what changed.

    They stay from 0 to the most the actor can have. A rule that sets as
    many as there were says that the blow did no harm.
    """
    old, most = ctx.field("actor", ident, "hp"), ctx.field("actor", ident, "hp_max")
    assert isinstance(old, int) and isinstance(most, int)
    same, value = value == old, max(0, min(value, most))
    if ident in ctx.state.party:
        ctx.book.store.write_hp(ctx.state, value, ident)
    else:
        ctx.book.creatures.write_hp(ctx.state, ident, value)
    name = _name(ctx, ident)
    if same and ctx.state.mode is not None:
        report(ctx, "unharmed", name=name)
        tell(ctx, "unharmed", of=ident, name=name)
    if value == old:
        return
    report(ctx, "creature_hp_gained" if value > old else "creature_hp_lost",
           name=name, amount=abs(value - old), now=value)
    if value > 0:  # at 0 the condition that follows says how it went
        _hurt_aloud(ctx, ident, old, value, most)


def set_number(ctx: LiveContext, ident: str, name: str, value: int) -> None:
    """Set someone's number of the game's own, within its limits, and report what changed.

    The narrator is told only when the number has come to another of its words.
    """
    spec, old = ctx.book.ruleset.numbers[name], ctx.number(ident, name)
    value = ctx.number_within(ident, name, value)
    if value == old:
        return
    ctx.kept_numbers(ident, name)[name] = value
    who = _name(ctx, ident)
    called = spec.name or ctx.book.lang.pack.rule_numbers[name]
    report(ctx, "number_changed", name=who, number=called, now=value)
    word = spec.word(value)
    if ctx.state.mode is not None and word != spec.word(old):
        tell(ctx, "number", of=ident, name=who, word=word)


def _set(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Give variables their values; each is worked out from how things were before any changed."""
    store, given = ctx.book.store, effect.set or {}
    if frame.place in (RULE, MODE):
        fields = [(_actor(ctx, path.partition(".")[0], frame), path.partition(".")[2],
                   ctx.evaluate(source, frame) if isinstance(source, str) else source)
                  for path, source in given.items()]
        for ident, field, value in fields:
            _set_field(ctx, ident, field, value)
        return frame
    values = {path: _value(ctx, path, source, frame) for path, source in given.items()}
    unfilled: list[str] = []
    for path, value in values.items():
        if path.startswith("counter."):
            old = store.read(ctx.state, path, ctx.speaker)
            _write_counter(ctx, path, value, value > old)
            continue
        flag = store.flag(path)
        assert flag is not None
        store.write(ctx.state, path, value, ctx.speaker)
        name = path.removeprefix("flag.")
        if flag.secret or flag.player_text:
            continue
        if name == TIME_FLAG and flag.type == "enum":
            report(ctx, "time_changed", value=value)
        elif "{{" in (text := store.rendering(path, value)):
            unfilled.append(text)
        elif text:
            report(ctx, "flag_set", text=text)
    for text in unfilled:  # it may read another variable that got its value here
        if filled := ctx.filled(text, Frame(STATE)):
            report(ctx, "flag_set", text=filled)
    return frame


def _add(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    store = ctx.book.store
    amounts = {path: source if isinstance(source, int) else _value(ctx, path, source, frame)
               for path, source in (effect.add or {}).items()}
    for path, amount in amounts.items():
        old = store.read(ctx.state, path, ctx.speaker)
        _write_counter(ctx, path, old + amount, amount > 0)
    return frame


def _grant(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.grant or {}
    name = str(args["name"])
    description = str(args.get("description", ""))
    actor = ctx.acting(args.get("target"))
    ctx.state.party[actor].inventory.append(InventoryItem(name=name, description=description))
    report(ctx, "item_gained", item=name)
    return frame


def _hp(sign: int) -> Handler:
    def handle(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
        args = (effect.damage if sign < 0 else effect.heal) or {}
        given = args["amount"]
        assert isinstance(given, int | str)
        amount = sign * max(0, _number(ctx, given, frame))
        target, creatures = args.get("target"), ctx.book.creatures
        if amount > 0 and _bars_healing(ctx, target):
            return frame
        if target in creatures.lasting:
            block = creatures.block(ctx.state, target)
            assert block is not None
            old, most = creatures.hp(ctx.state, target), block.hp.fixed
            now = max(0, min(most, old + amount))
            creatures.write_hp(ctx.state, target, now)
            report(ctx, "creature_hp_gained" if amount > 0 else "creature_hp_lost",
                    name=creatures.name(ctx.state, target), amount=abs(amount), now=now)
            _hurt_aloud(ctx, target, old, now, most)
            return frame
        actor = ctx.acting(target)
        character = ctx.state.party[actor]
        old, now = character.hp, max(0, min(character.max_hp, character.hp + amount))
        ctx.book.store.write_hp(ctx.state, now, actor)
        report(ctx, "hp_gained" if amount > 0 else "hp_lost", amount=abs(amount), now=now)
        _hurt_aloud(ctx, actor, old, now, character.max_hp)
        return frame

    return handle


def _hurt_aloud(ctx: LiveContext, ident: str, old: int, now: int, most: int) -> None:
    """Say how hurt someone is after a ``damage`` or a ``heal`` that changed it.

    In a scene only the announcer says it: the narrator is given facts in an
    encounter, and elsewhere what the action says of itself.
    """
    if now == old:
        return
    band = ctx.book.lang.pack.enum_words.get("hp_band", {}).get(hp_band(now, most), "")
    key, slots = "healed" if now > old else "hurt", {"name": _name(ctx, ident), "hp_band": band}
    if ctx.state.mode is not None:
        tell(ctx, key, of=ident, **slots)
    else:
        say(ctx, key, **slots)


def _bars_healing(ctx: LiveContext, target: Any) -> bool:
    """Whether whoever a ``heal`` names has a condition no healing helps, such as death."""
    ident = target if target in ctx.book.creatures.lasting else ctx.acting(target)
    return beyond_healing(ctx.book.ruleset, ctx.state, ident)


def _crystallize(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    actor = ctx.acting((effect.crystallize or {}).get("target"))
    if ctx.state.party[actor].crystallize_stats(ctx.book.ruleset):
        report(ctx, "stats_crystallized")
    else:
        report(ctx, "stats_already_crystallized")
    return frame


def gain_levels(ctx: LiveContext, actor: str, level: int) -> bool:
    """Raise a player character to a level, one at a time.

    Each level adds what the ruleset's ``progression.yaml`` says to the most hit points and to
    those left, unless there are none. A number of theirs that lasts and has changed goes up by
    as much as what it begins with does.

    Args:
        ctx: The session's rules context.
        actor: The player character.
        level: The level; the ruleset's last one stands for any above it.

    Returns:
        Whether they gained any: not when they have it already, or are beyond healing.
    """
    ruleset, pc = ctx.book.ruleset, ctx.state.party[actor]
    level = min(level, ruleset.highest_level)
    if ctx.level(actor) >= level or beyond_healing(ruleset, ctx.state, actor):
        return False
    assert ruleset.progression is not None
    lasting = [name for name, number in ruleset.numbers.items() if number.lasting]
    began = {name: ctx.number_start(actor, name) for name in lasting}
    while ctx.level(actor) < level:
        pc.level = ctx.level(actor) + 1
        more = _number(ctx, ruleset.progression.hp_per_level, Frame(RULE).bind(SELF, actor))
        pc.max_hp += more
        if pc.hp > 0:
            ctx.book.store.write_hp(ctx.state, pc.hp + more, actor)
    for name in lasting:
        if name in pc.numbers:
            pc.numbers[name] = ctx.number_within(
                actor, name, pc.numbers[name] + ctx.number_start(actor, name) - began[name])
    report(ctx, "level_gained", name=pc.name, now=pc.level)
    return True


def _level_up(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Raise every player character one level, or to one."""
    args = effect.level_up
    assert args is not None
    risen = [pc.name for actor, pc in ctx.state.party.items()
             if gain_levels(ctx, actor, args.to or ctx.level(actor) + 1)]
    if risen:
        say(ctx, "level_gained", names=ctx.book.lang.words.join(risen, ctx.book.lang.words.and_))
    return frame


def _goto(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    ctx.output.goto = effect.goto
    return frame


def _start(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Name the encounter that begins when these effects have run (``galdr.story.runner``)."""
    assert effect.start is not None
    if ctx.output.start is not None or ctx.output.goto is not None:
        raise EffectError(f"the encounter {effect.start.encounter} cannot begin: the effects "
                          "already lead somewhere else")
    ctx.output.start = effect.start.encounter
    return frame


def _call(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Run a ruleset's rule, which reads its parameters and none of the caller's names."""
    args = effect.call
    assert args is not None
    rule = ctx.book.ruleset.rules[args.rule]
    ctx.output.called.append(args.rule)
    inner = Frame(RULE)
    for name, kind in rule.params.items():
        value = args.with_[name]
        if isinstance(value, str):
            try:
                value = ctx.evaluate(value, frame, PARAM_TYPES[kind])
            except ExprError as exc:
                if exc.code != "expr.unset" or frame.place in IN_ENCOUNTER:
                    raise
                value = None  # nobody has spoken in the scene yet, or the flag is not set
        if kind == "actor" and isinstance(value, str):
            ctx.there(value)
        inner = inner.bind(Param(name, Decl(type=PARAM_TYPES[kind])), value)
    ctx.apply(rule.do, inner)
    return frame


def _exit(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Name the exit the encounter ends by; ``galdr.story.runner`` then leaves by it."""
    ctx.output.leaving = effect.exit
    return frame


def _apply(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Give an actor a condition; it is reported when the actor did not have it."""
    args, fight = effect.apply, ctx.state.mode
    assert args is not None and fight is not None
    target = _actor(ctx, args.target, frame)
    of = _actor(ctx, args.of, frame) if args.of is not None else target
    acting = fight.order[fight.turn] if fight.order and not ctx.between else None
    new = HeldCondition(
        id=args.condition, levels=args.levels, until=args.until,
        of=of if args.until is not None else "",
        skip=args.until == "turn_end" and of == acting,
        source=_actor(ctx, args.source, frame) if args.source is not None else "",
    )
    if give(ctx.book.ruleset, ctx.book.creatures, ctx.state, target, new):
        _condition(ctx, "condition_gained", target, args.condition)
    levels = ctx.book.ruleset.conditions[args.condition].levels
    if levels is not None and levels.at_max is not None and any(
            one.id == args.condition and one.levels >= levels.max
            for one in effective(ctx.book.ruleset, ctx.state, target)):
        last = HeldCondition(id=levels.at_max)
        if give(ctx.book.ruleset, ctx.book.creatures, ctx.state, target, last):
            _condition(ctx, "condition_gained", target, levels.at_max)
    return frame


def _remove(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.remove
    assert args is not None
    target = _actor(ctx, args.target, frame)
    if take(ctx.book.ruleset, ctx.state, target, args.condition) and not args.quiet:
        _condition(ctx, "condition_lost", target, args.condition)
    return frame


def _condition(ctx: LiveContext, kind: str, ident: str, condition: str) -> None:
    """Report that someone got a condition or lost one, and tell the narrator."""
    word = ctx.book.lang.pack.conditions[condition]
    report(ctx, kind, name=_name(ctx, ident), condition=word)
    tell(ctx, kind, of=ident, which=condition, name=_name(ctx, ident), condition=word)


def conditions_over(ctx: LiveContext, over: Sequence[tuple[str, str]]) -> None:
    """Report the conditions that ended by themselves (``galdr.rules.conditions.expire``)."""
    for ident, condition in over:
        _condition(ctx, "condition_lost", ident, condition)


def _spend(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    assert effect.spend is not None
    _change_budget(ctx, effect.spend, frame, -1)
    return frame


def _restore(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    assert effect.restore is not None
    if effect.restore.recharge is not None:
        _recharge(ctx, effect.restore, frame)
    else:
        _change_budget(ctx, effect.restore, frame, 1)
    return frame


def _recharge(ctx: LiveContext, args: RestoreArgs, frame: Frame) -> None:
    """Fill the devices a player character carries that these rests recharge; no other has any."""
    ident = _actor(ctx, args.target, frame)
    if ident not in ctx.state.party:
        return
    for held in ctx.field("actor", ident, "items"):
        item = ctx.book.items[held]
        if item.charges is None or item.recharge not in (args.recharge or ()):
            continue
        most = item.charges.max
        if ctx.charges(ident, held) < most:
            ctx.state.party[ident].charges[held] = most
            report(ctx, "charges_regained", item=item.name, now=most)


def _change_budget(ctx: LiveContext, args: SpendArgs | RestoreArgs, frame: Frame,
                   sign: int) -> None:
    """Spend a part of an actor's turn or give it back, between nothing and all of it.

    A number of the game's own is spent and given back too, and given back
    whole it is as it began, or stays where it is above that.
    """
    ident = _actor(ctx, args.target, frame) if frame.place in IN_ENCOUNTER \
        else ctx.acting(args.target)
    if args.resource in ctx.book.ruleset.numbers:
        now = ctx.number(ident, args.resource)
        most = max(0, ctx.number_start(ident, args.resource) - now)
        amount = most if args.amount is None else max(0, _number(ctx, args.amount, frame))
        set_number(ctx, ident, args.resource, now + sign * amount)
        return
    combatant = _combatant(ctx, ident)
    parts = ctx.book.ruleset.info.actor.budget
    if args.resource is None:
        kept = args.keep or () if isinstance(args, SpendArgs) else ()
        combatant.budget.update({part: most if sign > 0 else 0
                                 for part, most in parts.items() if part not in kept})
        return
    most = parts[args.resource]
    amount = most if args.amount is None else max(0, _number(ctx, args.amount, frame))
    now = combatant.budget.get(args.resource, 0) + sign * amount
    combatant.budget[args.resource] = max(0, min(most, now))


def _place(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    """Move an actor to a zone, out of melee.

    One that stands there already does not move, and in an encounter without
    zones nobody does.
    """
    args, fight = effect.place, ctx.state.mode
    assert args is not None and fight is not None
    zones = ctx.book.zones(fight.id)
    if not zones:
        return frame
    target = _actor(ctx, args.target, frame)
    zone = ctx.evaluate(args.zone, frame, PARAM_TYPES["zone"])
    assert isinstance(zone, str)
    if place(fight, target, zone):
        slots = {"name": _name(ctx, target), "zone": zones[zone].name}
        report(ctx, "moved", **slots)
        tell(ctx, "moved", of=target, **slots)
    return frame


def _engage(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args, fight = effect.engage, ctx.state.mode
    assert args is not None and fight is not None
    engage(fight, _actor(ctx, args.a, frame), _actor(ctx, args.b, frame))
    return frame


def _moment(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.moment
    assert args is not None
    occurs(ctx, args.id, _actor(ctx, args.who, frame))
    return frame


def _announce(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    assert effect.announce is not None
    announce(ctx, effect.announce, frame)
    return frame


def _cue(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    assert effect.cue is not None
    sound(ctx, effect.cue.id, last=effect.cue.last)
    return frame


def _save(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    ctx.output.saved = True
    return frame


def _line(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.line
    assert args is not None
    template = ctx.book.template(args.text, frame)
    fallback = ctx.book.template(args.fallback, frame) if args.fallback is not None else None
    guard = ctx.book.guard(ctx.scene) if template.player_text else None
    rendered = render_line(template, ctx, ctx.book.words, guard=guard, fallback=fallback,
                           names=frame.names, marker=ctx.book.lang.text("prompt.player_text"))
    if rendered.breach is not None:
        ctx.output.guards.append((rendered.breach, rendered.breached))
    if rendered.text:
        ctx.output.say(SpokenLine(
            cast=args.cast, text=rendered.text, history=rendered.history,
            player_text=template.player_text and rendered.breach is None, template=args.text,
        ))
    return frame


def _direct(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    assert effect.direct is not None
    text = ctx.filled(effect.direct.text, frame).strip()
    if text:
        ctx.direct(text)
    return frame


def _if(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    branch = effect.then if ctx.holds(effect.if_, frame) else effect.else_
    ctx.apply(branch or [], frame)
    return frame


def _for_each(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.for_each
    assert args is not None
    decl, items = ctx.each(args.in_, frame)
    local = (args.as_, decl)
    for item in items:
        inner = frame.bind(local, item)
        if not ctx.holds(args.where, inner):
            continue
        ctx.apply(args.do, inner)
        if args.first:
            break
    return frame


def _roll(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.roll
    assert args is not None
    written, more = args.dice, 0
    if args.weapon is not None:
        weapon = ctx.book.items[str(ctx.evaluate(args.weapon, frame, PARAM_TYPES["item"]))]
        if weapon.damage is None:
            raise EffectError(f"{weapon.name} is no weapon")
        written, more = weapon.damage, weapon.damage_bonus or 0
    assert written is not None
    dice = parse_dice(written)
    if args.crit is not None and ctx.evaluate(args.crit, frame, BOOL):
        dice = Dice(dice.count * 2, dice.sides, dice.keep, dice.kept * 2)
    if args.times is not None:
        count = min(MAX_COUNT, dice.count * max(0, _number(ctx, args.times, frame)))
        if not count:
            return frame.bind(args.name, {"total": 0 if args.plus is None
                                          else _number(ctx, args.plus, frame)})
        dice = Dice(count, dice.sides)
    total, _ = ctx.roll(dice, args.name)
    total += more
    if args.plus is not None:
        total += _number(ctx, args.plus, frame)
    return frame.bind(args.name, {"total": total})


def _check(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.check
    assert args is not None
    result = ctx.check(args, frame)
    if args.name is not None:
        _report_roll(ctx, args, result, frame)
        return frame.bind((args.name, CHECK), {
            "success": result.success, "crit": result.crit, "natural": result.face,
            "total": result.total,
        })
    outer = (ctx.odds_permille, ctx.band)
    ctx.odds_permille, ctx.band = result.odds_permille, result.band
    try:
        listed = outcome_effects(args.outcomes, result.tier, result.success)
        ctx.apply(listed, Frame(OUTCOME, frame.locals_, frame.names))
    finally:
        ctx.odds_permille, ctx.band = outer
    return frame


def _report_roll(ctx: LiveContext, args: CheckArgs, result: CheckResult, frame: Frame) -> None:
    """Report how a roll in a rule went.

    One without an ability, such as a death save, is known by what it leads to.
    """
    assert args.by is not None
    kind = ctx.book.ruleset.kind(args.use)
    if kind.versus != "ac":
        if result.ability is not None:
            what = "save" if kind.proficiency == "save" else "check"
            tell(ctx, f"{what}_{'made' if result.success else 'failed'}",
                 of=_actor(ctx, args.by, frame), name=_name(ctx, _actor(ctx, args.by, frame)))
        return
    assert args.target is not None and args.weapon is not None
    kind = "attack_missed" if not result.success else \
        "attack_crit" if result.crit else "attack_hit"
    weapon = ctx.evaluate(args.weapon, frame, PARAM_TYPES["item"])
    slots = {"name": _name(ctx, _actor(ctx, args.by, frame)),
             "target": _name(ctx, _actor(ctx, args.target, frame)),
             "weapon": ctx.book.items[str(weapon)].name}
    report(ctx, kind, **slots)
    tell(ctx, kind, of=_actor(ctx, args.by, frame), **slots)


def _keep_line(effect: Effect, ctx: LiveContext, frame: Frame) -> Frame:
    args = effect.keep_line
    assert args is not None
    store = ctx.book.store
    flag = store.flag(args.text)
    assert flag is not None and flag.max_words is not None
    kept = first_words(ctx.line, flag.max_words)
    store.write(ctx.state, args.text, kept)
    store.write(ctx.state, args.speaker, ctx.speaker)
    ctx.output.kept.append(args.text)
    key = args.text.removeprefix("flag.")
    if ctx.speaker is None:
        report(ctx, "line_kept_no_speaker", key=key)
    else:
        report(ctx, "line_kept", key=key, speaker=ctx.book.actor_name(ctx.speaker))
    return frame


def first_words(line: str, cap: int) -> str:
    """The first ``cap`` words of a line, cut at a word boundary.

    Words are what whitespace separates; the line keeps its own spacing and
    punctuation up to the end of the last word kept.
    """
    ends = [match_end for _, match_end in _words(line)]
    if len(ends) <= cap:
        return line.strip()
    return line[:ends[cap - 1]].strip()


def _words(line: str) -> Iterator[tuple[int, int]]:
    start: int | None = None
    for index, char in enumerate(line):
        if char.isspace():
            if start is not None:
                yield start, index
                start = None
        elif start is None:
            start = index
    if start is not None:
        yield start, len(line)


# The effects only a ruleset's rules and an item's actions have.
RULES_ONLY = ("apply", "remove", "spend", "place", "engage", "moment")
# The effects that act on one actor, which their ``target`` names; ``speaker`` by default.
ACTOR_EFFECTS = ("grant", "damage", "heal", "crystallize")

REGISTRY: dict[str, Handler] = {
    "set": _set,
    "add": _add,
    "grant": _grant,
    "damage": _hp(-1),
    "heal": _hp(1),
    "crystallize": _crystallize,
    "level_up": _level_up,
    "goto": _goto,
    "start": _start,
    "call": _call,
    "apply": _apply,
    "remove": _remove,
    "spend": _spend,
    "restore": _restore,
    "place": _place,
    "engage": _engage,
    "moment": _moment,
    "save": _save,
    "line": _line,
    "direct": _direct,
    "if": _if,
    "for_each": _for_each,
    "roll": _roll,
    "check": _check,
    "keep_line": _keep_line,
    "announce": _announce,
    "cue": _cue,
    "exit": _exit,
}


def unplayable_check(ruleset: Ruleset, use: str) -> Iterator[str]:
    """Why a check the compiler typed cannot be played yet.

    Args:
        ruleset: The game's ruleset.
        use: The check kind.

    Yields:
        A reason when the kind rolls with or against actors (step 7).
    """
    if use in ruleset.checks.kinds and ruleset.kind(use).versus != "dc":
        yield f"a {use} needs actors to roll with or against, which come in step 7"


def for_who_spoke(effects: Sequence[Effect]) -> Iterator[str]:
    """Why effects cannot run in a party of several while nobody has spoken.

    Args:
        effects: The effects; those nested in them are read too.

    Yields:
        A reason for each effect that acts on the player character who spoke.
    """
    for effect in nested(effects):
        for name in ("damage", "heal", "grant", "crystallize", "restore"):
            args = getattr(effect, name)
            if args is not None and SPEAKER == (
                    args.target if isinstance(args, RestoreArgs) else args.get("target") or SPEAKER):
                yield (f"{name} needs a target here; nobody has spoken yet, and the party has "
                       "several player characters")
        if effect.check is not None:
            yield "a check rolls for the player character who spoke, and nobody has spoken yet"
        if f"counter.{WEIGHT_PREFIX}" in effect.model_dump_json(
                exclude_none=True, exclude={"then", "else_", "for_each", "check"}):
            yield ("an ability weight belongs to the player character who spoke, and nobody has "
                   "spoken yet")


def _starts_and_leaves(effects: Sequence[Effect]) -> bool:
    """Whether a ``start`` in a list can run together with another or with a ``goto``.

    The branches of one ``if`` and the outcomes of one check exclude each
    other, so they are read one at a time.
    """
    ways = [{effect_name(inner) for inner in nested([effect])} & {"start", "goto"}
            for effect in effects]
    ways = [way for way in ways if way]
    return len(ways) > 1 and any("start" in way for way in ways)


def _unplayable_restore(args: RestoreArgs, ruleset: Ruleset, pcs: Collection[str]) -> Iterator[str]:
    """Why a scene cannot give something back: it can give a player character a lasting number."""
    if args.target != SPEAKER and args.target not in pcs:
        yield f"restore targets {args.target!r}, which is neither speaker nor a player character"
    number = ruleset.numbers.get(args.resource or "")
    if number is None or not number.lasting:
        yield ("restore in a scene names a resource that is one of the lasting numbers in "
               "rules.yaml, the only one there is outside an encounter")
    if isinstance(args.amount, str) or args.amount is not None and args.amount <= 0:
        yield "restore in a scene takes an amount, a whole number above 0, or none for all of it"


def unplayable(effects: Sequence[Effect], ruleset: Ruleset, pcs: Collection[str] = (),
               creatures: Collection[str] = ()) -> Iterator[str]:
    """Why each effect in a list, nested lists included, cannot be played yet.

    Args:
        effects: The effects.
        ruleset: The game's ruleset, which its checks are played under.
        pcs: The player characters' ids, which a ``target`` may name
            besides ``speaker``.
        creatures: The ids of the cast members with a stat block, which
            ``damage`` and ``heal`` may also name.

    Yields:
        One reason per effect the interpreter cannot run as written.
    """
    if _starts_and_leaves(effects):
        yield "start stands with another start or a goto on the same way, and only one can be taken"
    for effect in effects:
        name = effect_name(effect)
        if name in RULES_ONLY:
            yield f"{name} stands in a ruleset's rules and in an item's actions, not in a scene"
            continue
        if name == "exit":
            yield "exit stands in an encounter's clock and in its own actions, not in a scene"
            continue
        if name not in REGISTRY:
            yield f"the effect {name} cannot be played yet"
            continue
        if name in ACTOR_EFFECTS:
            target = (getattr(effect, name) or {}).get("target", SPEAKER)
            if name in ("damage", "heal"):
                if target != SPEAKER and target not in pcs and target not in creatures:
                    yield (f"{name} targets {target!r}, which is neither speaker, a player "
                           "character nor a cast member with a stat block")
            elif target != SPEAKER and target not in pcs:
                yield f"{name} targets {target!r}, which is neither speaker nor a player character"
        if effect.restore is not None:
            yield from _unplayable_restore(effect.restore, ruleset, pcs)
        elif name == "grant":
            args = effect.grant or {}
            if "name" not in args or not set(args) <= {"name", "description", "target"}:
                yield "grant takes an item's name and description until items are content"
        elif name in ("damage", "heal"):
            args = (effect.damage if name == "damage" else effect.heal) or {}
            amount = args.get("amount")
            if not {"amount"} <= set(args) <= {"amount", "target"} \
                    or not isinstance(amount, int | str) or isinstance(amount, bool) \
                    or (isinstance(amount, int) and amount <= 0):
                yield (f"{name} takes an amount, a whole number above 0 or an expression that "
                       "gives one, such as a roll's total")
        elif name == "crystallize" and set(effect.crystallize or {}) - {"target"}:
            yield "crystallize takes no arguments but its target"
        elif effect.level_up is not None:
            if ruleset.progression is None:
                yield (f"level_up needs a progression.yaml in the ruleset, and {ruleset.ref} "
                       "has none")
            elif (effect.level_up.to or 0) > ruleset.highest_level:
                yield (f"level_up goes to level {effect.level_up.to}, and the last level of "
                       f"{ruleset.ref} is {ruleset.highest_level}")
        elif name == "check":
            args_check = effect.check
            assert args_check is not None
            yield from unplayable_check(ruleset, args_check.use)
            for listed in args_check.outcomes.values():
                yield from unplayable(listed, ruleset, pcs, creatures)
        elif name == "if":
            yield from unplayable(effect.then or [], ruleset, pcs, creatures)
            yield from unplayable(effect.else_ or [], ruleset, pcs, creatures)
        elif effect.call is not None:
            if why := needs_encounter(ruleset, effect.call.rule):
                yield f"the rule {effect.call.rule} cannot be called in a scene: {why}"
        elif name == "for_each":
            assert effect.for_each is not None
            if any(inner.start is not None for inner in nested(effect.for_each.do)):
                yield "start stands in a for_each, and an encounter begins once"
            yield from unplayable(effect.for_each.do, ruleset, pcs, creatures)

