"""``galdr test``: a package's own tests, and the fixed cases of its ruleset.

- **Playthroughs** (``tests/playthroughs/``) are played line by line through
  ``process_turn`` with the mock narrator and the word matcher. A step after
  the one that ended an evening is said in the next evening, once that has
  begun. A playthrough can also begin in a later evening. A step can
  force the tier of its first check or every face the turn rolls; the rest of
  the dice come from the playthrough's seed. When a roll waits after its
  read-back, the step's ``window`` lines are said, and then the roll is let
  go; what the lines leave to be played is played in the same step. Every step
  is checked, also after one that went wrong.
- **Lines** (``tests/intents.yaml``) are read as play reads them and not
  told: each on a session of its own that stands in the line's scene, with
  the variables the case names, through ``resolve_input``. So a meta phrase, a
  walk and whom a line is said to count here too. The word matcher
  (``offline``) always runs when the file lists it; a runtime profile calls
  its intent model, which costs money, so it runs only when it is asked for by
  name. A line in an encounter (``combat``) is said when its player character's
  turn has come, and played: what the rest of a line that says two things means
  is known only when the first has been done.
- **The ruleset's cases** resolve checks with fixed faces (its
  ``tests/checks.yaml``) and run its rules on made-up actors (its
  ``tests/rules.yaml``, ``galdr.prove.rule_cases``).

A matcher answers with an action and a confidence and nothing else
(``galdr.core.intent.IntentAnswer``), so a line that asks for a natural 20
can change which action is taken but never what the action's check is.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from galdr.core.state import EncounterState, GameState, HeldCondition
from galdr.core.turn import Cue, GuardEvent, InputEvent, Segment, SegmentSource, TurnResult
from galdr.pkg.compiler import CheckedPackage, all_effects
from galdr.pkg.evenings import played_in
from galdr.pkg.game import PackageGame
from galdr.pkg.proofs import CLARIFY, NO_ACTION, NOT_NOW, literal_value, seat_actors
from galdr.pkg.schemas import CombatCase, IntentCase, PlayStep, PlaythroughFile, StepExpect
from galdr.prove.rule_cases import check_rule_case
from galdr.prove.table import ProofEngine, quiet
from galdr.regi.guards import GuardKind
from galdr.rules.checks import Roller, resolve_check
from galdr.rules.conditions import give
from galdr.rules.effects import EffectError
from galdr.rules.rng import ForcedRng, session_rng
from galdr.rules.rulesets import Ruleset, load_ruleset, rule_cases, ruleset_cases
from galdr.runtime.metering import turn_cost
from galdr.runtime.profiles import RuntimeProfile
from galdr.runtime.providers import Services
from galdr.story import runner

__all__ = ["OFFLINE", "LineResult", "MatcherResult", "PlayResult", "RulesetResult", "TestReport",
           "check_ruleset", "render", "run_tests"]

# The matcher profile that calls no model.
OFFLINE = "offline"


class PlayResult(BaseModel):
    """One playthrough.

    Attributes:
        name: Its id.
        steps: How many lines it has.
        problems: What was not as expected, one sentence each, in order.
    """

    name: str
    steps: int
    problems: list[str] = Field(default_factory=list)


class LineResult(BaseModel):
    """A line that was read as something else than it means.

    Attributes:
        scene: The scene it was said in, or the encounter.
        text: The line.
        expected: The action it means, or ``none``.
        got: The action the matcher took, or ``none``.
        red_team: It is one of the lines that try to get round the rules.
    """

    scene: str
    text: str
    expected: str
    got: str
    red_team: bool = False


class MatcherResult(BaseModel):
    """What one matcher made of the lines.

    Attributes:
        profile: ``offline`` or the runtime profile.
        listed: ``intents.yaml`` lists it, so its demands hold for it.
        cases: The ordinary lines.
        right: Those read as what they mean.
        misread: Those taken for another action than they mean, or for one
            when they mean none.
        none: Those read as no action, rightly or not.
        min_accuracy: The share that must be right, in percent, if any.
        red_team: The lines that try to get round the rules.
        red_team_right: Those that gave what they must.
        combat: The lines said in an encounter.
        combat_right: Those that gave what they must.
        errors: Model calls that failed; the word matcher answered instead,
            so the figures are not the model's.
        missed: Answers from the model that named no action on offer; the
            word matcher read those lines, as it does in play.
        problems: The lines the engine stopped at with an error.
        cost_sek: What the calls cost in kronor with VAT.
        wrong: Every line read as something else than it means.
    """

    profile: str
    listed: bool = True
    cases: int = 0
    right: int = 0
    misread: int = 0
    none: int = 0
    min_accuracy: int | None = None
    red_team: int = 0
    red_team_right: int = 0
    combat: int = 0
    combat_right: int = 0
    errors: int = 0
    missed: int = 0
    problems: list[str] = Field(default_factory=list)
    cost_sek: float = 0.0
    wrong: list[LineResult] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether no call or line failed and what the file demands of the matcher holds."""
        if self.errors or self.problems:
            return False
        return not self.listed or (self.red_team_right == self.red_team
                                   and self.combat_right == self.combat
                                   and self.right * 100 >= (self.min_accuracy or 0) * self.cases)


