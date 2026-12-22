"""``galdr eval``: intent and narrator runs against runtime profiles, with a blind test.

Three sets, each optional, are played against every profile given:

- **Intent lines** (``--intent``): JSONL, one labelled line per row with
  ``id``, ``node``, ``text`` and ``label`` (an action id, or ``none`` when no
  action fits), and optionally ``uncertain`` and ``seat``. Each line is
  matched in a fresh session standing on its node, the way a turn matches it
  (``GaldrEngine.match_input``), and nothing else happens: no roll, no move,
  no narration. The row records the method, whether the answer equals the
  label, the time the matching took and the intent call's tokens.
- **Generated turns** (``--turns``): JSONL with ``id``, ``node`` and ``text``.
  Each is played as one turn in a fresh session on its node, with a dice
  seed that is the same for every profile. The narrator's generated words go
  to the blind test.
- **The fixed evaluation prompt** (``--prompt``): a text file in the final
  prompt format (``load_eval_prompt``). Each of its turns is sent straight to
  the narrator role as one system and one user message.

Every row carries its usage and the cost of its model calls with VAT,
priced with the profile's table (``galdr.runtime.metering.turn_cost``).
Nothing is synthesized or recognized, so speech is never priced. The files the sets come from
may hold players' lines; they are read from the paths given and never
copied anywhere but the output folder.

The output folder gets ``results.json`` (a summary and every row per
profile), ``blind.md`` (for each generated turn and prompt turn, the answers
of all profiles under the letters A, B, C and so on, in an order shuffled
per item) and ``blind_key.json``, which says which profile wrote which
letter. A judge reads ``blind.md`` without the key.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galdr.core.engine import GaldrEngine
from galdr.core.intent import NO_ACTION
from galdr.core.turn import InputEvent, SegmentSource, TurnUsage
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.runtime.metering import turn_cost
from galdr.runtime.profiles import RuntimeProfile
from galdr.runtime.providers import Services, build_services
from galdr.services.interfaces import LLMStop, LLMUsage

# The header that starts a block of the evaluation prompt file.
BLOCK_MARK = "=== "


class EvalError(ValueError):
    """An evaluation set or prompt file cannot be used; the message says where."""


class _Row(BaseModel):
    """A row of a set file; fields the evaluation does not read are ignored."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    node: str = Field(min_length=1)
    text: str
    seat: str = ""


class IntentItem(_Row):
    """A labelled line for the intent run.

    Attributes:
        id: The line's id, unique in the file.
        node: The node the line was said in.
        text: The line.
        seat: Who spoke, or empty for the player character.
        label: The action the line means, or ``none``.
        uncertain: The label is a judgement call.
    """

    label: str = Field(min_length=1)
    uncertain: bool = False


class TurnItem(_Row):
    """A turn to play for the narrator run.

    Attributes:
        id: The turn's id, unique in the file.
        node: The node the turn starts in.
        text: The player's line.
        seat: Who spoke, or empty for the player character.
    """


class PromptTurn(BaseModel):
    """One turn of the fixed evaluation prompt.

    Attributes:
        id: The turn's id.
        scene: The scene whose block goes after the stable block.
        matched: Whether the player's line matched an action; an unmatched
            turn's outcome slot says that no action was decided.
        text: The user message: visible state, company, history, outcome
            and the player's line.
    """

    id: str
    scene: str
    matched: bool
    text: str


class EvalPrompt(BaseModel):
    """The fixed evaluation prompt: a stable block, scene blocks and turns.

    Attributes:
        stable: The block that is the same for every turn.
        scenes: Each scene's block by scene id.
        turns: The turns in file order.
    """

    stable: str
    scenes: dict[str, str]
    turns: list[PromptTurn]

    def messages(self, turn: PromptTurn) -> list[dict[str, str]]:
        """The narrator's messages for a turn.

        Args:
            turn: One of the prompt's turns.

        Returns:
            A system message (the stable block, then the scene's block) and
            the turn's user message.
        """
        system = f"{self.stable}\n\n{self.scenes[turn.scene]}"
        return [{"role": "system", "content": system}, {"role": "user", "content": turn.text}]


