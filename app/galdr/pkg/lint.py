"""Warnings on a compiled package that stop nothing.

A lint names something the dramatist probably wants to fix but that the
engine can play as it stands. ``galdr validate`` and ``galdr migrate`` print
every warning and still compile:

- An action without ``examples``, which is what ``galdr migrate`` writes for
  a format 1 action that has none.
- An ``example`` that is a phrase the engine takes for itself, such as the one
  that has the last reply said again, so a player who says it never gets the
  action.
- A scene where every action leads on, so the group cannot do anything there
  and stay (decision 38). An action leads on when every way it can end does:
  each tier of its check, the ones without effects among them, and both sides
  of an ``if``. An action that begins an encounter keeps the group in the
  scene until the encounter ends, so it does not lead on.
- An encounter with nobody on the other side.
- Two in an encounter with one name.
- Two zones of an encounter that can be called the same.
- A device's action whose label leaves out what it is aimed at, so the menu
  holds the same words more than once.
- A game that gives its players something to spend for advantage where no roll
  waits after it has been read back, or where every roll waits for a yes.
- A sound the game has and nothing plays.
- A line of the announcer's that the game gives words and nothing says, which
  is most often a misspelt key.
- Something said or sounded in ``on_session_start``, which runs before anybody
  listens.
- In a game with something to spend, a check whose ``advantage_when`` reads a flag or a counter
  that is hidden from the narrator: a player who spends in vain hears that it
  changes nothing, and learns from it what the table has not been told.
- In a game whose players roll dice of their own, a check of a kind they roll
  that no action makes: nothing waits there, so the engine rolls it.
- A ``level_up`` without ``to`` where the group can come again: everyone gains
  a level each time.
- What gets in the way of how a game's encounters are told (``narration``).
- A player character without ``tactics`` in a game with encounters that fewer
  can play than there are characters: its player cannot be away for an evening.
- An evening that no scene leads to: none that the evening before it comes to
  has ``end: evening``.
- A scene with ``end: evening`` that the last evening can come to as well as
  one before it: which of them it ends is known only in play.
"""

from __future__ import annotations

from collections.abc import Iterator

from galdr.expr.parser import parse, read_paths
from galdr.pkg.compiler import CompiledPackage, all_effects
from galdr.pkg.evenings import evening_lints
from galdr.pkg.lang import SAID_ALONE, load_lang, normalize_phrase, template_slots
from galdr.pkg.loader import suggest
from galdr.pkg.schemas import Action, Check, CheckArgs, Effect, EncounterFile, nested
from galdr.rules.effects import outcome_effects
from galdr.rules.rulesets import Ruleset, game_ruleset, spent_in