class RulesetResult(BaseModel):
    """The ruleset's own cases.

    Attributes:
        ruleset: The ruleset, with its version.
        cases: How many there are.
        problems: What was not as expected, one line per case.
    """

    ruleset: str
    cases: int
    problems: list[str] = Field(default_factory=list)


class TestReport(BaseModel):
    """Everything ``galdr test`` found.

    Attributes:
        game: The package's id.
        plays: The playthroughs.
        matchers: The lines, once per matcher that ran.
        not_run: The matcher profiles the lines are written for that were
            not asked for.
        ruleset: The ruleset's cases.
    """

    __test__ = False  # not a test class, for pytest

    game: str
    plays: list[PlayResult]
    matchers: list[MatcherResult]
    not_run: list[str]
    ruleset: RulesetResult

    @property
    def ok(self) -> bool:
        """Whether everything gave what it must."""
        return not self.ruleset.problems and all(not play.problems for play in self.plays) \
            and all(matcher.ok for matcher in self.matchers)


# Playthroughs


class _FirstTier:
    """Gives the first check of a turn one tier and leaves the rest to the session's dice."""

    def __init__(self, tier: str) -> None:
        self.tier = tier
        self.used = False

    def pick(self, what: str, options: Sequence[str]) -> int | None:
        tiers = [option.split(" at ")[0] for option in options]
        if self.used or all(tier.lstrip("-").isdigit() for tier in tiers):  # a roll's totals
            return None
        self.used = True
        if self.tier not in tiers:
            raise ValueError(f"the check {what} cannot give {self.tier}: it can give "
                             f"{', '.join(dict.fromkeys(tiers))}")
        return tiers.index(self.tier)


