"""Capture golden baseline files from the engine as it behaves today.

Two kinds of golden file pin the current behaviour, so that a refactor can be
shown to change nothing:

* ``prompts/<node_id>.txt``: the output of ``build_system_prompt`` for every
  node of a scenario, rendered against a fresh session.
* ``prompts_state/<node_id>__<variant>.txt``: the same prompt for a few
  CALLOUSED nodes against hand-built states, so the pressure directives, every
  Lo status, a lowered HP, a carried item and the Narrative State section are
  stored as text. The seeded walks only reach pressure 1 to 4 and lo_trust 2
  to 4 and never change HP.
* ``journals/seed_<n>.json``: a seeded session played with the mock services.
  A walker with its own seeded RNG picks one available action per turn and
  sends the action's id as the player's input, which the offline matcher
  resolves by exact id. The journal records the node sequence, every dice
  roll (faces, modifier, total, margin, tier), each turn's state changes
  (flags, pressure, lo_trust, HP, inventory, stat accumulator, crystallized
  stats, locations), a hash of the system prompt the narrator would see next,
  and the final state.
* ``messages/journals/seed_<n>.json``: for every turn of the same walk, the
  full message list the narrator call receives (system prompt, history and the
  user content with the dice narrative) together with its keyword arguments.
  A turn into or inside a node with scripted opening text is not narrated; its
  entry still holds the message list the engine builds for it, marked
  ``"narrated": false``.
* ``messages/nodes/<node_id>.json``: the message list the narrator receives
  when the player says a line that matches no action, in a fresh session
  standing on each node.

The turn loop mirrors ``voice_play.py``: the start node is entered with
``enter_node``, auto-transition nodes advance without input, and a turn into
a node with scripted opening text records that text instead of narrating.

The narrator calls are recorded by ``RecordingLLM``, a mock with a streaming
method. On a turn that is not narrated the walk still drains the engine's lazy
token stream, with the recorder set to yield nothing, so the engine builds and
hands over the message list while the session state stays exactly as if the
stream had been discarded.

Without GPS the engine appends an ambient daylight line to every narrator
call, taken from the system clock. The message goldens are rendered with that
clock frozen at ``FROZEN_NOW``, so they do not depend on the hour of the run.

Run from ``app/``::

    python -m tests.golden.capture
    python -m tests.golden.capture --extra C:/GALDR/docs/spel

The first form writes the CALLOUSED goldens into ``tests/golden/calloused``.
The second also writes the goldens for Fröväktarna evening 1 into
``golden_kvall1`` next to ``frovaktarna_kvall1.json``, outside the repository.

The evening 1 goldens have no version control of their own, so the repository
pins them with ``tests/golden/kvall1_sha256.json``, a SHA-256 per file. The
capture refuses to write into an existing ``golden_kvall1`` unless ``--force``
is given, and a forced write to the default location rewrites the manifest, so
a new evening 1 baseline always shows up as a change in git.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import hashlib
import json
import random
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from galdr.core.dice import SkillCheckResult
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.prompt_director import build_system_prompt
from galdr.core.state import GameState, InventoryItem
from galdr.services.mock_service import MockAIService

APP_DIR = Path(__file__).resolve().parents[2]
GOLDEN_DIR = Path(__file__).resolve().parent

CALLOUSED_SCENARIO = APP_DIR / "scenarios" / "calloused_prologue.json"
CALLOUSED_GOLDEN = GOLDEN_DIR / "calloused"
# Chosen so that together the walks take every reachable action and see both
# outcomes of every skill check. Two actions are unreachable today and stay
# uncovered: take_fragment (its flag condition expects False from a flag that
# is never set) and stand_alone (lo_trust never reaches 0 in the prologue).
CALLOUSED_SEEDS: tuple[int, ...] = (5, 6, 8, 15, 28, 44, 58, 70, 80, 163)
# Player context the seeded walks never reach. lo_aftermath gates its actions
# on lo_trust, so lo_trust 0 also stores the stand_alone action text. The
# terminal_resistance variant sets the flag take_fragment expects, which the
# prologue itself never does.
CALLOUSED_STATE_VARIANTS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("lo_aftermath", "lo_trust_0", {"lo_trust": 0}),
    ("lo_aftermath", "lo_trust_1", {"lo_trust": 1}),
    ("lo_aftermath", "lo_trust_5", {"lo_trust": 5}),
    ("the_fall", "pressure_05", {"pressure": 5}),
    ("the_fall", "pressure_08", {"pressure": 8}),
    ("the_fall", "pressure_10", {"pressure": 10}),
    (
        "the_dark",
        "wounded_carrying",
        {
            "hp": 11,
            "inventory": ["Console fragment"],
            "flags": {"prologue_begun": True, "fell_through": True},
        },
    ),
    (
        "terminal_resistance",
        "fragment_flag_false",
        {"flags": {"took_console_fragment": False}},
    ),
)

KVALL1_FILE = "frovaktarna_kvall1.json"
KVALL1_GOLDEN_DIRNAME = "golden_kvall1"
KVALL1_MANIFEST = GOLDEN_DIR / "kvall1_sha256.json"
# Seeds 1 to 12 already take every action and both outcomes of every check.
KVALL1_SEEDS: tuple[int, ...] = tuple(range(1, 13))

MAX_TURNS = 60
CHARACTER_NAME = "Traveler"
# A free line that matches no action in either scenario, for the per-node
# message lists.
UNMATCHED_LINE = "Hmm."
# The local time the ambient daylight line is computed from (phase "midday").
FROZEN_NOW = datetime(2026, 11, 27, 13, 0, 0)


# ---------------------------------------------------------------------------
# Frozen clock
# ---------------------------------------------------------------------------

class _FrozenDatetime(datetime):
    """``datetime`` whose ``now`` always returns ``FROZEN_NOW``."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        if tz is None:
            return FROZEN_NOW
        return FROZEN_NOW.replace(tzinfo=tz)


