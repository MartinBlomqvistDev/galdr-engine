"""Play an encounter many times on real dice and count how it ends.

``proofs.yaml`` says under ``encounters`` which encounters are tried, who plays
the player characters and how often each may end in which way. A persona is a
tactics table (``galdr.rules.tactics``): on their turn a player character takes
the first row that can be done, its steps in order, and then gives the turn on.
It chooses from the menu a player has, so that it does nothing a player could
not. Everyone else acts as in play.

A run begins where the encounter does, in the first scene that starts it, with
the flags and counters the trial gives and otherwise as the game begins. It
ends with the encounter. Nothing is told, no model is asked and nobody spends
what gives a roll advantage. The dice come from the seed, as in play, so the
same seed gives the same runs.

A share outside what the file allows can be chance. It is ``broken`` when a
game that keeps just within the limit would come that far out less than one
time in a thousand, else ``unclear``, which more runs settle. A run that stops
at an error or never ends breaks its trial whatever the shares are.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from math import exp, lgamma, log
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from galdr.pkg.compiler import CheckedPackage, all_effects
from galdr.pkg.proofs import literal_value
from galdr.prove.table import ProofEngine, quiet
from galdr.rules.modes import always_there
from galdr.rules.tactics import drawn, fitting, plan
from galdr.story import runner

if TYPE_CHECKING:
    from galdr.core.state import GameState
    from galdr.pkg.schemas import TacticStep, TacticTable, Trial
    from galdr.rules.context import LiveContext
    from galdr.rules.tactics import Plan
    from galdr.story.runner import Choice

__all__ = ["CHANCE", "Share", "TrialSeen", "try_encounters"]

# How unlikely a share must be, for a game within the limit, to be called broken.
CHANCE = 0.001
# The most a player character can do in one round before a run is taken to never end.
_ACTS = 50


class Share(BaseModel):
    """How often something came of a trial, against how often it may.

    Attributes:
        what: The exit, or the condition someone was left with.
        met: In how many of the runs.
        least: The least it may be, in percent.
        most: The most it may be, in percent.
        verdict: ``held``, ``broken`` or ``unclear``.
    """

    what: str
    met: int
    least: int
    most: int
    verdict: Literal["held", "broken", "unclear"]


class TrialSeen(BaseModel):
    """What the runs of one trial came to.

    Attributes:
        encounter: The encounter's id.
        persona: Who played the player characters.
        runs: How many times it was played.
        state: What it began with beside what the game begins with.
        exits: How many runs ended by each of its exits, those never met too.
        left_with: How many runs left some player character with each condition.
        rounds: The round it ended in: the middle one of the runs, and the highest.
        shares: What the file asks for, judged.
        failed: How many runs stopped at an error or never ended.
        failure: The first of them, with its seed.
    """

    encounter: str
    persona: str
    runs: int
    state: dict[str, str] = Field(default_factory=dict)
    exits: dict[str, int]
    left_with: dict[str, int]
    rounds: tuple[int, int] = (0, 0)
    shares: list[Share]
    failed: int = 0
    failure: str = ""

    @property
    def ok(self) -> bool:
        """Whether every run ended and no share is broken."""
        return not self.failed and all(share.verdict != "broken" for share in self.shares)


def try_encounters(checked: CheckedPackage, engine: ProofEngine, seed: int = 0,
                   most: int | None = None) -> list[TrialSeen]:
    """Play every trial in a package's ``proofs.yaml``.

    Args:
        checked: The package.
        engine: An engine for it.
        seed: The seed of the first run; each run after it has the next one.
        most: The most times one trial is played; None for as many as its file says.

    Returns:
        What each trial came to, in the file's order.
    """
    proofs = checked.checks.proofs
    if proofs is None or most == 0:
        return []
    with quiet():
        return [_try(checked, engine, ident, trial, proofs.personas[trial.persona], seed,
                     trial.runs if most is None else min(trial.runs, most))
                for ident, trials in proofs.encounters.items() for trial in trials]


def _try(checked: CheckedPackage, engine: ProofEngine, ident: str, trial: Trial,
         table: TacticTable, seed: int, runs: int) -> TrialSeen:
    """Play one trial."""
    book = engine.rules.book
    exits = Counter(dict.fromkeys(book.encounter(ident).exits, 0))
    left_with, rounds = Counter(dict.fromkeys(trial.left_with, 0)), []
    failed, failure = 0, ""
    begun = next((ref for ref, effect in all_effects(checked.package)
                  if effect.start is not None and effect.start.encounter == ident
                  and ref in engine.rules.node_ids), checked.package.game.start)
    for number in range(seed, seed + runs):
        state = engine.create_session(rng_seed=number)
        try:
            state.current_node_id = engine.rules.node_ids[begun]
            for ref, literal in trial.state.items():
                book.store.write(state, ref, literal_value(
                    checked.package.state, list(book.store.actors), ref, literal), None)
            exit_, held, last = _fight(engine, state, ident, table)
            exits[exit_] += 1
            left_with.update(held)
            rounds.append(last)
        except Exception as exc:  # noqa: BLE001  the report says which run it was
            failed += 1
            failure = failure or f"seed {number}: {type(exc).__name__}: {exc}"
        finally:
            engine.forget(state.session_id)
    ended = sum(exits.values())
    middle = sorted(rounds)[len(rounds) // 2] if rounds else 0
    return TrialSeen(
        encounter=ident, persona=trial.persona, runs=runs,
        state={ref: str(value).lower() if isinstance(value, bool) else str(value)
               for ref, value in trial.state.items()},
        exits=dict(exits), left_with={name: number for name, number in left_with.items()
                                      if number or name in trial.left_with},
        rounds=(middle, max(rounds, default=0)),
        shares=[_judged(name, met[name], ended, *asked[name])
                for asked, met in ((trial.exits, exits), (trial.left_with, left_with))
                for name in asked] if ended else [],
        failed=failed, failure=failure)


def _fight(engine: ProofEngine, state: GameState, ident: str,
           table: TacticTable) -> tuple[str, set[str], int]:
    """Play an encounter to its end: the exit, what the party was left with and the last round."""
    ctx = _anew(engine, state, None)
    runner.begin(ctx, ident)
    turn, planned, steps, last, acts = None, None, [], 1, 0
    while (fight := state.mode) is not None:
        acts = acts + 1 if fight.round == last else 1
        if acts > _ACTS * len(fight.combatants):
            raise RuntimeError(f"the round {fight.round} never ended")
        last = fight.round
        ctx = _anew(engine, state, fight.seat)
        choices = runner.menu(ctx)
        if turn != (turn := (fight.round, fight.turn)):
            with runner.facing(ctx, fight.seat):
                planned = plan(ctx, fight.seat, table, None, choices)
            steps = list(planned.row.do) if planned is not None else []
        runner.act(ctx, _chosen(ctx, fight.seat, planned, steps, choices))
    assert ctx.output.left is not None
    return ctx.output.left[1], {name for _, held in ctx.output.stood.values() for name in held}, last


def _anew(engine: ProofEngine, state: GameState, speaker: str | None) -> LiveContext:
    """A rules context for the next thing done, with nothing kept of the last."""
    engine.fresh(None)
    return engine.rules.context(state, state.current_node_id, speaker=speaker)


def _chosen(ctx: LiveContext, actor: str, planned: Plan | None, steps: list[TacticStep],
            choices: list[Choice]) -> str:
    """The next step of the turn that can be done, which is taken off the list, or to give it on."""
    while planned is not None and steps:
        with runner.facing(ctx, actor):
            fit = fitting(ctx, actor, steps.pop(0), planned.frame, choices)
        if fit:
            return drawn(ctx, fit).id
    rules = ctx.book.ruleset.actions
    return next(one.id for one in choices if one.name in rules and always_there(rules[one.name]))


def _judged(what: str, met: int, runs: int, least: int, most: int) -> Share:
    """Hold a share against its limits."""
    low, high = met * 100 < least * runs, met * 100 > most * runs
    chance = _at_most(met, runs, least / 100) if low else \
        _at_most(runs - met, runs, 1 - most / 100) if high else 1.0
    return Share(what=what, met=met, least=least, most=most, verdict=(
        "held" if not low and not high else "broken" if chance < CHANCE else "unclear"))


def _at_most(met: int, runs: int, share: float) -> float:
    """The chance that at most ``met`` of ``runs`` come out, when each does so with ``share``."""
    if share <= 0 or share >= 1:
        return 1.0 if share <= 0 or met >= runs else 0.0
    return min(1.0, sum(_binomial(range(met + 1), runs, share)))


def _binomial(numbers: Iterable[int], runs: int, share: float) -> Iterable[float]:
    for number in numbers:
        yield exp(lgamma(runs + 1) - lgamma(number + 1) - lgamma(runs - number + 1)
                  + number * log(share) + (runs - number) * log(1 - share))
