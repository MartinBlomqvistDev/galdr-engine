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
and ``timeout`` (``ModeFile.exits``); the package compiler checks that.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from galdr.expr.lexer import ExprError
from galdr.expr.typecheck import INT, Decl, Sink, check_derived, id_of
from galdr.pkg.expressions import (
    AIMED,
    MODE,
    PARAM_TYPES,
    RULE,
    Param,
    RuleWalker,
    actor_fields,
    asks_source,
    brought,
    rule_declarations,
)
from galdr.pkg.loader import DataPath, PackageIssue, SourceDoc
from galdr.pkg.schemas import Condition, ConditionModifier, ModeFile, RuleAction, nested

if TYPE_CHECKING:
    from galdr.rules.rulesets import RuleFiles, Ruleset

__all__ = ["START", "rule_issues"]

START = "start"


def rule_issues(ruleset: Ruleset, files: RuleFiles) -> list[PackageIssue]:
    """Every fault in how a ruleset's modes are played.

    Args:
        ruleset: The ruleset.
        files: Its files with their sources, for the line of each fault.

    Returns:
        One issue per fault; none for a ruleset without modes.
    """
    return _Check(ruleset, files).run()


class _Check:
    """Collects the faults of one ruleset."""

    def __init__(self, ruleset: Ruleset, files: RuleFiles) -> None:
        self.ruleset = ruleset
        self.files = files
        self.walker = RuleWalker(rule_declarations(ruleset), ruleset=ruleset)

    def run(self) -> list[PackageIssue]:
        try:
            check_derived(self.walker.decls)
        except ExprError as exc:
            self.issue(self.files.info, ("actor", "derived"), "err.expression", exc.message)
        actor, fields = self.ruleset.info.actor, actor_fields(self.ruleset)
        for name in sorted(set(actor.derived) & set(fields)):
            self.issue(self.files.info, ("actor", "derived", name), "err.duplicate_id",
                       f"every actor already has {name}; give the derived value a name of its own.")
        if actor.unarmoured is not None:
            self.known(self.files.info, ("actor", "unarmoured", "ability"), "the ability",
                       actor.unarmoured.ability, self.ruleset.abilities)
        elif any(kind.versus == "ac" for kind in self.ruleset.checks.kinds.values()):
            self.issue(self.files.info, ("actor",), "err.missing_field", (
                "a check is made against an armour class, so unarmoured must give that of someone "
                "whose file has none."))
        self.conditions()
        self.rules()
        self.actions()
        for doc, mode in self.files.modes:
            self.mode(doc, mode)
        if self.files.tactics is not None:
            doc, file = self.files.tactics
            self.walker.tactics(doc, file.tables)
        return self.walker.found()[1]

    def issue(self, doc: SourceDoc, path: DataPath, code: str, message: str) -> None:
        self.walker.issue(doc, path, code, message)

    def known(self, doc: SourceDoc, path: DataPath, what: str, name: str,
              names: Iterable[str]) -> None:
        """Report a name that is none of those there are."""
        self.walker.known(doc, path, what, name, list(names))

    # -- conditions ---------------------------------------------------------

    def conditions(self) -> None:
        if self.files.conditions is None:
            return
        doc, file = self.files.conditions
        for name, condition in file.conditions.items():
            here = ("conditions", name)
            for key in ("implies", "ends_with"):
                for index, other in enumerate(getattr(condition, key)):
                    self.known(doc, (*here, key, index), "the condition", other, file.conditions)
            if condition.levels is not None and condition.levels.at_max is not None:
                self.known(doc, (*here, "levels", "at_max"), "the condition",
                           condition.levels.at_max, file.conditions)
            circle = _circle(name, lambda one: [
                other for other in file.conditions[one].implies if other in file.conditions])
            if circle:
                self.issue(doc, here, "err.cycle",
                           f"the condition implies itself: {' -> '.join(circle)}.")
            else:
                self.comes(doc, here, name, file.conditions)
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

    # -- rules and actions --------------------------------------------------

    def rules(self) -> None:
        first: dict[str, str] = {}
        for doc, file in self.files.rules:
            for name, rule in file.rules.items():
                here = ("rules", name)
                if name in first:
                    self.issue(doc, here, "err.duplicate_id",
                               f"the rule '{name}' is also in {first[name]}.")
                first[name] = doc.file
                params = tuple(
                    Param(param, Decl(type=PARAM_TYPES[kind]))
                    for param, kind in rule.params.items()
                )
                try:
                    self.walker.scope(RULE, params)
                except ExprError as exc:
                    self.issue(doc, (*here, "params"), "err.expression", exc.message)
                    continue
                self.walker.effects(doc, rule.do, (*here, "do"), RULE, params)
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
        if self.files.actions is None:
            return
        doc, file = self.files.actions
        for menu, listed in file.menus.items():
            for index, action in enumerate(listed):
                self.known(doc, ("menus", menu, index), "the action", action, file.actions)
        for name, action in file.actions.items():
            here = ("actions", name)
            self.walker.condition(doc, (*here, "available_when"), action.available_when, MODE)
            self.walker.cost(doc, (*here, "cost"), action.cost)
            slots = self.walker.slots(doc, (*here, "slots"), action.slots)
            self.walker.legal(doc, (*here, "legal_when"), action.legal_when, slots)
            self.walker.effects(doc, action.do, (*here, "do"), MODE, slots)

    # -- modes --------------------------------------------------------------

    def mode(self, doc: SourceDoc, mode: ModeFile) -> None:
        stem = PurePosixPath(doc.file).stem
        if mode.mode != stem:
            self.issue(doc, ("mode",), "err.invalid_ref",
                       f"the mode '{mode.mode}' must be the file name '{stem}'.")
        self.walker.expression(doc, ("turn_order", "key"), mode.turn_order.key, MODE, INT,
                               Sink.BRANCH)
        for index, source in enumerate(mode.turn_order.tiebreak):
            self.walker.expression(doc, ("turn_order", "tiebreak", index), source, MODE, INT,
                                   Sink.BRANCH)
        if START not in mode.states:
            self.issue(doc, ("states",), "err.unknown_ref", f"a mode begins in the state '{START}'.")
            return
        for name in mode.states:
            self.state(doc, mode, name)
        self.ways(doc, mode)

    def state(self, doc: SourceDoc, mode: ModeFile, name: str) -> None:
        """One state: what it runs, waits for and leads to."""
        state = mode.states[name]
        here = ("states", name)
        # The order is made when start has run, so nobody's turn it is before that.
        self.walker.effects(doc, state.do, (*here, "do"), RULE if name == START else MODE)
        if state.await_ is not None:
            self.walker.expression(doc, (*here, "await", "seat"), state.await_.seat, MODE,
                                   id_of("actor"), Sink.BRANCH)
            self.menu(doc, (*here, "await", "menu"), state.await_.menu, awaited=True)
        if state.choose is not None:
            self.menu(doc, (*here, "choose", "menu"), state.choose.menu, awaited=False)
            self.known(doc, (*here, "choose", "tactics"), "the tactics table",
                       state.choose.tactics, self.ruleset.tactics)
            self.walker.condition(doc, (*here, "choose", "among"), state.choose.among, MODE,
                                  rolls=(AIMED,))
            self.walker.condition(doc, (*here, "choose", "while"), state.choose.while_, MODE)
        for index, way in enumerate(state.route):
            self.walker.condition(doc, (*here, "route", index, "when"), way.when, MODE)
            for key, target in (("goto", way.goto), ("else", way.else_)):
                if target is not None:
                    self.known(doc, (*here, "route", index, key), "the state", target, mode.states)
        if state.next is not None:
            self.known(doc, (*here, "next"), "the state", state.next, mode.states)
        if START in state.ways:
            self.issue(doc, here, "err.invalid_ref",
                       f"no state leads back to '{START}', where the order is made.")

    def menu(self, doc: SourceDoc, path: DataPath, name: str, *, awaited: bool) -> None:
        """A menu someone acts from: a player always has a choice, and nobody else needs one."""
        self.known(doc, path, "the menu", name, self.ruleset.menus)
        listed = [action for action in self.ruleset.menus.get(name, [])
                  if action in self.ruleset.actions]
        always = [action for action in listed if _always(self.ruleset.actions[action])]
        if awaited and listed and not always:
            self.issue(doc, path, "err.dead_end", (
                f"every action in {name} has an available_when, slots, a legal_when, a cost or "
                "expands; a player whose turn it is needs one that is always there."
            ))

    def ways(self, doc: SourceDoc, mode: ModeFile) -> None:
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
                self.issue(doc, ("states", name), "err.cycle", (
                    f"{' -> '.join(circle)} goes round without await or advance, and would "
                    "never end."
                ))
        # An exit's condition may never hold, so only advance makes the rounds pass.
        passes = {n for n, s in states.items() if s.advance is not None}
        for name in states:
            if _circle(name, onward) and not passes & _reached(name, onward):
                self.issue(doc, ("states", name), "err.dead_end",
                           f"the state '{name}' goes round without reaching advance, so no "
                           "round passes and the encounter would never time out.")


def _always(action: RuleAction) -> bool:
    """Whether an action is on offer whatever has happened."""
    return action.available_when is None and action.expand is None \
        and not action.slots and not action.cost and not action.legal_when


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
