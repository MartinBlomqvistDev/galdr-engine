"""Metering: the turn clock, usage, the [TURN] line, cost against a price table and the budget guard."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent, TurnTiming, TurnUsage
from galdr.pkg.loader import PackageError
from galdr.runtime.journal import TurnJournal, TurnRecord, read_journal
from galdr.runtime.metering import (
    TURN_LINE_MARK,
    Metering,
    TurnClock,
    TurnLine,
    cost_report,
    forecast_sek,
    turn_cost,
)
from galdr.runtime.profiles import PROFILE_ROOT, RuntimeProfile, load_profile
from galdr.services.interfaces import LLMUsage, collect_usage, report_usage
from galdr.services.mock_service import MockAIService
from galdr.services.openai_service import chat_answer

CALLOUSED = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
LINES = ["survey_the_crater", "read_the_ground", "go_still"]
AZURE = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8")


def _profile(tmp_path: Path, text: str, name: str = "priced.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# A price table with round numbers: 1 kr per unit, no VAT unless asked for.
ROUND_PRICES = """prices:
  as_of: 2026-12-17
  currency: USD
  sek_per_unit: 1.0
  vat_rate: 0.0
  models:
    gpt-4o: {input: 2.0, cached_input: 1.0, output: 10.0, cache_write: 3.0}
  speech:
    azure_speech: {synthesis_per_million_chars: 15.0, recognition_per_hour: 1.0}
