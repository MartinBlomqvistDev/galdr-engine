"""A ruleset's own cases for its rules (its ``tests/rules.yaml``).

A case puts made-up actors in an encounter, runs one rule on them through the
``LiveContext`` a game is played with, with every face given, and compares
what is so afterwards. It needs a package to play in, so one is made of the
case: an empty scene, a party of the case's player characters, a stat block
for each creature, the file's items and the case's zones.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from galdr.core.state import CombatantState, EncounterState, GameState, HeldCondition
from galdr.expr.typecheck import Decl
from galdr.pkg.compiler import CompiledPackage
from galdr.pkg.expressions import PARAM_TYPES, RULE, Param
from galdr.pkg.lang import load_lang
from galdr.pkg.schemas import BenchActor, Effect, RuleCase, RuleTestsFile
from galdr.rules.actors import party_actors
from galdr.rules.conditions import effective, give
from galdr.rules.context import Frame, LiveContext, RuleBook
from galdr.rules.effects import run
from galdr.rules.rng import ForcedRng
from galdr.rules.rulesets import Ruleset
from galdr.rules.spatial import engage, engaged_with

__all__ = ["check_rule_case"]

# The names the made-up package has, and the language its reports are in.
_BENCH, _SCENE, _LOCALE = "bench", "evening/scene", "en-GB"


def check_rule_case(ruleset: Ruleset, tests: RuleTestsFile, case: RuleCase) -> list[str]:
    """Run a case and say what was not as expected.

    Args:
        ruleset: The ruleset.
        tests: The file, for the items it lists.
        case: The case.

    Returns:
        One sentence for each thing that was otherwise; empty when it holds.
    """
    unknown = sorted({*case.options} - {*ruleset.info.options})
    if unknown:
        return [f"the ruleset has no option {', '.join(unknown)}"]
    if case.rule not in ruleset.rules:
        return [f"the ruleset has no rule {case.rule}"]
    parts = sorted({part for actor in case.actors.values() for part in actor.budget}
                   - {*ruleset.info.actor.budget})
    if parts:
        return [f"a turn has no {', '.join(parts)} in the ruleset"]
    ctx = _bench(ruleset, tests, case)
    dice = ForcedRng(case.faces)
    ctx.book.dice = lambda state, mode: dice
    frame = Frame(RULE)
    for ident in case.actors:
        frame = frame.bind(Param(ident, Decl(type=PARAM_TYPES["actor"])), ident)
    ctx.apply([Effect.model_validate({"call": {"rule": case.rule, "with": case.with_}})], frame)
    wrong = [f"{ref} is {_said(got)}, not {_said(wanted)}"
             for ref, got, wanted in _compared(ctx, case, frame) if got != wanted]
    if dice.faces:
        wrong.append(f"the faces {', '.join(map(str, dice.faces))} were not rolled")
    return wrong


def _bench(ruleset: Ruleset, tests: RuleTestsFile, case: RuleCase) -> LiveContext:
    """An encounter with the case's actors, each as the case gives it."""
    pcs = {ident: actor for ident, actor in case.actors.items() if actor.is_pc}
    creatures = {ident: actor for ident, actor in case.actors.items() if not actor.is_pc}
    book = RuleBook(_package(ruleset, tests, case, pcs, creatures), load_lang(_LOCALE), ruleset)
    party = book.compiled.party
    state = GameState(party=party_actors(party, ruleset, _BENCH) if party is not None else {})
    state.mode = EncounterState(id=_BENCH, order=list(case.actors), surprised=case.surprised,
                                combatants={
        ident: CombatantState(side="party" if actor.is_pc else "hostile",
                              block=None if actor.is_pc else ident,
                              hp=None if actor.is_pc else actor.hp,
                              zone=actor.zone,
                              budget={**dict.fromkeys(ruleset.info.actor.budget, 0),
                                      **actor.budget},
                              death_s=actor.death_s, death_f=actor.death_f)
        for ident, actor in case.actors.items()
    })
    for ident, actor in case.actors.items():
        for other in actor.engaged:
            engage(state.mode, ident, other)
    for ident, actor in pcs.items():
        state.party[ident].hp = actor.hp
    for ident, actor in case.actors.items():
        for one in actor.conditions:
            held = HeldCondition(id=one) if isinstance(one, str) else HeldCondition(
                id=one.id, levels=one.levels, source=one.source or "")
            give(ruleset, book.creatures, state, ident, held)
    return LiveContext(book=book, state=state, scene_ref=_SCENE, run=run)


