# GALDR Engine: app

This folder holds the engine (`galdr/`), its entry points and its tests. What GALDR is, the install steps and the latency profile are in the [root README](../README.md). The design reasoning is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Entry points

Run from this folder:

```bash
# Text runner: keyboard in, text out. The default mock model needs no keys.
python play_text.py --scenario scenarios/calloused_prologue.json --seed 7
python play_text.py --scenario scenarios/calloused_prologue.json --show-direction --mock-reply "The glass is warm."

# Voice loop: Azure keys in .env and a microphone.
python voice_play.py --scenario scenarios/calloused_prologue.json

# Game and language packages.
python -m galdr.cli validate ../packages/games/fixture_ship
python -m galdr.cli validate ../packages/lang/sv-SE
python -m galdr.cli schema scene

# Server: REST under /api/v1, WebSocket at /ws/{session_id}, browser client at /.
SCENARIO_PATH=scenarios/calloused_prologue.json uvicorn galdr.main:app --reload

# Latency and word counts from a voice loop log.
python parse_benchmark.py benchmark_09.log --no-transcript

# Tests: 596 pass and 4 are skipped without GALDR_EXTRA_PACKAGES.
python -m pytest tests
```

`play_text.py` and `voice_play.py` take `--journal path.jsonl` to write every turn to a JSONL journal. A journal holds the players' lines in full, so keep journals outside the repository.

## Contents

| Path | Holds |
|------|-------|
| `galdr/` | The engine package; the root README lists its modules |
| `scenarios/calloused_prologue.json` | CALLOUSED prologue, 19 nodes, format 1 |
| `static/index.html` | Browser client for the server |
| `benchmark_01.log` to `benchmark_09.log` | Voice loop logs from May 2026, the player's spoken turns redacted |
| `tests/` | 600 tests in 33 modules; goldens in `tests/golden`, package fixtures in `tests/fixtures` |
| `.env.example` | The settings the clients read, with their defaults where they have one; copy it to `.env` |