"""


def _round_profile(tmp_path: Path, vat: str = "0.0", budget: str = "") -> Path:
    head = AZURE.split("prices:\n", 1)[0]
    return _profile(tmp_path, head + ROUND_PRICES.replace("vat_rate: 0.0", f"vat_rate: {vat}") + budget)


def _record(at: datetime, usage: TurnUsage, profile: str = "", **extra) -> TurnRecord:
    return TurnRecord(
        at=at, session_id="s", seed=1, player_turns=1, kind="say", from_node="a", to_node="b",
        usage=usage, profile=profile, timing=TurnTiming(input_done=at - timedelta(seconds=2)),
        **extra,
    )


class _CountingIntent:
    """An intent model that reports its token counts the way the adapters do."""

    def __init__(self, answer: str) -> None:
        self.answer = answer

    async def generate_text(self, messages, **kwargs) -> str:
        report_usage(LLMUsage(prompt_tokens=120, completion_tokens=9, cache_read_tokens=64))
        return self.answer

    async def generate_text_stream(self, messages, **kwargs):
        yield self.answer


# ----- the clock -----

def test_the_clock_keeps_the_first_mark_of_each_part_in_ms_after_the_input():
    ticks = iter([10.0, 10.25, 10.5, 11.0])
    clock = TurnClock(heard_seconds=1.5, now=lambda: next(ticks))
    clock.mark("steps")
    clock.mark("steps")
    clock.mark("first_token")
    timing = clock.timing()
    assert (timing.steps_ms, timing.first_token_ms, timing.playback_ms) == (250.0, 500.0, None)
    with pytest.raises(ValueError):
        clock.mark("lunch")


def test_each_turn_journals_its_timing_and_the_seconds_listened(tmp_path):
    path = tmp_path / "evening.jsonl"
    ai = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai, journal=TurnJournal(path))
    state = engine.create_session(rng_seed=8)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent.start())
        for line in LINES:
            await engine.process_turn(
                state.session_id, InputEvent.say(line), clock=TurnClock(heard_seconds=2.5)
            )

    asyncio.run(run())
    records = read_journal(path)
    assert all(r.timing is not None and r.timing.steps_ms is not None for r in records)
    assert records[0].usage.stt_seconds == 0.0
    assert {r.usage.stt_seconds for r in records[1:]} == {2.5}
    generated = [r for r in records if r.usage.llm_calls]
    assert generated and all(r.timing.first_token_ms is not None for r in generated)
    for r in generated:
        assert r.timing.steps_ms <= r.timing.first_token_ms


def test_every_turn_logs_one_turn_line_without_the_players_words(caplog):
    ai = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai)
    state = engine.create_session(rng_seed=8)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent.start())
        await engine.process_turn(state.session_id, InputEvent.say("I keep my secret phrase"))

    with caplog.at_level(logging.INFO, logger="galdr.core.engine"):
        asyncio.run(run())
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith(TURN_LINE_MARK)]
    assert len(lines) == 2
    assert all("secret phrase" not in line for line in lines)
    parsed = TurnLine.model_validate_json(lines[1][len(TURN_LINE_MARK):])
    assert parsed.player_turns == 1 and parsed.timing is not None


# ----- usage -----

def test_the_intent_calls_and_their_tokens_count_in_the_turns_usage():
    ai = MockAIService()
    engine = GaldrEngine(
        Scenario.load_from_file(CALLOUSED), ai, ai, intent_llm=_CountingIntent('{"action_id": "none", "confidence": 0.9}'),
    )
    state = engine.create_session(rng_seed=8)

    async def run():
        await engine.process_turn(state.session_id, InputEvent.start())
        return await engine.process_turn(state.session_id, InputEvent.say("I look around slowly"))

    usage = asyncio.run(run()).usage
    assert (usage.intent_calls, usage.intent_prompt_tokens, usage.intent_completion_tokens) == (1, 120, 9)
    assert usage.intent_cache_read_tokens == 64


def test_a_whole_chat_answer_reports_its_usage_with_the_cached_tokens():
    message = SimpleNamespace(content="go_still", refusal=None)
    usage = SimpleNamespace(
        prompt_tokens=300, completion_tokens=12,
        prompt_tokens_details=SimpleNamespace(cached_tokens=256),
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage
    )
    with collect_usage() as reported:
        assert chat_answer(response) == "go_still"
    assert reported == [LLMUsage(prompt_tokens=300, completion_tokens=12, cache_read_tokens=256)]


def test_usage_reported_outside_a_collector_goes_nowhere():
    report_usage(LLMUsage(prompt_tokens=1))
    with collect_usage() as reported:
        pass
    assert reported == []


# ----- cost -----

def test_a_turns_cost_is_priced_with_the_table(tmp_path):
    profile = load_profile(_round_profile(tmp_path))
    usage = TurnUsage(
        llm_calls=1, prompt_tokens=1_000_000, completion_tokens=100_000,
        cache_read_tokens=400_000, cache_write_tokens=100_000,
        intent_calls=1, intent_prompt_tokens=500_000, intent_completion_tokens=10_000,
        tts_characters=200_000, stt_seconds=1800,
    )
    cost = turn_cost(usage, profile)
    # 500k fresh at 2, 400k cached at 1, 100k written at 3, 100k out at 10.
    assert cost.narrate == pytest.approx(1.0 + 0.4 + 0.3 + 1.0)
    assert cost.intent == pytest.approx(1.0 + 0.1)
    assert cost.synthesis == pytest.approx(3.0)
    assert cost.recognition == pytest.approx(0.5)


def test_the_mock_profile_costs_nothing():
    usage = TurnUsage(llm_calls=3, prompt_tokens=9000, completion_tokens=900, tts_characters=5000)
    assert turn_cost(usage, load_profile("mock")).total == 0.0


def test_the_cost_of_a_journal_is_computed_against_the_price_table(tmp_path):
    path = _round_profile(tmp_path, vat="0.25")
    start = datetime(2026, 12, 17, 19, 0)
    records = [
        _record(start, TurnUsage(tts_characters=100_000), profile=str(path)),
        _record(start + timedelta(minutes=30),
                TurnUsage(prompt_tokens=1_000_000, completion_tokens=100_000, stt_seconds=3600),
                profile=str(path)),
    ]
    report = cost_report(records, default_profile="mock")
    assert report.turns == 2
    assert report.cost.synthesis == pytest.approx(1.5)
    assert report.cost.narrate == pytest.approx(2.0 + 1.0)
    assert report.cost.recognition == pytest.approx(1.0)
    assert report.vat_sek == pytest.approx(5.5 * 0.25)
    assert report.total_sek == pytest.approx(5.5 * 1.25)
    assert report.profiles == {str(path): "2026-12-17"}
    assert report.forecast_sek is None


def test_a_record_without_a_profile_is_priced_with_the_default(tmp_path):
    path = _round_profile(tmp_path)
    records = [_record(datetime(2026, 12, 17, 19, 0), TurnUsage(tts_characters=1_000_000))]
    assert cost_report(records, default_profile=str(path)).total_sek == pytest.approx(15.0)


# ----- the forecast and the guard -----

BUDGET = """budget:
  max_sek_per_evening: 50
  switch_at: 0.8
  evening_hours: 3.0
  warmup_minutes: 15
  fallback: azure_lean
