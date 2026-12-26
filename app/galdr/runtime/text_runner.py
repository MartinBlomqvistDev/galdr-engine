"""The text runner behind ``galdr play``: a game at the keyboard, without audio.

``galdr play`` takes a game package folder, its ``build/compiled.json`` or a
format 1 scenario file::

    galdr play path/to/game --seed 7
    galdr play path/to/scenario.json --show-direction

Each line typed is one turn. Several players share the keyboard by starting
a line with a name and a colon, ``Ines: I force the hatch``; the name is the
turn's seat, which the journal records and the ``outcome`` narrator input
names as the actor. In a game with several player characters a line that
names none of them is no turn: the runner asks who says it. A quit word, with
or without a name before it, or the end of the input ends the session.

Every line the runner writes itself comes from the game's language package
(``engine_lines.play_*``), so a Swedish game is played without an English
line from the engine. The services come from a runtime profile through
``build_services``: ``--profile mock`` (the default) needs no keys and costs
nothing; with ``--show-direction`` every request the narrator model would get
is printed in full, and each ``--mock-reply`` gives the mock narrator's next
reply in words, in order. Without one, or once they run out, the mock says
``engine_lines.play_mock_reply`` in the game's language. Another profile,
such as ``azure`` or ``local``, reads its keys from ``app/.env``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import TextIO

from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, Segment, TurnResult
from galdr.pkg.game import load_game
from galdr.pkg.lang import Lang
from galdr.runtime.evening import Evening, GroupSave, take_up
from galdr.runtime.journal import TurnJournal
from galdr.runtime.metering import Metering
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.providers import Services, build_services, turn_options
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


def narrator_for(
    services: Services, show_direction: bool, out: TextIO, mock_replies: list[str] | None = None
) -> LLMService:
    """The narrator model of a profile's services, set up for the text runner.

    Args:
        services: The services the runtime profile names.
        show_direction: Print every narrator request in full.
        out: Where requests are printed.
        mock_replies: The mock narrator's written replies, in order.

    Returns:
        The narrator. The mock prints its own requests and takes the
        written replies; another model is wrapped so that its requests are
        printed before they are sent.

    Raises:
        ValueError: Written replies were given for a narrator that is not the mock.
    """
    narrator = services.narrate
    if isinstance(narrator, MockAIService):
        narrator.show_prompt = out if show_direction else None
        narrator.replies.extend(mock_replies or [])
        return narrator
    if mock_replies:
        raise ValueError("written replies need the mock narrator")
    return _ShowingLLM(narrator, out) if show_direction else narrator


def describe(result: TurnResult, lang: Lang) -> str:
    """One line on what the engine decided, in the game's language.

    Args:
        result: The turn's result.
        lang: The game's language package.

    Returns:
        The matched action by label (or that there was none), the check's
        ability and result tier, what an encounter's rules decided, the
        scenes entered, a blocked move and a checkpoint, in brackets; an
        empty string when the turn decided nothing to report.
    """
    parts: list[str] = []
    resolution = result.resolution
    if resolution is not None and not resolution.stopped:
        if resolution.action is not None:
            parts.append(lang.text("engine_lines.play_action", label=resolution.action.label))
        else:
            parts.append(lang.text("engine_lines.play_no_action"))
        if resolution.dice is not None:
            dice = resolution.dice
            parts.append(lang.text(
                "engine_lines.play_check",
                ability=lang.ruleset_word(f"prompt.abilities.{dice.ability}"),
                tier=lang.ruleset_word(f"engine_lines.play_tier_{dice.tier}"),
            ))
        parts.extend(fact.rstrip(".")
                     for fact in (*resolution.facts, *resolution.trigger_facts))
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
    profile: str | Path = "mock",
    show_direction: bool = False,
    journal_path: Path | None = None,
    mock_replies: list[str] | None = None,
    group: str | None = None,
    away: Sequence[str] = (),
) -> TurnResult | None:
    """Play a game as text until its end, a quit word or the end of input.

    Args:
        path: A game package folder, a ``compiled.json`` or a format 1
            scenario JSON.
        read_line: Returns the next typed line, or None at the end of input.
        out: Where the game is written.
        seed: The dice seed, or None to draw one.
        profile: The runtime profile: a name in ``config/runtime`` or the path
            to a profile file.
        show_direction: Print every narrator request in full.
        journal_path: A JSONL file for the turn journal, or None. Each turn
            names the profile, so ``galdr cost`` can price the journal.
        mock_replies: The mock narrator's written replies, in order.
        group: Whose evening it is, for a package: it is saved under this
            name, and the group's characters go with it from game to game.
            None saves nothing.
        away: The player characters whose players are not here this evening, by name.

    Returns:
        The last turn's result; None when the group kept a save that cannot be read.

    Raises:
        PackageError: The game or the profile cannot be loaded.
        MissingKeyError: The profile needs a key that is not in ``app/.env``.
        SeatingError: Those who are here cannot play the game.
    """
    game = load_game(path)
    loaded = load_profile(profile)
    budget = game.package.compiled.game.budget if game.package is not None else None
    metering = Metering(
        str(profile), loaded, ceiling_sek=budget.max_sek_per_evening if budget else None
    )
    services = build_services(loaded)
    narrator = narrator_for(services, show_direction, out, mock_replies)
    engine = GaldrEngine(
        game.scenario, narrator, services.tts, intent_llm=services.intent,
        journal=TurnJournal(journal_path) if journal_path else None,
        package=game.package, metering=metering, **services.engine_options(),
    )

    def switch(name: str, fallback: RuntimeProfile) -> None:
        """The budget guard's switch: the models and the synthesizer from the fallback."""
        rebuilt = build_services(fallback)
        engine.llm = narrator_for(rebuilt, show_direction, out, None)
        engine.intent_llm = rebuilt.intent
        engine.tts = rebuilt.tts
        engine.set_turn_options(**turn_options(fallback))
        out.write("[" + engine.lang.text("engine_lines.play_budget_switch", profile=name) + "]\n")

    metering.on_switch = switch
    absent = engine.absent(away)
    lang = engine.lang
    if isinstance(narrator, MockAIService):
        narrator.next_response = lang.text("engine_lines.play_mock_reply")

    async def ask(key: str) -> str:
        out.write("[" + lang.text(f"engine_lines.{key}") + "]\n")
        return parse_line(await read_line() or "").text

    save = GroupSave(engine, group) if group is not None and game.package is not None else None
    taken = await take_up(save, ask, lang, seed) if save is not None \
        else (engine.create_session(rng_seed=seed), False)
    if taken is None:
        return None
    state, resumed = taken
    resumed = resumed and state.started  # the next evening begins as the first one did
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
    evening = Evening(engine, state, sink, save)
    result = evening.result
    if (told := engine.sit_down(state, absent)) is not None:
        out.write(f"[{told.text}]\n")
    if resumed:
        for segment in engine.where(state):
            await sink(segment, None)
    else:
        if (told := engine.roll_call(state)) is not None:
            out.write(f"[{told.text}]\n")
        result = await evening.take(InputEvent.start())
    while not evening.over:
        event = evening.said_meanwhile()
        if event is None:
            if result.window is not None:
                hint = "play_die" if result.window.phase == "dice" else "play_window"
                out.write("[" + lang.text(f"engine_lines.{hint}") + "]\n")
            elif result.available_actions:
                options = separator.join(a["label"] for a in result.available_actions)
                out.write("  " + lang.text("engine_lines.play_options", options=options) + "\n")
            line = await read_line()
            if line is None or lang.is_phrase(parse_line(line).text, "meta.quit"):
                if (goodbye := evening.leave()) is not None:
                    out.write(f"[{goodbye.text}]\n")
                break
            if line.strip():
                event = parse_line(line)
            elif result.window is not None:
                event = InputEvent.let_go()
            else:
                continue
        if names := engine.who_speaks(state, event):
            asked = lang.text("engine_lines.play_who",
                              names=lang.words.join(names, lang.words.or_))
            out.write(f"[{asked}]\n")
            continue
        result = await evening.take(event)
        note = describe(result, lang)
        if note and result.window is None:
            out.write(note + "\n")
    if result.error:
        out.write("[" + lang.text("engine_lines.play_error", code=result.error) + "]\n")
    elif result.ended:
        over = "play_evening_end" if state.next_evening else "play_end"
        out.write("[" + lang.text(f"engine_lines.{over}") + "]\n")
    return result


async def read_stdin() -> str | None:
    """Read one line from the keyboard without blocking the event loop."""
    try:
        return await asyncio.to_thread(input, "> ")
    except EOFError:
        return None