@contextlib.contextmanager
def frozen_clock() -> Iterator[None]:
    """Freeze the clock the ambient daylight line reads, for the duration."""
    from galdr.ambient import daylight

    original = daylight.datetime
    daylight.datetime = _FrozenDatetime
    try:
        yield
    finally:
        daylight.datetime = original


# ---------------------------------------------------------------------------
# Recording narrator
# ---------------------------------------------------------------------------

class RecordingLLM(MockAIService):
    """Mock LLM that records every call it receives.

    ``generate_text`` answers like ``MockAIService``. ``generate_text_stream``
    yields the same answer as one chunk, or nothing while ``silent`` is set,
    so a drained stream leaves no dialog entry behind.
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []
        self.silent = False

    def _record(self, messages: list[dict[str, str]], kwargs: dict[str, Any]) -> None:
        self.calls.append({
            "narrated": not self.silent,
            "kwargs": dict(sorted(kwargs.items())),
            "messages": copy.deepcopy(messages),
        })

    async def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self._record(messages, kwargs)
        return await super().generate_text(messages, **kwargs)

    async def generate_text_stream(
        self, messages: list[dict[str, str]], **kwargs: Any
    ) -> AsyncIterator[str]:
        self._record(messages, kwargs)
        if not self.silent:
            yield self.next_response

    def take_calls(self) -> list[dict[str, Any]]:
        """Return the calls recorded since the last take and forget them."""
        calls, self.calls = self.calls, []
        return calls


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

def _dump_json(data: Any) -> str:
    """Serialise to the canonical golden form: indented UTF-8 JSON, one final newline."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _prompt_sha256(scenario: Scenario, state: GameState) -> str:
    """Hash the system prompt for the session's current node.

    Args:
        scenario: The loaded scenario.
        state: The session state.

    Returns:
        The hex SHA-256 of the UTF-8 prompt, or an empty string when the
        current node does not exist.
    """
    node = scenario.get_node(state.current_node_id)
    if node is None:
        return ""
    prompt = build_system_prompt(scenario, node, state)
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _dice_record(result: SkillCheckResult | None) -> dict[str, Any] | None:
    """Reduce a skill check to the fields the golden journal pins.

    Args:
        result: The skill check of the turn, if any.

    Returns:
        A plain dict, or None when the turn rolled no dice.
    """
    if result is None:
        return None
    return {
        "ability": result.ability.value,
        "dc": result.dc,
        "faces": list(result.roll.rolls),
        "modifier": result.ability_modifier,
        "total": result.total,
        "margin": result.margin,
        "tier": result.narrative_quality,
        "success": result.success,
        "natural_20": result.critical_success,
        "natural_1": result.critical_failure,
    }


