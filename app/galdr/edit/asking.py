"""What the narrator would read in a turn, without asking one.

A turn is played on the prover's table (``galdr.prove.table``) by the engine itself with a mock
narrator, so the messages are the ones play would send. Nothing leaves the machine. The session is
new: no flag is set and nothing has been said before, and the map says so.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from galdr.core.turn import SegmentSource
from galdr.edit.reading import Finding
from galdr.pkg.compiler import CompiledPackage
from galdr.pkg.schemas import SceneFile
from galdr.prove.table import Move, ProofEngine, open_table, quiet

ANSWER = "…"  # what the narrator is taken to have said, where a later request repeats it
_RESULT_WORDS = ("success", "failure", "succeeds", "fails", "lyckas", "misslyckas", "lyckat",
                 "misslyckat")


class Heard(BaseModel):
    """One thing the players hear in a turn.

    Attributes:
        source: ``written`` for the game's own words, ``narrator`` for a reply that is generated.
        scene: The scene whose voice speaks, and whose direction a generated reply follows.
        speaker: Who says a written line.
        text: The written words; empty for a generated reply.
        messages: What the narrator reads for a generated reply.
    """

    source: Literal["written", "narrator"]
    scene: str
    speaker: str = ""
    text: str = ""
    messages: list[dict[str, str]] = []


class Turn(BaseModel):
    """What happens in a turn.

    Attributes:
        offered: The action can be chosen on a new session.
        heard: What the players hear, in order.
        ends_in: The scene the turn ends in.
        problem: What stops the turn or the question to the narrator; empty when nothing does.
    """

    offered: bool = True
    heard: list[Heard] = []
    ends_in: str = ""
    problem: str = ""

    def reads(self) -> set[str]:
        """The scenes whose direction the narrator reads in the turn."""
        return {heard.scene for heard in self.heard if heard.source == "narrator"}


class _Outcome:
    """Gives a turn's first check the first of some tiers that it can give, and no other check."""

    def __init__(self, tiers: Sequence[str]) -> None:
        self.tiers = tiers
        self.used = False

    def pick(self, what: str, options: Sequence[str]) -> int | None:
        given = [option.split(" at ")[0] for option in options]
        tier = next((tier for tier in self.tiers if tier in given), None)
        if self.used or tier is None:
            return None
        self.used = True
        return given.index(tier)


class _Table(ProofEngine):
    """The prover's engine, which also keeps what the narrator was asked."""

    asked: list[tuple[str, list[dict[str, str]]]]

    def _compose(self, state, beat, *args, **kwargs):
        messages = super()._compose(state, beat, *args, **kwargs)
        self.asked.append((beat.node.id, messages))
        return messages