def lint(package: CompiledPackage) -> list[str]:
    """Return one warning line per lint hit, in scene and action order.

    Args:
        package: The compiled package.

    Returns:
        The warnings, each naming the scene and the action; empty when
        nothing is hit.
    """
    warnings: list[str] = []
    ruleset = game_ruleset(package)
    lang, taken = load_lang(package.game.language), _taken(package)
    for ref, scene in package.scenes.items():
        for action in scene.actions:
            for example in action.examples:
                if any(lang.is_phrase(example, key) for key in taken):
                    warnings.append(
                        f"scene {ref}, action {action.id}: the example '{example}' is a phrase the "
                        "engine takes for itself, so it never gives the action"
                    )
            # An action with match: any takes any line and is never matched.
            if not action.examples and action.match != "any":
                warnings.append(
                    f"scene {ref}, action {action.id}: no examples; "
                    "add a few lines a player might say for it"
                )
        if scene.actions and all(_leads_on(action, ruleset) for action in scene.actions):
            warnings.append(
                f"scene {ref}: every action leads on; give the group something to do here "
                "that keeps it in the scene"
            )
    for ident, item in (package.items or {}).items():
        for action in item.actions:
            for slot in sorted(set(action.slots) - template_slots(action.label)):
                warnings.append(
                    f"item {ident}, action {action.id}: its label does not say {{{{ slot.{slot} }}}}, "
                    "so a player cannot tell its choices apart"
                )
    blocks, cast = package.statblocks or {}, package.cast.members
    pcs = package.party.pcs if package.party is not None else {}
    for ident, encounter in (package.encounters or {}).items():
        called: dict[str, str] = {actor: pc.name for actor, pc in pcs.items()}
        for one in encounter.combatants:
            name = cast[one.ref].name if one.ref in cast else one.name or blocks[one.ref].name
            same = next((other for other, taken in called.items() if taken == name), None)
            if same is not None:
                warnings.append(
                    f"encounter {ident}: {same} and {one.id or one.ref} are both called "
                    f"'{name}', so a player cannot tell them apart; give one a name here"
                )
            called[one.id or one.ref] = name
        warnings += _said_of_two(package, ident, encounter)
        places: dict[str, str] = {}
        for zone_id, zone in (encounter.zones or {}).items():
            for spoken in (zone.name, *zone.spoken_aliases):
                other = places.setdefault(normalize_phrase(spoken), zone_id)
                if other != zone_id:
                    warnings.append(
                        f"encounter {ident}: the zones {other} and {zone_id} are both called "
                        f"'{spoken}', so a player cannot tell them apart"
                    )
        against = [
            one for one in encounter.combatants if "hostile" == (
                one.side or blocks[cast[one.ref].statblock if one.ref in cast else one.ref].side)
        ]
        if not against:
            warnings.append(
                f"encounter {ident}: nobody is on the hostile side, so in a fight the party "
                "has won at once"
            )
        elif all(one.when is not None for one in against):
            warnings.append(
                f"encounter {ident}: everyone on the hostile side has a when, and when none of "
                "them hold the party has won a fight at once"
            )
    system = package.voices.system
    unheard = set((system.cues if system is not None else None) or ()) - ruleset.cues() - {
        effect.cue.id for effect in _effects(package) if effect.cue is not None}
    warnings += [f"voices.yaml has the sound {cue}, and nothing plays it" for cue in sorted(unheard)]
    warnings += _unsaid(package, ruleset)
    if spent := spent_in(package, ruleset):
        warnings += _spending(package, spent)
    warnings += _rolled_by_the_engine(package)
    warnings += _levels_again(package)
    warnings += _told_in_writing(package)
    if package.game.players.min < len(pcs):
        warnings += [f"party.yaml: {actor} has no tactics, so its player cannot be away for an "
                     "evening" for actor in pcs if actor not in package.can_be_away]
    warnings += evening_lints(package)
    return warnings


def _told_in_writing(package: CompiledPackage) -> Iterator[str]:
    """What gets in the way of how a game's encounters are told."""
    told, limits, blocks = package.game.narration, package.game.limits, package.statblocks or {}
    if limits.combat_words is not None and limits.combat_words >= limits.max_words:
        yield (f"game.yaml: limits.combat_words is {limits.combat_words} and limits.max_words "
               f"{limits.max_words}, so a reply in an encounter is no shorter than another")
    if told is None:
        yield from (f"stat block {ident} has lines and nothing says them; add narration to "
                    "game.yaml" for ident, block in blocks.items() if block.lines)
    elif told.others == "written":
        cast = package.cast.members
        fighting = {cast[one.ref].statblock if one.ref in cast else one.ref
                    for encounter in (package.encounters or {}).values()
                    for one in encounter.combatants}
        yield from (f"stat block {ident} has no lines, so only the announcer says what it does and "
                    "what happens to it" for ident, block in blocks.items()
                    if ident in fighting and not block.lines)