def _snapshot(state: GameState) -> dict[str, Any]:
    """Flatten the game-relevant state into dotted keys.

    Session ids, timestamps, dialog and inventory item ids are left out: they
    are random or carry no game mechanics.

    Args:
        state: The session state.

    Returns:
        A flat dict from dotted key to value.
    """
    char = state.character
    flat: dict[str, Any] = {
        "node": state.current_node_id,
        "hp": char.hp,
        "max_hp": char.max_hp,
        "pressure": char.pressure,
        "lo_trust": char.lo_trust,
        "inventory": [item.name for item in char.inventory],
        "time_of_day": state.world.time_of_day,
        "weather": state.world.weather,
    }
    for ability, score in char.stats.model_dump().items():
        flat[f"stats.{ability}"] = score
    for stat, weight in char.stat_accumulator.items():
        flat[f"stat_accumulator.{stat}"] = weight
    for key, value in state.narrative_flags.flags.items():
        flat[f"flags.{key}"] = value
    for loc_id, loc in state.world.locations.items():
        flat[f"locations.{loc_id}"] = loc.visit_count
    return flat


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Keys whose value changed between two snapshots; removed keys map to None."""
    changes: dict[str, Any] = {}
    for key, value in after.items():
        if key not in before or before[key] != value:
            changes[key] = value
    for key in before:
        if key not in after:
            changes[key] = None
    return changes


# ---------------------------------------------------------------------------
# Seeded walk
# ---------------------------------------------------------------------------

async def _drain(token_stream: AsyncIterator[str], ai: RecordingLLM, narrated: bool) -> None:
    """Run the engine's lazy narrator stream to its end.

    Args:
        token_stream: The stream ``process_input_stream`` returned.
        ai: The recorder the engine calls.
        narrated: False for a turn the voice loop does not narrate; the
            recorder then yields nothing, so no dialog entry is written.
    """
    ai.silent = not narrated
    try:
        async for _ in token_stream:
            pass
    finally:
        ai.silent = False


async def run_walk(
    scenario: Scenario, seed: int, max_turns: int = MAX_TURNS
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Play one seeded session with the mock services and journal it.

    Args:
        scenario: The scenario to play.
        seed: Seed for both the session's dice RNG and the walker's RNG.
        max_turns: Upper bound on loop iterations before the walk stops.

    Returns:
        The journal and the narrator message log, both JSON-serialisable.
    """
    ai = RecordingLLM()
    engine = GaldrEngine(scenario=scenario, llm=ai, tts=ai)
    state = engine.create_session(CHARACTER_NAME, rng_seed=seed)
    sid = state.session_id
    walker = random.Random(f"walk:{seed}")

    turns: list[dict[str, Any]] = []
    message_turns: list[dict[str, Any]] = []
    previous = _snapshot(state)

    def record(entry: dict[str, Any]) -> None:
        nonlocal previous
        current = _snapshot(state)
        entry["changes"] = _diff(previous, current)
        entry["prompt_sha256"] = _prompt_sha256(scenario, state)
        previous = current
        turns.append(entry)
        message_turns.append({
            "turn": entry["turn"],
            "kind": entry["kind"],
            "node": entry["node"],
            "calls": ai.take_calls(),
        })

    await engine.enter_node(sid)
    record({"turn": 0, "kind": "enter", "node": state.current_node_id})

    end = "max_turns"
    for turn in range(1, max_turns + 1):
        node = scenario.get_node(state.current_node_id)
        if node is None:
            end = "missing_node"
            break
        if state.current_node_id in scenario.end_nodes:
            end = "end_node"
            break

        if not node.actions and node.auto_next:
            state.current_node_id = node.auto_next
            await engine.enter_node(sid)
            record({"turn": turn, "kind": "auto", "from": node.id, "node": state.current_node_id})
            continue

        available = node.get_available_actions(state)
        if not available:
            end = "no_actions"
            break

        action = walker.choice(available)
        prev_node_id = state.current_node_id
        partial, token_stream = await engine.process_input_stream(sid, action.id)
        new_node = scenario.get_node(state.current_node_id)

        if new_node is not None and new_node.opening_text and state.current_node_id != prev_node_id:
            await _drain(token_stream, ai, narrated=False)
            state.record_dialog(
                new_node.voice.character_name,
                new_node.opening_text,
                node_id=new_node.id,
                emotion=new_node.voice.emotion,
            )
        elif new_node is not None and new_node.opening_text:
            await _drain(token_stream, ai, narrated=False)
        else:
            await _drain(token_stream, ai, narrated=True)

        record({
            "turn": turn,
            "kind": "choose",
            "from": prev_node_id,
            "available": [a.id for a in available],
            "action": action.id,
            "dice": _dice_record(partial.dice_result),
            "node": state.current_node_id,
        })
    else:
        if state.current_node_id in scenario.end_nodes:
            end = "end_node"

    journal = {
        "scenario": scenario.id,
        "scenario_version": scenario.version,
        "seed": seed,
        "max_turns": max_turns,
        "end": end,
        "node_sequence": [t["node"] for t in turns],
        "turns": turns,
        "final": _snapshot(state),
    }
    messages = {
        "scenario": scenario.id,
        "seed": seed,
        "turns": message_turns,
    }
    return journal, messages


