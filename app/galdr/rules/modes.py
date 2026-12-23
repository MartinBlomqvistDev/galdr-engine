"""The static check of a ruleset's rules, actions and modes.

A mode is a small state machine that an encounter is played in
(``galdr.story.runner``). ``rule_issues`` finds, before anyone plays it:

- a state, menu, action or rule that does not exist, and a name used twice;
- rules that call each other in a circle, which would never end;
- a way around the states that passes neither ``await`` nor ``advance``,
  which the engine would run for ever between two players' lines;
- a state from which neither ``advance`` nor an exit can be reached, where the
  rounds would never pass and the encounter never time out;
- an awaited menu in which a player could be left with nothing to choose;
- a condition that names a check kind, an ability or a condition that does not
  exist, and conditions that imply each other in a circle;
- a tactics table with a step that is not on the menu, or that lacks what its
  action asks for;
- every expression and effect, with the names its place reads
  (``galdr.pkg.expressions.RuleWalker``).

A game's encounter must have an exit of every name its mode's routes leave by,
and ``timeout`` (``ModeSpec.exits``); the package compiler checks that.

A game that changes its ruleset in a ``rules.yaml`` is checked in the same way,
the whole ruleset as it plays it: what it puts in place of an entry must fit
the entries it leaves as they are.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

from galdr.expr.lexer import ExprError
from galdr.expr.typecheck import INT, Decl, Declarations, Sink, check_derived, id_of
from galdr.pkg.expressions import (
    AIMED,
    CHARGES,
    MODE,
    PARAM_TYPES,
    RULE,
    Param,
    RuleWalker,
    actor_fields,
    asks_source,
    brought,
    check_start,
    every_actor,
    rule_declarations,
)
from galdr.pkg.loader import DataPath, PackageIssue, SourceDoc
from galdr.pkg.schemas import (
    Condition,
    ConditionModifier,
    ModeSpec,
    RuleAction,
    RuleOrder,
    nested,
)

if TYPE_CHECKING:
    from galdr.expr.templates import TemplateWords
    from galdr.rules.rulesets import Entry, Ruleset

__all__ = ["START", "always_there", "rule_issues"]

START = "start"


def rule_issues(ruleset: Ruleset, decls: Declarations | None = None,
                words: TemplateWords | None = None) -> list[PackageIssue]:
    """Every fault in how a ruleset's modes are played.

    Args:
        ruleset: The ruleset, by itself or as a game changes it.
        decls: What a rule of the game reads; what the ruleset's own read when
            None.
        words: The words of the game's language, which what a rule announces
            needs; without them that is not checked.

    Returns:
        One issue per fault; none for a ruleset without modes. One in the
        ruleset's own files says that the game's ``rules.yaml`` brought it.
    """
    issues = _Check(ruleset, decls or rule_declarations(ruleset), words).run()
    own = ruleset.files.own
    return issues if own is None else [
        issue if issue.file == own.file else issue.model_copy(update={
            "message": f"with what {own.file} changes, {issue.message}"})
        for issue in issues]


class _Check:
    """Collects the faults of one ruleset."""

    def __init__(self, ruleset: Ruleset, decls: Declarations,
                 words: TemplateWords | None) -> None:
        self.ruleset = ruleset
        self.files = ruleset.files
        self.walker = RuleWalker(decls, words, ruleset=ruleset)

    def run(self) -> list[PackageIssue]:
        try:
            check_derived(self.walker.decls)
        except ExprError as exc:
            self.issue(*self.stated("actor", "derived"), "err.expression", exc.message)
        actor, fields = self.ruleset.info.actor, actor_fields(self.ruleset)
        for name in sorted(set(actor.fields) & set(every_actor(self.ruleset))):
            self.issue(*self.stated("actor", "fields", name), "err.duplicate_id",
                       f"every actor already has {name}; give the field a name of its own.")
        if actor.spent_for_advantage is not None:
            self.known(*self.stated("actor", "spent_for_advantage"), "the field",
                       actor.spent_for_advantage, actor.fields)
        for name in sorted(set(actor.derived) & set(fields)):
            self.issue(*self.stated("actor", "derived", name), "err.duplicate_id",
                       f"every actor already has {name}; give the derived value a name of its own.")
        if actor.unarmoured is not None:
            self.known(*self.stated("actor", "unarmoured", "ability"), "the ability",
                       actor.unarmoured.ability, self.ruleset.abilities)
        elif any(kind.versus == "ac" for kind in self.ruleset.checks.kinds.values()):
            self.issue(self.files.info, ("actor",), "err.missing_field", (
                "a check is made against an armour class, so unarmoured must give that of someone "
                "whose file has none."))
        checks = self.ruleset.checks
        others = {tier.id for tier in checks.contest_tiers + checks.group_tiers}
        for index, tier in enumerate(checks.tiers):
            if tier.id in others:
                self.issue(*self.stated("tiers", index, "id"), "err.duplicate_id",
                           f"a contest or a group check has the tier {tier.id} already.")
        info = self.ruleset.info
        if info.bands_alone:
            self.issue(*self.stated("range_bands"), "err.missing_field",
                       "range_bands and weapon_range come together.")
        for kind in ("melee", "ranged"):
            band = getattr(info.weapon_range, kind, None)
            if band is not None:
                self.known(*self.stated("weapon_range", kind), "the range band", band,
                           info.range_bands)
        self.conditions()
        self.numbers()
        self.progression()
        self.rules()
        self.actions()
        self.orders()
        for mode in self.files.modes.values():
            self.mode(mode.doc, mode.path, mode.value)
        for name, table in self.files.tactics.items():
            self.walker.tactics(table.doc, {name: table.value})
        return self.walker.found()[1]

    def stated(self, *path: str | int) -> tuple[SourceDoc, DataPath]:
        """Where something of ``ruleset.yaml`` is said: in the game's file if that has it too."""
        own = self.files.own
        found = own.data if own is not None else None
        for key in path:
            found = found.get(key) if isinstance(found, dict) else \
                found[key] if isinstance(found, list) and isinstance(key, int) else None
        return (self.files.info if own is None or found is None else own), path

    def issue(self, doc: SourceDoc, path: DataPath, code: str, message: str) -> None:
        self.walker.issue(doc, path, code, message)

    def known(self, doc: SourceDoc, path: DataPath, what: str, name: str,
              names: Iterable[str]) -> None:
        """Report a name that is none of those there are."""
        self.walker.known(doc, path, what, name, list(names))

    # -- conditions ---------------------------------------------------------

    def conditions(self) -> None:
        there = self.ruleset.conditions
        for name, entry in self.files.conditions.items():
            doc, here, condition = entry.doc, entry.path, entry.value
            for key in ("implies", "ends_with"):
                for index, other in enumerate(getattr(condition, key)):
                    self.known(doc, (*here, key, index), "the condition", other, there)
            if condition.levels is not None and condition.levels.at_max is not None:
                self.known(doc, (*here, "levels", "at_max"), "the condition",
                           condition.levels.at_max, there)
            circle = _circle(name, lambda one: [
                other for other in there[one].implies if other in there])
            if circle:
                self.issue(doc, here, "err.cycle",
                           f"the condition implies itself: {' -> '.join(circle)}.")
            else:
                self.comes(doc, here, name, there)
            for index, modifier in enumerate(condition.modifiers):
                self.modifier(doc, (*here, "modifiers", index), modifier)

    def comes(self, doc: SourceDoc, here: DataPath, name: str,
              conditions: Mapping[str, Condition]) -> None:
        """A condition does not end what it brings, and the last level's has no source to ask for."""
        brings = brought(conditions, name)
        for index, other in enumerate(conditions[name].ends_with):
            if other in brings:
                self.issue(doc, (*here, "ends_with", index), "err.invalid",
                           f"{name} brings {other}, which would end it as it comes.")
        levels = conditions[name].levels
        if levels is not None and levels.at_max is not None \
                and asks_source(conditions, levels.at_max):
            self.issue(doc, (*here, "levels", "at_max"), "err.invalid", (
                f"{levels.at_max} needs its source, which the last level of another condition "
                "does not have."))

    def modifier(self, doc: SourceDoc, path: DataPath, modifier: ConditionModifier) -> None:
        """What a condition does to rolls names what there is, and what something reads."""
        checks = self.ruleset.checks
        for index, use in enumerate(modifier.rolls):
            self.known(doc, (*path, "rolls", index), "the check kind", use, checks.kinds)
        for index, ability in enumerate(modifier.abilities):
            self.known(doc, (*path, "abilities", index), "the ability", ability,
                       self.ruleset.abilities)
        attacks = all(checks.kinds[use].versus == "ac" for use in modifier.rolls
                      if use in checks.kinds)
        if not attacks and (modifier.seen == "against_self" or modifier.range is not None
                            or modifier.source == "other" or modifier.gives == "crit"):
            self.issue(doc, path, "err.invalid", (
                "only an attack roll has someone it is made against, a range and a critical hit."))
        if modifier.gives in ("advantage", "disadvantage") and not checks.advantage:
            self.issue(doc, path, "err.invalid", "the ruleset has no advantage or disadvantage.")

    # -- the game's own numbers ---------------------------------------------

    def numbers(self) -> None:
        """Each has a name that no cost can take for another, and begins within its limits."""
        for name, entry in self.files.numbers.items():
            doc, here, number = entry.doc, entry.path, entry.value
            if name == CHARGES or name in self.ruleset.info.actor.budget:
                self.issue(doc, here, "err.duplicate_id", (
                    f"an action can cost {name} already; give the number a name of its own."))
            if isinstance(number.start, str):
                wrong = check_start(self.walker.decls, number.start)
                if wrong:
                    self.issue(doc, (*here, "start"), "err.expression", wrong)
            elif not number.holds(number.start):
                self.issue(doc, (*here, "start"), "err.invalid",
                           f"{name} begins at {number.start}, which is {number.limits}.")

    def progression(self) -> None:
        """What a level adds reads only what no encounter changes."""
        entry = self.files.progression
        if entry is not None and isinstance(entry.value.hp_per_level, str) and (
                wrong := check_start(self.walker.decls, entry.value.hp_per_level,
                                     "what a level adds")):
            self.issue(entry.doc, ("hp_per_level",), "err.expression", wrong)

    # -- rules and actions --------------------------------------------------

    def rules(self) -> None:
        for name, entry in self.files.rules.items():
            doc, here, rule = entry.doc, entry.path, entry.value
            params = tuple(Param(param, Decl(type=PARAM_TYPES[kind]))
                           for param, kind in rule.params.items())
            try:
                self.walker.scope(RULE, params)
            except ExprError as exc:
                self.issue(doc, (*here, "params"), "err.expression", exc.message)
                continue
            self.walker.outside = bool(rule.outside_encounters)
            self.walker.effects(doc, rule.do, (*here, "do"), RULE, params)
            self.walker.outside = False
            circle = _circle(name, self.calls)
            if circle:
                self.issue(doc, here, "err.cycle",
                           f"the rule calls itself: {' -> '.join(circle)}.")

    def calls(self, name: str) -> list[str]:
        """The rules a rule calls."""
        rule = self.ruleset.rules.get(name)
        return [] if rule is None else [
            effect.call.rule for effect in nested(rule.do) if effect.call is not None
        ]

    def actions(self) -> None:
        for listed in self.files.menus.values():
            for index, name in enumerate(listed.value):
                self.known(listed.doc, (*listed.path, index), "the action", name,
                           self.ruleset.actions)
        for entry in self.files.actions.values():
            doc, here, action = entry.doc, entry.path, entry.value
            self.walker.condition(doc, (*here, "available_when"), action.available_when, MODE)
            self.walker.cost(doc, (*here, "cost"), action.cost)
            slots = self.walker.slots(doc, (*here, "slots"), action.slots)
            self.walker.legal(doc, (*here, "legal_when"), action.legal_when, slots)
            self.walker.effects(doc, action.do, (*here, "do"), MODE, slots)

    def orders(self) -> None:
        """What can be ordered in advance: its menu, what it costs and what it reads."""
        ruleset = self.ruleset
        for entry in self.files.orders.values():
            doc, here, order = entry.doc, entry.path, entry.value
            self.known(doc, (*here, "menu"), "the menu", order.menu, ruleset.menus)
            for part in order.cost:
                self.known(doc, (*here, "cost", part), "the part of a turn", part,
                           ruleset.info.actor.budget)
            self.walker.condition(doc, (*here, "available_when"), order.available_when, MODE)
            for listed in ruleset.menus.get(order.menu, ()):
                if (action := ruleset.actions.get(listed)) is None:
                    continue  # reported where the menu is
                if action.expand is not None:
                    self.issue(doc, (*here, "menu"), "err.invalid_ref", (
                        f"the action {listed} on the menu {order.menu} stands for other actions, "
                        "which an order cannot name."))
                    continue
                self.ordered(entry, listed, action)

    def ordered(self, entry: Entry[RuleOrder], name: str, action: RuleAction) -> None:
        """What an order reads of one of the actions that can be ordered."""
        doc, here, order = entry.doc, entry.path, entry.value
        # The action itself is checked where it stands, so its faults are not told twice.
        walker = RuleWalker(self.walker.decls, None, ruleset=self.ruleset)
        slots = walker.slots(doc, here, action.slots)
        whom = next((one for one in slots if one.name == order.whom), None)
        if whom is None or whom.decl.type != PARAM_TYPES["actor"]:
            actors = [one.name for one in slots if one.decl.type == PARAM_TYPES["actor"]]
            self.issue(doc, (*here, "whom"), "err.invalid_ref", (
                f"the action {name}, on the menu {order.menu}, has no slot '{order.whom}' for "
                f"whoever sets the order off; its slots over actors are: "
                f"{', '.join(actors) or 'none'}. Take it off that menu if it is not to be ordered."
            ))
            return
        for key in ("where", "when"):
            self.walker.condition(doc, (*here, key), getattr(order, key), MODE, rolls=slots)

    # -- modes --------------------------------------------------------------

    def mode(self, doc: SourceDoc, path: DataPath, mode: ModeSpec) -> None:
        self.walker.expression(doc, (*path, "turn_order", "key"), mode.turn_order.key, MODE, INT,
                               Sink.BRANCH)
        for index, source in enumerate(mode.turn_order.tiebreak):
            self.walker.expression(doc, (*path, "turn_order", "tiebreak", index), source, MODE,
                                   INT, Sink.BRANCH)
        if START not in mode.states:
            self.issue(doc, (*path, "states"), "err.unknown_ref",
                       f"a mode begins in the state '{START}'.")
            return
        if mode.over is not None:
            self.walker.announce(doc, (*path, "over", "slots"), mode.over, MODE, ())
        for state in mode.states:
            self.state(doc, path, mode, state)
        self.ways(doc, path, mode)

    def state(self, doc: SourceDoc, path: DataPath, mode: ModeSpec, name: str) -> None:
        """One state: what it runs, waits for and leads to."""
        state = mode.states[name]
        here = (*path, "states", name)
        # The order is made when start has run, so nobody's turn it is before that.
        self.walker.effects(doc, state.do, (*here, "do"), RULE if name == START else MODE)
        if state.await_ is not None:
            self.walker.expression(doc, (*here, "await", "seat"), state.await_.seat, MODE,
                                   id_of("actor"), Sink.BRANCH)
            self.menu(doc, (*here, "await", "menu"), state.await_.menu, awaited=True)
        if state.choose is not None:
            self.menu(doc, (*here, "choose", "menu"), state.choose.menu, awaited=False)
            self.known(doc, (*here, "choose", "tactics"), "the tactics table",
                       state.choose.tactics, {*self.ruleset.tactics, *self.files.tables})
            self.walker.condition(doc, (*here, "choose", "among"), state.choose.among, MODE,
                                  rolls=(AIMED,))
            self.walker.condition(doc, (*here, "choose", "while"), state.choose.while_, MODE)
        for index, way in enumerate(state.route):
            self.walker.condition(doc, (*here, "route", index, "when"), way.when, MODE)
            for key, target in (("goto", way.goto), ("else", way.else_)):
                if target is not None:
                    self.known(doc, (*here, "route", index, key), "the state", target, mode.states)
            if way.announce is not None:
                self.walker.announce(doc, (*here, "route", index, "announce", "slots"),
                                     way.announce, MODE, ())
        if state.next is not None:
            self.known(doc, (*here, "next"), "the state", state.next, mode.states)
        if START in state.ways:
            self.issue(doc, here, "err.invalid_ref",
                       f"no state leads back to '{START}', where the order is made.")

    def menu(self, doc: SourceDoc, path: DataPath, name: str, *, awaited: bool) -> None:
        """A menu someone acts from: a player always has a choice, and nobody else needs one."""
        self.known(doc, path, "the menu", name, self.ruleset.menus)
        menu = self.ruleset.menus.get(name)
        listed = [action for action in menu or () if action in self.ruleset.actions]
        always = [action for action in listed if always_there(self.ruleset.actions[action])]
        if awaited and not always and (listed or menu == []):
            self.issue(doc, path, "err.dead_end", (
                f"every action in {name} has an available_when, slots, a legal_when, a cost or "
                "expands, or does nothing; a player whose turn it is needs one that is always "
                "there."
            ))

    def ways(self, doc: SourceDoc, path: DataPath, mode: ModeSpec) -> None:
        """No way round runs for ever, and every state can end the turn or the encounter."""
        states = mode.states

        def onward(name: str) -> list[str]:
            return [way for way in states[name].ways if way in states]

        pauses = {n for n, s in states.items() if s.await_ is not None or s.advance is not None}

        def straight(name: str) -> list[str]:
            return [way for way in onward(name) if way not in pauses]

        seen: set[str] = set()
        for name in states:
            circle = _circle(name, straight) if name not in pauses else []
            if circle and not seen & set(circle):
                seen |= set(circle)
                self.issue(doc, (*path, "states", name), "err.cycle", (
                    f"{' -> '.join(circle)} goes round without await or advance, and would "
                    "never end."
                ))
        # An exit's condition may never hold, so only advance makes the rounds pass.
        passes = {n for n, s in states.items() if s.advance is not None}
        for name in states:
            if _circle(name, onward) and not passes & _reached(name, onward):
                self.issue(doc, (*path, "states", name), "err.dead_end",
                           f"the state '{name}' goes round without reaching advance, so no "
                           "round passes and the encounter would never time out.")


def always_there(action: RuleAction) -> bool:
    """Whether an action is on offer whatever has happened, and does something."""
    return action.available_when is None and action.expand is None \
        and not action.slots and not action.cost and not action.legal_when and bool(action.do)


def _reached(start: str, onward: Callable[[str], Iterable[str]]) -> set[str]:
    """Every name that can be reached from ``start``, itself included."""
    reached: set[str] = set()
    todo = [start]
    while todo:
        name = todo.pop()
        if name not in reached:
            reached.add(name)
            todo.extend(onward(name))
    return reached


def _circle(start: str, onward: Callable[[str], Iterable[str]]) -> list[str]:
    """A shortest way from ``start`` back to itself, both ends included; empty if there is none."""
    came: dict[str, str] = {}
    todo = [start]
    for name in todo:
        for target in onward(name):
            if target == start:
                path = [start, name]
                while path[-1] != start:
                    path.append(came[path[-1]])
                return path[::-1]
            if target not in came:
                came[target] = name
                todo.append(target)
    return []