def _package(ruleset: Ruleset, tests: RuleTestsFile, case: RuleCase, pcs: dict[str, BenchActor],
             creatures: dict[str, BenchActor]) -> CompiledPackage:
    """The smallest package the case's actors can be in."""
    evening = _SCENE.partition("/")[0]
    first = next(iter(case.zones), None)
    content: dict[str, Any] = {
        "format": "galdr/compiled@1", "engine_api": 1, "content_hash": "sha256:" + "0" * 64,
        "game": {
            "schema": "galdr/game@2", "engine_api": 1, "id": _BENCH, "version": "0.0.0",
            "title": _BENCH, "ruleset": {"use": ruleset.ref, "options": case.options},
            "language": _LOCALE, "players": {"min": 1, "max": max(1, len(pcs))},
            "start": _SCENE, "evenings": [{"id": evening, "start": _SCENE}],
            "direction": {"identity": _BENCH},
        },
        "state": {"schema": "galdr/state@2"},
        "cast": {"schema": "galdr/cast@2", "narrator": {"name": _BENCH, "voice": "narrator"}},
        "voices": {"schema": "galdr/voices@2",
                   "voices": {"narrator": {"bind": {"mock": {"voice": "narrator"}}}}},
        "scenes": {_SCENE: {"schema": "galdr/scene@2", "id": _SCENE.partition("/")[2],
                            "title": _BENCH}},
        "encounters": {_BENCH: {
            "schema": "galdr/encounter@2", "id": _BENCH, "mode": next(iter(ruleset.modes)),
            "combatants": [{"ref": ident, "zone": first} for ident in creatures or [_BENCH]],
            "max_rounds": 1, "exits": {"timeout": {"goto": _SCENE}},
            **({"zones": {ident: {"name": ident, "adjacent": beside}
                          for ident, beside in case.zones.items()},
                "start_positions": {"party": first}} if case.zones else {}),
        }},
        "statblocks": {ident: {
            "name": ident, "side": "hostile", "hp": {"fixed": actor.hp_max},
            "initiative": {"fixed": 10}, "ac": actor.ac, "items": actor.items,
            "abilities": actor.abilities, "proficiencies": actor.proficiencies.model_dump(),
            "proficiency_bonus": actor.proficiency_bonus,
            "immune": actor.immune, "resist": actor.resist, "vulnerable": actor.vulnerable,
        } for ident, actor in creatures.items()},
        "items": {ident: item.model_dump(by_alias=True) for ident, item in tests.items.items()},
    }
    if pcs:
        content["party"] = {
            "schema": "galdr/party@2", "creation": "authored",
            "level": next(iter(pcs.values())).level,
            "roles": {ident: {"proficiencies": actor.proficiencies.model_dump()}
                      for ident, actor in pcs.items()},
            "pcs": {ident: {
                "name": ident, "role": ident, "hp_max": actor.hp_max, "ac": actor.ac,
                "abilities": actor.abilities, "items": actor.items,
            } for ident, actor in pcs.items()},
        }
    return CompiledPackage.model_validate(content)


def _compared(ctx: LiveContext, case: RuleCase, frame: Frame) -> Iterator[tuple[str, Any, Any]]:
    """Each thing the case expects, with what is so and what should be."""
    for ref, wanted in case.expect.items():
        name, _, field = ref.partition(".")
        if name not in case.actors:
            check = ctx.named.get(name)
            yield ref, getattr(check, field, None) if field != "natural" or check is None \
                else check.face, wanted
        elif field == "conditions":
            assert isinstance(wanted, list)
            have = {one.id for one in effective(ctx.book.ruleset, ctx.state, name)}
            yield ref, sorted(have), sorted(wanted)
        elif field == "engaged":
            assert isinstance(wanted, list) and ctx.state.mode is not None
            yield ref, sorted(other for other in case.actors
                              if engaged_with(ctx.state.mode, name, other)), sorted(wanted)
        elif field == "zone":
            yield ref, ctx.evaluate(f"zone({name})", frame), wanted
        elif field in ctx.book.ruleset.info.actor.budget:
            yield ref, ctx.evaluate(f"{name}.budget.{field}", frame), wanted
        else:
            yield ref, ctx.evaluate(ref, frame), wanted


def _said(value: Any) -> str:
    """A value as the report says it."""
    if isinstance(value, list):
        return f"[{', '.join(map(_said, value))}]"
    return "none" if value is None else str(value).lower() if isinstance(value, bool) \
        else str(value)