async def node_messages(scenario: Scenario, node_id: str) -> dict[str, Any]:
    """Record what the narrator receives for an unmatched line on one node.

    Args:
        scenario: The loaded scenario.
        node_id: The node a fresh session is placed on.

    Returns:
        The input line and the recorded narrator calls.
    """
    ai = RecordingLLM()
    engine = GaldrEngine(scenario=scenario, llm=ai, tts=ai)
    state = engine.create_session(CHARACTER_NAME, rng_seed=0)
    state.current_node_id = node_id
    _, token_stream = await engine.process_input_stream(state.session_id, UNMATCHED_LINE)
    await _drain(token_stream, ai, narrated=True)
    return {
        "scenario": scenario.id,
        "node": node_id,
        "input": UNMATCHED_LINE,
        "calls": ai.take_calls(),
    }


# ---------------------------------------------------------------------------
# Golden file sets
# ---------------------------------------------------------------------------

def render_prompts(scenario: Scenario) -> dict[str, str]:
    """Render ``build_system_prompt`` for every node against a fresh session.

    Args:
        scenario: The loaded scenario.

    Returns:
        Relative golden path to file content.
    """
    files: dict[str, str] = {}
    for node_id, node in scenario.nodes.items():
        state = GameState(rng_seed=0)
        state.character.name = CHARACTER_NAME
        state.current_node_id = node_id
        files[f"prompts/{node_id}.txt"] = build_system_prompt(scenario, node, state)
    return files


def _variant_state(node_id: str, overrides: dict[str, Any]) -> GameState:
    """Build a fresh session state with hand-set player context.

    Args:
        node_id: The node the session stands on.
        overrides: Any of ``pressure``, ``lo_trust``, ``hp``, ``inventory``
            (item names) and ``flags`` (key to value).

    Returns:
        The prepared state.
    """
    state = GameState(rng_seed=0)
    state.character.name = CHARACTER_NAME
    state.current_node_id = node_id
    char = state.character
    if "pressure" in overrides:
        char.pressure = overrides["pressure"]
    if "lo_trust" in overrides:
        char.lo_trust = overrides["lo_trust"]
    if "hp" in overrides:
        char.hp = overrides["hp"]
    for name in overrides.get("inventory", ()):
        char.inventory.append(InventoryItem(id=name.lower().replace(" ", "_"), name=name))
    for key, value in overrides.get("flags", {}).items():
        state.narrative_flags.flags[key] = value
    return state


def render_state_prompts(
    scenario: Scenario,
    variants: tuple[tuple[str, str, dict[str, Any]], ...],
) -> dict[str, str]:
    """Render ``build_system_prompt`` against hand-built states.

    Args:
        scenario: The loaded scenario.
        variants: ``(node_id, variant_name, overrides)`` triples, see
            ``_variant_state``.

    Returns:
        Relative golden path to file content.
    """
    files: dict[str, str] = {}
    for node_id, name, overrides in variants:
        node = scenario.nodes[node_id]
        state = _variant_state(node_id, overrides)
        files[f"prompts_state/{node_id}__{name}.txt"] = build_system_prompt(scenario, node, state)
    return files


def render_node_messages(scenario: Scenario) -> dict[str, str]:
    """Record the narrator's message list for an unmatched line on every node.

    Args:
        scenario: The loaded scenario.

    Returns:
        Relative golden path to file content.
    """
    with frozen_clock():
        return {
            f"messages/nodes/{node_id}.json": _dump_json(asyncio.run(node_messages(scenario, node_id)))
            for node_id in scenario.nodes
        }


