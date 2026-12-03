"""The text runner behind ``galdr play``: a game at the keyboard, without audio.

``galdr play`` takes a game package folder, its ``build/compiled.json`` or a
format 1 scenario file::

    galdr play path/to/game --seed 7
    galdr play path/to/scenario.json --show-direction

Each line typed is one turn. Several players share the keyboard by starting
a line with a name and a colon, ``Ines: I force the hatch``; the name is the
turn's seat, which the journal records and the ``outcome`` narrator input
names as the actor. A quit word or the end of the input ends the session.

Every line the runner writes itself comes from the game's language package
(``engine_lines.play_*``), so a Swedish game is played without an English
line from the engine. ``--llm mock`` (the default) needs no keys and costs
nothing; with ``--show-direction`` every request the narrator model would get
is printed in full, and each ``--mock-reply`` gives the mock narrator's next
reply in words, in order. Without one, or once they run out, the mock says
``engine_lines.play_mock_reply`` in the game's language. ``--llm azure`` and ``--llm openai`` use the keys in
``app/.env``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import TextIO

from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, Segment, TurnResult
from galdr.pkg.bridge import load_game
from galdr.pkg.lang import Lang
from galdr.runtime.journal import TurnJournal
from galdr.services.interfaces import LLMService
from galdr.services.mock_service import MockAIService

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


def describe(result: TurnResult, lang: Lang) -> str:
    """One line on what the engine decided, in the game's language.

    Args:
        result: The turn's result.
        lang: The game's language package.

    Returns:
        The matched action by label (or that there was none), the check's
        ability and result tier, the scenes entered, a blocked move and a
        checkpoint, in brackets; an empty string when the turn decided
        nothing to report.
    """
    parts: list[str] = []
    resolution = result.resolution
    if resolution is not None:
        if resolution.action is not None:
            parts.append(lang.text("engine_lines.play_action", label=resolution.action.label))
        else:
            parts.append(lang.text("engine_lines.play_no_action"))
        if resolution.dice is not None:
            dice = resolution.dice
            parts.append(lang.text(
                "engine_lines.play_check",
                ability=lang.text(f"prompt.abilities.{dice.ability.value}"),
                tier=lang.text(f"engine_lines.play_tier_{dice.narrative_quality}"),
            ))
    if result.path:
        parts.append(lang.text("engine_lines.play_path", path=" > ".join(result.path)))
    parts.extend(lang.text("engine_lines.play_blocked", scene=node) for node in result.blocked)
    if result.checkpoint:
        parts.append(lang.text("engine_lines.play_checkpoint"))
    return "[" + "; ".join(parts) + "]" if parts else ""


async def play(
    path: Path,
    read_line: LineReader,
    out: TextIO,
    seed: int | None = None,
    llm: str = "mock",
    show_direction: bool = False,
    journal_path: Path | None = None,
    wait_after_seconds: float | None = None,
    mock_replies: list[str] | None = None,
) -> TurnResult:
    """Play a game as text until its end, a quit word or the end of input.

    Args:
        path: A game package folder, a ``compiled.json`` or a format 1
            scenario JSON.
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
    game = load_game(path)
    narrator, intent = build_models(llm, show_direction, out, mock_replies)
    engine = GaldrEngine(
        game.scenario, narrator, narrator, intent_llm=intent,
        journal=TurnJournal(journal_path) if journal_path else None,
        wait_after_seconds=wait_after_seconds, package=game.package,
    )
    lang = engine.lang
    if isinstance(narrator, MockAIService):
        narrator.next_response = lang.text("engine_lines.play_mock_reply")
    state = engine.create_session(rng_seed=seed)
    out.write(lang.text("engine_lines.play_title", title=game.scenario.title, seed=state.rng_seed))
    out.write("\n")

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        if stream is None:
            out.write(f"{segment.speaker}: {segment.text}\n")
            return
        out.write(f"{segment.speaker}: ")
        async for sentence in stream:
            out.write(sentence + " ")
        out.write("\n")

    separator = lang.pack.list_join.sep
    result = await engine.process_turn(state.session_id, InputEvent.start(), sink=sink)
    while not result.ended and not result.error:
        if result.available_actions:
            options = separator.join(a["label"] for a in result.available_actions)
            out.write("  " + lang.text("engine_lines.play_options", options=options) + "\n")
        line = await read_line()
        if line is None or lang.is_phrase(line, "meta.quit"):
            break
        if not line.strip():
            continue
        result = await engine.process_turn(state.session_id, parse_line(line), sink=sink)
        note = describe(result, lang)
        if note:
            out.write(note + "\n")
    if result.error:
        out.write("[" + lang.text("engine_lines.play_error", code=result.error) + "]\n")
    elif result.ended:
        out.write("[" + lang.text("engine_lines.play_end") + "]\n")
    return result


async def read_stdin() -> str | None:
    """Read one line from the keyboard without blocking the event loop."""
    try:
        return await asyncio.to_thread(input, "> ")
    except EOFError:
        return None