def _levels_again(package: CompiledPackage) -> Iterator[str]:
    """The places that give one level more every time they are played."""
    hooks = package.state.hooks
    places = [("state.yaml, hooks.on_scene_enter", hooks.on_scene_enter),
              ("state.yaml, hooks.after_turn", hooks.after_turn)]
    for ref, scene in package.scenes.items():
        places.append((f"scene {ref}, on_enter", scene.on_enter))
        places += [(f"scene {ref}, trigger {trigger.id}", trigger.do)
                   for trigger in scene.triggers if not trigger.once]
    for where, listed in places:
        if any(effect.level_up is not None and effect.level_up.to is None
               for effect in nested(listed)):
            yield (f"{where}: level_up gives everyone one level more each time this is played; "
                   "say which level they come to, with to")


def _rolled_by_the_engine(package: CompiledPackage) -> Iterator[str]:
    """The checks a game's players would roll themselves if an action made them."""
    announcer = package.game.announcer
    physical = (announcer.physical_dice if announcer is not None else None) or ()
    hooks = package.state.hooks
    places = [("state.yaml, hooks", [*hooks.on_session_start, *hooks.on_scene_enter,
                                     *hooks.after_turn])]
    for ref, scene in package.scenes.items():
        places.append((f"scene {ref}, on_enter", scene.on_enter))
        places += [(f"scene {ref}, trigger {trigger.id}", trigger.do)
                   for trigger in scene.triggers]
    for where, listed in places:
        for effect in nested(listed):
            if effect.check is not None and effect.check.use in physical:
                yield (f"{where}: the engine rolls this {effect.check.use}, though the players "
                       "roll their own; only a roll that an action leads to waits for a die")


def _said_of_two(package: CompiledPackage, ident: str, encounter: EncounterFile) -> Iterator[str]:
    """The other words for somebody in an encounter that somebody else is called too.

    What all of a kind are called stands in their stat block, and says nothing
    of which is meant; two with the same name have a warning of their own.
    """
    blocks, cast = package.statblocks or {}, package.cast.members
    pcs = package.party.pcs if package.party is not None else {}
    said = [(actor, pc.name, pc.spoken_aliases) for actor, pc in pcs.items()]
    for one in encounter.combatants:
        member = cast.get(one.ref)
        said.append((one.id or one.ref,
                     member.name if member is not None else one.name or blocks[one.ref].name,
                     [*(member.spoken_aliases if member is not None else ()),
                      *(one.spoken_aliases or ())]))
    taken: dict[str, tuple[str, bool]] = {}
    for actor, name, others in said:
        for word in dict.fromkeys((name, *others)):
            other, named = taken.setdefault(normalize_phrase(word), (actor, word == name))
            if other != actor and not (named and word == name):
                yield (f"encounter {ident}: {other} and {actor} are both called '{word}', so a "
                       "player who says it is asked which")


def _unsaid(package: CompiledPackage, ruleset: Ruleset) -> Iterator[str]:
    """The lines of a game that nobody will hear."""
    announced = {key for key, _ in ruleset.announced()} | {
        effect.announce.key for effect in _effects(package) if effect.announce is not None}
    lines = load_lang(package.game.language).pack.announcer
    for locale, own in package.lang.items():
        for key in own.override:
            line = key.removeprefix("announcer.")
            if line != key and line not in announced and line not in lines:
                close = suggest(line, [*announced, *lines])
                yield (f"lang/{locale}.yaml has the line {key}, and nothing says it"
                       + (f"; did you mean announcer.{close}?" if close else ""))
    called, left = set[str](), list(package.state.hooks.on_session_start)
    while left:
        for effect in nested([left.pop()]):
            if effect.call is not None and effect.call.rule not in called:
                called.add(effect.call.rule)
                left += ruleset.rules[effect.call.rule].do
            said = next((name for name in ("line", "announce", "cue")
                         if getattr(effect, name) is not None), None)
            if said is not None:
                yield (f"on_session_start has a {said}, and nothing in it is heard, since nobody "
                       "listens yet; put it in on_scene_enter or in the first scene's on_enter")
                return


