"""Capture golden baseline files from the engine as it behaves today.

Two kinds of golden file pin the current behaviour, so that a refactor can be
shown to change nothing:

* ``prompts/<node_id>.txt``: the narrator's system message for every node of
  a scenario, rendered against a fresh session by the scenario's composer:
  the stable and scene slots of ``galdr.regi.composer``, or
  ``build_system_prompt`` of the legacy composer for CALLOUSED's format 1 file.
* ``prompts_state/<node_id>__<variant>.txt``: the same prompt for a few nodes
  of that file against hand-built states, so the pressure directives, every
  Lo status, a lowered HP, a carried item and the Narrative State section are
  stored as text. The seeded walks only reach pressure 1 to 4 and lo_trust 2
  to 4 and never change HP.
* ``journals/seed_<n>.json``: a seeded session played with the mock services
  through ``GaldrEngine.process_turn``, one entry per turn. Turn 0 is the
  start signal. A walker with its own seeded RNG then picks one available
  action per turn and says the action's id, which the offline matcher
  resolves by exact id. Each entry records the nodes entered during the turn
  (``auto_next`` hops included), the dice roll (faces, modifier, total,
  margin, tier), the speech as source, kind and node per segment, the state
  changes (flags, pressure, lo_trust, HP, inventory, stat accumulator,
  crystallized stats, locations) and a hash of the system prompt for the node
  the turn ends in. The journal ends with the final state.
* ``messages/journals/seed_<n>.json``: for every turn of the same walk, each
  narrator call with its full message list (system prompt, history and the
  user content with the dice narrative) and its keyword arguments.
* ``messages/nodes/<node_id>.json``: the message list the narrator receives
  when the player says a line that matches no action, in a fresh session
  standing on each node. These pin the composer, so they are rendered on a
  copy of the scenario without scripted opening texts, which never reach the
  narrator's messages, with ``unmatched_input`` set to ``generate`` and
  without end nodes: every node, the end node included, then answers the
  line with a generated reply instead of the listen line or the end.

The engine owns the turn rules, so the walk has none of its own: it sends
inputs and records what ``process_turn`` returns. The narrator calls are
recorded by ``RecordingLLM``, a mock with a streaming method.

CALLOUSED turns on the daylight source, so without GPS the engine appends an
ambient daylight line to every narrator call, taken from the system clock.
The message goldens are rendered with that clock frozen at ``FROZEN_NOW``, so
they do not depend on the hour of the run. Evening 1 turns on no source.

Run from ``app/``::

    python -m tests.golden.capture
    python -m tests.golden.capture --extra C:/GALDR/docs/spel

The first form writes two sets. ``tests/golden/calloused`` is CALLOUSED as it is
played, from ``packages/games/calloused``; its text changes when the game's text
does. ``tests/golden/calloused_format1`` is the earlier prologue, from
``scenarios/calloused_prologue.json``, which the voice loop and the server still
load; ``galdr migrate`` writes that file as a package that renders the same
bytes, which ``test_golden.py`` checks. The second also writes the goldens for Fröväktarna evening 1 into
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

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import format1_counter
from galdr.core.state import GameState, InventoryItem
from galdr.core.turn import InputEvent, TurnResult
from galdr.pkg.game import Game, load_game
from galdr.rules.checks import CheckResult
from galdr.services.mock_service import MockAIService

APP_DIR = Path(__file__).resolve().parents[2]
GOLDEN_DIR = Path(__file__).resolve().parent

CALLOUSED_PACKAGE = APP_DIR.parent / "packages" / "games" / "calloused"
CALLOUSED_GOLDEN = GOLDEN_DIR / "calloused"
# Chosen so that together the walks take every action and see both outcomes of
# every skill check.
CALLOUSED_SEEDS: tuple[int, ...] = (3, 7, 9, 14, 19, 44, 50, 64, 72, 80, 85, 86, 94)
# The walks whose requests to the narrator are stored word for word.
CALLOUSED_LOGGED: tuple[int, ...] = (9, 86)

# The earlier prologue, in format 1.
FORMAT1_SCENARIO = APP_DIR / "scenarios" / "calloused_prologue.json"
FORMAT1_GOLDEN = GOLDEN_DIR / "calloused_format1"
# Chosen so that together the walks take every reachable action and see both
# outcomes of every skill check. Two actions are unreachable today and stay
# uncovered: take_fragment (its flag condition expects False from a flag that
# is never set) and stand_alone (lo_trust never reaches 0 in the prologue).
FORMAT1_SEEDS: tuple[int, ...] = (5, 6, 8, 15, 28, 44, 58, 70, 80, 163)
# Player context the seeded walks never reach. lo_aftermath gates its actions
# on lo_trust, so lo_trust 0 also stores the stand_alone action text. The
# terminal_resistance variant sets the flag take_fragment expects, which the
# prologue itself never does.
FORMAT1_STATE_VARIANTS: tuple[tuple[str, str, dict[str, Any]], ...] = (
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
    yields the same answer as one chunk. Each record carries ``"narrated":
    true``: the engine calls the narrator only for speech, and the key keeps
    the records in the form of the first baseline.
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []

    def _record(self, messages: list[dict[str, str]], kwargs: dict[str, Any]) -> None:
        self.calls.append({
            "narrated": True,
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


def _prompt_sha256(engine: GaldrEngine, state: GameState) -> str:
    """Hash the system prompt for the session's current node.

    Args:
        engine: The engine playing the session, whose composer renders it.
        state: The session state.

    Returns:
        The hex SHA-256 of the UTF-8 prompt, or an empty string when the
        current node does not exist.
    """
    node = engine.scenario.get_node(state.current_node_id)
    if node is None:
        return ""
    prompt = engine.system_prompt(node, state)
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _dice_record(result: CheckResult | None) -> dict[str, Any] | None:
    """Reduce a skill check to the fields the golden journal pins.

    Args:
        result: The skill check of the turn, if any.

    Returns:
        A plain dict, or None when the turn rolled no dice.
    """
    if result is None:
        return None
    return {
        "ability": result.ability,
        "dc": result.dc,
        "faces": list(result.faces),
        "modifier": result.modifier,
        "total": result.total,
        "margin": result.margin,
        "tier": result.tier,
        "success": result.success,
        "natural_20": result.natural == "highest",
        "natural_1": result.natural == "lowest",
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
    char = state.pc()
    flat: dict[str, Any] = {
        "node": state.current_node_id,
        "hp": char.hp,
        "max_hp": char.max_hp,
        "pressure": format1_counter(state, "pressure"),
        "lo_trust": format1_counter(state, "lo_trust"),
        "inventory": [item.name for item in char.inventory],
        "time_of_day": state.world.time_of_day,
        "weather": state.world.weather,
    }
    for ability, score in char.stats.items():
        flat[f"stats.{ability}"] = score
    for stat, weight in char.stat_accumulator.items():
        flat[f"stat_accumulator.{stat}"] = weight
    for key, value in state.narrative_flags.flags.items():
        flat[f"flags.{key}"] = value
    for loc_id, loc in state.world.locations.items():
        flat[f"locations.{loc_id}"] = loc.visit_count
    for path, value in state.variables.items():
        if path not in ("counter.pressure", "counter.lo_trust"):
            flat[path] = value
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

def _speech(result: TurnResult) -> list[str]:
    """The turn's segments as ``source:kind:node`` strings, in spoken order."""
    return [f"{s.source.value}:{s.kind.value}:{s.node_id}" for s in result.segments]


