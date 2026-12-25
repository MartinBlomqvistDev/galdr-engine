"""galdr eval: the set files, the fixed evaluation prompt, the runs on the mock and the blind test.

Every line here is written for the tests. No test opens a network
connection: the services are the mock's, or written fakes in their place.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.core.engine import GaldrEngine
from galdr.pkg.game import load_game
from galdr.runtime.evaluation import (
    EvalError,
    IntentItem,
    TurnItem,
    check_items,
    evaluate_profile,
    load_eval_prompt,
    load_set,
    write_results,
)
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.providers import Services, SilentTTS
from galdr.services.interfaces import LLMUsage, report_usage
from galdr.services.mock_service import MockAIService

ROOT = Path(__file__).resolve().parents[2]
CALLOUSED = ROOT / "packages" / "games" / "calloused"
FIXTURE_SHIP = ROOT / "packages" / "games" / "fixture_ship"
PROMPT = Path(__file__).resolve().parent / "fixtures" / "eval_prompt_sv.txt"
NO_ACTION_LINE = "Ingen handling har avgjorts. Beskriv inte att något lyckas eller misslyckas."

INTENT_LINES = [
    {"id": "t1", "node": "the_dark", "text": "go_still", "label": "go_still"},
    {"id": "t2", "node": "the_dark", "text": "I throw my whole weight at the noise and charge",
     "label": "charge_at_it", "uncertain": True},
    {"id": "t3", "node": "the_dark", "text": "where am I", "label": "none"},
    {"id": "t4", "node": "crater_investigation", "text": "stamp_on_the_glass",
     "label": "stamp_on_the_glass", "note": "ignored"},
]
TURNS = [
    {"id": "g1", "node": "the_dark", "text": "make_a_sound"},
    {"id": "g2", "node": "crater_investigation", "text": "where am I"},
]


def _jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _run(*args, **kwargs):
    return asyncio.run(evaluate_profile(*args, **kwargs))


# ----- the fixed evaluation prompt -----

def test_the_evaluation_prompt_has_twenty_turns_and_at_least_four_unmatched():
    prompt = load_eval_prompt(PROMPT)
    assert len(prompt.turns) == 20
    unmatched = [turn for turn in prompt.turns if not turn.matched]
    assert len(unmatched) >= 4
    for turn in prompt.turns:
        assert (NO_ACTION_LINE in turn.text) is (not turn.matched), turn.id


def test_the_evaluation_prompt_is_in_the_final_format():
    prompt = load_eval_prompt(PROMPT)
    assert "Du avgör aldrig ett utfall." in prompt.stable
    # The output format is a scene slot (plan 4.6): each scene names the tags of
    # the characters present there, and the stable block names none.
    assert "[" not in prompt.stable
    for scene, block in prompt.scenes.items():
        present = block.split("Närvarande:", 1)[1].splitlines()[0]
        ids = {part.split("(")[0].strip().rstrip(".") for part in present.split(";")}
        tags = {word.split("]")[0] for word in block.split("[")[1:]}
        assert "narrator" in tags and tags <= ids, scene
        assert block.index("Utdata:") < block.index("Scenens regi:") < block.index("Ordtak:")
    for turn in prompt.turns:
        # The turn block: visible state, the company, the outcome, the player's line once, with a speaker.
        assert turn.text.index("Synligt tillstånd:") < turn.text.index("Utfall:")
        assert turn.text.count("Spelarens rad:") == 1
        line = turn.text.split("Spelarens rad:", 1)[1].strip()
        speaker, words = line.split(":", 1)
        assert speaker in {"Ama", "Kian", "Tove"} and words.strip().startswith('"')
        assert "Närvarande:" in prompt.scenes[turn.scene]
    system, user = prompt.messages(prompt.turns[0])
    assert system["role"] == "system" and system["content"].startswith(prompt.stable)
    assert prompt.scenes["ruth_radio"] in system["content"]
    assert user == {"role": "user", "content": prompt.turns[0].text}


@pytest.mark.parametrize(("text", "message"), [
    ("=== scene a\nx\n", "the first block must be '=== stable'"),
    ("=== stable\nx\n=== turn t1 nowhere matched\ny\n", "unknown scene 'nowhere'"),
    ("=== stable\nx\n=== scene a\ny\n=== turn t1 a maybe\nz\n", "unknown header"),
    ("=== stable\nx\n=== scene a\ny\n=== scene a\nz\n", "written twice"),
    ("loose text\n=== stable\nx\n", "text before the first block"),
])
def test_a_malformed_evaluation_prompt_stops_with_where(tmp_path, text, message):
    path = tmp_path / "prompt.txt"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(EvalError, match=message):
        load_eval_prompt(path)


# ----- the set files -----

def test_a_set_file_ignores_fields_it_does_not_read_and_refuses_a_repeated_id(tmp_path):
    items = load_set(_jsonl(tmp_path / "a.jsonl", INTENT_LINES), IntentItem)
    assert [item.id for item in items] == ["t1", "t2", "t3", "t4"]
    assert items[1].uncertain and not items[0].uncertain
    with pytest.raises(EvalError, match="used twice"):
        load_set(_jsonl(tmp_path / "b.jsonl", [INTENT_LINES[0], INTENT_LINES[0]]), IntentItem)
    (tmp_path / "c.jsonl").write_text('{"id": "x"}\nnot json\n', encoding="utf-8")
    with pytest.raises(EvalError, match="c.jsonl:1"):
        load_set(tmp_path / "c.jsonl", IntentItem)


def test_a_label_that_is_not_an_available_action_is_refused_with_every_bad_row():
    game = load_game(CALLOUSED)
    engine = GaldrEngine(game.scenario, MockAIService(), SilentTTS(), package=game.package)
    bad = [
        IntentItem(id="x1", node="the_dark", text="a", label="leave"),
        IntentItem(id="x2", node="no_such_node", text="b", label="none"),
    ]
    with pytest.raises(EvalError) as stopped:
        check_items(engine, bad, [TurnItem(id="x3", node="nowhere", text="c")])
    message = str(stopped.value)
    assert "x1: 'leave' is not an available action in the_dark" in message
    assert "x2: no node 'no_such_node'" in message and "x3: no node 'nowhere'" in message
    assert engine.sessions == {}


# ----- runs on the mock -----

def test_the_mock_profile_matches_the_lines_and_plays_the_turns_without_cost():
    intent = [IntentItem.model_validate(row) for row in INTENT_LINES]
    turns = [TurnItem.model_validate(row) for row in TURNS]
    result = _run("mock", load_profile("mock"), CALLOUSED, intent, turns, None)
    rows = {row.id: row for row in result.intent}
    assert (rows["t1"].method, rows["t1"].correct) == ("exact", True)
    assert (rows["t3"].predicted, rows["t3"].correct) == ("none", True)
    assert (rows["t4"].predicted, rows["t4"].method) == ("stamp_on_the_glass", "exact")
    assert all(row.intent_calls == 0 for row in result.intent)
    summary = result.summary
    assert (summary.intent_lines, summary.sure_lines, summary.intent_model_calls) == (4, 3, 0)
    assert summary.uncertain_lines == 1
    assert summary.uncertain_accuracy == float(rows["t2"].correct)
    assert summary.sure_accuracy == sum(rows[i].correct for i in ("t1", "t3", "t4")) / 3
    assert summary.intent_correct == sum(row.correct for row in result.intent)
    assert summary.cost_sek == 0.0 and summary.prices_as_of == "2026-11-27"
    played = {row.id: row for row in result.narration}
    assert played["g1"].kind == "turn" and played["g1"].matched
    assert played["g1"].answer == "Mock AI response" and played["g1"].first_token_ms is not None
    assert played["g2"].line == "where am I"


def test_the_same_turn_gets_the_same_dice_on_every_run():
    turns = [TurnItem.model_validate(TURNS[0])]
    first = _run("mock", load_profile("mock"), CALLOUSED, [], turns, None, seed=5)
    again = _run("mock", load_profile("mock"), CALLOUSED, [], turns, None, seed=5)
    assert first.narration[0].model_dump(exclude={"total_ms", "first_token_ms"}) == \
        again.narration[0].model_dump(exclude={"total_ms", "first_token_ms"})


def test_the_prompt_turns_go_straight_to_the_narrator_with_system_and_user():
    narrator = MockAIService()
    prompt = load_eval_prompt(PROMPT)
    profile = load_profile("mock")

    def services(loaded: RuntimeProfile) -> Services:
        return Services(profile=loaded, narrate=narrator, intent=None, tts=SilentTTS(), stt=None)

    result = _run("mock", profile, None, [], [], prompt, services_factory=services)
    assert len(result.narration) == 20 and len(narrator.requests) == 20
    assert [m["role"] for m in narrator.requests[0]] == ["system", "user"]
    assert narrator.requests[2][1]["content"] == prompt.turns[2].text
    assert all(row.kind == "prompt" and row.answer == "Mock AI response" for row in result.narration)
    assert [row.matched for row in result.narration] == [turn.matched for turn in prompt.turns]


class _CountingIntent(MockAIService):
    """A mock intent model that reports token counts, as an adapter does."""

    async def generate_text(self, messages, **kwargs) -> str:
        report_usage(LLMUsage(prompt_tokens=1000, completion_tokens=10))
        return await super().generate_text(messages, **kwargs)


PRICED = """\
schema: galdr/runtime@1
residency: any
roles:
  narrate: {provider: mock}
  intent:
    provider: openai
    model: test-model
    sampling: {temperature: 0, max_tokens: 40}
    timeout_seconds: 5
    max_retries: 0
