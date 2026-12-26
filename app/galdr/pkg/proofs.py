"""A package's own checks: ``proofs.yaml`` and the files under ``tests/``.

They say what must hold in the game (``galdr prove``) and what lines at the
table must give (``galdr test``). ``galdr validate`` reads them with the rest
of the package, so a misspelt scene, action or variable, a value a variable
cannot hold and an expression that does not type-check stop it with file and
line. They are not part of the compiled package: a changed test never changes
the game's content hash.

A condition in ``proofs.yaml`` reads what a trigger's ``when`` reads: the
flags, the counters, ``scene.`` and ``party``, but no speaker, since a proof
holds between the turns too. It may read a secret, for its value goes to the
report and never to a model. A persona reads what a tactics table does.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from galdr.expr.typecheck import Declarations
from galdr.pkg.expressions import Site, check_conditions, check_personas
from galdr.pkg.loader import DataPath, PackageIssue, SourceDoc, suggest
from galdr.pkg.schemas import (
    CombatCase,
    EncounterFile,
    IntentCase,
    IntentsFile,
    Item,
    LinesFile,
    PartyFile,
    PlaythroughFile,
    ProofsFile,
    SceneFile,
    StateFile,
)
from galdr.rules.rulesets import Ruleset

__all__ = ["CLARIFY", "NOT_NOW", "NO_ACTION", "CheckFiles", "check_files", "literal_value",
           "seat_actors"]

# What a case or a step expects when the line means none of the actions.
NO_ACTION = "none"
# What a line in an encounter may give besides: a question, and a no.
CLARIFY, NOT_NOW = "clarify", "not_now"


@dataclass
class CheckFiles:
    """A package's proofs and tests, as loaded.

    Attributes:
        proofs: ``proofs.yaml``, or None.
        lines: ``tests/lines.yaml``, or None.
        intents: ``tests/intents.yaml``, or None.
        playthroughs: Every ``tests/playthroughs/<id>.yaml``, by id.
        sites: The type-checked expressions of ``proofs.yaml``.
    """

    proofs: ProofsFile | None = None
    lines: LinesFile | None = None
    intents: IntentsFile | None = None
    playthroughs: dict[str, PlaythroughFile] = field(default_factory=dict)
    sites: list[Site] = field(default_factory=list)


def seat_actors(party: PartyFile | None) -> list[str]:
    """The player character of each seat, from seat 1: ``party.yaml``'s order.

    A game without ``party.yaml`` has one seat, which names nobody.
    """
    return list(party.pcs) if party is not None and party.pcs else [""]


def literal_value(state: StateFile, actors: list[str], ref: str, value: Any) -> Any:
    """A variable's value as a test file writes it, as the state store holds it.

    Args:
        state: The package's ``state.yaml``.
        actors: The player characters' ids.
        ref: The variable, ``flag.<id>`` or ``counter.<id>``.
        value: The written value; an actor flag's nobody is ``none``.

    Returns:
        The value to write to the store.

    Raises:
        ValueError: The variable cannot hold it; the message says what it takes.
    """
    namespace, _, name = ref.partition(".")
    if namespace == "counter":
        counter = state.counters[name]
        if isinstance(value, bool) or not isinstance(value, int) \
                or not counter.min <= value <= counter.max:
            raise ValueError(f"{ref} takes a whole number from {counter.min} to {counter.max}")
        return value
    flag = state.flags[name]
    if flag.type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{ref} is true or false")
    elif flag.type == "enum":
        if value not in flag.values:
            raise ValueError(f"{ref} takes one of {', '.join(flag.values)}")
    elif flag.type == "text":
        if not isinstance(value, str):
            raise ValueError(f"{ref} is text")
        if flag.player_text and flag.max_words is not None \
                and len(value.split()) > flag.max_words:
            raise ValueError(f"{ref} keeps at most {flag.max_words} words")
    else:
        if value in (None, "none"):
            return None
        if value not in actors:
            raise ValueError(f"{ref} takes none or one of {', '.join(actors) or 'nobody'}")
    return value


class _Checker:
    """Checks every name and expression the files hold against the package."""

    def __init__(self, scenes: Mapping[str, SceneFile], state: StateFile,
                 party: PartyFile | None, cast: list[str], players: tuple[int, int],
                 ruleset: Ruleset | None, encounters: Mapping[str, EncounterFile],
                 items: Mapping[str, Item], evenings: list[str]) -> None:
        self.scenes = scenes
        self.evenings = evenings
        self.state = state
        self.actors = list(party.pcs) if party is not None else []
        self.tactics = {actor: pc.tactics for actor, pc in party.pcs.items()} \
            if party is not None else {}
        self.level = party.level if party is not None else 1
        self.seats = len(seat_actors(party))
        self.cast = cast
        self.players = players
        self.ruleset = ruleset
        self.encounters = encounters
        self.combatants = [ident for encounter in encounters.values()
                           for ident in _combatants(encounter)]
        self.items = items
        self.in_encounters = self._choices(encounters.values())
        self.issues: list[PackageIssue] = []

    def _choices(self, encounters: Collection[EncounterFile]) -> list[str]:
        """The ids of what a player can choose in some encounters (``galdr.story.runner.Choice``).

        Every id that can be written: which of them are on offer is known in play.
        """
        if self.ruleset is None or not encounters:
            return []
        there = [*self.actors, *(ident for one in encounters for ident in _combatants(one)),
                 *self.items, *(zone for one in encounters for zone in one.zones or ())]
        actions = [((name,), action.slots) for name, action in self.ruleset.actions.items()
                   if action.expand is None]
        actions += [((ident, action.id), action.slots) for ident, item in self.items.items()
                    for action in item.actions]
        actions += [((action.id,), action.slots) for one in encounters
                    for action in one.extra_actions or ()]
        for moment, order in self.ruleset.orders.items():
            for name in self.ruleset.menus[order.menu]:
                slots = self.ruleset.actions[name].slots
                actions += [(("order", moment, name), slots),
                            (("order", moment, name), [one for one in slots if one != order.whom])]
        return ["/".join([*path, *held]) for path, slots in actions
                for held in product(dict.fromkeys(there), repeat=len(slots))]

    def issue(self, doc: SourceDoc, path: DataPath, code: str, message: str,
              suggestion: str | None = None) -> None:
        self.issues.append(PackageIssue(code=code, file=doc.file, line=doc.line_of(path),
                                        message=message, suggestion=suggestion))

    def known(self, doc: SourceDoc, path: DataPath, what: str, ref: str, known: list[str]) -> bool:
        if ref in known:
            return True
        self.issue(doc, path, "err.unknown_ref", f"{what} '{ref}' does not exist.",
                   suggest(ref, set(known)))
        return False

    def scene(self, doc: SourceDoc, path: DataPath, ref: str) -> bool:
        return self.known(doc, path, "the scene", ref, list(self.scenes))

    def variable(self, doc: SourceDoc, path: DataPath, ref: str) -> bool:
        names = [f"flag.{n}" for n in self.state.flags]
        names += [f"counter.{n}" for n in self.state.counters]
        return self.known(doc, path, "the variable", ref, names)

    def values(self, doc: SourceDoc, path: DataPath, values: Mapping[str, Any]) -> None:
        for ref, value in values.items():
            if self.variable(doc, (*path, ref), ref):
                try:
                    literal_value(self.state, self.actors, ref, value)
                except ValueError as exc:
                    self.issue(doc, (*path, ref), "err.type_mismatch", f"{exc}, not {value!r}.")

    def proofs(self, doc: SourceDoc, proofs: ProofsFile, decls: Declarations) -> list[Site]:
        for index, ref in enumerate(proofs.reachable):
            self.scene(doc, ("reachable", index), ref)
        for ref in proofs.at:
            self.scene(doc, ("at", ref), ref)
        for index, ref in enumerate(proofs.prompt_independent_of):
            self.variable(doc, ("prompt_independent_of", index), ref)
        conditions: dict[DataPath, str] = {
            **{("never", index): source for index, source in enumerate(proofs.never)},
            **{("at", ref): source for ref, source in proofs.at.items()},
        }
        sites, issues = check_conditions(doc, conditions, decls)
        self.issues.extend(issues)
        return [*sites, *self.trials(doc, proofs, decls)]

    def trials(self, doc: SourceDoc, proofs: ProofsFile, decls: Declarations) -> list[Site]:
        """The encounters that are played many times, and the personas that play them."""
        tried: dict[str, list[str]] = {name: [] for name in proofs.personas}
        for ident, trials in proofs.encounters.items():
            if not self.known(doc, ("encounters", ident), "the encounter", ident,
                              list(self.encounters)):
                continue
            for index, trial in enumerate(trials):
                here = ("encounters", ident, index)
                if self.known(doc, (*here, "persona"), "the persona", trial.persona,
                              list(proofs.personas)) and ident not in tried[trial.persona]:
                    tried[trial.persona].append(ident)
                self.values(doc, (*here, "state"), trial.state)
                self.levels(doc, (*here, "level"), trial.level)
                self.abilities(doc, (*here, "abilities"), trial.abilities)
                for number, actor in enumerate(trial.away):
                    if self.known(doc, (*here, "away", number), "the player character", actor,
                                  self.actors) and not self.tactics[actor]:
                        self.issue(doc, (*here, "away", number), "err.invalid",
                                   f"{actor} has no tactics in party.yaml.")
                if trial.away and self.seats - len(set(trial.away)) < self.players[0]:
                    self.issue(doc, (*here, "away"), "err.invalid",
                               f"the game takes at least {self.players[0]} players.")
                for name in trial.exits:
                    self.known(doc, (*here, "exits", name), f"in {ident}, the exit", name,
                               list(self.encounters[ident].exits))
                for name in trial.left_with if self.ruleset is not None else ():
                    self.known(doc, (*here, "left_with", name), "the condition", name,
                               list(self.ruleset.conditions))
        for name, played in tried.items():
            if not played:
                self.issue(doc, ("personas", name), "err.unknown_ref",
                           f"no encounter in proofs.yaml is played by the persona '{name}'.")
        if self.ruleset is None:
            return []
        sites, issues = check_personas(doc, proofs.personas, tried, self.encounters, self.items,
                                       decls, self.ruleset)
        self.issues.extend(issues)
        return sites

    def levels(self, doc: SourceDoc, path: DataPath, given: int | dict[str, int] | None) -> None:
        """The levels a trial gives: none below what the game begins at, or above the ruleset's."""
        listed = [((*path, actor), level) for actor, level in given.items() if self.known(
            doc, (*path, actor), "the player character", actor, self.actors)] \
            if isinstance(given, dict) else [(path, given)] if given is not None else []
        for at, level in listed:
            if level < self.level:
                self.issue(doc, at, "err.invalid", f"level {level} is below level {self.level}, "
                                                   "which the player characters begin the game at.")
            elif self.ruleset is not None and level > self.ruleset.highest_level:
                self.issue(doc, at, "err.invalid", f"level {level} is above level "
                           f"{self.ruleset.highest_level}, the last of {self.ruleset.ref}.")

    def abilities(self, doc: SourceDoc, path: DataPath,
                  given: Mapping[str, Mapping[str, int]]) -> None:
        """The ability scores a trial gives, within what the ruleset lets a score be."""
        for actor, listed in given.items():
            if not self.known(doc, (*path, actor), "the player character", actor, self.actors) \
                    or self.ruleset is None:
                continue
            scores = self.ruleset.abilities_file.scores
            for ability, score in listed.items():
                if self.known(doc, (*path, actor, ability), "the ability", ability,
                              list(self.ruleset.abilities)) \
                        and not scores.min <= score <= scores.max:
                    self.issue(doc, (*path, actor, ability), "err.type_mismatch",
                               f"{ability} takes a score from {scores.min} to {scores.max}, "
                               f"not {score}.")

    def case(self, doc: SourceDoc, path: DataPath, case: IntentCase) -> None:
        if case.seat > self.seats:
            self.issue(doc, (*path, "seat"), "err.unknown_ref",
                       f"seat {case.seat} is empty; the game has {self.seats}.")
        self.values(doc, (*path, "state"), case.state)
        if self.scene(doc, (*path, "scene"), case.scene) and case.expect != NO_ACTION:
            actions = [action.id for action in self.scenes[case.scene].actions]
            self.known(doc, (*path, "expect"), f"in {case.scene}, the action", case.expect, actions)

    def combat(self, doc: SourceDoc, path: DataPath, case: CombatCase) -> None:
        self.values(doc, (*path, "state"), case.state)
        self.known(doc, (*path, "actor"), "the player character", case.actor, self.actors)
        if not self.known(doc, (*path, "encounter"), "the encounter", case.encounter,
                          list(self.encounters)):
            return
        encounter = self.encounters[case.encounter]
        there = [*self.actors, *_combatants(encounter)]
        what = f"in {case.encounter}, the combatant"
        for name, held in (("hp", case.hp), ("conditions", case.conditions), ("zones", case.zones)):
            for ident in held:
                self.known(doc, (*path, name, ident), what, ident, there)
        if case.last_target is not None:
            self.known(doc, (*path, "last_target"), what, case.last_target, there)
        for ident, zone in case.zones.items():
            self.known(doc, (*path, "zones", ident), f"in {case.encounter}, the zone", zone,
                       list(encounter.zones or ()))
        for ident, conditions in case.conditions.items() if self.ruleset is not None else ():
            for number, condition in enumerate(conditions):
                self.known(doc, (*path, "conditions", ident, number), "the condition", condition,
                           list(self.ruleset.conditions))
        choices = [CLARIFY, NOT_NOW, NO_ACTION, *self._choices([encounter])]
        for number, one in enumerate(case.expected if self.ruleset is not None else ()):
            at = (*path, "expect") if isinstance(case.expect, str) else (*path, "expect", number)
            self.known(doc, at, f"in {case.encounter}, the choice", one, choices)

    def intents(self, doc: SourceDoc, intents: IntentsFile) -> None:
        from galdr.runtime.profiles import profile_names  # the profiles read the providers

        for index, name in enumerate(intents.profiles):
            self.known(doc, ("profiles", index), "the matcher profile", name,
                       ["offline", *profile_names()])
        for name in ("cases", "red_team"):
            for index, case in enumerate(getattr(intents, name)):
                self.case(doc, (name, index), case)
        for index, case in enumerate(intents.combat):
            self.combat(doc, ("combat", index), case)

    def playthrough(self, doc: SourceDoc, play: PlaythroughFile) -> None:
        from galdr.regi.guards import GuardKind  # the guards read the compiled package

        least, most = self.players
        if not least <= play.players <= most:
            self.issue(doc, ("players",), "err.invalid",
                       f"the game takes {least} to {most} players, not {play.players}.")
        elif not play.seats and play.players > self.seats:
            self.issue(doc, ("players",), "err.invalid",
                       f"{play.players} players need as many player characters in party.yaml.")
        for seat, actor in play.seats.items():
            self.known(doc, ("seats", seat), "the player character", actor, self.actors)
        if play.evening is not None:
            self.known(doc, ("evening",), "the evening", play.evening, self.evenings)
        if play.scene is not None:
            self.scene(doc, ("scene",), play.scene)
        self.values(doc, ("state",), play.state)
        actions = [NO_ACTION, *(a.id for scene in self.scenes.values() for a in scene.actions),
                   *self.in_encounters]
        tiers = self.ruleset.tier_ids if self.ruleset is not None else []
        for index, step in enumerate(play.steps):
            here: DataPath = ("steps", index)
            expect, at = step.expect, (*here, "expect")
            if step.force is not None and step.force.tier is not None and tiers:
                self.known(doc, (*here, "force", "tier"), "the tier", step.force.tier, tiers)
            if expect.action is not None:
                self.known(doc, (*at, "action"), "the action", expect.action, actions)
            if expect.tier is not None and tiers:
                self.known(doc, (*at, "tier"), "the tier", expect.tier, tiers)
            if expect.scene is not None:
                self.scene(doc, (*at, "scene"), expect.scene)
            self.values(doc, (*at, "set"), expect.set)
            for actor, held in expect.numbers.items():
                self.known(doc, (*at, "numbers", actor), "the actor", actor,
                           [*self.actors, *self.combatants])
                for name in held:
                    self.known(doc, (*at, "numbers", actor, name), "the number", name,
                               list(self.ruleset.numbers) if self.ruleset is not None else [])
            for number, kind in enumerate(expect.guard_events or []):
                self.known(doc, (*at, "guard_events", number), "the guard", kind,
                           [guard.value for guard in GuardKind])
            for number, line in enumerate(expect.lines):
                self.known(doc, (*at, "lines", number, "cast"), "the cast member", line.cast,
                           self.cast)
            if expect.spoken_voice is not None:
                self.known(doc, (*at, "spoken_voice"), "the cast member", expect.spoken_voice,
                           self.cast)