def load_set[Item: _Row](path: Path, model: type[Item]) -> list[Item]:
    """Read a JSONL set file.

    Args:
        path: The file.
        model: ``IntentItem`` or ``TurnItem``.

    Returns:
        The rows in file order.

    Raises:
        EvalError: A row is not JSON or breaks the model, or an id repeats.
    """
    items: list[Item] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = model.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise EvalError(f"{path.name}:{number}: {exc}") from exc
        if item.id in seen:
            raise EvalError(f"{path.name}:{number}: the id '{item.id}' is used twice")
        seen.add(item.id)
        items.append(item)
    return items


def load_eval_prompt(path: Path) -> EvalPrompt:
    """Read the fixed evaluation prompt file.

    The file is a series of blocks, each started by a header line:
    ``=== stable`` once and first, ``=== scene <id>`` per scene, and
    ``=== turn <id> <scene id> <matched|unmatched>`` per turn. A line that
    starts with ``#`` outside a block is a comment. A block's text is
    trimmed at both ends.

    Args:
        path: The file.

    Returns:
        The prompt.

    Raises:
        EvalError: A header is malformed, the stable block is missing or
            not first, a turn names an unknown scene, or an id repeats.
    """
    blocks: list[tuple[list[str], int, list[str]]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.startswith(BLOCK_MARK):
            blocks.append((line[len(BLOCK_MARK):].split(), number, []))
        elif blocks:
            blocks[-1][2].append(line)
        elif line.strip() and not line.startswith("#"):
            raise EvalError(f"{path.name}:{number}: text before the first block")
    if not blocks or blocks[0][0] != ["stable"]:
        raise EvalError(f"{path.name}: the first block must be '=== stable'")
    stable = "\n".join(blocks[0][2]).strip()
    scenes: dict[str, str] = {}
    turns: list[PromptTurn] = []
    for words, number, lines in blocks[1:]:
        text = "\n".join(lines).strip()
        where = f"{path.name}:{number}"
        match words:
            case ["scene", scene]:
                if scene in scenes:
                    raise EvalError(f"{where}: the scene '{scene}' is written twice")
                scenes[scene] = text
            case ["turn", turn_id, scene, ("matched" | "unmatched") as kind]:
                if scene not in scenes:
                    raise EvalError(f"{where}: the turn '{turn_id}' names the unknown scene '{scene}'")
                if any(turn.id == turn_id for turn in turns):
                    raise EvalError(f"{where}: the turn id '{turn_id}' is used twice")
                turns.append(PromptTurn(id=turn_id, scene=scene, matched=kind == "matched", text=text))
            case _:
                raise EvalError(f"{where}: unknown header '{' '.join(words)}'")
    return EvalPrompt(stable=stable, scenes=scenes, turns=turns)


class IntentRow(BaseModel):
    """One labelled line, matched with one profile.

    Attributes:
        id: The line's id.
        node: The node.
        label: The action the line means, or ``none``.
        uncertain: The label is a judgement call.
        predicted: The action the engine took, or ``none``.
        method: ``exact``, ``intent``, ``offline`` or ``none``.
        confidence: The intent model's confidence, when it decided and gave one.
        declined: The action the intent model named below the profile's
            ``min_confidence``, which the engine did not take; empty otherwise.
        correct: Whether ``predicted`` equals ``label``.
        latency_ms: How long the matching took.
        intent_calls: Intent model calls (0 or 1).
        usage: The tokens.
        cost_sek: The cost with VAT.
    """

    id: str
    node: str
    label: str
    uncertain: bool
    predicted: str
    method: str
    confidence: float | None
    declined: str = ""
    correct: bool
    latency_ms: float
    intent_calls: int
    usage: TurnUsage
    cost_sek: float


class NarrationRow(BaseModel):
    """One generated turn or prompt turn, narrated with one profile.

    Attributes:
        id: The item's id.
        kind: ``turn`` for a played turn, ``prompt`` for a prompt turn.
        where: The node or the prompt's scene.
        matched: For a prompt turn, whether its line matched an action; for
            a played turn, whether the engine took an action.
        line: What the narrator answered: the player's line of a played
            turn, the user message of a prompt turn.
        answer: The narrator's generated words; empty when it generated none.
        first_token_ms: Time to the narrator's first token.
        total_ms: Time to the end of the turn.
        usage: The tokens, the intent call's included.
        cost_sek: The cost with VAT.
        error: What went wrong, when something did.
    """

    id: str
    kind: str
    where: str
    matched: bool
    line: str
    answer: str
    first_token_ms: float | None
    total_ms: float
    usage: TurnUsage
    cost_sek: float
    error: str = ""


class ProfileSummary(BaseModel):
    """What one profile did over the sets.

    Attributes:
        profile: The profile as given.
        prices_as_of: The day its prices were read.
        intent_lines: Labelled lines matched.
        intent_correct: Lines whose answer equals the label.
        intent_accuracy: ``intent_correct`` over ``intent_lines``; None when
            an intent call failed, since the word matcher then answered in
            the model's place.
        sure_lines: Lines whose label is not marked uncertain.
        sure_accuracy: Accuracy on those lines; None as above.
        uncertain_lines: Lines whose label is marked uncertain.
        uncertain_accuracy: Accuracy on those lines, reported apart so a
            judgement call never hides in the headline figure; None as above.
        intent_model_calls: Lines the intent model was asked about.
        intent_errors: Of those, the calls that failed.
        intent_p50_ms: Median matching time of the calls that did not fail.
        intent_p90_ms: The 90th percentile of the same.
        narration_items: Generated turns and prompt turns narrated.
        narration_errors: Of those, the items where the narrator call or the
            turn's intent call failed. A model that stopped its answer early
            is a result, kept in the row's ``error``, and not counted here.
        first_token_p50_ms: Median time to the first token.
        first_token_p90_ms: The 90th percentile of the same.
        prompt_tokens: All input tokens, both roles.
        completion_tokens: All output tokens, both roles.
        cost_sek: The whole run's cost with VAT.
    """

    profile: str
    prices_as_of: str
    intent_lines: int = 0
    intent_correct: int = 0
    intent_accuracy: float | None = None
    sure_lines: int = 0
    sure_accuracy: float | None = None
    uncertain_lines: int = 0
    uncertain_accuracy: float | None = None
    intent_model_calls: int = 0
    intent_errors: int = 0
    intent_p50_ms: float | None = None
    intent_p90_ms: float | None = None
    narration_items: int = 0
    narration_errors: int = 0
    first_token_p50_ms: float | None = None
    first_token_p90_ms: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_sek: float = 0.0


class ProfileResult(BaseModel):
    """One profile's summary and rows.

    Attributes:
        summary: The figures over the sets.
        intent: The labelled lines.
        narration: The generated turns and the prompt turns.
    """

    summary: ProfileSummary
    intent: list[IntentRow] = Field(default_factory=list)
    narration: list[NarrationRow] = Field(default_factory=list)


def _percentile(values: list[float], share: float) -> float | None:
    """A percentile by linear interpolation between ranks, or None without values.

    The same definition ``parse_benchmark.py`` reports latencies with, so a
    p90 here and a p90 from a voice loop log mean the same thing.
    """
    if not values:
        return None
    ordered = sorted(values)
    index = share * (len(ordered) - 1)
    low = int(index)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (index - low) * (ordered[high] - ordered[low])


def _cost(usage: TurnUsage, profile: RuntimeProfile) -> float:
    """The model roles' cost of the usage in kronor with VAT.

    Only the narrator and the intent model are priced. Nothing is synthesized
    or recognized in a run, so a profile with speech is compared with one
    without on the same terms.
    """
    cost = turn_cost(usage, profile)
    return (cost.narrate + cost.intent) * (1 + profile.prices.vat_rate)


def check_items(engine: GaldrEngine, intent: list[IntentItem], turns: list[TurnItem]) -> None:
    """Check that every node exists and every label is an action of its node.

    A label is checked against the actions a fresh session sees on the node,
    which is what the run offers the intent model.

    Args:
        engine: The engine with the game loaded.
        intent: The labelled lines.
        turns: The generated turns.

    Raises:
        EvalError: A row names a node the game does not have, or a label
            that is not an available action there or ``none``; every such
            row is listed.
    """
    problems: list[str] = []
    for item in [*intent, *turns]:
        node = engine.scenario.get_node(item.node)
        if node is None:
            problems.append(f"{item.id}: no node '{item.node}' in {engine.scenario.id}")
            continue
        if isinstance(item, IntentItem) and item.label != NO_ACTION:
            state = engine.create_session(rng_seed=0)
            available = [a.id for a in engine.available_actions(state, node)]
            engine.sessions.pop(state.session_id)
            if item.label not in available:
                problems.append(
                    f"{item.id}: '{item.label}' is not an available action in {item.node} "
                    f"({', '.join(available) or 'none'})"
                )
    if problems:
        raise EvalError("\n".join(problems))


def _session_on(engine: GaldrEngine, node: str, seed: int) -> str:
    """A fresh, started session standing on a node; returns its id."""
    state = engine.create_session(rng_seed=seed)
    state.current_node_id = node
    state.started = True
    return state.session_id


async def _intent_rows(
    engine: GaldrEngine, profile: RuntimeProfile, items: list[IntentItem], seed: int
) -> list[IntentRow]:
    rows: list[IntentRow] = []
    for item in items:
        session_id = _session_on(engine, item.node, seed)
        started = time.perf_counter()
        resolution, usage = await engine.match_input(session_id, item.text, item.seat)
        latency = (time.perf_counter() - started) * 1000
        engine.sessions.pop(session_id)
        predicted = resolution.action.id if resolution.action is not None else NO_ACTION
        rows.append(IntentRow(
            id=item.id, node=item.node, label=item.label, uncertain=item.uncertain,
            predicted=predicted, method=resolution.method, confidence=resolution.confidence,
            declined=resolution.declined, correct=predicted == item.label,
            latency_ms=round(latency, 1),
            intent_calls=usage.intent_calls, usage=usage, cost_sek=_cost(usage, profile),
        ))
    return rows


async def _turn_rows(
    engine: GaldrEngine, profile: RuntimeProfile, items: list[TurnItem], seed: int
) -> list[NarrationRow]:
    rows: list[NarrationRow] = []
    for index, item in enumerate(items):
        session_id = _session_on(engine, item.node, seed + index)
        event = InputEvent.say(item.text).model_copy(update={"seat": item.seat})
        started = time.perf_counter()
        result = await engine.process_turn(session_id, event)
        total = (time.perf_counter() - started) * 1000
        engine.sessions.pop(session_id)
        answer = "\n".join(
            segment.text for segment in result.segments
            if segment.source == SegmentSource.GENERATED and segment.text
        )
        matched = result.resolution is not None and result.resolution.action is not None
        rows.append(NarrationRow(
            id=item.id, kind="turn", where=item.node, matched=matched, line=item.text,
            answer=answer,
            first_token_ms=result.timing.first_token_ms if result.timing else None,
            total_ms=round(total, 1), usage=result.usage, cost_sek=_cost(result.usage, profile),
            error=result.error,
        ))
    return rows


async def _prompt_rows(
    services: Services, profile: RuntimeProfile, prompt: EvalPrompt, max_tokens: int
) -> list[NarrationRow]:
    rows: list[NarrationRow] = []
    for turn in prompt.turns:
        usage = TurnUsage(llm_calls=1)
        words: list[str] = []
        first: float | None = None
        error = ""
        started = time.perf_counter()
        try:
            async for item in services.narrate.generate_text_stream(
                prompt.messages(turn), max_tokens=max_tokens
            ):
                if isinstance(item, LLMUsage):
                    usage.prompt_tokens += item.prompt_tokens
                    usage.completion_tokens += item.completion_tokens
                    usage.cache_read_tokens += item.cache_read_tokens
                    usage.cache_write_tokens += item.cache_write_tokens
                elif isinstance(item, LLMStop):
                    if not item.finished:
                        error = f"stopped: {item.raw or item.reason.value}"
                elif item:
                    if first is None:
                        first = (time.perf_counter() - started) * 1000
                    words.append(item)
        except Exception as exc:  # noqa: BLE001  a failed call is a result of the run
            error = f"{type(exc).__name__}: {exc}"
            usage.llm_errors += 1
        total = (time.perf_counter() - started) * 1000
        rows.append(NarrationRow(
            id=turn.id, kind="prompt", where=turn.scene, matched=turn.matched, line=turn.text,
            answer="".join(words).strip(),
            first_token_ms=round(first, 1) if first is not None else None,
            total_ms=round(total, 1), usage=usage, cost_sek=_cost(usage, profile), error=error,
        ))
    return rows


def summarize(name: str, profile: RuntimeProfile, result: ProfileResult) -> ProfileSummary:
    """The figures over one profile's rows.

    Args:
        name: The profile as given.
        profile: The loaded profile.
        result: Its rows.

    Returns:
        The summary.
    """
    intent, narration = result.intent, result.narration
    sure = [row for row in intent if not row.uncertain]
    uncertain = [row for row in intent if row.uncertain]
    failed = sum(row.usage.intent_errors for row in intent)
    called = [
        row.latency_ms for row in intent if row.intent_calls and not row.usage.intent_errors
    ]
    first = [row.first_token_ms for row in narration if row.first_token_ms is not None]
    usages = [row.usage for row in [*intent, *narration]]

    def accuracy(rows: list[IntentRow]) -> float | None:
        # A failed call was answered by the word matcher, which says nothing
        # about the profile's model, so no share is given at all.
        if not rows or failed:
            return None
        return sum(row.correct for row in rows) / len(rows)

    return ProfileSummary(
        profile=name,
        prices_as_of=profile.prices.as_of.isoformat(),
        intent_lines=len(intent),
        intent_correct=sum(row.correct for row in intent),
        intent_accuracy=accuracy(intent),
        sure_lines=len(sure),
        sure_accuracy=accuracy(sure),
        uncertain_lines=len(uncertain),
        uncertain_accuracy=accuracy(uncertain),
        intent_model_calls=sum(1 for row in intent if row.intent_calls),
        intent_errors=failed,
        intent_p50_ms=_percentile(called, 0.5),
        intent_p90_ms=_percentile(called, 0.9),
        narration_items=len(narration),
        narration_errors=sum(
            1 for row in narration
            if row.usage.llm_errors or row.usage.intent_errors or (row.kind == "turn" and row.error)
        ),
        first_token_p50_ms=_percentile(first, 0.5),
        first_token_p90_ms=_percentile(first, 0.9),
        prompt_tokens=sum(u.prompt_tokens + u.intent_prompt_tokens for u in usages),
        completion_tokens=sum(u.completion_tokens + u.intent_completion_tokens for u in usages),
        cost_sek=sum(row.cost_sek for row in [*intent, *narration]),
    )


ServicesFactory = Callable[[RuntimeProfile], Services]


async def evaluate_profile(
    name: str,
    profile: RuntimeProfile,
    game: Path | None,
    intent: list[IntentItem],
    turns: list[TurnItem],
    prompt: EvalPrompt | None,
    seed: int = 1,
    services_factory: ServicesFactory = build_services,
) -> ProfileResult:
    """Run the sets against one profile.

    Args:
        name: The profile as given, for the output.
        profile: The loaded profile.
        game: The game the intent lines and turns are played in; needed
            when either set is given.
        intent: The labelled lines; may be empty.
        turns: The generated turns; may be empty.
        prompt: The fixed evaluation prompt, or None.
        seed: The dice seed of the first turn; turn ``n`` uses ``seed + n``,
            the same for every profile.
        services_factory: Builds the services from the profile; tests pass
            one with written answers.

    Returns:
        The summary and every row.

    Raises:
        EvalError: A set does not fit the game, or no game was given for it.
        PackageError: The game cannot be loaded.
        MissingKeyError: The profile needs a key that is not in ``app/.env``.
    """
    services = services_factory(profile)
    result = ProfileResult(summary=ProfileSummary(profile=name, prices_as_of=""))
    if intent or turns:
        if game is None:
            raise EvalError("intent lines and turns need a game")
        loaded = load_game(game)
        engine = GaldrEngine(
            loaded.scenario, services.narrate, services.tts, intent_llm=services.intent,
            package=loaded.package, **services.engine_options(),
        )
        engine.waits = False  # nobody is there to let a roll go
        check_items(engine, intent, turns)
        result.intent = await _intent_rows(engine, profile, intent, seed)
        result.narration = await _turn_rows(engine, profile, turns, seed)
    if prompt is not None:
        lang = load_lang("sv-SE")
        words = 60
        tokens = words * lang.pack.tokens_per_word * profile.narration.tokenizer_percent // 1000
        max_tokens = max(profile.narration.token_floor, tokens)
        result.narration += await _prompt_rows(services, profile, prompt, max_tokens)
    result.summary = summarize(name, profile, result)
    return result


def write_results(results: list[ProfileResult], out: Path, seed: int) -> list[Path]:
    """Write the results and the blind test to a folder.

    Args:
        results: One result per profile, in the order the profiles were given.
        out: The folder; it is created when missing.
        seed: The seed of the shuffle, so the same run gives the same letters.

    Returns:
        The paths written: ``results.json``, ``blind.md`` and ``blind_key.json``.
    """
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / "results.json", out / "blind.md", out / "blind_key.json"]
    paths[0].write_text(
        json.dumps([r.model_dump(mode="json") for r in results], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    shuffle = random.Random(seed)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    by_item: dict[str, list[tuple[str, NarrationRow]]] = {}
    for result in results:
        for row in result.narration:
            by_item.setdefault(f"{row.kind}:{row.id}", []).append((result.summary.profile, row))
    lines = [
        "# Blind test",
        "",
        (
            "Each item shows the answers of every profile under a letter. The order is "
            "shuffled per item. Judge direction, invented outcomes (also where no action "
            "was decided), prompt leaks and the language. The key is in blind_key.json."
        ),
        "",
    ]
    key: dict[str, dict[str, str]] = {}
    for item, answers in by_item.items():
        order = answers[:]
        shuffle.shuffle(order)
        first = order[0][1]
        where = first.where
        if first.kind == "prompt":
            where += "; the line matched an action" if first.matched else "; no action was decided"
        quoted = "\n".join(f"> {line}" for line in first.line.splitlines())
        lines += [f"## {item}", "", f"Where: {where}.", "", quoted, ""]
        key[item] = {}
        for letter, (profile, row) in zip(letters, order):
            key[item][letter] = profile
            # An error names the provider's client or stop reason, so it stays in
            # results.json and the blind test shows only that nothing came.
            text = row.answer or "(no generated answer)"
            lines += [f"**{letter}.** {text}", ""]
    paths[1].write_text("\n".join(lines), encoding="utf-8")
    paths[2].write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return paths