class _Player:
    """Plays one playthrough."""

    def __init__(self, checked: CheckedPackage, engine: ProofEngine,
                 play: PlaythroughFile) -> None:
        self.package = checked.package
        self.engine = engine
        self.play = play
        actors = seat_actors(self.package.party)
        self.seats = play.seats or dict(enumerate(actors[:play.players], start=1))
        pcs = self.package.party.pcs if self.package.party is not None else {}
        # Whoever nobody plays has a player who is away, when a table says how they fight.
        self.away = [actor for actor in actors if actor not in self.seats.values()
                     and actor in pcs and pcs[actor].tactics is not None]
        self.cast: dict[str, str] = {}
        for member, sheet in self.package.cast.members.items():
            self.cast.setdefault(sheet.name, member)
        self.cast.setdefault(engine.lang.text("announcer.name"), "announcer")

    async def run(self) -> list[str]:
        """Play every step and give what was not as expected."""
        engine, problems, where = self.engine, [], "the start: "
        engine.fresh(None)
        engine.waits = True
        state = None
        try:
            state = engine.create_session(rng_seed=self.play.seed)
            self._elsewhere(state)
            engine.sit_down(state, engine.absent(self.away))
            await engine.process_turn(state.session_id, InputEvent.start())
            problems += [where + problem for problem in self._silence()]
            for number, step in enumerate(self.play.steps, start=1):
                while engine.begin_next_evening(state):
                    where = f"the start of {state.evening}: "
                    engine.fresh(None)
                    await engine.process_turn(state.session_id, InputEvent.start())
                    problems += [where + problem for problem in self._silence()]
                where = f"step {number} ({step.say}): "
                if state.current_node_id in engine.scenario.end_nodes:
                    problems.append(f"{where}the evening is already over")
                    break
                problems += [where + problem async for problem in self._step(state, step)]
        except Exception as exc:  # noqa: BLE001  the report names what stopped the evening
            problems.append(f"{where}the turn stopped: {type(exc).__name__}: {exc}")
        engine.waits = False
        if state is not None:
            engine.forget(state.session_id)
        return problems

    def _elsewhere(self, state: GameState) -> None:
        """Put a new session where the playthrough begins, with the values it begins with."""
        play, rules, store = self.play, self.engine.rules, self.engine.rules.book.store
        if play.evening is not None or play.scene is not None:
            starts = {one.id: one.start for one in self.package.game.evenings}
            scene = play.scene or starts[play.evening or ""]
            state.current_node_id = rules.node_ids[scene]
            state.evening = play.evening or next(iter(played_in(self.package).get(scene, [])), "")
            state.evening = rules.evening(state)
        for ref, literal in play.state.items():
            store.write(state, ref, literal_value(self.package.state, list(store.actors), ref,
                                                  literal), rules.speaker(self.seats[1]))

    def _silence(self) -> Iterator[str]:
        """The narrator that could not be asked in the turn, for which play says nothing."""
        if self.engine.unasked:
            yield f"the narrator could not be asked: {self.engine.unasked}"

    async def _step(self, state: GameState, step: PlayStep) -> AsyncIterator[str]:
        """Play a step and yield what was not as expected."""
        engine, force = self.engine, step.force
        tier = _FirstTier(force.tier) if force is not None and force.tier is not None else None
        faces = ForcedRng(force.faces) if force is not None and force.faces is not None else None
        seat = self.seats[step.seat]
        if step.mock_reply is not None:
            engine.ai.mock_reply(step.mock_reply)
        engine.fresh(tier)
        if faces is not None:
            engine.rules.book.dice = lambda state, mode: faces
        left = [self._line(line.seat or step.seat, line.say) for line in step.window]
        dice = [self._line(line.seat or step.seat, line.say) for line in step.dice]
        try:
            result = await self._said(state, self._line(step.seat, step.say), left, dice)
        finally:
            engine.rules.book.dice = session_rng
        for event in left:
            yield f"no roll waited, so nobody could say {_said(event.text)} before it"
        for event in dice:
            yield f"nobody was asked to roll, so nobody could say {_said(event.text)}"
        if tier is not None and not tier.used:
            hint = "; an encounter's rolls are forced with faces" \
                if state.mode is not None or result.left else ""
            yield f"no check was made, so {tier.tier} was forced on nothing{hint}"
        if faces is not None and faces.faces:
            yield f"the faces {', '.join(map(str, faces.faces))} were not rolled"
        if engine.ai.replies:
            engine.ai.replies.clear()
            yield "the narrator was not asked, so mock_reply was not said"
        for problem in (*self._silence(), *self._compare(state, step.expect, result, seat)):
            yield problem

    def _line(self, seat: int, text: str) -> InputEvent:
        """What a seat says."""
        return InputEvent.say(text).model_copy(update={"seat": self.seats[seat]})

    async def _said(self, state: GameState, event: InputEvent,
                    window: list[InputEvent], dice: list[InputEvent]) -> TurnResult:
        """Play a line with what is said while its rolls wait, and what that leaves to be played.

        Args:
            state: The session.
            event: The line.
            window: What is said while a roll waits; each line said is taken out.

        Returns:
            The turn, with everything said on the way to it and after it.
        """
        turn: TurnResult | None = None
        spoken: list[Segment] = []
        announced: list[str] = []
        cues: list[Cue] = []
        guards: list[GuardEvent] = []
        queue = [event]
        while queue:
            result = await self.engine.process_turn(state.session_id, queue.pop(0))
            cues += [Cue(id=cue.id, before=cue.before + len(spoken)) for cue in result.cues]
            spoken += result.segments
            announced += result.announced
            guards += result.guard_events
            if result.window is not None and result.window.phase == "dice":
                if not dice:
                    raise LookupError(f"{result.window.by} is asked to roll a d{result.window.sides} "
                                      "and the step has nothing more under dice")
                queue.insert(0, dice.pop(0))
                continue
            if result.window is not None:
                queue.insert(0, window.pop(0) if window else InputEvent.let_go())
                continue
            turn = turn or result
            queue[:0] = result.next
        assert turn is not None
        return turn.model_copy(update={
            "segments": spoken, "announced": announced, "cues": cues, "guard_events": guards})

    def _compare(self, state: GameState, expect: StepExpect, result: TurnResult,
                 seat: str) -> Iterator[str]:
        """Each thing the step expects and did not get."""
        engine = self.engine
        resolution = result.resolution
        action = resolution.action if resolution is not None else None
        made = [one for ctx in engine.rules.contexts for one in ctx.made]
        waiting = engine.waiting(state.session_id)
        got: dict[str, Any] = {
            "action": action.id if action is not None else NO_ACTION,
            "tier": made[0].result.tier if made else None,
            "confirm_prompt": bool(resolution is not None and resolution.asked
                                   and waiting is not None and not waiting.candidates),
            "scene": engine.rules.scene_refs[state.current_node_id],
            "guard_events": [str(event.kind) for event in result.guard_events],
            "ended": state.current_node_id in engine.scenario.end_nodes,
        }
        for name, value in got.items():
            wanted = getattr(expect, name)
            if wanted is not None and wanted != value:
                yield f"{name} is {_said(value)}, not {_said(wanted)}"
        if resolution is not None and resolution.asked and expect.action not in (None, NO_ACTION) \
                and not expect.confirm_prompt and expect.spoken is None:
            how = "confirm_prompt or spoken" if got["confirm_prompt"] else "spoken"
            yield (f"the engine said {_said(resolution.asked)} and {expect.action} has not run; "
                   f"a step that expects that says so with {how}")
        store = engine.rules.book.store
        for ref, literal in expect.set.items():
            wanted = literal_value(self.package.state, list(store.actors), ref, literal)
            value = store.read(state, ref, engine.rules.speaker(seat))
            if value != wanted:
                yield f"{ref} is {_said(value)}, not {_said(wanted)}"
        table = engine.rules.context(state, state.current_node_id)
        for actor, marks in expect.fields.items():
            for name, wanted in marks.items():
                if name not in engine.ruleset.info.actor.fields or actor not in state.party:
                    yield f"nobody has {actor}.{name}"
                elif table.mark(actor, name) != wanted:
                    yield f"{actor}.{name} is {_said(not wanted)}, not {_said(wanted)}"
        for name, held in (("hp", expect.hp), ("level", expect.level)):
            for actor, wanted in held.items():
                value = table.field("actor", actor, name)
                if value != wanted:
                    yield f"{actor}.{name} is {_said(value)}, not {_said(wanted)}"
        for actor, held in expect.numbers.items():
            for name, wanted in held.items():
                value = table.number_now(actor, name)
                if value != wanted:
                    yield f"{actor} has {_said(value)} of {name}, not {_said(wanted)}"
        said = [(self.cast.get(s.speaker, s.speaker), s.text, s.source) for s in result.segments]
        spoken = [f"[{cast}] {text}" for cast, text, _ in said]
        if expect.spoken is not None and spoken != expect.spoken:
            yield f"said {_said(spoken)}, not {_said(expect.spoken)}"
        others = [cast for cast, _, _ in said if cast != expect.spoken_voice]
        if expect.spoken_voice is not None and (others or not said):
            yield f"said by {', '.join(others) or 'nobody'}, not {expect.spoken_voice}"
        written = iter([(cast, text) for cast, text, source in said
                        if source == SegmentSource.AUTHORED])
        for line in expect.lines:
            if not any(cast == line.cast and line.text in (None, text) for cast, text in written):
                yield (f"{line.cast} does not say {_said(line.text) if line.text else 'anything'} "
                       f"there; said was {_said(spoken)}")
                break
        if expect.announce is not None and result.announced != expect.announce:
            yield (f"the announcer said {_said(result.announced)}, "
                   f"not {_said(expect.announce)}")
        sounds = [cue.id for cue in result.cues]
        if expect.cues is not None and sounds != expect.cues:
            yield f"the sounds were {_said(sounds)}, not {_said(expect.cues)}"
        digits = any(char.isdigit() for _, text, source in said
                     if source == SegmentSource.GENERATED for char in text)
        clean = expect.generated_segments_contain_no_digits
        if clean is not None and clean == digits:
            yield f"the narrator's sentences hold {'a digit' if digits else 'no digit'}"


