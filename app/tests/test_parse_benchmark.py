"""parse_benchmark reads only the [TURN] lines of a log; the fixture lines are written here."""

from __future__ import annotations

import io
import json

import parse_benchmark


def _turn(kind: str, playback: float | None, **timing: float) -> str:
    """One log line as the engine writes it, with a logging prefix."""
    data = {
        "at": "2026-12-17T19:05:00", "session_id": "s1", "player_turns": 1, "kind": kind,
        "node_id": "the_dark", "method": "exact", "profile": "azure",
        "timing": {"input_done": "2026-12-17T19:04:57", "playback_ms": playback, **timing},
        "usage": {"llm_calls": 1, "prompt_tokens": 900, "completion_tokens": 60,
                  "intent_calls": 1, "intent_prompt_tokens": 300, "intent_completion_tokens": 12,
                  "tts_characters": 240, "stt_seconds": 3.5},
    }
    return f"2026-12-17 19:05:00,001 [INFO] galdr.core.engine: [TURN] {json.dumps(data)}"


FIXTURE = [
    "2026-12-17 19:04:50,000 [INFO] __main__: [STREAM TTFA] 1631ms to first sentence",
    "2026-12-17 19:04:51,000 [INFO] galdr.services.azure_service: [TTS] voice=en-GB-RyanNeural chars=40 latency_ms=310",
    "2026-12-17 19:04:52,000 [INFO] __main__: [USER INPUT]: a line the tool must not read",
    _turn("signal", 400.0, steps_ms=1.0, first_chunk_ms=2.0, first_synthesis_ms=300.0),
    _turn("say", 2000.0, steps_ms=600.0, first_token_ms=1400.0, first_chunk_ms=1700.0,
          first_synthesis_ms=1990.0),
    _turn("say", 3000.0, steps_ms=700.0, first_token_ms=2100.0, first_chunk_ms=2600.0,
          first_synthesis_ms=2950.0),
    _turn("say", None, steps_ms=650.0),
    "2026-12-17 19:06:00,000 [INFO] galdr.core.engine: [TURN] {not json",
    "2026-12-17 19:06:01,000 [ERROR] __main__: [TURN ERROR] session_not_found",
]


def test_only_the_turn_lines_are_read(capsys):
    turns = parse_benchmark.parse_lines(FIXTURE)
    assert [t.kind for t in turns] == ["signal", "say", "say", "say"]
    # The broken JSON line is noted; the voice loop's turn error line is no turn line.
    assert capsys.readouterr().err.count("does not parse") == 1


def test_player_turns_give_each_timing_and_the_first_chunks_synthesis():
    results = parse_benchmark.metrics(parse_benchmark.parse_lines(FIXTURE))
    assert results["Steps 1-4 done"] == [600.0, 700.0, 650.0]
    assert results["Narrator first token"] == [1400.0, 2100.0]
    assert results["First audio (playback started)"] == [2000.0, 3000.0]
    assert results[parse_benchmark.SYNTHESIS] == [290.0, 350.0]


def test_all_turns_counts_the_opening_too():
    results = parse_benchmark.metrics(parse_benchmark.parse_lines(FIXTURE), all_turns=True)
    assert results["First audio (playback started)"] == [400.0, 2000.0, 3000.0]


def test_the_report_measures_first_audio_against_the_target():
    text = parse_benchmark.report(parse_benchmark.metrics(parse_benchmark.parse_lines(FIXTURE)), 2500)
    assert "First audio target 2500ms: p50 2500ms, p95 2950ms; 50% of turns under the target" in text
    assert "Narrator first token" in text


def test_the_usage_is_summed_over_every_turn_line():
    text = parse_benchmark.usage_report(parse_benchmark.parse_lines(FIXTURE))
    assert text.startswith("4 turn lines")
    assert "narrator tokens in                     3600" in text
    assert "seconds listened                       14.0" in text


def test_the_command_takes_the_target_from_the_profile(tmp_path, capsys, monkeypatch):
    log = tmp_path / "voice.log"
    log.write_text("\n".join(FIXTURE), encoding="utf-8")
    assert parse_benchmark.main([str(log)]) == 0
    captured = capsys.readouterr()
    assert "First audio target 2000ms" in captured.out
    assert "does not parse" in captured.err
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(FIXTURE)))
    assert parse_benchmark.main(["-", "--target-ms", "3500"]) == 0
    assert "100% of turns under the target" in capsys.readouterr().out


def test_a_log_without_turn_lines_is_an_error(tmp_path, capsys):
    log = tmp_path / "old.log"
    log.write_text("\n".join(FIXTURE[:3]), encoding="utf-8")
    assert parse_benchmark.main([str(log)]) == 1
    assert "No [TURN] lines found" in capsys.readouterr().err


def test_generated_counts_only_turns_with_a_narrator_call():
    scripted = _turn("say", 900.0, steps_ms=5.0).replace('"llm_calls": 1', '"llm_calls": 0')
    turns = parse_benchmark.parse_lines([*FIXTURE, scripted])
    every = parse_benchmark.metrics(turns)
    generated = parse_benchmark.metrics(turns, generated=True)
    assert every["First audio (playback started)"] == [2000.0, 3000.0, 900.0]
    assert generated["First audio (playback started)"] == [2000.0, 3000.0]