speech: {synthesis: null, recognition: null}
narration: {token_floor: 80, tokenizer_percent: 100, wait_line_after_seconds: 4.0}
ambient: {timeout_seconds: 3.0, cache_seconds: 600}
audio: {reverb: false, chunk_min_chars: 200, keep_written_lines: false, first_audio_target_ms: 2000}
prices:
  as_of: 2026-12-01
  currency: USD
  sek_per_unit: 10.0
  models:
    test-model: {input: 1.0, cached_input: 0.5, output: 2.0}
  speech: {}
"""


def test_an_intent_model_answer_is_scored_timed_and_priced_with_vat(tmp_path):
    path = tmp_path / "priced.yaml"
    path.write_text(PRICED, encoding="utf-8")
    profile = load_profile(path)
    intent_model = _CountingIntent(responses=[
        '{"action_id": "charge_at_it", "confidence": 0.8}',
        '{"action_id": "none", "confidence": 0.6}',
    ])

    def services(loaded: RuntimeProfile) -> Services:
        # No client is built: the intent role is a written fake, so nothing goes out.
        return Services(profile=loaded, narrate=MockAIService(), intent=intent_model,
                        tts=SilentTTS(), stt=None)

    intent = [IntentItem.model_validate(row) for row in INTENT_LINES[1:3]]
    result = _run("priced", profile, CALLOUSED, intent, [], None, services_factory=services)
    first, second = result.intent
    assert (first.predicted, first.method, first.confidence, first.correct) == (
        "charge_at_it", "intent", 0.8, True)
    assert (second.predicted, second.method, second.correct) == ("none", "none", True)
    assert first.intent_calls == 1 and first.usage.intent_prompt_tokens == 1000
    # 1000 tokens in at 1 USD and 10 out at 2 USD per million, 10 kr per USD, 25 % VAT.
    assert first.cost_sek == pytest.approx((1000 * 1.0 + 10 * 2.0) / 1e6 * 10 * 1.25)
    summary = result.summary
    assert summary.intent_model_calls == 2 and summary.intent_p50_ms is not None
    assert summary.prices_as_of == "2026-12-01"
    assert summary.cost_sek == pytest.approx(2 * first.cost_sek)
    assert summary.intent_errors == 0 and summary.intent_accuracy == 1.0


class _RefusingIntent(MockAIService):
    """An intent model whose every call fails, as with a wrong key."""

    async def generate_text(self, messages, **kwargs) -> str:
        raise RuntimeError("Error code: 401 - invalid subscription key")


class _RefusingNarrator(MockAIService):
    """A narrator whose stream fails before the first word."""

    async def generate_text_stream(self, messages, **kwargs):
        raise RuntimeError("Error code: 401 - invalid subscription key")
        yield ""  # an async generator, as the engine reads one


def _priced(tmp_path: Path, text: str = PRICED) -> RuntimeProfile:
    path = tmp_path / "priced.yaml"
    path.write_text(text, encoding="utf-8")
    return load_profile(path)


def test_a_failed_intent_call_is_counted_and_no_accuracy_is_given(tmp_path):
    def services(loaded: RuntimeProfile) -> Services:
        return Services(profile=loaded, narrate=MockAIService(), intent=_RefusingIntent(),
                        tts=SilentTTS(), stt=None)

    intent = [IntentItem.model_validate(row) for row in INTENT_LINES[1:3]]
    result = _run("priced", _priced(tmp_path), CALLOUSED, intent, [], None,
                  services_factory=services)
    assert [row.usage.intent_errors for row in result.intent] == [1, 1]
    # The word matcher still answered: the 401 run of 2026-12-17 read as 56 % right.
    assert [row.method for row in result.intent] == ["offline", "none"]
    summary = result.summary
    assert (summary.intent_model_calls, summary.intent_errors) == (2, 2)
    assert summary.intent_accuracy is None and summary.sure_accuracy is None
    assert summary.uncertain_accuracy is None and summary.intent_p50_ms is None


def test_a_failed_narrator_call_in_a_played_turn_and_a_prompt_turn_is_counted(tmp_path):
    def services(loaded: RuntimeProfile) -> Services:
        return Services(profile=loaded, narrate=_RefusingNarrator(), intent=None,
                        tts=SilentTTS(), stt=None)

    turns = [TurnItem.model_validate(TURNS[0])]
    result = _run("mock", load_profile("mock"), CALLOUSED, [], turns, load_eval_prompt(PROMPT),
                  services_factory=services)
    played = result.narration[0]
    assert played.kind == "turn" and played.usage.llm_errors == 1
    assert all(row.usage.llm_errors == 1 and row.error for row in result.narration[1:])
    assert result.summary.narration_errors == result.summary.narration_items == 21


def test_galdr_eval_exits_with_1_and_gives_no_accuracy_when_calls_fail(tmp_path, capsys,
                                                                     monkeypatch):
    from galdr import cli

    path = tmp_path / "priced.yaml"
    path.write_text(PRICED, encoding="utf-8")

    def build(profile: RuntimeProfile) -> Services:
        return Services(profile=profile, narrate=MockAIService(), intent=_RefusingIntent(),
                        tts=SilentTTS(), stt=None)

    monkeypatch.setattr(cli, "build_services", build)
    lines = _jsonl(tmp_path / "lines.jsonl", INTENT_LINES[1:3])
    out = tmp_path / "out"
    code = main(["eval", "--profile", str(path), "--game", str(CALLOUSED), "--intent", str(lines),
                 "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 1
    assert "intent: 2 of 2 model calls failed, so no accuracy is given" in captured.out
    assert "right" not in captured.out
    assert "calls failed for" in captured.err and "not a measurement" in captured.err
    saved = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert saved[0]["summary"]["intent_errors"] == 2
    assert saved[0]["summary"]["intent_accuracy"] is None


def test_an_intent_match_below_the_profiles_floor_is_no_action(tmp_path):
    floored = PRICED.replace("    max_retries: 0\n", "    max_retries: 0\n    min_confidence: 0.85\n")
    profile = _priced(tmp_path, floored)
    assert profile.roles.intent is not None and profile.roles.intent.min_confidence == 0.85
    intent_model = MockAIService(responses=[
        '{"action_id": "charge_at_it", "confidence": 0.8}',
        '{"action_id": "charge_at_it", "confidence": 0.85}',
        '{"action_id": "charge_at_it"}',
    ])

    def services(loaded: RuntimeProfile) -> Services:
        return Services(profile=loaded, narrate=MockAIService(), intent=intent_model,
                        tts=SilentTTS(), stt=None)

    line = {"node": "the_dark", "text": "I throw my whole weight at the noise and charge",
            "label": "charge_at_it"}
    intent = [IntentItem.model_validate({"id": f"f{n}", **line}) for n in range(3)]
    result = _run("floored", profile, CALLOUSED, intent, [], None, services_factory=services)
    low, at_floor, without = result.intent
    # Below the floor is no action, and the word matcher is not asked instead.
    assert (low.predicted, low.method, low.confidence) == ("none", "none", 0.8)
    assert low.declined == "charge_at_it" and at_floor.declined == ""
    assert (at_floor.predicted, at_floor.method) == ("charge_at_it", "intent")
    # A match without a confidence is not a low one.
    assert (without.predicted, without.method) == ("charge_at_it", "intent")


@pytest.mark.parametrize("role, message", [
    ("narrate", "min_confidence is for roles.intent"),
    ("mock", "the mock makes no call, so it takes no min_confidence"),
])
def test_only_a_called_intent_role_takes_a_confidence_floor(tmp_path, role, message):
    if role == "narrate":
        text = PRICED.replace("  narrate: {provider: mock}",
                              "  narrate:\n    provider: openai\n    model: test-model\n"
                              "    sampling: {temperature: 0, max_tokens: 40}\n"
                              "    timeout_seconds: 5\n    max_retries: 0\n"
                              "    min_confidence: 0.85")
    else:
        text = PRICED.replace("  narrate: {provider: mock}",
                              "  narrate: {provider: mock, min_confidence: 0.85}")
    with pytest.raises(Exception, match=message):
        _priced(tmp_path, text)


@pytest.mark.parametrize("limits", ["{take: 0.8, ask: 0.8}", "{take: 0.8, ask: 0.9}", "{ask: 0.5}"])
def test_what_is_asked_about_in_a_fight_lies_below_what_is_taken(tmp_path, limits):
    with pytest.raises(Exception, match="fight_confidence"):
        _priced(tmp_path, PRICED.replace(
            "    max_retries: 0\n", f"    max_retries: 0\n    fight_confidence: {limits}\n"))


# ----- the blind test and the command -----

def test_the_blind_test_hides_the_profiles_and_the_key_names_them(tmp_path):
    turns = [TurnItem.model_validate(row) for row in TURNS]
    results = [
        _run(name, load_profile("mock"), CALLOUSED, [], turns, None) for name in ("mock", "mock_b")
    ]
    results[1].summary.profile = "mock_b"
    paths = write_results(results, tmp_path / "out", seed=4)
    blind = paths[1].read_text(encoding="utf-8")
    key = json.loads(paths[2].read_text(encoding="utf-8"))
    assert "mock" not in blind and "**A.**" in blind and "**B.**" in blind
    assert set(key) == {"turn:g1", "turn:g2"}
    assert all(sorted(letters.values()) == ["mock", "mock_b"] for letters in key.values())
    again = write_results(results, tmp_path / "again", seed=4)
    assert again[2].read_text(encoding="utf-8") == paths[2].read_text(encoding="utf-8")
    saved = json.loads(paths[0].read_text(encoding="utf-8"))
    assert [r["summary"]["profile"] for r in saved] == ["mock", "mock_b"]


def test_galdr_eval_runs_the_prompt_and_a_swedish_set_on_the_mock(tmp_path, capsys):
    lines = _jsonl(tmp_path / "sv.jsonl", [
        {"id": "s1", "node": "kajen", "text": "vi öppnar lastluckan", "label": "oppna_luckan"},
        {"id": "s2", "node": "kajen", "text": "vad heter båten", "label": "none"},
    ])
    out = tmp_path / "out"
    code = main(["eval", "--game", str(FIXTURE_SHIP), "--intent", str(lines),
                 "--prompt", str(PROMPT), "--out", str(out)])
    printed = capsys.readouterr().out
    assert code == 0
    assert "mock (prices as of 2026-11-27)" in printed and "intent: 2/2 right" in printed
    assert "sure labels 100% of 2, uncertain labels - of 0" in printed
    assert "narrator: 20 answers" in printed
    assert {p.name for p in out.iterdir()} == {"results.json", "blind.md", "blind_key.json"}


def test_galdr_eval_needs_a_set_and_a_game_for_lines(tmp_path, capsys):
    assert main(["eval", "--out", str(tmp_path)]) == 2
    lines = _jsonl(tmp_path / "a.jsonl", INTENT_LINES[:1])
    assert main(["eval", "--intent", str(lines), "--out", str(tmp_path)]) == 2
    assert main(["eval", "--prompt", str(tmp_path / "missing.txt"), "--out", str(tmp_path)]) == 2
    errors = capsys.readouterr().err
    assert "give at least one of" in errors and "need --game" in errors and "no file at" in errors


def test_the_latency_percentiles_interpolate_as_parse_benchmark_does():
    from galdr.runtime.evaluation import _percentile
    from parse_benchmark import _percentile as benchmark_percentile

    values = [float(v) for v in (120, 40, 300, 80, 95, 210, 60, 150, 75, 500, 66)]
    for share in (0.5, 0.9):
        assert _percentile(values, share) == pytest.approx(benchmark_percentile(values, share * 100))
    assert _percentile([], 0.9) is None and _percentile([7.0], 0.9) == 7.0


def test_a_played_turn_prices_the_model_roles_and_never_speech(tmp_path):
    path = tmp_path / "speech.yaml"
    path.write_text(PRICED.replace(
        "speech: {synthesis: null, recognition: null}",
        "speech:\n  synthesis: {provider: azure_speech, region: swedencentral}\n  recognition: null",
    ).replace("  speech: {}", "  speech:\n    azure_speech: {synthesis_per_million_chars: 15.0}"),
        encoding="utf-8")
    profile = load_profile(path)

    def services(loaded: RuntimeProfile) -> Services:
        return Services(profile=loaded, narrate=MockAIService(), intent=None, tts=SilentTTS(), stt=None)

    turns = [TurnItem.model_validate(TURNS[0])]
    result = _run("speech", profile, CALLOUSED, [], turns, None, services_factory=services)
    row = result.narration[0]
    assert row.answer and row.usage.tts_characters > 0
    assert row.cost_sek == 0.0 and result.summary.cost_sek == 0.0


def test_the_blind_test_never_shows_an_error_that_could_name_the_provider(tmp_path):
    turns = [TurnItem.model_validate(TURNS[0])]
    results = [
        _run(name, load_profile("mock"), CALLOUSED, [], turns, None) for name in ("mock", "other")
    ]
    results[1].summary.profile = "other"
    failed = results[1].narration[0]
    failed.answer, failed.error = "", "AuthenticationError: provider says no; stopped: end_turn"
    paths = write_results(results, tmp_path / "out", seed=2)
    blind = paths[1].read_text(encoding="utf-8")
    assert "(no generated answer)" in blind
    assert "AuthenticationError" not in blind and "end_turn" not in blind
    saved = json.loads(paths[0].read_text(encoding="utf-8"))
    assert saved[1]["narration"][0]["error"] == failed.error


def test_galdr_eval_builds_every_profile_before_the_first_run(tmp_path, capsys, monkeypatch):
    import galdr.cli as cli
    from galdr.services.interfaces import MissingPackageError

    built, ran = [], []

    def build(profile: RuntimeProfile) -> Services:
        built.append(profile.roles.narrate.provider)
        if len(built) == 2:
            raise MissingPackageError("the anthropic provider needs the Python package 'anthropic'")
        return Services(profile=profile, narrate=MockAIService(), intent=None, tts=SilentTTS(), stt=None)

    async def evaluate(*args, **kwargs):
        ran.append(args[0])

    monkeypatch.setattr(cli, "build_services", build)
    monkeypatch.setattr(cli, "evaluate_profile", evaluate)
    out = tmp_path / "out"
    code = main(["eval", "--profile", "mock", "--profile", "mock", "--prompt", str(PROMPT),
                 "--out", str(out)])
    assert code == 2 and built == ["mock", "mock"] and ran == []
    assert "mock: the anthropic provider needs" in capsys.readouterr().err
    assert not out.exists()