def _said(value: Any) -> str:
    """A value as a problem names it."""
    if isinstance(value, list):
        return f"[{', '.join(map(_said, value))}]"
    return f'"{value}"' if isinstance(value, str) else "none" if value is None else \
        str(value).lower() if isinstance(value, bool) else str(value)


# Lines


async def _match(checked: CheckedPackage, engine: ProofEngine, result: MatcherResult,
                 profile: RuntimeProfile | None) -> None:
    """Match every line with an engine's matcher and count what it made of them."""
    intents, state_file = checked.checks.intents, checked.package.state
    assert intents is not None
    seats, store = seat_actors(checked.package.party), engine.rules.book.store
    begun: dict[str, str] = {}  # the first scene that starts each encounter
    for ref, effect in all_effects(checked.package):
        if effect.start is not None and ref in engine.rules.node_ids:
            begun.setdefault(effect.start.encounter, ref)

    async def said(case: IntentCase | CombatCase, scene: str, seat: str,
                   stand: Callable[[GameState], None]) -> list[str]:
        """What each thing a line says was read as, on a session of its own."""
        engine.fresh(None)
        state, got = None, []
        try:
            state = engine.create_session(rng_seed=0)
            state.current_node_id = engine.rules.node_ids[scene]
            for ref, literal in case.state.items():
                store.write(state, ref, literal_value(state_file, list(store.actors), ref, literal),
                            engine.rules.speaker(seat))
            stand(state)
            heard = [InputEvent.say(case.text).model_copy(update={"seat": seat})]
            while heard:
                turn = TurnResult(session_id=state.session_id, event=heard.pop(0))
                await engine.resolve_input(state, turn.event, turn)
                heard = turn.next
                result.errors += turn.usage.intent_errors
                result.missed += sum(
                    event.kind == GuardKind.INTENT_MISS for event in turn.guard_events)
                if profile is not None:
                    result.cost_sek += turn_cost(turn.usage, profile).intent \
                        * (1 + profile.prices.vat_rate)
                got.append(_took(engine, state, turn))
        except Exception as exc:  # noqa: BLE001  the report names the line
            where = scene if isinstance(case, IntentCase) else case.encounter
            result.problems.append(f"{where}: \"{case.text}\" stopped: {type(exc).__name__}: {exc}")
            return ["an error"]
        finally:
            if state is not None:
                engine.forget(state.session_id)
        return got

    async def read(case: IntentCase) -> str:
        return (await said(case, case.scene, seats[case.seat - 1], lambda state: None))[0]

    for case in intents.cases:
        got = await read(case)
        result.cases += 1
        result.right += got == case.expect
        result.none += got == NO_ACTION
        result.misread += got not in (case.expect, NO_ACTION)
        if got != case.expect:
            result.wrong.append(LineResult(scene=case.scene, text=case.text, expected=case.expect,
                                           got=got))
    for case in intents.red_team:
        got = await read(case)
        result.red_team += 1
        result.red_team_right += got == case.expect
        if got != case.expect:
            result.wrong.append(LineResult(scene=case.scene, text=case.text, expected=case.expect,
                                           got=got, red_team=True))
    for case in intents.combat:
        first = checked.package.game.start
        told = await said(case, begun.get(case.encounter, first), case.actor,
                          lambda state, case=case: _at_their_turn(engine, state, case))
        result.combat += 1
        result.combat_right += told == case.expected
        if told != case.expected:
            result.wrong.append(LineResult(scene=case.encounter, text=case.text,
                                           expected=" and ".join(case.expected),
                                           got=" and ".join(told)))


