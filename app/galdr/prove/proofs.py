"""What a walk shows: the proofs of ``proofs.yaml``, and what is wrong with the game.

A proof is ``proven``, ``broken`` or ``open``. It is open when the walk may
not have seen everything (``Walk.unseen``): a scene nobody reached may still be
reachable, and a condition that never held may still hold further on. What
was met is met, however much was seen. The walk does not play an encounter: it
takes each exit as possible, and which exits are depends on how the encounter
was begun. What it met only on a way through an encounter is therefore ``open``
too, whether it would prove or break something, until a random run, which plays
its encounters, has met the same.

Two things settle what the walk leaves open. What a random run came to can be
come to, so its first ``Witness`` proves a scene ``reachable`` and an action
alive, and the note names it. A ``never`` or an ``at`` that a cut walk did not
break is judged by a walk of its own (``galdr.prove.slices``).

In a game of several evenings a cut leaves open only what a later evening can
still come to (``Walk.unseen_in``). A condition on the whole game stays open
then, and its note names the evenings it held in.

Beside the proofs the walk is searched for what an author wants to know:
errors that stop an evening (a turn that fails, a narrator that cannot be
asked, triggers or routes that send the group round, a state no end can be
reached from) and warnings (an action never offered, a line never said, a gain
that can be repeated for ever).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, Field

from galdr.expr.templates import Hole, parse_template
from galdr.pkg.compiler import CheckedPackage, CompiledPackage, all_effects
from galdr.pkg.schemas import Action, EncounterAction
from galdr.prove.fights import FOUGHT, SUPPOSED
from galdr.prove.random_walker import RandomPlay
from galdr.prove.reads import variables_in
from galdr.prove.slices import Slice
from galdr.prove.table import Invariant, Move, ProofEngine, invariants, keeps_line
from galdr.prove.walker import Edge, Met, Walk, fought
from galdr.rules.effects import outcome_effects
from galdr.story.triggers import trigger_key

__all__ = ["Finding", "Proof", "find", "groups", "prove"]

Status = Literal["proven", "broken", "open"]


class Proof(BaseModel):
    """One thing that must hold, and whether it does.

    Attributes:
        kind: ``reachable``, ``no_dead_actions``, ``never``, ``at`` or
            ``prompt_independent_of``.
        what: The scene, the expression or the variable.
        status: ``proven``, ``broken`` or ``open``, when the walk did not see
            enough to tell.
        note: What there is to say about it.
        way: The turns of a shortest way to where it was met or broken.
    """

    kind: str
    what: str = ""
    status: Status
    note: str = ""
    way: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    """Something wrong with the game, or worth a look.

    Attributes:
        level: ``error`` for what stops an evening, else ``warning``.
        code: What kind of thing, such as ``dead_action``.
        scene: The scene, as ``evening/scene``; empty for the whole game.
        message: What it is.
        way: The turns of a shortest way there, when there is one.
    """

    level: Literal["error", "warning"]
    code: str
    scene: str = ""
    message: str
    way: list[str] = Field(default_factory=list)


def _doubt(walk: Walk, met: Met, seen: bool) -> str:
    """What a way through an encounter leaves open; empty when nothing.

    Args:
        walk: The walk.
        met: Where the walk met something.
        seen: Whether some random run met the same, which settles it.
    """
    way = walk.way(met)
    left = [step.move for step in way if fought(step.move) is not None]
    supposed = [f"{given.removeprefix(SUPPOSED)} there" for step in way for given in step.gave
                if given.startswith(SUPPOSED)]
    if seen or not (left or supposed):
        return ""
    unmet = [*(_can(move) for move in left if walk.assumes(move)), *supposed]
    ends = " and ".join(dict.fromkeys(unmet or map(_can, left)))
    return f"if {ends}, which no random run met" if unmet \
        else f"if {ends} on that way; no random run got that far"


def _can(move: Move) -> str:
    """What has to be possible in an encounter for a move that is not played there."""
    if move.kind == "leave":
        return f"{move.action} can end by {move.to}"
    if move.kind == "round":
        return f"{move.action} can come to round {move.to}"
    _, encounter, action = move.action.split("/")
    return f"{action} can be taken in {encounter}"


@dataclass
class _Seen:
    """What the walk and the random runs met between them.

    Attributes:
        scenes: The scenes entered.
        begun: The encounters begun.
        taken: The actions taken, by scene or ``encounters/<id>``.
        left: The exits encounters ended by.
        fired: The triggers that ran, by key.
        walked: The exits walked, by scene and node.
        tiers: What each action's own check gave, by place, action and tier.
        lines: The written lines said, by scene, line and ``words`` or ``said``.
    """

    scenes: set[str]
    begun: set[str]
    taken: set[tuple[str, str]]
    left: set[tuple[str, str]]
    fired: set[str]
    walked: set[tuple[str, str]]
    tiers: set[tuple[str, str, str]]
    lines: set[tuple[str, str, str]]


def _seen(engine: ProofEngine, walk: Walk, random: RandomPlay | None) -> _Seen:
    seen = _Seen(
        scenes={engine.rules.scene_refs[node] for node in walk.entered},
        begun={ident for ident, _ in walk.begun},
        taken=set(walk.taken), left=set(walk.left), fired=set(walk.fired),
        walked=set(walk.walked),
        tiers={(*taken, tier) for taken, tiers in walk.given.items() for tier in tiers},
        lines={(*said, how) for said, ways in walk.lines.items() for how in ways})
    if random is not None:
        seen.scenes |= {one.scene for one in random.scenes if one.first is not None}
        seen.begun |= {one.encounter for one in random.encounters if one.begun}
        seen.taken |= random.met
        seen.left |= random.exits
        seen.fired |= random.also.triggers
        seen.walked |= random.also.exits
        seen.tiers |= random.also.tiers
        seen.lines |= random.also.lines
    return seen


def _actions(checked: CheckedPackage) -> list[tuple[str, str]]:
    """Every action somebody should be able to take: the scenes', then the encounters' own."""
    listed = [(ref, action.id) for ref, scene in checked.package.scenes.items() if not scene.end
              for action in scene.actions]
    return listed + [(f"{FOUGHT}{ident}", action.id)
                     for ident, encounter in (checked.package.encounters or {}).items()
                     for action in encounter.extra_actions or ()]


def _alive(walk: Walk, ran: AbstractSet[tuple[str, str]]) -> list[str]:
    """The actions that were taken only beyond an encounter, with what that leaves open."""
    return [f"{action} in {ref} {doubt}" for (ref, action), met in walk.taken.items()
            if (doubt := _doubt(walk, met, (ref, action) in ran))]


def _only_random(walk: Walk, met: Met | None) -> bool:
    """Whether what a random run met rests on that run alone.

    A walk that was not cut and met it on a way through an encounter shows
    that way, so the run only confirms it.
    """
    return met is None or (walk.cut and bool(_doubt(walk, met, False)))


def _witness(random: RandomPlay, place: str, action: str = "") -> str:
    """Who came to a scene, or took an action there, first at random."""
    return f"{random.first(place, action)}, seed {random.seed}"


def _judged_alone(proof: Proof, one: Invariant, walk: Walk, random: RandomPlay | None,
                  alone: Slice | None, came: bool) -> Proof:
    """A ``never`` or ``at`` a cut walk left open, by what else is known of it.

    Args:
        proof: The proof as the walk leaves it.
        one: The condition.
        walk: The walk.
        random: What the personas met, if they played.
        alone: What a walk of its own came to, if there was one.
        came: For an ``at``, whether anything is known to come to its scene.
    """
    failed = random.breaking(one) if random is not None else None
    if failed is not None:
        return proof.model_copy(update={
            "status": "broken", "note": f"broken in random play, first by {failed.first}"})
    if alone is None:
        if walk.made or random is None:
            return proof
        return proof.model_copy(update={"note": f"{walk.unseen}; no random evening " + (
            "broke it" if came or not one.node else "came there")})
    if alone.walk is not None and alone.met is not None:
        doubt = _doubt(alone.walk, alone.met, False)
        return Proof(
            kind=proof.kind, what=proof.what, status="open" if doubt else "broken",
            note="; ".join(filter(None, (
                alone.met.note, f"broken {doubt}" if doubt else ""))),
            way=alone.walk.told(alone.met))
    if alone.status == "open":
        return proof.model_copy(update={"note": f"{proof.note}; {alone.note}"})
    if one.node and not came:
        return proof.model_copy(update={
            "note": f"{walk.unseen}; it holds wherever the scene is entered, but nothing shows "
                    "that it can be"} if alone.came else {
            "status": "broken", "note": "no way leads there, so it says nothing"})
    states = "1 state" if alone.states == 1 else f"{alone.states} states"
    return proof.model_copy(update={
        "status": "proven", "note": f"by a walk of its own, {states} told apart by "
                                    f"{', '.join(alone.follows) or 'the scene alone'}"})


def prove(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
          random: RandomPlay | None = None,
          sliced: Mapping[Invariant, Slice] | None = None) -> list[Proof]:
    """Judge the proofs of ``proofs.yaml``, and that no prompt depends on a secret.

    Args:
        checked: The package with its proofs.
        engine: The engine it was walked on.
        walk: The walk.
        random: What the personas met, if they played.
        sliced: What each ``never`` and ``at`` came to in a walk of its own,
            for those that had one.

    Returns:
        The proofs, in the file's order; the secrets last.
    """
    proofs = checked.checks.proofs
    ran = random.met if random is not None else frozenset()
    node_ids = engine.rules.node_ids
    held = ", ".join(walk.finished) if walk.cut and not walk.missed() else ""
    unseen = walk.unseen + (f"; it holds in {held}, where every way was walked" if held else "")
    judged: list[Proof] = []

    def lasting(kind: str, what: str, met: Met | None, seen: bool = False,
                unseen: str = unseen) -> Proof:
        """A proof that holds as long as nothing broke it; ``unseen`` is why it may break yet."""
        if met is not None:
            doubt = _doubt(walk, met, seen)
            note = "; ".join(filter(None, (met.note, f"broken {doubt}" if doubt else "")))
            return Proof(kind=kind, what=what, status="open" if doubt else "broken",
                         note=note, way=walk.told(met))
        return Proof(kind=kind, what=what, status="open" if unseen else "proven", note=unseen)

    if proofs is not None:
        for ref in proofs.reachable:
            met = walk.entered.get(node_ids[ref])
            if random is not None and random.first(ref) is not None and _only_random(walk, met):
                judged.append(Proof(
                    kind="reachable", what=ref, status="proven",
                    note=f"in random play, first by {_witness(random, ref)}",
                    way=walk.told(met) if met is not None else []))
            elif met is not None:
                doubt = _doubt(walk, met, (ref, "") in ran)
                judged.append(Proof(kind="reachable", what=ref, note=doubt,
                                    status="open" if doubt else "proven",
                                    way=walk.told(met)))
            else:
                judged.append(Proof(kind="reachable", what=ref,
                                    status="open" if walk.unseen_in(ref) else "broken",
                                    note=walk.unseen_in(ref) or "no way leads there"))
        if proofs.no_dead_actions:
            listed = _actions(checked)
            untaken = [one for one in listed if one not in walk.taken and one not in ran]
            surely = [one for one in untaken if not walk.unseen_in(one[0])]
            dead = [f"{action} in {ref}" for ref, action in surely or untaken]
            alive = _alive(walk, ran)
            status: Status = "broken" if surely else "open" if dead or alive else "proven"
            note = ", ".join([*dead, *alive])
            lone = [one for one in listed if one in ran and _only_random(walk, walk.taken.get(one))]
            if lone and not note:
                assert random is not None
                note = (f"{len(lone)} of {len(listed)} only in random play, such as {lone[0][1]} "
                        f"in {lone[0][0]}, first by {_witness(random, *lone[0])}")
            judged.append(Proof(kind="no_dead_actions", status=status, note=note))
        for one in invariants(checked, node_ids):
            left = walk.unseen_in(engine.rules.scene_refs[one.node]) if one.node else unseen
            proof = lasting(one.kind, one.what, walk.broken.get(one),
                            random is not None and random.broke(one), left)
            entered = walk.entered.get(one.node)
            if one.node and entered is None and not left:
                proof = proof.model_copy(update={
                    "status": "broken", "note": "no way leads there, so it says nothing"})
            elif entered is not None and proof.status == "proven" and (doubt := _doubt(
                    walk, entered, (engine.rules.scene_refs[one.node], "") in ran)):
                proof = proof.model_copy(update={"status": "open", "note": f"entered {doubt}"})
            if walk.cut and one not in walk.broken and proof.status == "open":
                scene = engine.rules.scene_refs.get(one.node, "")
                proof = _judged_alone(proof, one, walk, random, (sliced or {}).get(one), came=(
                    (random is not None and random.first(scene) is not None)
                    or (entered is not None and not _doubt(walk, entered, False))))
            judged.append(proof)
    said = _said_aloud(checked, walk)
    named = proofs.prompt_independent_of if proofs is not None else []
    state = checked.package.state
    secrets = [*(f"flag.{name}" for name, flag in state.flags.items() if flag.secret),
               *(f"counter.{name}" for name, counter in state.counters.items() if counter.secret)]
    for path in dict.fromkeys([*named, *secrets]):
        proof = lasting("prompt_independent_of", path, walk.leaked.get(path) or said.get(path))
        if proof.status == "proven" and walk.unasked:
            proof = proof.model_copy(update={
                "status": "open", "note": "the narrator could not be asked everywhere"})
        judged.append(proof)
    return judged


def _said_aloud(checked: CheckedPackage, walk: Walk) -> dict[str, Met]:
    """The variables a written line said, which leaves them in the narrator's history.

    A player's own words are not among them: the history holds a marker in
    their place.
    """
    holes = {site.source: site.checked for site in checked.sites
             if len(site.path) > 1 and site.path[-2] == "line"}
    found: dict[str, Met] = {}
    for (_, text), ways in walk.lines.items():
        if "said" not in ways:
            continue
        for part in parse_template(text):
            checked_hole = holes.get(part.source) if isinstance(part, Hole) else None
            if checked_hole is not None and not checked_hole.player_text:
                for path in variables_in([checked_hole.tree]):
                    found.setdefault(path, replace(ways["said"], note=(
                        "a written line says it, and what is said stays in the narrator's "
                        "history")))
    return found


def find(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
         random: RandomPlay | None = None,
         sliced: Mapping[Invariant, Slice] | None = None) -> list[Finding]:
    """What is wrong with a game, and what is worth a look, errors first.

    Args:
        checked: The package.
        engine: The engine it was walked on.
        walk: The walk.
        random: What the personas met, if they played.
        sliced: What each ``never`` and ``at`` came to in a walk of its own,
            which may have met an error that the walk was cut before.

    Returns:
        The findings. When the walk was cut, one that says something is never
        met says so.
    """
    found = [*_stops(checked, engine, walk, random is not None),
             *_stops_beyond(walk, (sliced or {}).values()),
             *(_never_met(checked, engine, walk, _seen(engine, walk, random))
               if walk.made or random is not None else ()),  # else nobody looked
             *_player_lines(checked, engine, walk), *_gains(walk, engine),
             *_given_again(walk),
             *(_unended(random) if random is not None else ()),
             *(_forgotten(random) if random is not None else ())]
    return sorted(found, key=lambda finding: finding.level != "error")


def _unended(random: RandomPlay) -> Iterable[Finding]:
    """The encounters that random play began and never came out of."""
    for one in random.encounters:
        if one.begun and not any(one.exits.values()):
            yield Finding(level="warning", code="never_ends", scene=f"{FOUGHT}{one.encounter}",
                          message=("no random evening that began it came out of it in "
                                   f"{random.turns} turns"))


def _forgotten(random: RandomPlay) -> Iterable[Finding]:
    """The player characters a fight left down or dead, whom the game says nothing of after it."""
    for encounter in random.encounters:
        for one in encounter.fallen:
            times = "once" if one.times == 1 else f"{one.times} times"
            asked = f"has(speaker, '{one.how}')" if one.how else "speaker.hp"
            mend = "" if one.how else "let the exit heal whoever is down, or "
            yield Finding(level="warning", code="fallen", scene=f"{FOUGHT}{encounter.encounter}",
                          message=(
                f"random play ended it {times} by {one.exit} with {one.who} "
                f"{one.how or 'at 0 hit points'}, and {one.scene} then lets {one.who} act as "
                f"before: {mend}say there or in the exit what happens, with {asked}"))


def _fails(walk: Walk, scene: str, message: str, met: Met) -> Finding:
    return Finding(level="error", code="turn_fails", scene=scene, way=walk.told(met),
                   message=f"the turn stops with an error: {message}")


def _stops_beyond(walk: Walk, sliced: Iterable[Slice]) -> Iterable[Finding]:
    """The turns that stop with an error on a way a cut walk did not come to, each once."""
    found: dict[tuple[str, str], Finding] = {}
    for alone in sliced:
        if alone.walk is not None:
            for (scene, message), met in alone.walk.failed.items():
                if (scene, message) not in walk.failed:
                    found.setdefault((scene, message), _fails(alone.walk, scene, message, met))
    return found.values()


def _stops(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
           ran: bool) -> Iterable[Finding]:
    """What stops an evening, or a turn; ``ran`` when random play has tried the exits."""
    refs = engine.rules.scene_refs

    def error(code: str, scene: str, message: str, met: Met | int) -> Finding:
        return Finding(level="error", code=code, scene=scene, message=message,
                       way=walk.told(met))

    for (scene, message), met in walk.failed.items():
        yield _fails(walk, scene, message, met)
    for (scene, message), met in walk.unasked.items():
        yield error("no_reply", scene, (
            f"the narrator cannot be asked here, so the table hears only the fallback line: "
            f"{message}"), met)
    for chain, met in walk.looped.items():
        yield error("trigger_loop", _scene_of(walk, engine, met), (
            f"the triggers run on past limits.trigger_chain: {chain}"), met)
    for scene, met in walk.routed.items():
        yield error("route_loop", scene, "the routes send the group round without a stop", met)
    for (scene, action), met in walk.shared.items():
        yield error("any_shares_menu", scene, (
            f"{action} takes any line, but {met.note} then, and it has no examples for the "
            "matcher to tell its lines by"), met)
    if any(scene.end for scene in checked.package.scenes.values()):
        stuck = _stuck(walk, walk.edges)
        for index in stuck:
            yield error("no_end", refs[walk.places[index].node],
                        "no end can be reached from here", index)
        for index in _stuck(walk, [edge for edge in walk.edges
                                   if not walk.assumes(edge.step.move)]) if ran else []:
            if index not in stuck and not walk.places[index].assumed[0]:
                yield error("no_end", refs[walk.places[index].node], (
                    "no end can be reached from here by the exits random play has met"), index)
    for met in walk.rounds.values():
        yield Finding(level="warning", code="round", scene=_scene_of(walk, engine, met),
                      message=f"one turn goes round: {met.note}", way=walk.told(met))
    for (scene, what, target), met in walk.refused.items():
        kind = "route" if not what else f"trigger {what.rpartition('#')[2]}" if "#" in what \
            else f"action {what}"
        if what.startswith("encounters/"):
            _, encounter, name = what.split("/")
            kind = f"exit {name} of the encounter {encounter}"
        yield Finding(level="warning", code="refused", scene=scene, message=(
            f"the {kind} leads to {target}, whose enter_when refused it"), way=walk.told(met))


def _scene_of(walk: Walk, engine: ProofEngine, met: Met) -> str:
    node = walk.places[met.place].node if met.place is not None else engine.scenario.start_node
    return engine.rules.scene_refs[node]


def _stuck(walk: Walk, edges: Iterable[Edge]) -> list[int]:
    """The first place in each scene that no end can be reached from by some turns.

    A place the walk did not go on from may lead to an end.
    """
    back: dict[int, list[int]] = {}
    for edge in edges:
        back.setdefault(edge.target, []).append(edge.source)
    left = [i for i, place in enumerate(walk.places) if place.ended or place.open]
    good = set(left)
    while left:
        for source in back.get(left.pop(), []):
            if source not in good:
                good.add(source)
                left.append(source)
    first: dict[str, int] = {}
    for index, place in enumerate(walk.places):
        if index not in good:
            first.setdefault(place.node, index)
    return list(first.values())


def _never_met(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
               seen: _Seen) -> Iterable[Finding]:
    """What the package holds that no way through it meets, and no random run met."""
    package = checked.package
    node_ids = engine.rules.node_ids

    def warning(code: str, scene: str, message: str) -> Finding:
        unseen = walk.unseen_in(scene) if walk.made else "no random evening met it"
        return Finding(level="warning", code=code, scene=scene,
                       message=message + (f" ({unseen})" if unseen else ""))

    reached = [ref for ref in package.scenes if ref in seen.scenes]
    for ref in package.scenes:
        if ref not in reached:
            yield warning("unreached", ref, "no way leads to this scene")
    for ident, encounter in (package.encounters or {}).items():
        place = f"encounters/{ident}"
        if ident not in seen.begun:
            yield warning("unreached", place, "no way begins this encounter")
        else:
            yield from (warning("dead_line", place, message)
                        for message in _unsaid(package, seen, place))
            yield from (warning("dead_exit", place, f"nothing ends it by {name}")
                        for name in encounter.exits if (ident, name) not in seen.left)
            yield from _outcomes(engine, seen, place, encounter.extra_actions or (), warning)
    for ref, action in _actions(checked):
        if (ref, action) not in seen.taken and (
                ref in reached or ref.removeprefix(FOUGHT) in seen.begun):
            yield warning("dead_action", ref, f"nobody can ever take {action}")
    for message in _unsaid(package, seen, ""):
        yield warning("dead_line", "", f"state.yaml: {message}")
    for ref in reached:
        scene = package.scenes[ref]
        for trigger in scene.triggers:
            if trigger_key(package.game.id, ref, trigger.id) not in seen.fired:
                yield warning("dead_trigger", ref, f"the trigger {trigger.id} never fires")
        for exit_, target in scene.exits.items():
            if (ref, node_ids[target]) not in seen.walked:
                yield warning("closed_exit", ref, f"the exit to {exit_} never opens")
        yield from (warning("dead_line", ref, message)
                    for message in _unsaid(package, seen, ref))
        yield from _outcomes(engine, seen, ref, scene.actions, warning)


def _outcomes(engine: ProofEngine, seen: _Seen, place: str,
              actions: Iterable[Action | EncounterAction],
              warning: Callable[[str, str, str], Finding]) -> Iterable[Finding]:
    """The outcomes no check of the actions taken in a place gives."""
    ruleset = engine.rules.book.ruleset
    for action in actions:
        if action.check is None:
            continue
        tiers = [tier for tier in ruleset.tiers(action.check.use)
                 if (place, action.id, tier.id) in seen.tiers]
        if not tiers:
            continue
        used = [outcome_effects(action.outcomes, tier.id, tier.group == "success")
                for tier in tiers]
        for name, listed in action.outcomes.items():
            if not any(listed is effects for effects in used):
                yield warning("dead_outcome", place, f"{action.id} never gives {name}")


def _unsaid(package: CompiledPackage, seen: _Seen, ref: str) -> Iterable[str]:
    """The written lines of a scene that were never said, or not both ways.

    Lines are told apart by their words. A line of ``state.yaml``'s hooks, for
    an empty ``ref``, and one of an encounter's exits may be said in any scene.
    """
    anywhere = ref not in package.scenes
    texts = {effect.line.text: effect.line.fallback for scene, effect in all_effects(package)
             if scene == ref and effect.line is not None}
    for text, fallback in texts.items():
        said = {how for scene, line, how in seen.lines
                if line == text and (anywhere or ref == scene)}
        if fallback is None and not said:
            yield f"the line '{text}' is never said"
        if fallback is not None and "words" not in said:
            yield f"the line '{text}' is never said with a player's words"
        if fallback is not None and "said" not in said:
            yield f"the fallback '{fallback}' is never said"


def _player_lines(checked: CheckedPackage, engine: ProofEngine, walk: Walk) -> Iterable[Finding]:
    """Whether ``tests/lines.yaml`` can try the lines with a player's words (decision 36)."""
    package = checked.package
    if not any(keeps_line(a) for scene in package.scenes.values() for a in scene.actions):
        return
    lines = checked.checks.lines
    if lines is None:
        yield Finding(level="error", code="no_test_lines", message=(
            "an action keeps a player's line, so tests/lines.yaml is needed: a plain line and "
            "one that breaks the safety floor"))
        return
    # Only a line that inserts a player's words has a fallback.
    inserts = [(ref, effect.line.text) for ref, effect in all_effects(package)
               if effect.line is not None and effect.line.fallback is not None]
    for ref in dict.fromkeys(ref for ref, _ in inserts):
        scenes = [package.scenes[ref]] if ref in package.scenes else list(package.scenes.values())
        guards = [engine.rules.book.guard(scene) for scene in scenes]
        if not all(guard.check(lines.plain).passed for guard in guards):
            yield Finding(level="error", code="plain_line", scene=ref, message=(
                f"the plain line of tests/lines.yaml, '{lines.plain}', breaks a guard here"))
        if any(guard.check(lines.unsafe).passed for guard in guards):
            yield Finding(level="error", code="unsafe_line", scene=ref, message=(
                f"the unsafe line of tests/lines.yaml, '{lines.unsafe}', breaks no guard here"))