def _taken(package: CompiledPackage) -> list[str]:
    """The phrase lists the engine answers itself in a game, by key."""
    # A walk back is one where no action takes the line, two need an announcer, what is asked
    # of an encounter is heard in no scene, and what is said of a die only while it waits.
    left_out = {"meta.back", "meta.roll_for_me", "meta.status_self", "meta.status_all",
                "meta.whose_turn"}
    if package.game.announcer is None:
        left_out |= {"meta.numbers", "meta.spend_inspiration"}
    return [key for key in SAID_ALONE if key not in left_out]


def _effects(package: CompiledPackage) -> Iterator[Effect]:
    """Every effect the game itself has, those of its items included."""
    yield from (effect for _, effect in all_effects(package))
    for item in (package.items or {}).values():
        yield from nested(effect for action in item.actions for effect in action.do)


def _spending(package: CompiledPackage, spent: str) -> Iterator[str]:
    """What gets in the way of a player who can spend something for advantage."""
    announcer = package.game.announcer
    if announcer is None:
        yield (f"the game gives {spent} but has no announcer, so no roll is read back and nobody "
               "can spend it; add announcer to game.yaml")
        return
    if announcer.confirm.mode == "none":
        yield (f"the game gives {spent} but announcer.confirm.mode is none, so no roll waits and "
               "nobody can spend it; use implicit")
        return
    if announcer.confirm.mode == "explicit":
        yield (f"the game gives {spent} and announcer.confirm.mode is explicit, so whoever has it "
               "has to say yes to each of their rolls; with implicit silence is enough")
    for where, check in _checks(package):
        reads = read_paths(parse(check.advantage_when)) if check.advantage_when else set()
        for path in sorted(reads):
            kind, _, name = path.partition(".")
            declared = {"flag": package.state.flags, "counter": package.state.counters}.get(kind, {})
            if name in declared and declared[name].narrator == "hidden":
                yield (f"{where}: advantage_when reads {path}, which is hidden from the narrator; "
                       f"a player who tries to spend {spent} there is told that it changes "
                       "nothing, and so learns what it is")


def _checks(package: CompiledPackage) -> Iterator[tuple[str, Check | CheckArgs]]:
    """Every check a game makes, with where it stands."""
    for ref, scene in package.scenes.items():
        yield from ((f"scene {ref}, action {action.id}", action.check)
                    for action in scene.actions if action.check is not None)
    for ident, encounter in (package.encounters or {}).items():
        yield from ((f"encounter {ident}, action {action.id}", action.check)
                    for action in encounter.extra_actions or () if action.check is not None)
    for ident, item in (package.items or {}).items():
        yield from ((f"item {ident}, action {action.id}", effect.check)
                    for action in item.actions for effect in nested(action.do)
                    if effect.check is not None)
    for place, effect in all_effects(package):
        if effect.check is not None:
            where = place.replace("encounters/", "encounter ") if place.startswith("encounters/") \
                else f"scene {place}" if place else "state.yaml"
            yield where, effect.check


def _leads_on(action: Action, ruleset: Ruleset) -> bool:
    """Whether every way an action can end moves the group to another scene."""
    if action.check is None:
        return _goes(action.do, ruleset)
    return _every_tier_goes(action.check.use, action.outcomes, ruleset)


def _every_tier_goes(kind: str, outcomes: dict[str, list[Effect]], ruleset: Ruleset) -> bool:
    """Whether a check leads on whatever its tier, also where no effects are written."""
    return all(_goes(outcome_effects(outcomes, tier.id, tier.group == "success"), ruleset)
               for tier in ruleset.tiers(kind))


def _goes(effects: list[Effect], ruleset: Ruleset) -> bool:
    """Whether a list of effects always goes to a scene."""
    for effect in effects:
        if effect.goto is not None:
            return True
        if effect.if_ is not None and all(
                _goes(branch or [], ruleset) for branch in (effect.then, effect.else_)):
            return True
        if effect.check is not None and _every_tier_goes(
                effect.check.use, effect.check.outcomes, ruleset):
            return True
    return False