async def run_walk(
    game: Game, seed: int, max_turns: int = MAX_TURNS
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Play one seeded session with the mock services and journal it.

    Args:
        game: The game to play: a scenario, and its package when it has one.
        seed: Seed for both the session's dice RNG and the walker's RNG.
        max_turns: Upper bound on loop iterations before the walk stops.

    Returns:
        The journal and the narrator message log, both JSON-serialisable.
    """
    scenario = game.scenario
    ai = RecordingLLM()
    engine = GaldrEngine(scenario=scenario, llm=ai, tts=ai, package=game.package)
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
        entry["prompt_sha256"] = _prompt_sha256(engine, state)
        previous = current
        turns.append(entry)
        message_turns.append({
            "turn": entry["turn"],
            "kind": entry["kind"],
            "node": entry["node"],
            "calls": ai.take_calls(),
        })

    result = await engine.process_turn(sid, InputEvent.start())
    record({
        "turn": 0,
        "kind": "enter",
        "path": result.path,
        "speech": _speech(result),
        "node": state.current_node_id,
    })

    end = "max_turns"
    for turn in range(1, max_turns + 1):
        if result.error:
            end = "error"
            break
        if result.ended:
            end = "end_node"
            break
        if not result.available_actions:
            end = "no_actions"
            break

        available = [a["id"] for a in result.available_actions]
        action_id = walker.choice(available)
        prev_node_id = state.current_node_id
        result = await engine.process_turn(sid, InputEvent.say(action_id))
        record({
            "turn": turn,
            "kind": "choose",
            "from": prev_node_id,
            "available": available,
            "action": action_id,
            "dice": _dice_record(result.dice),
            "path": result.path,
            "speech": _speech(result),
            "node": state.current_node_id,
        })
    else:
        if result.ended:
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


def _without_openings(game: Game) -> Game:
    """A copy of the game whose scenario answers every unmatched line with a reply.

    Every scripted opening text is removed, ``unmatched_input`` is set to
    ``generate`` on the scenario and on every node, and the list of end nodes
    is emptied, since the engine takes no input on an end node.

    Args:
        game: The loaded game.

    Returns:
        The copy. Neither the opening texts, the policy nor the end nodes are
        part of the narrator's messages in a fresh session, so its composed
        messages equal the original's. A package is left as it is.
    """
    copy_ = game.scenario.model_copy(deep=True)
    copy_.unmatched_input = "generate"
    copy_.end_nodes = []
    for node in copy_.nodes.values():
        node.opening_text = ""
        node.unmatched_input = None
    return Game(scenario=copy_, package=game.package)


async def node_messages(game: Game, node_id: str) -> dict[str, Any]:
    """Record what the narrator receives for an unmatched line on one node.

    Args:
        game: The loaded game.
        node_id: The node a fresh session is placed on.

    Returns:
        The input line and the recorded narrator calls.
    """
    ai = RecordingLLM()
    copy_ = _without_openings(game)
    engine = GaldrEngine(scenario=copy_.scenario, llm=ai, tts=ai, package=copy_.package)
    state = engine.create_session(CHARACTER_NAME, rng_seed=0)
    state.current_node_id = node_id
    await engine.process_turn(state.session_id, InputEvent.say(UNMATCHED_LINE))
    return {
        "scenario": game.scenario.id,
        "node": node_id,
        "input": UNMATCHED_LINE,
        "calls": ai.take_calls(),
    }


# ---------------------------------------------------------------------------
# Golden file sets
# ---------------------------------------------------------------------------

def _engine(game: Game) -> GaldrEngine:
    """An engine for the game on the mock, used only to render system messages."""
    ai = MockAIService()
    return GaldrEngine(scenario=game.scenario, llm=ai, tts=ai, package=game.package)


def render_prompts(game: Game) -> dict[str, str]:
    """Render the narrator's system message for every node against a fresh session.

    Args:
        game: The loaded game.

    Returns:
        Relative golden path to file content.
    """
    engine = _engine(game)
    files: dict[str, str] = {}
    for node_id, node in game.scenario.nodes.items():
        state = engine.create_session(CHARACTER_NAME, rng_seed=0)
        state.current_node_id = node_id
        files[f"prompts/{node_id}.txt"] = engine.system_prompt(node, state)
    return files


def _variant_state(engine: GaldrEngine, node_id: str, overrides: dict[str, Any]) -> GameState:
    """Start a session with hand-set player context.

    Args:
        engine: The engine, which writes the game's start values.
        node_id: The node the session stands on.
        overrides: Any of ``pressure``, ``lo_trust``, ``hp``, ``inventory``
            (item names) and ``flags`` (key to value).

    Returns:
        The prepared state.
    """
    state = engine.create_session(CHARACTER_NAME, rng_seed=0)
    state.current_node_id = node_id
    char = state.pc()
    for name in ("pressure", "lo_trust"):
        if name in overrides:
            state.variables[f"counter.{name}"] = overrides[name]
    if "hp" in overrides:
        char.hp = overrides["hp"]
    for name in overrides.get("inventory", ()):
        char.inventory.append(InventoryItem(id=name.lower().replace(" ", "_"), name=name))
    for key, value in overrides.get("flags", {}).items():
        state.narrative_flags.flags[key] = value
    return state


def render_state_prompts(
    game: Game,
    variants: tuple[tuple[str, str, dict[str, Any]], ...],
) -> dict[str, str]:
    """Render the narrator's system message against hand-built states.

    Args:
        game: The loaded game.
        variants: ``(node_id, variant_name, overrides)`` triples, see
            ``_variant_state``.

    Returns:
        Relative golden path to file content.
    """
    engine = _engine(game)
    files: dict[str, str] = {}
    for node_id, name, overrides in variants:
        node = game.scenario.nodes[node_id]
        state = _variant_state(engine, node_id, overrides)
        files[f"prompts_state/{node_id}__{name}.txt"] = engine.system_prompt(node, state)
    return files


def render_node_messages(game: Game) -> dict[str, str]:
    """Record the narrator's message list for an unmatched line on every node.

    Args:
        game: The loaded game.

    Returns:
        Relative golden path to file content.
    """
    with frozen_clock():
        return {
            f"messages/nodes/{node_id}.json": _dump_json(asyncio.run(node_messages(game, node_id)))
            for node_id in game.scenario.nodes
        }


def render_journals(
    game: Game, seeds: tuple[int, ...], logged: tuple[int, ...] | None = None
) -> dict[str, str]:
    """Play one seeded walk per seed and serialise its journal and message log.

    Args:
        game: The loaded game.
        seeds: The seeds to play.
        logged: The seeds that also get a message log; None for all of them.

    Returns:
        Relative golden path to file content.
    """
    files: dict[str, str] = {}
    for seed in seeds:
        with frozen_clock():
            journal, messages = asyncio.run(run_walk(game, seed))
        files[f"journals/seed_{seed:02d}.json"] = _dump_json(journal)
        if logged is None or seed in logged:
            files[f"messages/journals/seed_{seed:02d}.json"] = _dump_json(messages)
    return files


def render_goldens(
    scenario_path: Path,
    seeds: tuple[int, ...],
    variants: tuple[tuple[str, str, dict[str, Any]], ...] = (),
    logged: tuple[int, ...] | None = None,
) -> dict[str, str]:
    """Render the full golden set for one scenario file or game package.

    Args:
        scenario_path: Path to the scenario JSON, or to a game package folder,
            which is played from its compiled form through its rules.
        seeds: The seeds to play.
        variants: Hand-built states to render prompts against, see
            ``render_state_prompts``.
        logged: The seeds that also get a message log; None for all of them.

    Returns:
        Relative golden path to file content, prompts first.
    """
    game = load_game(scenario_path)
    files = render_prompts(game)
    files.update(render_state_prompts(game, variants))
    files.update(render_node_messages(game))
    files.update(render_journals(game, seeds, logged))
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
        default=GOLDEN_DIR,
        help="Directory for the two CALLOUSED sets (default: tests/golden).",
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

    for name, files in (
        (CALLOUSED_GOLDEN.name,
         render_goldens(CALLOUSED_PACKAGE, CALLOUSED_SEEDS, logged=CALLOUSED_LOGGED)),
        (FORMAT1_GOLDEN.name,
         render_goldens(FORMAT1_SCENARIO, FORMAT1_SEEDS, FORMAT1_STATE_VARIANTS)),
    ):
        write_goldens(files, args.out / name)
        print(f"CALLOUSED goldens written to {args.out / name}")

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