"""


def test_the_forecast_spreads_the_cost_over_the_evening_after_the_warmup(tmp_path):
    budget = load_profile(_round_profile(tmp_path, budget=BUDGET)).budget
    start = datetime(2026, 12, 17, 19, 0)
    # Before the warmup is over, 15 minutes count as gone: 1 kr becomes 12 kr.
    assert forecast_sek(1.0, start, start + timedelta(minutes=2), budget) == pytest.approx(12.0)
    assert forecast_sek(10.0, start, start + timedelta(minutes=60), budget) == pytest.approx(30.0)
    # Past the planned evening the forecast is what was spent.
    assert forecast_sek(40.0, start, start + timedelta(hours=4), budget) == pytest.approx(40.0)


def test_a_journal_whose_forecast_passes_the_threshold_switches_to_the_fallback(tmp_path):
    expensive = AZURE.replace("synthesis_per_million_chars: 15.0", "synthesis_per_million_chars: 100000.0")
    expensive = expensive.split("budget:\n", 1)[0] + BUDGET
    path = _profile(tmp_path, expensive)
    journal = tmp_path / "evening.jsonl"
    ai = MockAIService()
    switched: list[tuple[str, RuntimeProfile]] = []
    fallback_llm = MockAIService()

    def on_switch(name: str, profile: RuntimeProfile) -> None:
        switched.append((name, profile))
        engine.llm = fallback_llm

    metering = Metering(str(path), load_profile(path), on_switch=on_switch)
    engine = GaldrEngine(
        Scenario.load_from_file(CALLOUSED), ai, ai, journal=TurnJournal(journal), metering=metering
    )
    state = engine.create_session(rng_seed=8)

    async def run() -> None:
        await engine.process_turn(state.session_id, InputEvent.start())
        for line in LINES:
            await engine.process_turn(state.session_id, InputEvent.say(line))

    asyncio.run(run())
    records = read_journal(journal)
    switch = records[0].budget_switch
    assert switch is not None and switch.error == ""
    assert (switch.from_profile, switch.to_profile) == (str(path), "azure_lean")
    assert switch.forecast_sek >= switch.threshold_sek == 40.0
    assert [name for name, _ in switched] == ["azure_lean"]
    assert engine.llm is fallback_llm
    assert {r.profile for r in records[1:]} == {"azure_lean"}
    assert all(r.budget_switch is None for r in records[1:])
    raw = json.loads(journal.read_text(encoding="utf-8").splitlines()[0])
    assert raw["budget_switch"]["to_profile"] == "azure_lean"


def test_a_cheap_evening_never_switches(tmp_path):
    metering = Metering("azure", load_profile("azure"))
    start = datetime(2026, 12, 17, 19, 0)
    for minute in range(0, 120, 5):
        metering.observe(_record(start + timedelta(minutes=minute), TurnUsage(tts_characters=400)))
    assert metering.switch is None
    assert metering.spent_sek > 0


def test_a_switch_that_fails_is_recorded_and_the_evening_goes_on(tmp_path, caplog):
    def broken(name: str, profile: RuntimeProfile) -> None:
        raise RuntimeError("AZURE_SPEECH_KEY is missing")

    metering = Metering("azure", load_profile("azure"), ceiling_sek=0.01, on_switch=broken)
    record = _record(datetime(2026, 12, 17, 19, 0), TurnUsage(tts_characters=10_000))
    with caplog.at_level(logging.WARNING):
        metering.observe(record)
    assert record.budget_switch is not None
    assert record.budget_switch.error == "AZURE_SPEECH_KEY is missing"
    assert metering.profile_name == "azure"
    assert any("[BUDGET]" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_a_missing_fallback_stops_the_start(tmp_path):
    text = AZURE.replace("fallback: azure_lean", "fallback: no_such_profile")
    with pytest.raises(PackageError):
        Metering("x", load_profile(_profile(tmp_path, text)))


def test_the_report_forecasts_with_the_budget_of_the_first_profile(tmp_path):
    path = _round_profile(tmp_path, budget=BUDGET)
    start = datetime(2026, 12, 17, 19, 0)
    records = [
        _record(start + timedelta(seconds=2), TurnUsage(tts_characters=100_000), profile=str(path)),
        _record(start + timedelta(minutes=60), TurnUsage(tts_characters=100_000),
                profile=str(path)),
    ]
    report = cost_report(records, default_profile="mock")
    assert report.total_sek == pytest.approx(3.0)
    assert report.forecast_sek == pytest.approx(9.0)
    assert (report.ceiling_sek, report.threshold_sek) == (50.0, 40.0)


# ----- galdr cost -----

def test_galdr_cost_prints_the_journal_cost_with_vat_and_the_switch(tmp_path, capsys):
    from galdr.cli import main
    from galdr.runtime.metering import BudgetSwitch

    path = _round_profile(tmp_path, vat="0.25", budget=BUDGET)
    start = datetime(2026, 12, 17, 19, 0)
    switch = BudgetSwitch(at=start + timedelta(minutes=30), from_profile=str(path),
                          to_profile="azure_lean", spent_sek=1.0, forecast_sek=41.0,
                          threshold_sek=40.0)
    records = [
        _record(start + timedelta(seconds=2), TurnUsage(tts_characters=100_000), profile=str(path)),
        _record(start + timedelta(minutes=30), TurnUsage(stt_seconds=3600), profile=str(path),
                budget_switch=switch),
    ]
    journal = tmp_path / "evening.jsonl"
    journal.write_text("".join(r.model_dump_json() + "\n" for r in records), encoding="utf-8")
    assert main(["cost", str(journal)]) == 0
    out = capsys.readouterr().out
    assert "evening.jsonl: 2 turns, 2026-12-17 19:00 to 19:30 (0 h 30 min)" in out
    assert "synthesis       1.50 kr" in out
    assert "recognition     1.00 kr" in out
    assert "total           3.12 kr" in out
    assert "the guard switches at 40.00 kr of the ceiling 50.00 kr" in out
    assert "switched from" in out and "to azure_lean at 19:30 (forecast 41.00 kr)" in out


def test_galdr_cost_asks_for_a_profile_when_a_turn_names_none(tmp_path, capsys):
    from galdr.cli import main

    journal = tmp_path / "old.jsonl"
    journal.write_text(
        _record(datetime(2026, 12, 17, 19, 0), TurnUsage(tts_characters=10)).model_dump_json() + "\n",
        encoding="utf-8",
    )
    assert main(["cost", str(journal)]) == 2
    assert "give --profile" in capsys.readouterr().err
    assert main(["cost", str(journal), "--profile", "mock"]) == 0
    assert "total           0.00 kr" in capsys.readouterr().out