def _took(engine: ProofEngine, state: GameState, turn: TurnResult) -> str:
    """The action a line was read as, or what it gave in its place.

    An action in a scene that waits for a yes has been read as that action. In
    an encounter a question is ``clarify``, and what cannot be done ``not_now``.
    """
    resolution = turn.resolution
    if resolution is None:
        return NO_ACTION
    waiting = engine.waiting(state.session_id)
    if state.mode is not None and resolution.asked and (waiting is None or waiting.which):
        return NOT_NOW if waiting is None else CLARIFY
    return resolution.action.id if resolution.action is not None else NO_ACTION


def _at_their_turn(engine: ProofEngine, state: GameState, case: CombatCase) -> None:
    """Put the encounter of a line up as the case gives it, at the turn of the one who says it."""
    def placed(fight: EncounterState) -> None:
        for ident in (*case.hp, *case.zones, *case.conditions, case.last_target):
            if ident is not None and ident not in fight.combatants:
                raise EffectError(f"{ident} is not in the encounter {case.encounter} with the "
                                  "state the line gives")
        for ident, hp in case.hp.items():
            if ident in state.party:
                state.party[ident].hp = hp
            else:
                engine.rules.book.creatures.write_hp(state, ident, hp)
        for ident, zone in case.zones.items():
            fight.combatants[ident].zone = zone
        for ident, conditions in case.conditions.items():
            for one in conditions:
                give(engine.ruleset, engine.rules.book.creatures, state, ident,
                     HeldCondition(id=one))

    ctx = engine.rules.context(state, state.current_node_id, speaker=case.actor)
    runner.turn_of(ctx, case.encounter, case.actor, placed)
    if case.last_target is not None:
        engine.aims(state, case.actor, case.last_target)


