"""GALDR text runner: play a scenario at the keyboard, without audio.

Run from ``app/`` (the scenario path is resolved against the working directory):

    python play_text.py --scenario scenarios/calloused_prologue.json --seed 7
    python play_text.py --scenario scenarios/calloused_prologue.json --show-direction

Each line you type is one turn. Several players share the keyboard by starting
a line with a name and a colon, ``Ines: I force the hatch``; the name is the
turn's seat, which the journal records and the ``outcome`` narrator input
names as the actor. ``quit`` or an empty input stream ends the session.

``--llm mock`` (the default) needs no keys and costs nothing; with
``--show-direction`` every request the narrator model would get is printed in
full, and each ``--mock-reply`` gives the mock narrator's next reply in
words, in order. ``--llm azure`` and ``--llm openai`` use the keys in ``app/.env``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).parent))

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent, Segment, TurnResult
from galdr.runtime.journal import TurnJournal
from galdr.services.interfaces import LLMService
from galdr.services.mock_service import MockAIService

QUIT_WORDS = {"quit", "exit"}
LineReader = Callable[[], Awaitable[str | None]]


def parse_line(line: str) -> InputEvent:
    """Turn a typed line into an input, with a seat when it starts with ``Name:``.

    Args:
        line: The typed line.

    Returns:
        A ``say`` input. ``Ines: open it`` gives seat ``Ines`` and text
        ``open it``; a line without a name before a colon has no seat.
    """
    name, sep, rest = line.partition(":")
    name = name.strip()
    if sep and name and " " not in name and rest.strip():
        return InputEvent(text=rest.strip(), seat=name)
    return InputEvent.say(line.strip())


class _ShowingLLM:
    """Wraps a model and prints every request before it is sent."""

    def __init__(self, inner: LLMService, out: TextIO) -> None:
        self.inner = inner
        self.out = out

    def _show(self, messages: list[dict[str, str]], kwargs: dict) -> None:
        self.out.write(f"--- request {kwargs} ---\n")
        for message in messages:
            self.out.write(f"[{message['role']}]\n{message['content']}\n")
        self.out.write("--- end of request ---\n")

    async def generate_text(self, messages: list[dict[str, str]], **kwargs) -> str:
        self._show(messages, kwargs)
        return await self.inner.generate_text(messages, **kwargs)

    async def generate_text_stream(self, messages: list[dict[str, str]], **kwargs):
        self._show(messages, kwargs)
        async for item in self.inner.generate_text_stream(messages, **kwargs):
            yield item


def build_models(
    kind: str, show_direction: bool, out: TextIO, mock_replies: list[str] | None = None
) -> tuple[LLMService, LLMService | None]:
    """The narrator and intent models for a ``--llm`` choice.

    Args:
        kind: ``mock``, ``azure`` or ``openai``.
        show_direction: Print every narrator request in full.
        out: Where requests are printed.
        mock_replies: The mock narrator's written replies, in order.

    Returns:
        The narrator model and the intent model; the intent model is None for
        the mock, so the offline word matcher resolves input.
    """
    if kind == "mock":
        mock = MockAIService(show_prompt=out if show_direction else None, replies=mock_replies)
        return mock, None
    from galdr.config import settings

    if kind == "azure":
        from galdr.services.azure_service import AzureOpenAIService

        model: LLMService = AzureOpenAIService(
            api_key=settings.azure_openai_api_key,
            endpoint=settings.azure_openai_endpoint,
            deployment=settings.azure_openai_deployment,
            api_version=settings.azure_openai_api_version,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
    else:
        from galdr.services.openai_service import OpenAIService

        model = OpenAIService(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
    narrator = _ShowingLLM(model, out) if show_direction else model
    return narrator, model


def _describe(result: TurnResult) -> str:
    """One line on what the engine decided, for the player at the keyboard."""
    parts: list[str] = []
    resolution = result.resolution
    if resolution is not None:
        if resolution.action is not None:
            parts.append(f"action {resolution.action.id} ({resolution.method})")
        else:
            parts.append("no action")
        if resolution.dice is not None:
            dice = resolution.dice
            parts.append(f"{dice.ability.value} check: {dice.narrative_quality}")
    if result.path:
        parts.append("to " + " > ".join(result.path))
    parts.extend(f"blocked: {node}" for node in result.blocked)
    if result.checkpoint:
        parts.append("checkpoint")
    return "[" + "; ".join(parts) + "]" if parts else ""


async def play(
    scenario_path: Path,
    read_line: LineReader,
    out: TextIO,
    seed: int | None = None,
    llm: str = "mock",
    show_direction: bool = False,
    journal_path: Path | None = None,
    wait_after_seconds: float | None = None,
    mock_replies: list[str] | None = None,
) -> TurnResult:
    """Play a scenario as text until an end node, a quit word or the end of input.

    Args:
        scenario_path: The scenario JSON.
        read_line: Returns the next typed line, or None at the end of input.
        out: Where the game is written.
        seed: The dice seed, or None to draw one.
        llm: ``mock``, ``azure`` or ``openai``.
        show_direction: Print every narrator request in full.
        journal_path: A JSONL file for the turn journal, or None.
        wait_after_seconds: Seconds without a first narrated sentence before
            the scenario's ``wait_line`` is said, or None to never say it.
        mock_replies: The mock narrator's written replies, in order.

    Returns:
        The last turn's result.
    """
    narrator, intent = build_models(llm, show_direction, out, mock_replies)
    engine = GaldrEngine(
        Scenario.load_from_file(scenario_path), narrator, narrator, intent_llm=intent,
        journal=TurnJournal(journal_path) if journal_path else None,
        wait_after_seconds=wait_after_seconds,
    )
    state = engine.create_session(rng_seed=seed)
    out.write(f"{engine.scenario.title} (seed {state.rng_seed})\n")

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        if stream is None:
            out.write(f"{segment.speaker}: {segment.text}\n")
            return
        out.write(f"{segment.speaker}: ")
        async for sentence in stream:
            out.write(sentence + " ")
        out.write("\n")

    result = await engine.process_turn(state.session_id, InputEvent.start(), sink=sink)
    while not result.ended and not result.error:
        if result.available_actions:
            out.write("  options: " + ", ".join(a["label"] for a in result.available_actions) + "\n")
        line = await read_line()
        if line is None or line.strip().lower() in QUIT_WORDS:
            break
        if not line.strip():
            continue
        result = await engine.process_turn(state.session_id, parse_line(line), sink=sink)
        note = _describe(result)
        if note:
            out.write(note + "\n")
    if result.error:
        out.write(f"[{result.error}]\n")
    elif result.ended:
        out.write("[the end]\n")
    return result


async def _read_stdin() -> str | None:
    """Read one line from the keyboard without blocking the event loop."""
    try:
        return await asyncio.to_thread(input, "> ")
    except EOFError:
        return None


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point.

    Args:
        argv: The arguments, or None to read them from the command line.
    """
    parser = argparse.ArgumentParser(description="GALDR text runner")
    parser.add_argument("--scenario", required=True, type=Path,
                        help="Path to the scenario JSON, relative to the working directory")
    parser.add_argument("--seed", type=int, default=None, help="Dice seed (default: random, printed)")
    parser.add_argument("--llm", choices=("mock", "azure", "openai"), default="mock",
                        help="Narrator model (default: mock, no keys needed)")
    parser.add_argument("--show-direction", action="store_true",
                        help="Print every request the narrator model gets")
    parser.add_argument("--mock-reply", action="append", default=None, metavar="TEXT",
                        help="The mock narrator's next reply, word for word; repeat for later replies")
    parser.add_argument("--journal", type=Path, default=None,
                        help="Write every turn to this JSONL file (holds the players' lines in full)")
    args = parser.parse_args(argv)
    scenario_path = args.scenario.expanduser().resolve()
    if not scenario_path.is_file():
        parser.error(f"scenario file not found: {scenario_path}")
    if args.mock_reply and args.llm != "mock":
        parser.error("--mock-reply needs --llm mock")
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    journal_path = args.journal.expanduser().resolve() if args.journal else None
    from galdr.config import settings

    try:
        asyncio.run(play(
            scenario_path, _read_stdin, sys.stdout, seed=args.seed, llm=args.llm,
            show_direction=args.show_direction, journal_path=journal_path,
            wait_after_seconds=settings.wait_line_after_seconds,
            mock_replies=args.mock_reply,
        ))
    except KeyboardInterrupt:
        print("\n[interrupted]")


if __name__ == "__main__":
    main()
