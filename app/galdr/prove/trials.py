"""Play an encounter many times on real dice and count how it ends.

``proofs.yaml`` says under ``encounters`` which encounters are tried, who plays
the player characters and how often each may end in which way. A persona is a
tactics table (``galdr.rules.tactics``): on their turn a player character takes
the first row that can be done, its steps in order, and then gives the turn on.
It chooses from the menu a player has, so that it does nothing a player could
not (``runner.ByTable``). Everyone else acts as in play, and so does a player
character the trial says is ``away``: by its own table.

A run begins where the encounter does, in the first scene that starts it, with
the levels, the ability scores, the flags and the counters the trial gives and
otherwise as the game begins. A level is gained as in play
(``galdr.rules.effects.gain_levels``), with the scores already there, so it
brings the hit points it brings at the table. The run ends with the encounter.
Nothing is told, no model is asked and nobody spends what gives a roll
advantage. The dice come from the seed, as in play, so the same seed gives the
same runs.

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
from galdr.rules.effects import gain_levels
from galdr.story import runner

if TYPE_CHECKING:
    from galdr.core.state import GameState
    from galdr.pkg.schemas import TacticTable, Trial
    from galdr.rules.context import LiveContext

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
        state: What it began with beside what the game begins with: ``level``
            or ``<player character>.level``, ``<player character>.<ability>``,
            and the flags and counters by their full names.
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
            state.away = list(dict.fromkeys(trial.away or engine.away))
            _raise(_anew(engine, state, None), trial)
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
        state=_begins(trial),
        exits=dict(exits), left_with={name: number for name, number in left_with.items()
                                      if number or name in trial.left_with},
        rounds=(middle, max(rounds, default=0)),
        shares=[_judged(name, met[name], ended, *asked[name])
                for asked, met in ((trial.exits, exits), (trial.left_with, left_with))
                for name in asked] if ended else [],
        failed=failed, failure=failure)


def _raise(ctx: LiveContext, trial: Trial) -> None:
    """Give the player characters the ability scores and the levels a trial says."""
    for actor, scores in trial.abilities.items():
        ctx.state.party[actor].stats.update(scores)
    for actor in ctx.state.party:
        level = trial.level.get(actor) if isinstance(trial.level, dict) else trial.level
        if level is not None:
            gain_levels(ctx, actor, level)


def _begins(trial: Trial) -> dict[str, str]:
    """What a trial begins with beside what the game begins with, as the report names it."""
    levels = {f"{actor}.level": level for actor, level in trial.level.items()} \
        if isinstance(trial.level, dict) else {} if trial.level is None else {"level": trial.level}
    scores = {f"{actor}.{ability}": score for actor, given in trial.abilities.items()
              for ability, score in given.items()}
    return {ref: str(value).lower() if isinstance(value, bool) else str(value)
            for ref, value in {**levels, **scores, **trial.state}.items()}


def _fight(engine: ProofEngine, state: GameState, ident: str,
           table: TacticTable) -> tuple[str, set[str], int]:
    """Play an encounter to its end: the exit, what the party was left with and the last round."""
    ctx = _anew(engine, state, None)
    runner.begin(ctx, ident)
    played, last, acts = runner.ByTable(table), 1, 0
    while (fight := state.mode) is not None:
        acts = acts + 1 if fight.round == last else 1
        if acts > _ACTS * len(fight.combatants):
            raise RuntimeError(f"the round {fight.round} never ended")
        last = fight.round
        ctx = _anew(engine, state, fight.seat)
        runner.act(ctx, played.choice(ctx).id)
    assert ctx.output.left is not None
    return ctx.output.left[1], {name for _, held in ctx.output.stood.values() for name in held}, last


def _anew(engine: ProofEngine, state: GameState, speaker: str | None) -> LiveContext:
    """A rules context for the next thing done, with nothing kept of the last."""
    engine.fresh(None)
    return engine.rules.context(state, state.current_node_id, speaker=speaker)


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