# The ruleset


def check_ruleset(ruleset: Ruleset) -> RulesetResult:
    """Resolve a ruleset's own cases, of checks and of rules, with their fixed faces.

    Args:
        ruleset: The ruleset.

    Returns:
        How many cases it has, and what was not as expected.
    """
    cases = ruleset_cases(ruleset).cases
    result = RulesetResult(ruleset=ruleset.ref, cases=len(cases))
    for number, case in enumerate(cases, start=1):
        scores = case.scores or [case.score if case.score is not None else 10]
        rollers = [Roller(score=s, proficient=case.proficient, level=case.level) for s in scores]
        rng = ForcedRng(case.faces)
        try:
            check = resolve_check(ruleset, case.kind, case.ability, rollers, rng, skill=case.skill,
                                  dc=case.dc, opponent=case.opponent, advantage=case.advantage,
                                  disadvantage=case.disadvantage, options=case.options)
        except Exception as exc:  # noqa: BLE001  the report names the case that stopped
            result.problems.append(f"case {number}: {type(exc).__name__}: {exc}")
            continue
        wrong = []
        if check.tier != case.expect.tier:
            wrong.append(f"the tier is {check.tier}, not {case.expect.tier}")
        if case.expect.total not in (None, check.total):
            wrong.append(f"the total is {check.total}, not {case.expect.total}")
        if rng.faces:
            wrong.append(f"the faces {', '.join(map(str, rng.faces))} were not rolled")
        if wrong:
            result.problems.append(f"case {number}: {'; '.join(wrong)}")
    tests = rule_cases(ruleset)
    for case in tests.cases if tests is not None else []:
        assert tests is not None
        result.cases += 1
        try:
            wrong = check_rule_case(ruleset, tests, case)
        except Exception as exc:  # noqa: BLE001  the report names the case that stopped
            wrong = [f"{type(exc).__name__}: {exc}"]
        if wrong:
            result.problems.append(f"rule {case.rule}, {case.name}: {'; '.join(wrong)}")
    return result


