"""A game package's turn mechanics, as the engine runs them.

``PackageRules`` answers the engine's four questions about a package
through the state store, GEL and the effect interpreter:

- ``available``: the scene's actions whose ``available_when`` holds;
- ``can_enter``: whether a scene's ``enter_when`` holds;
- ``enter``: run a scene's ``on_enter``;
- ``resolve``: make an action's check, run its ``do`` or the outcome's
  effects, and say which scene the turn moves to.

A format 1 scenario file keeps its own conditions and consequences; the
engine plays it without this module.

A ``start`` in an action or a trigger begins an encounter when the effects
have run (``galdr.story.runner``). While the encounter is played, the scene
rests: its actions, its ways out and its triggers wait, ``available`` gives
the player whose turn it is the mode's menu and everyone else nothing, and
``resolve`` hands the choice to the runner. The scene an exit leads to is
tried and entered as the scene of a ``goto`` found by running.

The order of a resolution follows format 1, so a migrated game plays the
same: the check is rolled, then the scene the outcome's ``goto`` names is
tried with its ``enter_when``, and only then do the effects run. When the
scene refuses, the turn stays and none of the outcome's effects run, the
ability weights among them (format 1 added its stat weights even then). A
``goto`` inside an ``if`` is only known once the effects have run, so its
scene is tried after them, and a refusal there keeps the effects.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING

from galdr.core.nodes import NodeAction
from galdr.core.state import Character, GameState
from galdr.pkg.evenings import OVER_FOR_NOW, evening_after
from galdr.pkg.expressions import ACTION, OUTCOME, STATE
from galdr.pkg.lang import as_sentence, normalize_phrase
from galdr.pkg.schemas import (
    Action,
    Effect,
    Evening,
    Patience,
    Room,
    SceneFile,
    Trigger,
    effect_name,
    nested,
)
from galdr.rules import standing_orders
from galdr.rules.actors import party_actors
from galdr.rules.announcer import Desk, Waits
from galdr.rules.checks import CheckResult
from galdr.rules.conditions import held_by
from galdr.rules.context import Frame, LiveContext, RuleBook, TurnOutput
from galdr.rules.effects import for_who_spoke, outcome_effects, run
from galdr.story import runner
from galdr.story.combat_grammar import Fight
from galdr.story.triggers import due, trigger_key
from galdr.story.walk import group_goes

if TYPE_CHECKING:
    from galdr.core.nodes import NarrativeNode
    from galdr.pkg.compiler import CompiledPackage
    from galdr.pkg.lang import Lang

__all__ = ["PackageRules", "Resolution", "TriggerPass"]


@contextmanager
def _whole(state: GameState) -> Iterator[None]:
    """Play a turn of an encounter whole, or leave the session as it was.

    A turn that breaks off halfway could stand on one combatant and wait for
    the player of another.
    """
    before = state.model_copy(deep=True)
    try:
        yield
    except Exception:
        for name in type(state).model_fields:
            setattr(state, name, getattr(before, name))
        state._rng = before._rng  # a stream's dice are the generator's, which is no field
        raise


@dataclass
class Resolution:
    """What an action decided.

    Attributes:
        dice: The action's check, when it has one.
        output: What the effects left besides state changes.
        node_id: The node the turn moves to; the current one when it stays.
        blocked: The node whose ``enter_when`` refused the turn, or empty.
    """

    dice: CheckResult | None
    node_id: str
    output: TurnOutput = field(default_factory=TurnOutput)
    blocked: str = ""


@dataclass
class TriggerPass:
    """What the triggers of one scene did after a turn.

    Attributes:
        steps: One resolution per trigger tried, in order. The last one names
            the node a trigger moved the session to, if one did; one whose
            target's entry refused names the target in ``blocked``.
        ran: The keys of the triggers whose effects ran.
        left: The key of a trigger that was due when no more could fire this
            turn, or empty.
    """

    steps: list[Resolution] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    left: str = ""


class PackageRules:
    """The turn mechanics of one compiled package.

    Args:
        compiled: The compiled package.
        lang: The language package the game is played in.
        scene_refs: The scene, as ``evening/scene``, of every node id.
    """

    def __init__(self, compiled: CompiledPackage, lang: Lang, scene_refs: dict[str, str]) -> None:
        self.book = RuleBook(compiled, lang)
        self.scene_refs = scene_refs
        self.node_ids = {ref: node_id for node_id, ref in scene_refs.items()}

    def start(self, state: GameState, group: Mapping[str, Character] | None = None) -> None:
        """Write the party and the declared start values into a new session.

        A package with player characters in ``party.yaml`` starts with them,
        in place of the engine's party of one. The ``on_session_start`` hook
        runs last, on the start scene; what it says is not said.

        Args:
            state: The new session.
            group: The characters of a group that has played before, by
                actor id. Each one that plays in this package comes as it
                was, with its scores, weights, hit points and items.
        """
        state.evening = self.evening(state)
        party = self.book.compiled.party
        if party is not None and party.pcs:
            state.party = party_actors(party, self.book.ruleset, state.pc().name)
        known = {actor: pc.model_copy(deep=True) for actor, pc in (group or {}).items()
                 if actor in state.party}
        if known:
            state.party = {**state.party, **known}
        self.book.store.start(state, known)
        hooks = self.book.compiled.state.hooks
        if hooks.on_session_start:
            self.context(state, state.current_node_id).apply(hooks.on_session_start, Frame(STATE))

    def evening(self, state: GameState) -> str:
        """The evening a session is on, by id; empty in a game without evenings.

        A save from before the evening was kept, or from before it was given
        another id, is on the one whose folder its scene lies in, else on the first.
        """
        ids = [evening.id for evening in self.book.compiled.game.evenings]
        folder = self.scene_refs[state.current_node_id].rpartition("/")[0]
        return next((one for one in (state.evening, folder) if one in ids), ids[0] if ids else "")

    def next_evening(self, state: GameState) -> Evening | None:
        """The evening that waits where a session stands: its scene has ended the one before it.

        None anywhere else, and where the last evening ends, since the story is over there.
        """
        if self.scene(state.current_node_id).end != OVER_FOR_NOW:
            return None
        return evening_after(self.book.compiled.game, self.evening(state))

    def begins_later(self, state: GameState) -> bool:
        """Whether the session is on an evening after the game's first."""
        return state.evening in [one.id for one in self.book.compiled.game.evenings[1:]]

    @cached_property
    def after_a_line(self) -> list[str]:
        """The keys of the triggers that only a player's turn can fire.

        They are not read as a later evening begins, when nobody has done
        anything: those that begin an encounter and, in a party of several,
        those that act on whoever spoke or lead to a scene whose
        ``on_enter`` does.
        """
        package = self.book.compiled
        several = len(self.book.store.actors) > 1

        def asks(ref: str) -> bool:
            """Whether coming to a scene, or to where its ``route`` leads, takes a speaker."""
            seen: list[str] = []
            while ref not in seen:
                seen.append(ref)
                scene = package.scenes[ref]
                if any(for_who_spoke(scene.on_enter)):
                    return True
                ref = scene.route.goto if scene.route is not None else ref
            return False

        def waits(trigger: Trigger) -> bool:
            effects = list(nested(trigger.do))
            if any(effect.start is not None for effect in effects):
                return True
            return several and (any(for_who_spoke(trigger.do)) or any(
                asks(effect.goto) for effect in effects if effect.goto is not None))

        return [trigger_key(package.game.id, ref, trigger.id)
                for ref, scene in package.scenes.items()
                for trigger in scene.triggers or () if waits(trigger)]

    def after_turn(self, state: GameState, node_id: str, seat: str = "") -> TurnOutput:
        """Run the ``after_turn`` hook on the scene a turn ended in, for the seat that took it."""
        ctx = self.context(state, node_id, speaker=self.speaker(seat))
        ctx.apply(self.book.compiled.state.hooks.after_turn, Frame(STATE))
        return ctx.output

    def triggers(self, state: GameState, node_id: str, fired: list[str],
                 budget: int, seat: str = "") -> TriggerPass:
        """Fire a scene's triggers after a turn, in order, until one moves the session.

        A trigger whose target cannot be entered moves no one, and the
        triggers after it are still read. None fires while an encounter is
        played, so one that begins an encounter is the last of its turn.

        Args:
            state: The session; it is changed in place.
            node_id: The node the turn ended in.
            fired: The keys of the triggers tried earlier in this turn; the
                ones tried here are added, so none fires twice in a turn.
            budget: The most triggers that may still fire this turn; one
                that is blocked before its effects run is not counted.
            seat: Who took the turn; the triggers' effects act on that
                player character when they name no other.

        Returns:
            What the triggers did.
        """
        package = self.book.compiled.game.id
        scene_ref = self.scene_refs[node_id]
        done = TriggerPass()
        while state.mode is None:
            ctx = self.context(state, node_id, speaker=self.speaker(seat))
            trigger = due(self.scene(node_id).triggers, [*state.fired_triggers, *fired],
                          package, scene_ref, lambda t, c=ctx: self.fires(c, t))
            if trigger is None:
                return done
            key = trigger_key(package, scene_ref, trigger.id)
            if len(done.ran) >= budget:
                done.left = key
                return done
            fired.append(key)
            target = self._top_goto(trigger.do)
            if target is not None and target != node_id \
                    and not self.can_enter(state, target, seat):
                done.steps.append(Resolution(dice=None, node_id=node_id, output=ctx.output,
                                             blocked=target))
                continue
            if trigger.once:  # used up when it runs, not while its way is closed
                state.fired_triggers.append(key)
            done.ran.append(key)
            self._run(trigger.do, ctx, Frame(STATE))
            if state.mode is not None:
                state.mode.fired = list(fired)
            target = self.node_ids[ctx.output.goto] if ctx.output.goto is not None else node_id
            if target != node_id and not self.can_enter(state, target, seat):
                done.steps.append(Resolution(dice=None, node_id=node_id, output=ctx.output,
                                             blocked=target))
                continue
            done.steps.append(Resolution(dice=None, node_id=target, output=ctx.output))
            if target != node_id:
                return done
        return done

    def fires(self, ctx: LiveContext, trigger: Trigger) -> bool:
        """Whether a trigger that is still to be tried runs where the session stands."""
        return ctx.holds(trigger.when, Frame(STATE))

    def _run(self, effects: list[Effect], ctx: LiveContext, frame: Frame) -> None:
        """Run effects, and then begin the encounter they started."""
        ctx.apply(effects, frame)
        if ctx.output.start is not None:
            self._begin(ctx, ctx.output.start)

    def _begin(self, ctx: LiveContext, encounter_id: str) -> None:
        """Begin an encounter and play it until it waits for a player or ends."""
        with _whole(ctx.state):
            runner.begin(ctx, encounter_id)

    def context(self, state: GameState, node_id: str, *, speaker: str | None = None,
                line: str = "", addressee: str | None = None) -> LiveContext:
        """A rules context for a session standing on a node."""
        return LiveContext(self.book, state, self.scene_refs[node_id], run,
                           speaker=speaker, line=line, addressee=addressee)

    def speaker(self, seat: str) -> str | None:
        """The player character who spoke from a seat.

        The character the seat names (``named``); with no such seat, the
        party's only character; otherwise none.
        """
        actors = self.book.store.actors
        return self.named(seat) or (actors[0] if len(actors) == 1 else None)

    def named(self, seat: str) -> str | None:
        """The player character whose id, name or spoken alias a seat is, or None."""
        if seat in self.book.store.actors:
            return seat
        party = self.book.compiled.party
        if seat and party is not None:
            said = normalize_phrase(seat)
            for actor, pc in party.pcs.items():
                if said in {normalize_phrase(name) for name in (pc.name, *pc.spoken_aliases)}:
                    return actor
        return None

    def others(self, node_id: str, actor: str) -> list[str]:
        """The names a player can call on somebody by who does not answer on a node.

        The other player characters, and the cast members who cannot be talked to here.
        """
        compiled, present = self.book.compiled, self.addressees(node_id)
        party = compiled.party.pcs if compiled.party is not None else {}
        return [name for one in (
            *(pc for ident, pc in party.items() if ident != actor),
            *(member for ident, member in compiled.cast.members.items() if ident not in present),
        ) for name in (one.name, *one.spoken_aliases)]

    def addressees(self, node_id: str) -> dict[str, list[str]]:
        """The cast members a player can talk to on a node, each with its spoken names.

        Every member present but the first, who speaks the narration.
        """
        cast = self.book.compiled.cast
        return {member: [cast.members[member].name, *cast.members[member].spoken_aliases]
                for member in self.scene(node_id).present[1:]}

    def scene(self, node_id: str) -> SceneFile:
        """The scene of a node."""
        return self.book.compiled.scenes[self.scene_refs[node_id]]

    def available(self, state: GameState, node: NarrativeNode, seat: str = "",
                  addressee: str | None = None) -> list[NodeAction]:
        """The node's actions whose ``available_when`` holds, in the scene's order.

        In an encounter it is the mode's menu, for the player whose turn it is.

        Args:
            state: The session.
            node: The node it stands on.
            seat: Who would act.
            addressee: The cast member the seat talks to, by id.
        """
        ctx = self.context(state, node.id, speaker=self.speaker(seat), addressee=addressee)
        if state.mode is not None:
            if ctx.speaker != state.mode.seat:
                return []
            return [runner.worded(ctx, choice) for choice in runner.menu(ctx)]
        offered = {
            action.id for action in self.scene(node.id).actions
            if ctx.holds(action.available_when, Frame(ACTION))
        }
        return [self.worded(ctx, action) for action in node.actions if action.id in offered]

    def worded(self, ctx: LiveContext, action: NodeAction) -> NodeAction:
        """A scene's action with the holes in its label, narration and examples filled."""
        texts = (action.label, action.description, *action.examples)
        if not any("{{" in text for text in texts):
            return action
        label, description, *examples = (ctx.filled(text, Frame(ACTION)) for text in texts)
        return action.model_copy(update={
            "label": label, "description": description, "examples": examples})

    def opening(self, state: GameState, node_id: str, text: str) -> str:
        """One segment of a scene's written opening as the session makes it; it may be empty."""
        return self.context(state, node_id).filled(text, Frame(STATE), spoken=True)

    def barred(self, state: GameState, node_id: str, seat: str = "") -> dict[str, tuple[
            NodeAction, str]]:
        """What the player whose turn it is could choose in an encounter if it were possible now.

        Args:
            state: The session.
            node_id: The node it stands on.
            seat: Who would act.

        Returns:
            The actions that are not on offer, by id, each with the line that
            says why; none outside an encounter.
        """
        if state.mode is None or self.speaker(seat) != state.mode.seat:
            return {}
        ctx, lang = self.context(state, node_id, speaker=state.mode.seat), self.book.lang
        return {choice.id: (runner.worded(ctx, choice), lang.text(
                    "engine_lines.illegal", reason=lang.reason(choice.reason)))
                for choice in runner.barred(ctx)}

    def closer(self, state: GameState, node_id: str, action_id: str) -> str:
        """The name of the zone to go to first for what is not possible from here, or nothing."""
        assert state.mode is not None
        zone = runner.closer(self.context(state, node_id, speaker=state.mode.seat), action_id)
        return self.book.zones(state.mode.id)[zone].name if zone else ""

    def patience(self, state: GameState) -> Patience | None:
        """How long the encounter waits for a player who gets nowhere with their turn."""
        return self.book.encounter(state.mode.id).patience if state.mode is not None else None

    def giving_up(self, state: GameState, node_id: str) -> str:
        """What the player whose turn it is can choose to give the turn up, by its id."""
        assert state.mode is not None
        return runner.giving_up(self.context(state, node_id, speaker=state.mode.seat))

    def stand_in(self, state: GameState, node_id: str) -> str:
        """What the one an encounter waits for does by its own tactics table, by the action's id.

        For a player character whose player has gone since the encounter began
        to wait for it.
        """
        assert state.mode is not None
        actor = state.mode.seat
        ctx = self.context(state.model_copy(deep=True), node_id, speaker=actor)
        return runner.ByTable(self.book.stand_ins[actor]).choice(ctx).id

    def orders(self, state: GameState, node_id: str, seat: str = "") -> dict[str, NodeAction]:
        """The standing orders the player whose turn it is can give, by id.

        Each is labelled with what the player hears of it. They are not on
        the menu.
        """
        if state.mode is None or self.speaker(seat) != state.mode.seat:
            return {}
        ctx = self.context(state, node_id, speaker=state.mode.seat)
        return {one.id: NodeAction(id=one.id, label=as_sentence(standing_orders.words(ctx, one)))
                for one in standing_orders.offered(ctx)}

    def give_order(self, state: GameState, node_id: str, order_id: str, seat: str = "") -> str:
        """Keep the standing order of the player whose turn it is, in place of the one it had.

        Args:
            state: The session.
            node_id: The node it stands on.
            order_id: What the player asked for, as ``orders`` has it.
            seat: Who asked.

        Returns:
            What the player hears; empty for what is no order they can give.
        """
        if state.mode is None or self.speaker(seat) != state.mode.seat:
            return ""
        ctx = self.context(state, node_id, speaker=state.mode.seat)
        found = next((one for one in standing_orders.offered(ctx) if one.id == order_id), None)
        if found is None:
            return ""
        state.mode.combatants[state.mode.seat].order = found.order
        return as_sentence(standing_orders.words(ctx, found))

    def spoken(self, state: GameState, node_id: str, seat: str = "") -> Fight | None:
        """The encounter as the player whose turn it is can speak of it; None for anyone else."""
        if state.mode is None or self.speaker(seat) != state.mode.seat:
            return None
        return runner.spoken(self.context(state, node_id, speaker=state.mode.seat))

    def spoken_names(self, state: GameState, node_id: str) -> list[str]:
        """Every name a player can say on a node, with its other spoken names.

        The player characters, the cast members present, the rooms and the
        items; in an encounter everyone in it, its zones and the items.
        """
        if state.mode is not None:
            fight = self.spoken(state, node_id, state.mode.seat)
            return [name for thing in fight.things for name in thing.names] if fight else []
        compiled = self.book.compiled
        party = compiled.party.pcs.values() if compiled.party is not None else ()
        spoken = [(one.name, *one.spoken_aliases)
                  for one in (*party, *compiled.game.rooms.values(), *self.book.items.values())]
        return [name for names in (*spoken, *self.addressees(node_id).values()) for name in names]

    def walk(self, state: GameState, node_id: str, line: str,
             offered: Collection[str] = ()) -> tuple[bool, str | None]:
        """Whether a line walks the group, and the node it walks to (decision 38).

        A line that is one of ``meta.back`` leads to the room the group came
        from, when it is among the scene's exits. A line that says the group
        goes (``galdr.story.walk``) and names a room leads to that room, when
        it is among the exits. A room's name in any other line walks no one,
        and neither does the name of the room the group stands in. A room
        that is not among the exits can still be reached by an action: when
        one on offer leads to a scene there, or has the room in its label,
        the line is no walk, and the matcher and the action's check decide. Nobody walks out of an
        encounter. No model is asked here.

        Of several rooms the line names, the first one after the words for
        going counts.

        Args:
            state: The session.
            node_id: The node it stands on.
            line: The player's line.
            offered: The ids of the actions the player can take now.

        Returns:
            Whether the line is a walk, and the node it reaches; None for a
            walk to a room that is not among the exits.
        """
        scene = self.scene(node_id)
        if not scene.exits or state.mode is not None:
            return False, None
        lang = self.book.lang
        if lang.is_phrase(line, "meta.back"):
            room = state.previous_room
            return True, self.node_ids[scene.exits[room]] if room in scene.exits else None
        cast = [name for names in self.addressees(node_id).values() for name in names]
        where = group_goes(line, lang, cast)
        if not where:
            return False, None
        rooms = self.book.compiled.game.rooms
        # What stands after the words for going counts before the rest of the line.
        said = f" {where}  {normalize_phrase(line)} "
        found = {room: min((at for name in (spec.name, *spec.spoken_aliases)
                            if (at := said.find(f" {normalize_phrase(name)} ")) >= 0), default=-1)
                 for room, spec in rooms.items()}
        named = sorted((room for room, at in found.items() if at >= 0), key=found.__getitem__)
        room = next((room for room in named if room in scene.exits), None)
        if room is not None:
            return True, self.node_ids[scene.exits[room]]
        beyond = {room for room in named if room != scene.location}
        led = any(self._rooms_led_to(action) & beyond
                  or any(f" {normalize_phrase(rooms[room].name)} "
                         in f" {normalize_phrase(action.label)} " for room in beyond)
                  for action in scene.actions if action.id in offered)
        return bool(beyond) and not led, None

    def ways_out(self, node_id: str) -> set[str]:
        """The nodes the group can walk to from a node, whatever their entry conditions say."""
        return {self.node_ids[ref] for ref in self.scene(node_id).exits.values()}

    def rooms_near(self, state: GameState, node_id: str, seat: str = "") -> dict[str, Room]:
        """The rooms the group can walk to now, by the node each one leads to; none in an encounter."""
        if state.mode is not None:
            return {}
        rooms = self.book.compiled.game.rooms
        near = {self.node_ids[ref]: rooms[room] for room, ref in self.scene(node_id).exits.items()}
        return {node: room for node, room in near.items() if self.can_enter(state, node, seat)}

    def _rooms_led_to(self, action: Action) -> set[str]:
        """The rooms an action can take the group to, whatever its check gives."""
        listed = [action.do, *action.outcomes.values()]
        scenes = [effect.goto for effects in listed for effect in nested(effects)]
        rooms: set[str] = set()
        for ref in scenes:
            passed: set[str] = set()
            while ref is not None and ref not in passed:  # on through the routes
                passed.add(ref)
                scene = self.book.compiled.scenes[ref]
                if scene.location is not None:
                    rooms.add(scene.location)
                ref = scene.route.goto if scene.route is not None else None
        return rooms

    def asks(self, state: GameState, node_id: str, action_id: str) -> tuple[bool, list[str]]:
        """Whether an action asks for a yes, and the cast members it must be said to."""
        if state.mode is not None:
            return False, []
        action = self._action(node_id, action_id)
        return action.confirm, list(action.addressees)

    def matches_any(self, state: GameState, node_id: str, action_id: str) -> bool:
        """True when an action of a node's scene has ``match: any``; one in a mode never has."""
        return state.mode is None and any(
            action.id == action_id and action.match == "any"
            for action in self.scene(node_id).actions)

    def renderings(self, state: GameState, node_id: str, seat: str = "") -> list[str]:
        """What the narrator may be told about the state, for a session on a node.

        A flag is said only through its narrator text, never by its key, and
        a counter through the first band whose ``when`` holds (MODELL-17).
        Their holes are filled from the session, and a text that comes out
        empty is left out.
        The composer reads these from step 7.4. In an encounter with zones
        they also say who stands where, so that the narrator lets nobody
        reach across.

        Args:
            state: The session.
            node_id: The node it stands on.
            seat: Who took the turn, whose ability weights a band may read.

        Returns:
            The texts, in declaration order.
        """
        ctx = self.context(state, node_id, speaker=self.speaker(seat))
        told = self.book.store.renderings(state, lambda when: ctx.holds(when, Frame(STATE)))
        filled = (ctx.filled(text, Frame(STATE)) for text in told)
        return [*(text for text in filled if text), *self._standing(ctx)]

    def shapes(self, state: GameState, node_id: str) -> dict[str, str]:
        """How each player character in the encounter is, in words and never in numbers.

        How hurt they are, unless they are down and a condition says so, then
        the conditions they have and the words for the game's own numbers.
        """
        ctx, lang = self.context(state, node_id), self.book.lang
        bands, shapes = lang.pack.enum_words.get("hp_band", {}), {}
        for actor in state.mode.combatants if state.mode is not None else ():
            if actor not in state.party:
                continue
            hurt = str(ctx.field("actor", actor, "hp_band"))
            held = [lang.pack.conditions.get(one.id, one.id) for one in held_by(state, actor)]
            counted = [word for name, spec in self.book.ruleset.numbers.items()
                       if (word := spec.word(ctx.number(actor, name)))]
            said = held if held and state.party[actor].hp <= 0 else [bands.get(hurt, hurt), *held]
            shapes[actor] = lang.words.join(list(dict.fromkeys([*said, *counted])), lang.words.and_)
        return shapes

    def _standing(self, ctx: LiveContext) -> Iterator[str]:
        """Who is in each zone of the encounter being played, a line for each with anyone.

        Someone without a player is named with their conditions, such as dead,
        or the narrator would have them on their feet. Those of the player
        characters stand among the lines on the party.
        """
        fight, lang = ctx.state.mode, self.book.lang
        if fight is None:
            return
        for ident, zone in self.book.zones(fight.id).items():
            there = []
            for one, combatant in fight.combatants.items():
                if combatant.zone != ident:
                    continue
                name = str(ctx.field("actor", one, "name"))
                words = [lang.pack.conditions.get(held.id, held.id)
                         for held in held_by(ctx.state, one)] if one not in ctx.state.party else []
                there.append(lang.text("prompt.encounter.with_conditions", name=name,
                                       conditions=", ".join(words)) if words else name)
            if there:
                yield lang.text("prompt.encounter.standing", zone=zone.name,
                                names=lang.pack.list_join.sep.join(there))

    def can_enter(self, state: GameState, node_id: str, seat: str = "") -> bool:
        """Whether a node's scene lets the session in, on a turn a seat took."""
        ctx = self.context(state, node_id, speaker=self.speaker(seat))
        return ctx.holds(self.scene(node_id).enter_when, Frame(STATE))

    def enter(self, state: GameState, node_id: str, seat: str = "") -> TurnOutput:
        """Run a scene's ``on_enter``; the session already stands on it.

        The seat that took the turn is the speaker the effects act on; the
        start signal has none.
        """
        following = self.next_evening(state)
        state.next_evening = following.id if following is not None else ""
        room = self.scene(node_id).location
        if room is not None:
            if state.room is not None and state.room != room:
                state.previous_room = state.room
            state.room = room
        ctx = self.context(state, node_id, speaker=self.speaker(seat))
        ctx.apply(self.book.compiled.state.hooks.on_scene_enter, Frame(STATE))
        ctx.apply(self.scene(node_id).on_enter, Frame(STATE))
        return ctx.output

    def resolve(self, state: GameState, node_id: str, action_id: str, *, line: str,
                seat: str, addressee: str | None = None, desk: Desk | None = None) -> Resolution:
        """Resolve an action the player took.

        Args:
            state: The session; it is changed in place.
            node_id: The node the turn starts in.
            action_id: The action taken.
            line: The words that triggered it, as heard; empty for a choice
                without words.
            seat: Who spoke.
            addressee: The cast member the line talks to, if any (decision 32).
            desk: What the announcer knows of the action, for its read-back.

        Returns:
            The check, what the effects left and where the turn goes.

        Raises:
            Waits: A roll waits for its player; the session is as it was.
        """
        ctx = self.context(state, node_id, speaker=self.speaker(seat), line=line,
                           addressee=addressee)
        ctx.desk = desk
        waits = desk is not None and (desk.confirm != "none" or bool(desk.physical))
        if desk is not None:
            desk.again()
        try:
            with _whole(state) if waits or state.mode is not None else nullcontext():
                return self._resolved(ctx, node_id, action_id, seat)
        except Waits:
            assert desk is not None
            self.book.dice(state, self.book.compiled.game.dice).take_back(desk.drawn)
            raise

    def _resolved(self, ctx: LiveContext, node_id: str, action_id: str, seat: str) -> Resolution:
        """The body of ``resolve``, on the turn's context."""
        state = ctx.state
        if state.mode is not None:
            dice = runner.act(ctx, action_id)
            return self._arrive(state, node_id, seat, ctx, dice)
        action = self._action(node_id, action_id)
        dice = None
        listed = action.do
        frame = Frame(ACTION)
        check = action.check
        if check is not None:
            dice = ctx.check(check, frame)
            ctx.odds_permille, ctx.band = dice.odds_permille, dice.band
            listed = outcome_effects(action.outcomes, dice.tier, dice.success)
            frame = Frame(OUTCOME)
        target = self._top_goto(listed)
        if target is not None and target != node_id and not self.can_enter(state, target, seat):
            return Resolution(dice=dice, node_id=node_id, output=ctx.output, blocked=target)
        self._run(listed, ctx, frame)
        return self._arrive(state, node_id, seat, ctx, dice)

    def _arrive(self, state: GameState, node_id: str, seat: str, ctx: LiveContext,
                dice: CheckResult | None) -> Resolution:
        """Where the turn goes once its effects have run, if that scene lets the session in."""
        target = self.node_ids[ctx.output.goto] if ctx.output.goto is not None else node_id
        if target != node_id and not self.can_enter(state, target, seat):
            return Resolution(dice=dice, node_id=node_id, output=ctx.output, blocked=target)
        return Resolution(dice=dice, node_id=target, output=ctx.output)

    def _action(self, node_id: str, action_id: str) -> Action:
        for action in self.scene(node_id).actions:
            if action.id == action_id:
                return action
        raise KeyError(f"the scene {self.scene_refs[node_id]} has no action {action_id}")

    def _top_goto(self, effects: list[Effect]) -> str | None:
        """The node the last ``goto`` at the top of a list names, or None."""
        target = None
        for effect in effects:
            if effect_name(effect) == "goto":
                assert effect.goto is not None
                target = self.node_ids[effect.goto]
        return target
