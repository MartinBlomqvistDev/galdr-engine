"""Report latency from the ``[TURN]`` lines of a GALDR log.

The engine logs one ``[TURN]`` line of JSON per turn (``galdr.runtime.metering``)
with the turn's timing and usage and without the player's words. This tool
reads only those lines; every other log line is ignored. Each time is in ms
after the player's input was done: steps 1 to 4, the narrator's first token,
the first speech chunk, its synthesis, and the start of playback, which is
the time to first audio.

Usage (from the repository root):
    python app/parse_benchmark.py voice.log
    python app/parse_benchmark.py voice_01.log voice_02.log --profile azure
    python app/voice_play.py ... 2>&1 | python app/parse_benchmark.py -

Only player turns count unless ``--all`` is given; the session's opening has
no player input. ``--generated`` counts only turns with a narrator call, the
population of the May latency profile (44 generated turns), so the two can
be compared. The target for the time to first audio is the runtime
profile's ``audio.first_audio_target_ms``, or ``--target-ms``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from pydantic import ValidationError

from galdr.pkg.loader import PackageError
from galdr.runtime.metering import TURN_LINE_MARK, TurnLine
from galdr.runtime.profiles import load_profile

# The timing fields reported, with their labels, in the order they happen.
METRICS: list[tuple[str, str]] = [
    ("steps_ms", "Steps 1-4 done"),
    ("first_token_ms", "Narrator first token"),
    ("first_chunk_ms", "First chunk to synthesis"),
    ("first_synthesis_ms", "First synthesis audio"),
    ("playback_ms", "First audio (playback started)"),
]
SYNTHESIS = "First chunk wait for audio"


def parse_lines(lines: list[str]) -> list[TurnLine]:
    """The turn lines among a log's lines.

    Args:
        lines: The log's lines.

    Returns:
        Each ``[TURN]`` line's contents, in order. A line whose JSON does
        not parse is skipped with a note on stderr.
    """
    turns: list[TurnLine] = []
    for number, line in enumerate(lines, start=1):
        at = line.find(TURN_LINE_MARK)
        if at < 0:
            continue
        try:
            turns.append(TurnLine.model_validate_json(line[at + len(TURN_LINE_MARK):].strip()))
        except ValidationError:
            print(f"line {number}: a {TURN_LINE_MARK} line that does not parse; skipped",
                  file=sys.stderr)
    return turns


def metrics(
    turns: list[TurnLine], all_turns: bool = False, generated: bool = False
) -> dict[str, list[float]]:
    """Each timing's values across the turns that reached it.

    Args:
        turns: The parsed turn lines.
        all_turns: Count the opening and other signal turns too.
        generated: Count only turns with a narrator call.

    Returns:
        The values per label, plus the first chunk's synthesis time.
    """
    results: dict[str, list[float]] = {label: [] for _, label in METRICS}
    results[SYNTHESIS] = []
    for turn in turns:
        if turn.timing is None or (turn.kind == "signal" and not all_turns):
            continue
        if generated and turn.usage.llm_calls == 0:
            continue
        for field, label in METRICS:
            value = getattr(turn.timing, field)
            if value is not None:
                results[label].append(value)
        chunk, done = turn.timing.first_chunk_ms, turn.timing.first_synthesis_ms
        if chunk is not None and done is not None:
            results[SYNTHESIS].append(done - chunk)
    return results


def _percentile(data: list[float], p: float) -> float:
    if not data:
        return 0.0
    s = sorted(data)
    idx = (p / 100) * (len(s) - 1)
    lo, hi = int(idx), min(int(idx) + 1, len(s) - 1)
    return s[lo] + (idx - lo) * (s[hi] - s[lo])


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    return {
        "n": len(values),
        "min": min(values),
        "mean": sum(values) / len(values),
        "p50": _percentile(values, 50),
        "p95": _percentile(values, 95),
        "max": max(values),
    }


def report(results: dict[str, list[float]], target_ms: int) -> str:
    """The latency table and the target line.

    Args:
        results: The values per label, from ``metrics``.
        target_ms: The target for the time to first audio.

    Returns:
        The report text.
    """
    out = [
        f"\n{'Metric':<34} {'n':>4}  {'min':>8}  {'mean':>8}  {'p50':>8}  {'p95':>8}  {'max':>8}",
        "-" * 90,
    ]
    for label, values in results.items():
        if not values:
            continue
        s = _stats(values)
        out.append(
            f"{label:<34} {s['n']:>4.0f}  {s['min']:>6.0f}ms  {s['mean']:>6.0f}ms  "
            f"{s['p50']:>6.0f}ms  {s['p95']:>6.0f}ms  {s['max']:>6.0f}ms"
        )
    audio = results.get("First audio (playback started)", [])
    if audio:
        s = _stats(audio)
        under = sum(1 for v in audio if v < target_ms) / len(audio) * 100
        out.append("")
        out.append(
            f"First audio target {target_ms}ms: p50 {s['p50']:.0f}ms, p95 {s['p95']:.0f}ms; "
            f"{under:.0f}% of turns under the target"
        )
    return "\n".join(out) + "\n"


def usage_report(turns: list[TurnLine]) -> str:
    """What the turns spent, summed: model calls and tokens, speech characters and seconds."""
    total = {"narrator calls": 0, "narrator calls failed": 0, "narrator tokens in": 0,
             "narrator tokens out": 0, "intent calls": 0, "intent calls failed": 0,
             "intent tokens in": 0, "intent tokens out": 0, "speech characters": 0}
    seconds = 0.0
    for turn in turns:
        u = turn.usage
        total["narrator calls"] += u.llm_calls
        total["narrator calls failed"] += u.llm_errors
        total["narrator tokens in"] += u.prompt_tokens
        total["narrator tokens out"] += u.completion_tokens
        total["intent calls"] += u.intent_calls
        total["intent calls failed"] += u.intent_errors
        total["intent tokens in"] += u.intent_prompt_tokens
        total["intent tokens out"] += u.intent_completion_tokens
        total["speech characters"] += u.tts_characters
        seconds += u.stt_seconds
    lines = [f"{label:<34} {value:>8}" for label, value in total.items()]
    lines.append(f"{'seconds listened':<34} {seconds:>8.1f}")
    return f"{len(turns)} turn lines\n" + "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point.

    Args:
        argv: The arguments, or None to read them from the command line.

    Returns:
        0, or 1 when there is no input or no turn line.
    """
    parser = argparse.ArgumentParser(description="Latency from the [TURN] lines of a GALDR log")
    parser.add_argument("files", nargs="*", default=["-"], help="log files to read (- for stdin)")
    parser.add_argument("--all", action="store_true", help="count the opening and signal turns")
    parser.add_argument(
        "--generated", action="store_true",
        help="count only turns with a narrator call, as the May latency profile did",
    )
    parser.add_argument(
        "--profile", default="azure",
        help="runtime profile whose audio.first_audio_target_ms is the target (default: azure)",
    )
    parser.add_argument("--target-ms", type=int, default=None, help="the target, overriding the profile's")
    args = parser.parse_args(argv)

    lines: list[str] = []
    for name in args.files:
        if name == "-":
            lines.extend(sys.stdin.read().splitlines())
            continue
        path = Path(name)
        if not path.exists():
            print(f"File not found: {name}", file=sys.stderr)
            continue
        lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
    if not lines:
        print("No input.", file=sys.stderr)
        return 1

    turns = parse_lines(lines)
    if not turns:
        print(f"No {TURN_LINE_MARK} lines found. Is this a log from today's engine?", file=sys.stderr)
        return 1
    target = args.target_ms
    if target is None:
        try:
            target = load_profile(args.profile).audio.first_audio_target_ms
        except PackageError as exc:
            parser.error(str(exc))
    print(report(metrics(turns, args.all, args.generated), target))
    print(usage_report(turns))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
