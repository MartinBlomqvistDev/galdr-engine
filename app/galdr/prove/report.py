"""The report of ``galdr prove``: what was proved, what is wrong, and how far the walk saw.

The report states its limits. A walk that was cut says so first, and
everything it did not meet is then ``open`` and never called impossible,
until a random run or a walk of its own settles it. The odds of a check are
exact. The odds of an end depend on what the players
choose, so they are given only as the share of a named persona's runs, and
what no run met is coverage and no proof.

A report of random play alone, without a walk, says only what the runs met.
It can break a proof and show a scene reachable, and it can never prove that
something does not happen.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from pydantic import BaseModel, Field

from galdr.pkg.compiler import CheckedPackage
from galdr.prove.proofs import Finding, Proof, find, groups, prove
from galdr.prove.random_walker import PERSONAS, RandomPlay, Witness
from galdr.prove.reads import Bounds
from galdr.prove.slices import Slice
from galdr.prove.table import Invariant, ProofEngine, quiet
from galdr.prove.trials import TrialSeen
from galdr.prove.walker import Walk

__all__ = ["EncounterSeen", "Odds", "Range", "Report", "SceneSeen", "Way", "render", "report"]


class Way(BaseModel):
    """A shortest way to an end.

    Attributes:
        scene: The end, as ``evening/scene``.
        turns: The turns on it.
        steps: The turns, the start first.
        written: Characters of authored speech on it.
        replies: Replies the narrator generates on it.
        words: The most words those replies hold together.
    """

    scene: str
    turns: int
    steps: list[str]
    written: int
    replies: int
    words: int


class Odds(BaseModel):
    """What a check can give, for one score.

    Attributes:
        scene: The scene, as ``evening/scene``.
        action: The action; empty for a check in other effects.
        ability: The ability.
        dc: The difficulty.
        score: The score in the ability.
        advantage: It is rolled with advantage.
        disadvantage: It is rolled with disadvantage; with both, neither counts.
        spends: What its player spends to roll with advantage, by its name in
            the ruleset; empty for nothing.
        tiers: The chance of each tier in thousandths, best tier first.
        success: The chance it succeeds, in thousandths, rounded down.
        band: The odds band, by id.
        word: The band's word, as the game's language says it.
    """

    scene: str
    action: str
    ability: str
    dc: int
    score: int
    advantage: bool = False
    disadvantage: bool = False
    spends: str = ""
    tiers: dict[str, float]
    success: int
    band: str
    word: str


class Range(BaseModel):
    """The values a counter had in a scene.

    Attributes:
        low: The lowest.
        high: The highest.
        below: The lowest stands for every lower value too.
        above: The highest stands for every higher value too.
    """

    low: int
    high: int
    below: bool = False
    above: bool = False

    def __str__(self) -> str:
        if self.low == self.high and not self.below and not self.above:
            return str(self.low)
        return f"{self.low}{' or less' if self.below else ''} to {self.high}" \
               f"{' or more' if self.above else ''}"


class EveningSeen(BaseModel):
    """How far the walk came in one evening of several.

    Attributes:
        evening: The evening's id.
        states: How many states it reached there.
        finished: Every way there was walked, and in every evening before it.
    """

    evening: str
    states: int
    finished: bool


class SceneSeen(BaseModel):
    """What the walk saw of one scene.

    Attributes:
        scene: The scene.
        states: How many states the group stood there in; 0 for a scene it
            only passed through.
        counters: The values of each counter a rule or a proof reads.
    """

    scene: str
    states: int
    counters: dict[str, Range] = Field(default_factory=dict)


class EncounterSeen(BaseModel):
    """What the walk took to be possible in one encounter, which it does not play.

    Attributes:
        encounter: The encounter's id.
        begun: The scenes it was begun in; empty when the walk met no way to
            begin it.
        possible: The exits random play has met.
        assumed: The other exits, which it was taken to end by all the same.
    """

    encounter: str
    begun: list[str]
    possible: list[str]
    assumed: list[str]


class Report(BaseModel):
    """Everything ``galdr prove`` says about a package.

    Attributes:
        game: The package's id.
        states: How many states the walk reached.
        turns: The longest shortest way, in turns.
        walked: False when only random play and the trials of encounters
            were asked for.
        cut: The walk stopped at a limit, or none was made, so not everything
            was seen.
        proofs: The proofs, judged.
        findings: What is wrong or worth a look.
        ways: A shortest way to each end.
        odds: What each check can give.
        evenings: How far it came in each evening; empty in a game of one.
        scenes: What was seen of each scene.
        encounters: What was assumed of each encounter.
        loops: The scenes the group can go round between, one list per round.
        random: What the personas met; None when they did not play.
        trials: What came of the encounters that were played many times.
        limits: What the report does not say, one sentence each.
    """

    game: str
    walked: bool = True
    states: int
    turns: int
    cut: bool
    proofs: list[Proof]
    findings: list[Finding]
    ways: list[Way]
    odds: list[Odds]
    evenings: list[EveningSeen] = Field(default_factory=list)
    scenes: list[SceneSeen]
    encounters: list[EncounterSeen] = Field(default_factory=list)
    loops: list[list[str]]
    random: RandomPlay | None = None
    trials: list[TrialSeen] = Field(default_factory=list)
    limits: list[str]

    @property
    def ok(self) -> bool:
        """Whether every proof is proven, no trial is broken and nothing went wrong.

        A walk that was cut has to have proofs to show: without any, nothing
        says what it did not see. Without a walk most proofs stay open, and it
        is enough that none is broken.
        """
        return (not self.walked or not self.cut or bool(self.proofs)) \
            and all(proof.status == "proven" or not self.walked and proof.status == "open"
                    for proof in self.proofs) \
            and all(finding.level != "error" for finding in self.findings) \
            and not (self.random is not None and self.random.failures) \
            and all(trial.ok for trial in self.trials)


def report(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
           random: RandomPlay | None = None,
           sliced: Mapping[Invariant, Slice] | None = None,
           trials: Iterable[TrialSeen] = ()) -> Report:
    """Write down what a walk shows.

    Args:
        checked: The package.
        engine: The engine it was walked on.
        walk: The walk.
        random: What the personas met, if they played.
        sliced: What each ``never`` and ``at`` came to in a walk of its own
            (``galdr.prove.slices``), for those that had one.
        trials: What came of the encounters that were played many times
            (``galdr.prove.trials``).

    Returns:
        The report.
    """
    with quiet():
        proofs = prove(checked, engine, walk, random, sliced)
        findings = find(checked, engine, walk, random, sliced)
    refs = engine.rules.scene_refs
    ends: dict[str, int] = {}
    states: dict[str, int] = {}
    for index, place in enumerate(walk.places):
        states[place.node] = states.get(place.node, 0) + 1
        if place.ended:
            ends.setdefault(place.node, index)
    ways = [Way(scene=refs[node], turns=(place := walk.places[index]).turns,
                steps=walk.told(index), written=place.told.written,
                replies=place.told.replies, words=place.told.words)
            for node, index in ends.items()]
    scenes = [SceneSeen(scene=refs[node], states=count, counters={
        path: _range(low, high, walk.reads.bounds.get(path, Bounds()))
        for path, (low, high) in walk.counters.get(node, {}).items()
    }) for node, count in states.items()]
    scenes += [SceneSeen(scene=refs[node], states=0) for node in walk.entered
               if node not in states]
    return Report(
        game=checked.package.game.id,
        walked=walk.made,
        states=len(walk.places),
        turns=max((place.turns for place in walk.places), default=0),
        cut=walk.cut,
        proofs=proofs,
        findings=findings,
        ways=ways,
        odds=list(_odds(engine, walk)),
        evenings=[EveningSeen(evening=ident, finished=ident in walk.finished,
                              states=sum(place.evening == ident for place in walk.places))
                  for ident in walk.evenings] if len(walk.evenings) > 1 else [],
        scenes=scenes,
        encounters=[EncounterSeen(
            encounter=ident,
            begun=sorted(scene for begun, scene in walk.begun if begun == ident),
            possible=[name for name in encounter.exits if (ident, name) in walk.possible],
            assumed=[name for name in encounter.exits
                     if (ident, name) in walk.left and (ident, name) not in walk.possible],
        ) for ident, encounter in (checked.package.encounters or {}).items()],
        loops=_loops(engine, walk),
        random=random,
        trials=list(trials),
        limits=list(_limits(checked, engine, walk, proofs)),
    )


def _range(low: int, high: int, bounds: Bounds) -> Range:
    return Range(low=low, high=high, below=bounds.low is not None and low <= bounds.low,
                 above=bounds.high is not None and high >= bounds.high)


def _odds(engine: ProofEngine, walk: Walk) -> Iterable[Odds]:
    ruleset, words = engine.rules.book.ruleset, engine.lang.pack.odds_bands
    good = {tier.id for tier in ruleset.checks.tiers if tier.group == "success"}
    for (scene, action, ability, dc, advantage, disadvantage, spends), scores in walk.odds.items():
        for score, tiers in sorted(scores.items()):
            success = sum(tier.faces for tier in tiers if tier.tier in good) * 1000 // tiers[0].of
            band = ruleset.band(success)
            yield Odds(scene=scene, action=action, ability=ability, dc=dc, score=score,
                       advantage=advantage, disadvantage=disadvantage, spends=spends,
                       tiers={tier.tier: tier.faces * 1000 / tier.of for tier in tiers},
                       success=success, band=band, word=words.get(band, band))


def _loops(engine: ProofEngine, walk: Walk) -> list[list[str]]:
    """The scenes the group can go round between; a round inside another is left out."""
    rounds: dict[int, set[str]] = {}
    for index, group in enumerate(groups(len(walk.places), walk.edges)):
        rounds.setdefault(group, set()).add(
            engine.rules.scene_refs[walk.places[index].node])
    several = {frozenset(scenes) for scenes in rounds.values() if len(scenes) > 1}
    return sorted(sorted(scenes) for scenes in several
                  if not any(scenes < other for other in several))


def _limits(checked: CheckedPackage, engine: ProofEngine, walk: Walk,
            proofs: list[Proof]) -> Iterable[str]:
    """What the walk did not see or tell apart."""
    package = checked.package
    several = len(walk.evenings) > 1
    where = f" in {' and '.join(one for one in walk.evenings if one in walk.short)}" \
        if several else ""
    if not walk.made:
        yield ("No walk was made: what no random evening met may still be possible, and that "
               "something never happens is not proved.")
    elif walk.stopped:
        yield (f"The walk was cut at {walk.limits.states} states{where}, when it had gone on from "
               f"{walk.stopped} of them: what it did not meet may still be possible. Given "
               "--states it goes on from every state it keeps.")
    elif walk.cut:
        yield (f"The walk was cut at {walk.limits.states} states or {walk.limits.turns} turns"
               f"{where}: what it did not meet may still be possible.")
    if several and walk.cut and walk.finished:
        yield (f"Every way in {' and '.join(walk.finished)} was walked, so the cut leaves nothing "
               "open there.")
    seats = engine.seats
    if len(walk.seats) < len(seats):
        yield (f"Only {walk.seats[0]}'s turns were played: no rule tells the "
               f"{len(seats)} player characters apart.")
    if engine.away:
        yield (f"The players of {', '.join(engine.away)} were away from the walk and the random "
               "evenings: what only those characters can do was not played outside the encounters.")
    if len(seats) > 1:
        yield ("Every line was said by a player character: a line that nobody is named for was "
               "not played.")
        if package.game.players.min < len(seats) and not engine.away:
            yield (f"All {len(seats)} player characters were at the table: an evening for fewer "
                   "was not played. --away NAME leaves one out.")
    if walk.begun:
        yield ("The walk did not play the encounters: it took each to end by every one of its "
               "mode's exits, also by one its rules may never reach. It ran an encounter's clock "
               "and took its own actions round by round, wherever nothing outside the fight "
               "forbids it. What it met only on a way through "
               "an encounter leaves a proof open until a random run has met it too; the "
               "warnings, the ways and the scenes count every exit as possible. A way round an "
               "encounter goes before a shorter one through it, where the turns count as one. "
               "Only random play can find what goes wrong in an encounter.")
    if walk.made and any(
            action.confirm for scene in package.scenes.values() for action in scene.actions):
        yield ("An action that asks for a yes has got it: the ways count neither the question "
               "nor the turn for the answer.")
    unread = [name for name in package.state.counters
              if f"counter.{name}" not in walk.reads.variables]
    if unread and walk.made:
        yield (f"No rule and no proof reads {', '.join(f'counter.{name}' for name in unread)}, "
               "so what values they can have was not followed.")
    if walk.reads.crystallizes and walk.made:
        yield ("After crystallize a character is taken to have any score of the creation array "
               "in every ability; which one it gets depends on the whole way there.")
    spends = walk.reads.spends
    if spends:
        spent = ", ".join(f"{one.spends * 100:g} % of the rolls that can take it by the {one.name}"
                          for one in PERSONAS) + "."
        if walk.made:
            yield (f"A check is listed twice where its player can spend {spends}, without it and "
                   "with it. " + (
                       "The walk took every way both with and without what was spent."
                       if spends in walk.reads.fields else
                       "No condition can tell afterwards whether it was spent, so the walk did not "
                       "follow it.")
                   + f" In random play it is spent on {spent}")
        else:
            yield f"In random play {spends} is spent on {spent}"
    if walk.reads.free and walk.made:
        yield (f"A rule reads a player's own words in {', '.join(walk.reads.free)}, which can be "
               "anything: only a few lines were tried.")
    if walk.made and any(proof.kind == "prompt_independent_of" for proof in proofs):
        yield ("Whether the narrator's request depends on a variable was tried on the request "
               "for each state. That a written line was said at all may still tell the narrator "
               "something, since it stays in the history.")
    if walk.spans:
        yield f"Rolled at their lowest and highest only: {', '.join(sorted(walk.spans))}."
    yield (("The odds are those of single checks. " if walk.made else "")
           + "The odds of an end depend on what the players "
             "choose: the shares under random play hold for that persona only.")
    yield ("Random play is coverage: that no run met something does not say it cannot happen.")
    yield ("Nothing a model says or understands is part of this: galdr test tries the lines "
           "players say.")


def render(found: Report) -> str:
    """The report as text for a terminal.

    Args:
        found: The report.

    Returns:
        The text, with a line break at the end.
    """
    lines = [f"{found.game}: {_count(found.states, 'state')}, the longest shortest way "
             f"{_count(found.turns, 'turn')}" + (", CUT at a limit" if found.cut else "")
             if found.walked else f"{found.game}: no walk was made"]
    if found.evenings:
        lines += ["", "Evenings"]
    for evening in found.evenings:
        lines.append(f"  {evening.evening}: {_count(evening.states, 'state')}, "
                     + ("every way walked" if evening.finished else "not every way walked"))
    if found.proofs:
        lines += ["", "Proofs"]
    for proof in found.proofs:
        note = f": {proof.note}" if proof.note else ""
        lines.append(f"  {proof.status:7} {proof.kind} {proof.what}".rstrip() + note)
        if proof.status == "broken":
            lines += _steps(proof.way)
    for level, title in (("error", "Errors"), ("warning", "Warnings")):
        listed = [finding for finding in found.findings if finding.level == level]
        if listed:
            lines += ["", title]
        for finding in listed:
            lines.append(f"  {finding.scene + ': ' if finding.scene else ''}{finding.message}")
            lines += _steps(finding.way)
    if found.walked:
        lines += _walked(found)
    if found.random is not None:
        lines += _random(found.random, found.cut, "an evening" if found.evenings else "a run")
    if found.trials:
        lines += ["", "Encounters played many times", *_tried(found.trials)]
    lines += ["", "Limits of this report", *(f"  {limit}" for limit in found.limits), ""]
    verdict = ("OK" if found.ok else "NOT PROVED") if found.walked else \
        "NOTHING BROKEN" if found.ok else "BROKEN"
    warnings = sum(finding.level == "warning" for finding in found.findings)
    failures = len(found.random.failures) if found.random is not None else 0
    broken = sum(not trial.ok for trial in found.trials)
    lines.append(f"{verdict}: {sum(p.status == 'proven' for p in found.proofs)} of "
                 f"{_count(len(found.proofs), 'proof')} proven, "
                 f"{_count(len(found.findings) - warnings, 'error')}, "
                 f"{_count(warnings, 'warning')}"
                 + (f", {_count(failures, 'failure')} in random play" if failures else "")
                 + (f", {broken} of {_count(len(found.trials), 'trial')} broken" if broken else "")
                 + ("; no walk was made" if not found.walked
                    else "; not every way was walked" if found.cut else ""))
    return "\n".join(lines) + "\n"


def _walked(found: Report) -> list[str]:
    """What the walk saw on its ways, as text."""
    lines = ["", "Shortest way to each end"]
    for way in found.ways:
        lines.append(f"  {way.scene}: {_count(way.turns, 'turn')}, {way.written} characters "
                     f"written, {_count(way.replies, 'generated reply', 'generated replies')} of "
                     f"at most {way.words} words in all")
        lines += _steps(way.steps)
    if not found.ways:
        lines.append("  none was reached" + (" before the walk was cut" if found.cut else ""))
    if found.odds:
        lines += ["", "Checks"]
    for odds in found.odds:
        tiers = ", ".join(f"{tier} {chance / 10:g} %" for tier, chance in odds.tiers.items())
        terms = (" and advantage" if odds.advantage else "") + (
            " and disadvantage" if odds.disadvantage else "") + (
            f" and {odds.spends} spent" if odds.spends else "")
        lines.append(f"  {odds.scene}, {odds.action or 'an effect'}: {odds.ability} {odds.dc} "
                     f"with {odds.score}{terms}: {odds.success / 10:g} % ({odds.word}); {tiers}")
    lines += ["", "Scenes"]
    for scene in found.scenes:
        counters = "".join(f", {path} {values}" for path, values in scene.counters.items())
        lines.append(f"  {scene.scene}: " + (
            f"{_count(scene.states, 'state')}{counters}" if scene.states
            else "only passed through"))
    for loop in found.loops:
        lines.append(f"  The group can go round between {', '.join(loop)}")
    if found.encounters:
        lines += ["", "Encounters"]
    for one in found.encounters:
        lines.append(f"  {one.encounter}: " + (
            f"begun in {', '.join(one.begun)}; "
            f"ended by {', '.join(one.possible) or 'no exit'} in random play"
            + (f", only assumed to end by {', '.join(one.assumed)}" if one.assumed else "")
            if one.begun else "the walk met no way to begin it"))
    return lines


def _random(play: RandomPlay, cut: bool, limit: str) -> list[str]:
    """What the personas met, as text; with who met it first when a cut walk rests on it.

    ``limit`` is what the turn limit is for.
    """
    def first(witness: Witness | None) -> str:
        return f", first {witness}" if cut and witness is not None else ""

    lines = ["", f"Random play, seed {play.seed}, at most {_count(play.turns, 'turn')} {limit}"]
    for one in play.personas:
        shares = [*one.ended.items(), ("not ended", one.unfinished), ("failed", one.failed)]
        ends = ", ".join(f"{name} {_share(number, one.runs)} %"
                         for name, number in shares if number)
        lines.append(f"  {one.persona}, {_count(one.runs, 'run')} ({one.about}): {ends}")
        for which, amount in (("the middle", "middle"), ("the most", "most")):
            if one.turns is None or one.written is None or one.replies is None or one.words is None:
                continue
            turns, written, replies, words = (
                getattr(spread, amount) for spread in (one.turns, one.written, one.replies,
                                                       one.words))
            lines.append(f"          {which}: {_count(turns, 'turn')}, {written} characters written, "
                         f"{_count(replies, 'generated reply', 'generated replies')} of at most "
                         f"{words} words in all")
    runs, unfinished, stopped = (sum(getattr(one, name) for one in play.personas)
                                 for name in ("runs", "unfinished", "failed"))
    lines.append(f"  in all, {_count(runs, 'run')}: {runs - unfinished - stopped} reached an end, "
                 f"{unfinished} ran out of turns, {stopped} failed")
    if play.ends:
        lines.append("          " + ", ".join(
            f"{end} {number} ({_share(number, runs)} %)" if number else f"{end} never"
            for end, number in sorted(play.ends.items(), key=lambda end: -end[1])))
    for failed in play.failures:
        lines.append(f"  FAILED {failed.failure.code} in {failed.failure.scene}: "
                     f"{failed.failure.message} ({_count(failed.runs, 'run')}, first "
                     f"{failed.first})")
        lines.append(f"          the shortest, {failed.shortest}: "
                     f"{_count(failed.turns, 'turn')} with the dice seed {failed.seed}")
        lines += _steps(failed.inputs)
        if failed.journal:
            lines.append(f"          play it again: --replay {failed.journal}")
    lines += ["", "Met in random play"]
    for scene in play.scenes:
        lines.append(f"  {scene.scene}: {_count(scene.runs, 'run')}{first(scene.first)}")
        for hits in scene.actions:
            tiers = ", ".join(f"{tier} {number}" for tier, number in hits.tiers.items())
            lines.append(f"          {hits.action or 'other checks'}"
                         + (f" {hits.taken}" if hits.action else "")
                         + (f" ({tiers})" if tiers else "") + first(hits.first))
    for one in play.encounters:
        ended = sum(one.exits.values())
        met, left = ([f"{name} {number} ({_share(number, ended)} %)"
                      for name, number in ways.items() if number]
                     for ways in (one.exits, one.left_with))
        never = [name for name, number in one.exits.items() if not number]
        lines.append(f"  the encounter {one.encounter}: begun {_count(one.begun, 'time')}, ended by "
                     f"{', '.join(met) or 'no exit'}"
                     + (f", never by {', '.join(never)}" if never else "")
                     + (f"; someone left {', '.join(left)}" if left else ""))
        lines += [f"          {name} {number}{first(one.firsts.get(name))}"
                  for name, number in one.actions.items()]
    return lines


def _tried(trials: Iterable[TrialSeen]) -> Iterable[str]:
    """What came of each trial, as text."""
    for one in trials:
        begins = "".join(f", {ref} {value}" for ref, value in one.state.items())
        ended = one.runs - one.failed
        yield (f"  {one.encounter}, played by {one.persona}{begins}: {_count(one.runs, 'run')}"
               + (f", over in round {one.rounds[0]} in the middle run and {one.rounds[1]} at most"
                  if ended else ""))
        for title, met in (("ended by", one.exits), ("someone left", one.left_with)):
            if ended and met:
                yield f"          {title} " + ", ".join(
                    f"{name} {_share(number, ended)} %" for name, number in met.items())
        for share in one.shares:
            yield (f"  {share.verdict:7} {share.what} {_share(share.met, ended)} %, "
                   f"may be {share.least} to {share.most} %"
                   + ("; chance may have done it, more runs tell" if share.verdict == "unclear"
                      else ""))
        if one.failed:
            yield f"  FAILED {_count(one.failed, 'run')}, first {one.failure}"


def _share(number: int, of: int) -> str:
    """A share in percent, which is 100 only when it is all of them."""
    share = number * 100 / of
    return f"{min(share, 99.99):.2f}" if 99.9 < share < 100 else f"{share:.3g}"


def _steps(way: list[str]) -> list[str]:
    return [f"          way: {' > '.join(way)}"] if way else []


def _count(number: int, one: str, several: str = "") -> str:
    return f"{number} {one if number == 1 else several or one + 's'}"