def _gains(walk: Walk, engine: ProofEngine) -> Iterable[Finding]:
    """The numbers a group can raise or lower for ever by going round (TESTER-16)."""
    group = groups(len(walk.places), walk.edges)
    gains: dict[tuple[str, str], tuple[Met, dict[str, int]]] = {}
    for edge in walk.edges:
        if edge.changes and group[edge.source] == group[edge.target]:
            scene = engine.rules.scene_refs[walk.places[edge.source].node]
            _, changes = gains.setdefault(
                (scene, edge.step.move.action or str(edge.step.move)),
                (Met(edge.source, edge.step), {}))
            for name, change in edge.changes:
                changes.setdefault(name, change)
    for (scene, what), (met, changes) in gains.items():
        listed = ", ".join(f"{name} by {change:+d}" for name, change in changes.items())
        yield Finding(level="warning", code="repeats", scene=scene, message=(
            f"{what} can be repeated without end, and it can change {listed}"),
            way=walk.told(met))


def _given_again(walk: Walk) -> Iterable[Finding]:
    """The places that can give what a player spends for advantage more than once on a way."""
    after: dict[int, set[int]] = {}
    for edge in walk.edges:
        after.setdefault(edge.source, set()).add(edge.target)
    for (scene, what, rule), turns in walk.giving.items():
        reached = {target for _, target in turns}
        left = list(reached)
        while left:
            new = after.get(left.pop(), set()) - reached
            reached |= new
            left += new
        again = next((met for (source, _), met in turns.items() if source in reached), None)
        if again is not None:
            yield Finding(level="warning", code="given_again", scene=scene, message=(
                f"{what or 'an effect of its own'} can call {rule} more than once on the same "
                "way"), way=walk.told(again))


def groups(count: int, edges: list[Edge]) -> list[int]:
    """Number the places so that those that all lead to each other share a number.

    Tarjan's algorithm for strongly connected components, without recursion.

    Args:
        count: How many places there are.
        edges: The turns between them.

    Returns:
        Each place's group.
    """
    after: list[list[int]] = [[] for _ in range(count)]
    for edge in edges:
        after[edge.source].append(edge.target)
    order: list[int] = [-1] * count
    low: list[int] = [0] * count
    group: list[int] = [-1] * count
    stack: list[int] = []
    met = number = 0
    for start in range(count):
        if order[start] >= 0:
            continue
        work = [(start, 0)]
        while work:
            place, child = work.pop()
            if order[place] < 0:
                order[place] = low[place] = met
                met += 1
                stack.append(place)
            for next_child in range(child, len(after[place])):
                target = after[place][next_child]
                if order[target] < 0:
                    work += [(place, next_child), (target, 0)]
                    break
                if group[target] < 0:
                    low[place] = min(low[place], low[target])
            else:
                if low[place] == order[place]:
                    while group[place] < 0:
                        group[stack.pop()] = number
                    number += 1
    return group