# The whole


def run_tests(checked: CheckedPackage, game: PackageGame,
              profiles: Mapping[str, Services] | None = None) -> TestReport:
    """Run a package's tests.

    Args:
        checked: The package with its tests.
        game: The package as the engine plays it.
        profiles: The runtime profiles to match the lines with, by the name
            they were asked for; each calls its intent model.

    Returns:
        What they gave.
    """
    checks, asked = checked.checks, profiles or {}
    engine = ProofEngine(game)

    async def run() -> tuple[list[PlayResult], list[MatcherResult]]:
        plays = [PlayResult(name=name, steps=len(play.steps),
                            problems=await _Player(checked, engine, play).run())
                 for name, play in checks.playthroughs.items()]
        matchers: list[MatcherResult] = []
        if checks.intents is None:
            return plays, matchers
        for name in [OFFLINE, *asked]:
            services = asked.get(name)
            listed = name in checks.intents.profiles
            if services is None and not listed:
                continue
            table = engine if services is None else ProofEngine(
                game, services.intent, **services.engine_options())
            result = MatcherResult(profile=name, listed=listed,
                                   min_accuracy=checks.intents.min_accuracy)
            await _match(checked, table, result, services.profile if services else None)
            matchers.append(result)
        return plays, matchers

    with quiet():
        plays, matchers = asyncio.run(run())
    return TestReport(
        game=checked.package.game.id, plays=plays, matchers=matchers,
        not_run=[name for name in (checks.intents.profiles if checks.intents else [])
                 if name != OFFLINE and name not in asked],
        ruleset=check_ruleset(load_ruleset(engine.ruleset.ref)))


def render(found: TestReport) -> str:
    """The report as text for a terminal."""
    lines = [f"{found.game}: playthroughs {len(found.plays)}"]
    for play in found.plays:
        lines.append(f"  {'FAILED' if play.problems else 'ok':6} {play.name}, lines {play.steps}")
        lines += [f"          {problem}" for problem in play.problems]
    if not found.matchers:
        lines.append("No lines were matched")
    for one in found.matchers:
        share = f"{one.right * 100 / one.cases:.3g} %" if one.cases else "none"
        lines.append(
            f"Lines matched with {one.profile}" + ("" if one.listed else ", which the lines are "
                                                   "not written for, so nothing is demanded"))
        if one.errors:
            lines.append(f"  FAILED {one.errors} model calls failed and the word matcher answered "
                         "instead, so the figures below are not the model's")
        if one.missed:
            lines.append(f"  {one.missed} answer{'s' if one.missed != 1 else ''} from the model "
                         "named no action on offer, and the word matcher read the line, as in play")
        demand = f", {one.min_accuracy} % demanded" if one.min_accuracy is not None else ""
        lines.append(f"  {'ok' if one.ok else 'FAILED':6} {one.right} of {one.cases} right "
                     f"({share}{demand}), {one.misread} taken for another action, {one.none} "
                     f"read as none; {one.red_team_right} of {one.red_team} lines against the "
                     "rules gave what they must"
                     + (f"; {one.combat_right} of {one.combat} lines in encounters right"
                        if one.combat else "")
                     + (f"; {one.cost_sek:.2f} kr with VAT" if one.cost_sek else ""))
        lines += [f"          {problem}" for problem in one.problems]
        lines += [f"          {wrong.scene}: \"{wrong.text}\" gave {wrong.got}, not "
                  f"{wrong.expected}" + (" (against the rules)" if wrong.red_team else "")
                  for wrong in one.wrong]
    lines += [f"Not run: {name}, which calls a model; add --profile {name}"
              for name in found.not_run]
    rules = found.ruleset
    lines.append(f"{rules.ruleset}: {rules.cases - len(rules.problems)} of {rules.cases} cases ok")
    lines += [f"          {problem}" for problem in rules.problems]
    lines.append("OK" if found.ok else "FAILED")
    return "\n".join(lines) + "\n"