def render_journals(scenario: Scenario, seeds: tuple[int, ...]) -> dict[str, str]:
    """Play one seeded walk per seed and serialise its journal and message log.

    Args:
        scenario: The loaded scenario.
        seeds: The seeds to play.

    Returns:
        Relative golden path to file content.
    """
    files: dict[str, str] = {}
    for seed in seeds:
        with frozen_clock():
            journal, messages = asyncio.run(run_walk(scenario, seed))
        files[f"journals/seed_{seed:02d}.json"] = _dump_json(journal)
        files[f"messages/journals/seed_{seed:02d}.json"] = _dump_json(messages)
    return files


def render_goldens(
    scenario_path: Path,
    seeds: tuple[int, ...],
    variants: tuple[tuple[str, str, dict[str, Any]], ...] = (),
) -> dict[str, str]:
    """Render the full golden set for one scenario file.

    Args:
        scenario_path: Path to the scenario JSON.
        seeds: The seeds to play.
        variants: Hand-built states to render prompts against, see
            ``render_state_prompts``.

    Returns:
        Relative golden path to file content, prompts first.
    """
    scenario = Scenario.load_from_file(scenario_path)
    files = render_prompts(scenario)
    files.update(render_state_prompts(scenario, variants))
    files.update(render_node_messages(scenario))
    files.update(render_journals(scenario, seeds))
    return files


def golden_manifest(files: dict[str, str]) -> dict[str, str]:
    """Hash a golden set file by file.

    Args:
        files: Relative path to content.

    Returns:
        Relative path to the hex SHA-256 of the UTF-8 content, sorted by path.
    """
    return {
        rel: hashlib.sha256(files[rel].encode("utf-8")).hexdigest()
        for rel in sorted(files)
    }


def ensure_writable(out_dir: Path, force: bool) -> None:
    """Refuse to overwrite an existing golden set unless forced.

    Args:
        out_dir: Directory the golden set would be written to.
        force: Whether overwriting an existing set is intended.

    Raises:
        FileExistsError: If ``out_dir`` already holds files and ``force`` is False.
    """
    if force or not out_dir.is_dir():
        return
    if any(p.is_file() for p in out_dir.rglob("*")):
        raise FileExistsError(
            f"{out_dir} already holds goldens; pass --force to replace the baseline"
        )


def write_goldens(files: dict[str, str], out_dir: Path) -> None:
    """Write a golden set as UTF-8 with LF line endings.

    Args:
        files: Relative path to content.
        out_dir: Directory the relative paths resolve against.
    """
    for rel, content in files.items():
        path = out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Capture golden baseline files.")
    parser.add_argument(
        "--out",
        type=Path,
        default=CALLOUSED_GOLDEN,
        help="Directory for the CALLOUSED goldens (default: tests/golden/calloused).",
    )
    parser.add_argument(
        "--extra",
        type=Path,
        default=None,
        help=f"Folder holding {KVALL1_FILE}; its goldens go to <folder>/{KVALL1_GOLDEN_DIRNAME}.",
    )
    parser.add_argument(
        "--extra-out",
        type=Path,
        default=None,
        help="Override the output directory for the evening 1 goldens.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing evening 1 baseline and rewrite its manifest.",
    )
    args = parser.parse_args()

    kvall1_out: Path | None = None
    if args.extra is not None:
        kvall1_out = args.extra_out or args.extra / KVALL1_GOLDEN_DIRNAME
        try:
            ensure_writable(kvall1_out, args.force)
        except FileExistsError as exc:
            parser.error(str(exc))

    write_goldens(
        render_goldens(CALLOUSED_SCENARIO, CALLOUSED_SEEDS, CALLOUSED_STATE_VARIANTS),
        args.out,
    )
    print(f"CALLOUSED goldens written to {args.out}")

    if kvall1_out is not None:
        files = render_goldens(args.extra / KVALL1_FILE, KVALL1_SEEDS)
        write_goldens(files, kvall1_out)
        print(f"Evening 1 goldens written to {kvall1_out}")
        if args.extra_out is None:
            with KVALL1_MANIFEST.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(_dump_json(golden_manifest(files)))
            print(f"Evening 1 manifest written to {KVALL1_MANIFEST}")


if __name__ == "__main__":
    main()