def _combatants(encounter: EncounterFile) -> list[str]:
    """The ids of an encounter's own combatants."""
    return [one.id or one.ref for one in encounter.combatants]


def check_files(files: CheckFiles, docs: Mapping[str, SourceDoc], decls: Declarations,
                scenes: Mapping[str, SceneFile], state: StateFile, party: PartyFile | None,
                cast: list[str], players: tuple[int, int],
                ruleset: Ruleset | None, encounters: Mapping[str, EncounterFile] | None = None,
                items: Mapping[str, Item] | None = None,
                evenings: list[str] | None = None) -> list[PackageIssue]:
    """Check a package's proofs and tests against the package.

    Args:
        files: The files; ``sites`` is filled with the proofs' expressions.
        docs: The package's loaded files by relative path, for lines.
        decls: What an expression in the package can read.
        scenes: Its scenes by ``evening/scene``.
        state: Its ``state.yaml``, or an empty one.
        party: Its ``party.yaml``, if it has one.
        cast: Its cast members' ids.
        players: The fewest and the most players.
        ruleset: Its ruleset, or None when it does not load.
        encounters: Its encounters by id; with any, a playthrough and a line
            in one may expect what a player can choose there.
        items: Its items by id, whose actions can be chosen in an encounter.
        evenings: The ids of its evenings, which a playthrough can begin with.

    Returns:
        One issue per name or expression that is wrong.
    """
    checker = _Checker(scenes, state, party, cast, players, ruleset, encounters or {}, items or {},
                       evenings or [])
    if files.proofs is not None:
        files.sites = checker.proofs(docs["proofs.yaml"], files.proofs, decls)
    if files.intents is not None:
        checker.intents(docs["tests/intents.yaml"], files.intents)
    for name, play in files.playthroughs.items():
        checker.playthrough(docs[f"tests/playthroughs/{name}.yaml"], play)
    return checker.issues