class Asker:
    """Plays single turns of a package.

    Args:
        package_dir: The package folder.

    Raises:
        PackageError: The package has issues.
    """

    def __init__(self, package_dir: Path) -> None:
        checked, game = open_table(package_dir)
        self.package: CompiledPackage = checked.package
        self.engine = _Table(game)
        self.scenes = {node: ref for ref, node in self.engine.rules.node_ids.items()}
        self.party = list(self.package.party.pcs) if self.package.party else []

    def turn(self, scene: str, action: str = "", outcome: str = "", *, enter: bool = False,
             walk: str = "") -> Turn:
        """Play one turn on a new session that stands in a scene.

        Args:
            scene: The scene, as ``evening/scene``.
            action: The action's id; without one the player says something the scene has no
                action for.
            outcome: The outcome the action's check gives, as it is written in the scene.
            enter: The players come into the scene, and nobody says anything.
            walk: The scene they walk to.

        Returns:
            What happens.
        """
        engine = self.engine
        engine.asked = []
        state = engine.create_session(rng_seed=1)
        state.current_node_id = engine.rules.node_ids[scene]
        state.started = not enter
        engine.ai.mock_reply(ANSWER)
        seat = self.party[0] if self.party else ""
        if enter:
            move = Move("start")
        elif action:
            move = Move("act", seat, action)
        else:
            move = Move("walk" if walk else "line", seat,
                        to=engine.rules.node_ids[walk] if walk else "")
        engine.fresh(_Outcome(self._tiers(scene, action, outcome)) if outcome else None)
        try:
            with quiet():
                result = asyncio.run(engine.process_turn(state.session_id, move.event()))
        except Exception as exc:  # noqa: BLE001  the map shows what stops it at the table
            return Turn(problem=f"{type(exc).__name__}: {exc}")
        finally:
            engine.forget(state.session_id)
        asked = iter(engine.asked)
        heard = []
        for segment in result.segments:
            ref = self.scenes.get(segment.node_id, segment.node_id)
            if segment.source is SegmentSource.GENERATED:
                node, messages = next(asked, (segment.node_id, []))
                heard.append(Heard(source="narrator", scene=self.scenes.get(node, node),
                                   messages=messages))
            else:
                heard.append(Heard(source="written", scene=ref, speaker=segment.speaker,
                                   text=segment.text))
        chosen = result.resolution is not None and result.resolution.action is not None
        return Turn(offered=chosen or not action, heard=heard, problem=engine.unasked,
                    ends_in=self.scenes.get(result.node_id, result.node_id))

    def _tiers(self, scene: str, action: str, outcome: str) -> list[str]:
        """The tiers of the ruleset that an outcome is written for, the most ordinary first."""
        written = next(a for a in self.package.scenes[scene].actions if a.id == action)
        if written.check is None:
            return []
        tiers = self.engine.ruleset.tiers(written.check.use)
        if any(tier.id == outcome for tier in tiers):
            return [outcome]
        group = [tier.id for tier in tiers
                 if tier.group == outcome and tier.id not in written.outcomes]
        middle = len(group) // 2  # they are listed from the best to the worst
        return group[middle:] + group[:middle]

    def look(self) -> list[Finding]:
        """Turns that fail, and direction that is never read, comes late or cannot be followed."""
        turns = {ref: self._all_turns(ref, scene) for ref, scene in self.package.scenes.items()}
        read = set[str]()
        unsure = set[str]()  # scenes a turn that fails or is not on offer yet could have read
        failed: dict[str, str] = {}
        for ref, played in turns.items():
            for (action, outcome), turn in played.items():
                read |= turn.reads()
                if turn.problem:
                    failed.setdefault(ref, turn.problem)
                if turn.problem or not turn.offered:
                    unsure |= {ref, *self._leads_to(ref, action, outcome)}
        found = [Finding(code="turn_fails", scene=ref, severe=True, detail=problem)
                 for ref, problem in failed.items()]
        flags = self._flags()
        for ref, scene in self.package.scenes.items():
            if not scene.direction.strip():
                continue
            if ref not in read | unsure:
                found.append(Finding(code="never_read", scene=ref))
                continue
            line = self._elsewhere(ref, scene, turns[ref])
            if line:
                found.append(Finding(code="wrong_turn", scene=ref, severe=True, detail=line))
            named = [flag for flag in flags if flag in scene.direction]
            if named:
                found.append(Finding(code="names_flags", scene=ref, detail=", ".join(named)))
        return found

    def _all_turns(self, ref: str, scene: SceneFile) -> dict[tuple[str, str], Turn]:
        turns = {("", "enter"): self.turn(ref, enter=True)}
        if not scene.end and not scene.route:
            turns["", "line"] = self.turn(ref)
        for action in scene.actions:
            for outcome in (action.outcomes if action.check else [""]):
                turns[action.id, outcome] = self.turn(ref, action.id, outcome)
        return turns

    def _leads_to(self, ref: str, action: str, outcome: str) -> set[str]:
        """Every scene named in an outcome's effects."""
        if not action:
            return set()
        written = next(a for a in self.package.scenes[ref].actions if a.id == action)
        effects = written.outcomes[outcome] if written.check else written.do
        text = " ".join(effect.model_dump_json(by_alias=True) for effect in effects)
        return {to for to in self.package.scenes if f'"{to}"' in text}

    def _elsewhere(self, ref: str, scene: SceneFile,
                   turns: dict[tuple[str, str], Turn]) -> str:
        """A line of direction about how a choice went, when no such turn reads it.

        The scene's direction is read in the turns that stay in the scene. A line that tells how
        a check went, or opens with an action's label, is about a turn; this gives the first such
        line of a scene where every such turn reads another scene's direction instead.
        """
        checks = {action.id for action in scene.actions if action.check}
        away = {action.id for action in scene.actions if all(
            turn.offered and not turn.problem and turn.ends_in != ref and ref not in turn.reads()
            for (ident, _), turn in turns.items() if ident == action.id)}
        labels = [_first_words(action.label) for action in scene.actions if action.id in away]
        for line in scene.direction.splitlines():
            low = line.lower()
            told = checks and checks <= away and any(
                word in low.replace(":", " ").split() for word in _RESULT_WORDS)
            if told or any(label and label in low for label in labels):
                return line.strip().lstrip("—- ")
        return ""

    def _flags(self) -> list[str]:
        """The names of the game's variables that only a file would use, such as ``met_lo``."""
        names = (ref.rpartition(".")[2] for ref in self.engine.rules.book.decls.variables)
        return sorted({name for name in names if "_" in name})


def _first_words(label: str) -> str:
    """The start of a label up to its first pause, when it is more than one word."""
    start = label.lower()
    for stop in ("—", ".", ",", ":", ";"):
        start = start.split(stop)[0]
    start = start.strip()
    return start if " " in start else ""
