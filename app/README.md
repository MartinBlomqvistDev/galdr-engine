# GALDR Engine: app

This folder holds the engine (`galdr/`), its entry points and its tests. What GALDR is, the install steps and the latency profile are in the [root README](../README.md). The design reasoning is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Entry points

Run from this folder:

```bash
# Text runner: keyboard in, text out. The default mock profile needs no keys. It plays
# a game package folder, its build/compiled.json or a format 1 scenario file.
# --profile names another runtime profile in ../config/runtime.
python -m galdr.cli play ../packages/games/calloused --seed 7
python -m galdr.cli play ../packages/games/fixture_ship --seed 7
python -m galdr.cli play scenarios/calloused_prologue.json --show-direction --mock-reply "The glass is warm."

# Voice loop: the azure profile (or --profile) with its keys in .env, and a microphone.
python voice_play.py --scenario scenarios/calloused_prologue.json
python voice_play.py --game ../packages/games/fyrstationen --profile eu
# On the console with no keys: it prints what it would say and reads typed lines.
python voice_play.py --game ../packages/games/fyrstationen --profile mock_voice

# Game and language packages.
python -m galdr.cli validate ../packages/games/fixture_ship
python -m galdr.cli validate ../packages/lang/sv-SE
python -m galdr.cli schema scene

# Every way a package can be played, and its own tests.
python -m galdr.cli prove ../packages/games/fixture_ship
python -m galdr.cli prove ../packages/games/fixture_ship --no-walk --runs 50 --run-turns 200  # random play, no walk
python -m galdr.cli test ../packages/games/fixture_ship

# A format 1 scenario to a package.
python -m galdr.cli migrate my_scenario.json ../build/my_game --evening evening1

# Server: REST under /api/v1, WebSocket at /ws/{session_id}, browser client at /.
SCENARIO_PATH=../packages/games/calloused RUNTIME_PROFILE=mock uvicorn galdr.main:app --reload

# Latency and usage from the [TURN] lines of a voice loop log.
python parse_benchmark.py voice.log

# Tests: 3561 pass and 7 are skipped without GALDR_EXTRA_PACKAGES.
python -m pytest tests
```

`python -m galdr.cli play` and `voice_play.py` take `--journal path.jsonl` to write every turn to a JSONL journal. A journal holds the players' lines in full, so keep journals outside the repository.

## Contents

| Path | Holds |
|------|-------|
| `galdr/` | The engine package; the root README lists its modules |
| `scenarios/calloused_prologue.json` | CALLOUSED's earlier prologue, 19 nodes, format 1; the prologue as it is now is `../packages/games/calloused` |
| `static/` | Browser client for the server: a page, its style and two scripts, with no build step |
| `benchmark_01.log` to `benchmark_09.log` | Voice loop logs from May 2026, the player's spoken turns redacted |
| `tests/` | 3568 tests in 110 modules; goldens in `tests/golden`, package fixtures in `tests/fixtures` |
| `.env.example` | The keys and server settings, generated from `galdr/config.py` by `python -m galdr.config --write`; copy it to `.env` |
