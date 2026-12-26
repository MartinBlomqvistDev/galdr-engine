# GALDR Engine

[![CI](https://github.com/MartinBlomqvistDev/galdr-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/MartinBlomqvistDev/galdr-engine/actions/workflows/ci.yml)

GALDR is an engine for voice-first interactive stories, written from scratch in Python 3.12 with no agent framework. A dramatist authors the story graph (nod-regi) and directs the AI's performance in each scene (prompt-regi). Dice and authored rules decide every outcome. The AI narrates the decided outcome and never decides it.

**What runs today**

- Plays a game written as one JSON scenario (format 1) or as a game package (format 2, a folder of YAML files that `galdr validate` checks and compiles).
- The repository ships CALLOUSED, a voice-only RPG in English, as the game package `packages/games/calloused`: 65 scenes over two evenings, the prologue first and then the days at home and the way over the White Sea. Its narrator has a voice at Azure. `app/scenarios/calloused_prologue.json` is an earlier version of the prologue, 19 nodes in format 1. The repository also ships `packages/games/fyrstationen`, a short Swedish game for three players with a talk, a frozen hatch, a fight in an engine room and an end, and `packages/games/fixture_ship`, a small Swedish package with five scenes and two ends that the tests play.
- Every client sends its turns through one function, `process_turn`: a voice loop (Azure Speech in and out, ElevenLabs optional, or the console with no keys), the text runner `galdr play`, which needs no API keys, and a FastAPI server with REST, WebSocket and a browser client. Each takes a package or a scenario file.
- The server plays one game for several groups at once, each with a session, a budget and a save of its own. A group can sit at one screen or open the same evening on several phones. The browser client takes its title, language and every word from the game, reads lines aloud on request and has a button to hold while speaking. Without an access token the server answers only the computer it runs on. On a server without keys, a group can bring its own for the evening.
- A package's own rules decide each turn. A state store with one write gate keeps every declared flag and counter to its type and bounds, and an effect interpreter runs the effects. Conditions, computed values and template holes are written in GEL, the engine's expression language. Anything in a package that the engine cannot play yet stops the load. Each refusal names the file it is in; a refusal inside an action also names the action.
- A game can hold encounters, played in turns by a mode of its ruleset: initiative order, rounds, exits with effects and the way back into the scenes. Under `srd521` a player character can attack, attack to knock out, use a device with charges, dodge, pass and, in an encounter with zones, move or withdraw. The rules hold attack rolls against armour class, critical hits, damage with immunity, resistance and vulnerability, death saves, conditions, reach counted in zones, opportunity attacks by the opponents, and standing orders: a player can say in advance that their character strikes if someone leaves. Tactics tables decide what opponents and allied cast members do, and no model picks a move. An encounter can have a clock that acts every round, actions of its own and exits only they lead to.
- A game sets how its fights go in its own files: tactics, the clock, the ruleset's options and a `rules.yaml` that gives everyone in a fight numbers of the game's own, such as mana or morale, and adds to or replaces the ruleset's actions, rules, conditions and turn order. None of it needs engine code.
- Between the fights a scene can rest the player characters, for an hour or a night, and raise their level. What a rest gives and what a level adds are the ruleset's data, and a game can change both.
- A game can have an announcer that says what the rules decide before the narrator tells it: turn order, hits and misses, wounds and conditions. It reads a player's roll back with the odds in words, and the roll waits until the player has let it go or stopped it. Under `srd521` a player can then spend Heroic Inspiration for advantage. The players can also roll real dice and say what they show. A game chooses how its fights are told: one reply to a turn, one to the player and one to what the opponents do, or written lines without a model call. `galdr prove` lists the odds of each roll with and without it.
- The voice loop saves a package at every turn, before the outcome is told, in one file per group of players. The next evening goes on from there with the same dice, and the characters follow the group to its next game.
- With `--buttons` each player at the table has a key of their own. A press opens the microphone for that player and cuts the narrator short, but never the announcer.
- Turns can be written to a JSONL journal, one line per turn. A journal replays to the same state from the session's dice seed. `galdr mask` copies a journal without the players' words, and `galdr replay` checks a journal against the game, masked or not.
- `galdr prove` checks a package before anyone plays it. It plays every action, walk and unmatched line in every state the group can reach, with every tier a check can give, and judges what the package's `proofs.yaml` says must hold. When a game has too many states for that, each condition gets a walk of its own that follows only what can touch it. Four personas play whole evenings with seeded dice, and a run that fails is written as a journal that replays to the same failure. They can also play without the walk, for a game that is too large for it. A fight can be played thousands of times by a persona the package describes, and the package says how often it may be won, lost or cost a life. `galdr test` plays the package's own playthroughs and scores the lines players may say. Neither calls a model unless a profile is named.
- Deterministic output guards check each generated sentence before it is spoken.
- Engine language packages for `en-GB` and `sv-SE` hold the lines the engine speaks, the fixed text of its prompts, the words it matches input against and the text runner's own lines. A format 1 node without a voice name gets the English default `Narrator` as its cast name.
- Every turn logs one line with when each part was done and what it spent; `galdr cost` prices a turn journal, and a budget guard can switch to a cheaper runtime profile during the evening. `galdr eval` measures candidate models on labelled intent lines and played turns and writes their answers for a blind test.
- 3690 tests in 113 modules. Without the game files kept outside the repository, 3683 pass and 7 are skipped.

**What is being built next**

- A new latency measurement of the voice chain as it is now.
- Later: GPS triggering of scenes.

**Measured latency.** Input to first audio was 2.9s at p50 over 44 generated turns in May 2026 (Azure gpt-4o and Azure AI Speech), too slow for conversational turn-taking. That profile was measured on code from before commit `74bff2f`, which made the voice loop merge streamed sentences into chunks before synthesis. The voice loop has changed again since: it now speaks the first sentence alone and plays it as soon as it is synthesised. Today's chain has not been measured. See [Latency profile](#latency-profile-n44-generated-turns-benchmarks-03-09-azure-gpt-4o--azure-ai-speech).

---

## What it does

- **Authored outcomes**: a player's line is matched to one of the scene's authored actions, the action's skill check is rolled (d20 plus ability modifier against a DC, D&D 5e style), and the authored consequences and transition are applied. Only then is the narrator model called, with the outcome already decided.
- **Prompt composed from data**: `galdr/regi/composer.py` builds the narrator's messages in stable, scene and turn slots, with every fixed word from the language package.
- **Output guards**: each generated sentence is checked for a safety floor matched by stem, the scene's forbidden topics, text from a cast member's `never_reveal`, a prompt leak, numbers the author did not write, a sentence in another language, an outcome told after input that resolved no action, a hit or a death the dice ruled out in a game with an announcer, a line that has been said in the same turn, and the scene's word cap. A stopped sentence is left out and journalled, and a fallback line is said when nothing of the answer is left. The guards match words. A paraphrase passes. A correct sentence can also be stopped.
- **Streaming speech**: the model's token stream is split into sentences. The voice loop merges them into chunks of at least 200 characters (the last one may be shorter). Synthesis of the next chunk runs while the current one plays. Written openings are synthesised in one block without a model call. Written lines are kept on disk once they have been spoken, so the next time they start at once and cost nothing.
- **Narrator tonality**: each node carries authored `VoiceParams` (emotion, tempo, reverb) for the speech synthesiser. What the state holds, such as how worn out the player is, reaches the narrator as the sentences the author wrote for it.
- **Outside sources, off by default**: a game turns on daylight, weather (Open-Meteo) and the players' position under `sources`. Answers are cached and a turn never waits for them. CALLOUSED turns on daylight from the local clock.
- **Location**: a node can carry a GPS anchor. With `sources.geo`, a position sent over REST or WebSocket gives the narrator a proximity line and the voice its reverb. GPS triggering is planned and not built: no position activates a node or advances the story. The voice loop sends no position.
- **Offline**: dice, flags, transitions and offline intent matching run without an API key. The mock model narrates in the text runner and in the tests. On the `mock_voice` profile the voice loop runs without keys too: it prints what it would say and reads typed lines.
- **Backends**: Azure OpenAI and Azure AI Speech (the voice loop), ElevenLabs TTS (optional), OpenAI and servers with its API such as Ollama, Claude through the Anthropic SDK (on Vertex AI in `eu` when the profile keeps data in the EU; the SDK comes with the `anthropic` extra), mock (offline and tests).

---

## Processing pipeline

```text
Player speech (microphone)
         |
         v
    Azure Speech STT
         |
         v
    Intent matching          <- an exact digit, id or example first; else the intent model
         |                      picks one of the node's actions, or none; offline matching
         |                      when there is no model, the call fails or the answer misses
         v
    Skill check              <- d20 + modifier against the action's DC, five result tiers
         |
         v
    Entry conditions,        <- the target's entry conditions, then the consequences
    consequences                (Pydantic-validated)
         |
         v
    Node transition          <- on_enter once, every auto_next hop
         |
         v
    Ambient and geofence     <- daylight, weather and proximity lines from the cache,
         |                      for the scene being narrated, when the game turns them on
         v
    Prompt                   <- composed from the game's data and its language package
         |
         v
    LLM (streaming token stream)
         |
         v
    Sentence splitter        <- abbreviations from the language package stay whole
         |
         v
    Output guards            <- every generated sentence, before speech
         |
         v
    TTS synthesis            <- chunks of at least 200 characters; the next chunk
         |                      synthesises while the current one plays
         v
    Playback (sounddevice, 16kHz, reverb post-processing)
```

Steps from intent matching to the node transition are written to the session once, before anything is said. The full turn is described in [app/ARCHITECTURE.md](app/ARCHITECTURE.md#one-turn-process_turn).

---

## Repo layout

```text
app/
├── galdr/
│   ├── core/
│   │   ├── engine.py              # GaldrEngine and process_turn: resolve the turn, then narrate it
│   │   ├── turn.py                # InputEvent, TurnResult, speech segments
│   │   ├── window.py              # What is said while a roll waits, and what it means
│   │   ├── nodes.py               # Scenario (format 1), NarrativeNode, Condition, Consequence
│   │   ├── state.py               # GameState, its party of Characters, World: all Pydantic
│   │   └── saves.py               # Checkpoints and group saves, written atomically
│   ├── expr/                      # GEL: lexer, parser, type check, evaluator, templates, dice strings
│   ├── story/
│   │   ├── runner.py              # An encounter played from its start to an exit, state by state
│   │   ├── seats.py               # Seats: who each seat and the table last talked to (decision 32)
│   │   └── triggers.py            # A scene's triggers after a turn; once for the whole save
│   ├── rules/
│   │   ├── rulesets.py            # Ruleset packages loaded, with what a game's rules.yaml changes in them
│   │   ├── modes.py               # A ruleset's modes, rules and actions checked: no loop without a stop
│   │   ├── tactics.py             # What someone without a player does: the first row of its table that can be done
│   │   ├── spatial.py             # Zones, steps between them and who is in melee with whom
│   │   ├── standing_orders.py     # What a player has said in advance that their character does
│   │   ├── conditions.py          # Conditions: who has which, what they do to a roll, when they end
│   │   ├── checks.py              # resolve_check: a check under the game's ruleset, with its odds
│   │   ├── rng.py                 # The random number port: keyed, stream and forced dice
│   │   ├── actors.py              # The party, the creatures with stat blocks and an effect's target
│   │   ├── store.py               # Declared state: one write gate with types, bounds and start values
│   │   ├── context.py             # RulesContext: what GEL and the effects read and write in a turn
│   │   ├── effects.py             # The effect interpreter: one handler per effect, in a registry
│   │   ├── announcer.py           # What the announcer says, and the roll that waits after its read-back
│   │   └── play.py                # A package's rules in a turn: what is offered, entered and resolved
│   ├── runtime/
│   │   ├── journal.py             # One JSON line per turn, masking for publishing, and replay_journal
│   │   ├── profiles.py            # Runtime profiles: the schema and load_profile
│   │   ├── voices.py              # A game's spoken languages, and whether a provider has its voices
│   │   ├── providers.py           # build_services: every model and speech client from a profile
│   │   ├── speech_cache.py        # Written lines kept on disk once they have been spoken
│   │   ├── sounds.py              # A game's sounds, played among the lines
│   │   ├── buttons.py             # A button for each player: who pressed, and what waits to be answered
│   │   ├── evening.py             # An evening's turns and its save, for every client
│   │   └── text_runner.py         # galdr play: a game as text at the keyboard
│   ├── prove/
│   │   ├── table.py               # The engine as the prover plays it: real rules, chosen dice
│   │   ├── reads.py               # What the rules read, which is what tells two states apart
│   │   ├── walker.py              # Every way a game can go, the shortest first
│   │   ├── fights.py              # An encounter's clock and own actions, gone through round by round
│   │   ├── ahead.py               # What can still be read from a place on, so the walk forgets the rest
│   │   ├── slices.py              # A walk of its own for one condition, when the whole was cut
│   │   ├── random_walker.py       # Personas that play whole evenings on seeded dice
│   │   ├── trials.py              # A fight played many times, and how often it ends in which way
│   │   ├── proofs.py              # proofs.yaml judged, and what is wrong or worth a look
│   │   ├── rule_cases.py          # A ruleset's tests/rules.yaml, on made-up actors with forced dice
│   │   ├── report.py              # The report of galdr prove
│   │   └── playtest.py            # galdr test: playthroughs, players' lines, ruleset cases
│   ├── edit/
│   │   ├── reading.py             # Scenes and ways read from the files, half-written ones too
│   │   ├── asking.py              # What the narrator reads in a turn, asked of the engine itself
│   │   ├── layout.py              # Where the boxes stand, kept in .editor/ in the package
│   │   ├── server.py              # galdr edit: the map and its page, on this machine only
│   │   └── static/                # The page: HTML, CSS and plain JavaScript
│   ├── pkg/
│   │   ├── loader.py              # Package YAML with line marks; only true and false are booleans
│   │   ├── schemas.py             # Strict schemas for every package file
│   │   ├── compiler.py            # References resolved, build/compiled.json with a content hash
│   │   ├── evenings.py            # Which evenings can come to a scene, and whether one follows
│   │   ├── proofs.py              # proofs.yaml and tests/ checked against the package
│   │   ├── lint.py                # Warnings that stop nothing: missing examples, scenes nobody can stay in
│   │   ├── lang.py                # Engine language packages and their key registry
│   │   ├── expressions.py         # Every expression and template hole of a package type-checked
│   │   ├── game.py                # A compiled package as the engine plays it: scenes as nodes, rules as data
│   │   └── migrate_v1.py          # galdr migrate: a format 1 scenario to a package
│   ├── regi/
│   │   ├── composer.py            # Narrator prompt from data: stable, scene and turn slots
│   │   ├── guards.py              # Output guards on every generated sentence
│   │   ├── tagstream.py           # Speaker tags in a generated answer, read as it streams
│   ├── services/
│   │   ├── interfaces.py          # VoiceParams, service protocols
│   │   ├── azure_service.py       # Azure OpenAI LLM + Azure Speech STT/TTS
│   │   ├── elevenlabs_service.py  # ElevenLabs TTS (optional)
│   │   ├── openai_service.py      # OpenAI chat completions, also for local servers
│   │   ├── anthropic_service.py   # Claude through the Anthropic SDK, or on Vertex AI
│   │   └── mock_service.py        # Offline model: queued replies, written replies, a failing stream
│   ├── api/
│   │   ├── tables.py              # One table per session: its engine, evening, listeners and speech
│   │   ├── access.py              # Who may use the server, and a group's own keys kept out of every log
│   │   ├── routes.py              # REST under /api/v1: sessions, input, speech, state
│   │   ├── websocket.py           # Real-time: text and recorded speech in, turns and requested speech out
│   │   └── middleware.py          # Request timing, warns above 500ms
│   ├── geo/
│   │   └── geofence.py            # Haversine distance, proximity line, reverb from distance
│   ├── guardrails/
│   │   └── filter.py              # Safety floor and per-scene topics, matched by stem
│   ├── ambient/
│   │   ├── context.py             # Ambient line: cached, never waited for, words from the language
│   │   ├── daylight.py            # Daylight phase from sunrise and sunset or the clock
│   │   └── weather.py             # Current weather from Open-Meteo
│   ├── utils/
│   │   ├── sentence_splitter.py   # Async token stream -> sentence iterator
│   │   └── audio.py               # Reverb post-processing (scipy fftconvolve)
│   ├── cli.py                     # The galdr command: validate, prove, test, schema, migrate, play
│   ├── config.py                  # Keys and server settings from app/.env; writes .env.example
│   └── main.py                    # FastAPI app entry point
├── scenarios/
│   └── calloused_prologue.json    # CALLOUSED's earlier prologue, 19 nodes (format 1)
├── static/                        # Browser client for the server: HTML, CSS and plain JavaScript
├── voice_play.py                  # Voice loop
├── parse_benchmark.py             # Latency and usage from the [TURN] lines of a log
├── benchmark_01.log ... 09.log    # The logs behind the May 2026 latency profile
└── tests/                         # The pytest suite, goldens in tests/golden
config/
└── runtime/                       # Runtime profiles: mock, mock_voice, azure, azure_lean, eu, claude, claude_lean, local, and the candidates luna, terra, haiku, sonnet
packages/
├── lang/en-GB, lang/sv-SE         # Engine language packages
├── rulesets/galdr-classic         # The skill check format 1 has always rolled, as data
├── rulesets/srd521                # The checks and the combat rules of the SRD 5.2.1, with its attribution
└── games/
    ├── calloused                  # CALLOUSED, 65 scenes over two evenings
    │   └── lang                   # CALLOUSED's language override (speech recognition stays en-US)
    ├── fixture_ship               # Small Swedish game package that the tests play
    └── fyrstationen               # Short Swedish game for three, with an SRD fight and its attribution
Calloused_game/                    # Authoring guide, package field reference, CALLOUSED design and log
```

---

## Running

Requires Python 3.12 (`requires-python = ">=3.12,<3.13"` in the root `pyproject.toml`) and, for the voice loop with speech recognition, a microphone. The engine needs only the runtime dependencies. The voice loop on Azure AI Speech also needs the `azure` and `audio` extras, ElevenLabs TTS the `elevenlabs` extra, a Claude profile the `anthropic` extra, and the tests the `dev` extra. On `mock_voice` the voice loop needs no extra and no microphone. `requirements-lock.txt` holds the exact versions the test suite passed on.

From the repository root:

```bash
python -m venv .venv   # then activate it
pip install -e ".[azure,elevenlabs,anthropic,audio,dev]"
# or pinned: pip install -r requirements-lock.txt, then pip install -e . --no-deps

# Text runner: galdr play takes a game package folder, its build/compiled.json or a
# format 1 scenario file. No audio and no keys with the default mock profile. Each line
# is one turn; "Name: line" sets the speaker, which a party of several needs. A quit
# word from the game's language package (quit in English, avsluta in Swedish), with or
# without a name before it, ends the session. --show-direction
# prints every request the narrator model would get, each --mock-reply "text" gives
# the mock narrator's next reply word for word, and --journal writes every turn to a
# JSONL file. --profile azure (or eu, local, or the path to a profile file) runs on
# another runtime profile in config/runtime, with its keys in app/.env. The runner's
# own lines come from the game's language package.
galdr play packages/games/calloused --seed 7 --show-direction
galdr play packages/games/fyrstationen --seed 7
galdr play app/scenarios/calloused_prologue.json --seed 7

# Voice loop: runs on the azure runtime profile unless --profile names another with
# speech recognition and synthesis. Needs the profile's keys in app/.env and a microphone.
python app/voice_play.py --scenario app/scenarios/calloused_prologue.json
# A package is spoken in its own voices and its own language.
python app/voice_play.py --game packages/games/fyrstationen --profile eu
# The same with a button for each player: a key, a pedal or a USB button that sends one.
python app/voice_play.py --game packages/games/fyrstationen --profile eu --buttons
# The same loop with no keys, no network and no sound: the mock narrates, the console
# prints what would be said and reads typed lines.
python app/voice_play.py --game packages/games/fyrstationen --profile mock_voice

# Game packages (format 2): check a package and write its build/compiled.json,
# check an engine language package, or print the JSON Schema of a file kind.
galdr validate packages/games/fixture_ship
galdr validate packages/lang/sv-SE
galdr validate packages/games/fyrstationen --profile eu   # has every voice a name at its speech provider?
galdr schema scene

# galdr prove walks every way a package can be played, judges its proofs.yaml and lets
# four personas play it at random. galdr test plays its own playthroughs and matches the
# lines in its tests/ folder. No keys are needed. --no-walk leaves the walk out for a game
# too large for it, and --run-turns says how many turns a random evening may take.
galdr prove packages/games/fixture_ship
galdr prove packages/games/fixture_ship --no-walk --runs 50 --run-turns 200
galdr test packages/games/fixture_ship

# galdr edit draws a package as a map at http://127.0.0.1:8790 and follows its files as
# they change. It shows what the narrator reads on each way, and writes no package file.
galdr edit packages/games/calloused

# galdr migrate writes a format 1 scenario as a package folder, compiles it and checks
# that the engine can play it. It stops, naming the node, at what a package has no
# place for: the earlier CALLOUSED file stops at the pressure_base of its places.
galdr migrate my_scenario.json build/my_game --evening evening1

# Latency from the voice loop's log: the engine logs one [TURN] line per turn, and
# parse_benchmark reads only those lines. galdr cost prices a turn journal.
python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --journal evening.jsonl 2>&1 | tee voice.log
python app/parse_benchmark.py voice.log
galdr cost evening.jsonl

# galdr eval runs evaluation sets against runtime profiles and writes results.json,
# blind.md and blind_key.json. The fixed Swedish evaluation prompt is in the repository.
galdr eval --profile mock --prompt app/tests/fixtures/eval_prompt_sv.txt --out build/eval

# Tests
python -m pytest app/tests
```

From `app/` the same commands work without installing the `galdr` command: `python -m galdr.cli play ../packages/games/calloused --seed 7`, `python -m galdr.cli validate ../packages/games/fixture_ship`, `python -m pytest tests`.

The FastAPI server runs from `app/` and needs `SCENARIO_PATH` and `RUNTIME_PROFILE` in `app/.env` or the environment:

```bash
cd app
SCENARIO_PATH=../packages/games/calloused RUNTIME_PROFILE=mock uvicorn galdr.main:app --reload
# Browser client: http://127.0.0.1:8000    API docs: http://127.0.0.1:8000/docs
# REST: /api/v1/health, /api/v1/sessions, /api/v1/sessions/{id}/input, ...
```

uvicorn listens on 127.0.0.1:8000 unless `--host` and `--port` say otherwise. Without `ACCESS_TOKEN` in `app/.env` the server refuses every other computer. With it, every request has to carry the token, and the browser client asks for it once. On the `mock` profile the server makes no network call: actions match offline, written openings are returned and the mock narrator answers the rest. A profile that needs a key which is not in `app/.env` stops the start with the key's name, unless it keeps all data in the EU (`residency: eu`): then the server starts and each group is asked for its own keys. The guide describes [the server and the browser client](Calloused_game/SCENARIO_AUTHORING_GUIDE.md#the-server-and-the-browser-client).

---

## Configuration

Two places hold the configuration. A runtime profile in `config/runtime/` (`mock`, `azure`, `eu`, `local`, or your own file) names the provider and model for each role, the speech services, sampling, time limits and prices; the authoring guide lists its fields. `app/.env` holds only the keys, the Azure OpenAI endpoint and the server's settings. Copy `app/.env.example` to `app/.env` and fill in the keys the profile you run needs:

```env
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_ENDPOINT=https://...
AZURE_SPEECH_KEY=...

# Only for a profile that names them
OPENAI_API_KEY=...
ANTHROPIC_API_KEY=...
ANTHROPIC_VERTEX_PROJECT_ID=...
ELEVENLABS_API_KEY=...

# The server only
SCENARIO_PATH=../packages/games/calloused
RUNTIME_PROFILE=mock
ACCESS_TOKEN=...
```

`app/galdr/config.py` reads the file. A key it does not know stops the start and names the closest known key. A key that moved to the profile, such as `AZURE_OPENAI_DEPLOYMENT` or `WAIT_LINE_AFTER_SECONDS`, is a warning that says where it went. `app/.env.example` is generated from the settings with `python -m galdr.config --write`, run from `app/`.

---

## Tests

```bash
python -m pytest app/tests
```

3690 tests in 113 modules: 3683 pass and 7 are skipped. The skipped seven read evening 1 of a Swedish game whose files are kept outside the repository; `GALDR_EXTRA_PACKAGES` names their folder. With it, all 3690 pass. CALLOUSED's goldens in `app/tests/golden/calloused` hold the system prompt of every scene, the message list sent to the narrator for a line that matches nothing in every scene, and 12 seeded walks that together take every action and see both outcomes of every check. Two of the walks also hold every message sent to the narrator. `app/tests/golden/calloused_format1` holds the same for the earlier prologue, with ten walks. All are compared byte for byte. A boundary test checks that no game id or role name stands in `app/galdr`.

The workflow in `.github/workflows/ci.yml` runs the suite on Linux at every push and pull request, divided among eight jobs, together with `ruff check` and with `galdr validate` and `galdr test` on every package in `packages/games`. It uses the mock profile and no keys. `python -m pytest app/tests --part 2/8` runs the second of the eight parts.

---

## CALLOUSED

The included game is CALLOUSED, a voice-only RPG first built as a degree project. The heat a village lives on stopped three days ago, and the player and Lo have gone out on a crater floor of glass to find out why. The glass breaks. The player falls into a place that has been closed for 50,000 years: a small cleaning machine on its round in the dark, rows of people asleep in pods, a screen where a count stopped at 479 of 480. Lo is still up there. The prologue is 15 scenes with D&D 5e skill checks. Nobody fills in a character sheet: what the player does decides their abilities, which are dealt out at the end.

The second evening begins the morning after. The village has to decide what to do without the heat, and the first ones leave. When the player and Lo go too, they cross the White Sea, a plain of salt that does not hold everywhere. What happens on the way, and in which order, is drawn anew each time.

Stats emerge from play. Every action carries `stat_weights`, which add up across the prologue. At `prologue_close` the six abilities are ranked and given the standard array 15, 14, 13, 12, 10, 8 in rank order. The rank is the accumulated weight, highest first. On equal weight, the ability whose name starts earlier in the alphabet ranks higher. Constitution and charisma share a first letter, so between them the order in `state.py` decides (strength, dexterity, constitution, intelligence, wisdom, charisma). Constitution ranks before charisma. An empty accumulator gives constitution 15, charisma 14, dexterity 13, intelligence 12, strength 10, wisdom 8.

GPS-triggered scenes and outdoor performance are planned. The engine seats several players at one table, which CALLOUSED does not use.

---

## Key design decisions

| Decision | Reason |
|----------|--------|
| Pydantic for all state | Mutations fail loudly. Unknown fields in a scenario or package stop the load |
| Skill checks before LLM generation | Mechanics drive the story; the AI narrates the outcome and never decides it |
| One turn function | `process_turn()` resolves the turn first and then narrates it for every client; a node's written opening is read without an LLM call |
| Prompt slots by class | Stable slots, then scene slots, then the turn. The system message is byte-identical between turns in a scene. `validate_order` rejects a stable slot after a scene or turn slot |
| Words from language packages | The lines the engine says, the composer's fixed prompt text and the matcher's words come from the language package. A Swedish game gets a Swedish prompt from the same code |
| Guards after generation | The prompt shapes generation. The model can ignore it. The guards are deterministic and run on every generated sentence |
| `never_reveal` outside every prompt | The model gets the cast member's `cover` line; only the output guard reads the secret |
| Journal per turn | Seed, input, matched action, dice, effects, nodes and spoken segments, so a session can be replayed and checked |
| Streaming sentence pipeline | Synthesis of the next chunk overlaps playback of the current one. The gap between chunks is not logged |

---

## Latency profile (n=44 generated turns, benchmarks 03-09, Azure gpt-4o + Azure AI Speech)

**This profile describes code that no longer runs.** Benchmarks 01-09 were recorded between 19 and 22 May 2026, on code from before commit `74bff2f`. That commit and the next one, `cac92c2`, made the voice loop merge streamed sentences into chunks of at least 200 characters before the first synthesis. The voice loop has changed again since: the first sentence of a reply now goes to synthesis alone and plays as soon as it is synthesised, and later chunks hold at least the runtime profile's `audio.chunk_min_chars`. Every `[STREAM TTFA]` line in the logs says "to first sentence", the wording the voice loop used before the chunking. Input to first audio has not been measured on either later version, so the figures below describe the May code. The figures are also a lower bound for that code: they sum three logged segments, and first audio itself was never logged. Today every turn's `[TURN]` line holds the time to playback directly.

Three log lines measure three disjoint, sequential segments. The engine's `[STREAM] steps 1-4 done in` line covers pipeline steps 1-4. `[STREAM TTFA]` runs from the start of `narrate_stream()`, after the pipeline has returned, to the first sentence. The first `[TTS]` line after it is the synthesis of that sentence. `first_token_ms`, the narration model's round trip, falls inside `[STREAM TTFA]`. Because the segments do not overlap, the end-to-end figure is their sum. The clock starts when the transcript is ready; the time from end of speech to transcript is not logged.

Every row is computed over the same 44 generated turns, pairing each turn's segments; percentiles use linear interpolation, as in `parse_benchmark.py`. Benchmark 02 is left out: it synthesised and played each sentence in one blocking call, so its TTS figures include playback. The logs for benchmarks 01-09 are in `app/`. The player's spoken turns in them are redacted; every timing line is unchanged.

| Segment | mean | p50 | p95 |
|---------|------|-----|-----|
| Pipeline steps 1-4 (intent-matching LLM call, then dice, state, transition) | 713ms | 669ms | 906ms |
| `[STREAM TTFA]` (LLM call -> first sentence) | 1936ms | 1848ms | 3255ms |
| Azure OpenAI first token (inside the above) | 1933ms | 1842ms | 3254ms |
| Azure TTS synthesis, first sentence of the turn | 342ms | 326ms | 611ms |
| **Input -> first audio (sum, paired n=44)** | **2991ms** | **2914ms** | **4401ms** |

Time to first audio was therefore about **2.9s at p50**, against an original 500ms design target that this pipeline, two cloud model calls in sequence, did not reach. Per-observation median shares: narration LLM 63%, steps 1-4 24%, TTS 11%.

The LLM round trip is the bottleneck and is measured directly: `first_token_ms` p50 1842ms over n=44 (min 815ms, max 4401ms). It accounts for essentially all of `[STREAM TTFA]`; the sentence splitter adds under 10ms. Steps 1-4 contribute 669ms at p50. That time is a second cloud call: intent matching sends the player's words to gpt-4o, which picks one of the node's authored actions. Dice, state mutation and the node transition take about 1ms. Each generated turn is therefore two LLM calls in sequence. An earlier local-inference estimate (roughly 950-1050ms) assumed the steps 1-4 time would remain. That time is itself an LLM call and would move local too. A local figure has not been measured. TTS cold start is not structural. In benchmark 01 the first call, which synthesised a line and played it in one call, took 5270ms. A `warmup()` at session start now opens the Azure synthesiser WebSocket; after it, the first synthesis in benchmark 03 took 520ms.

The paired table above was computed from the logs turn by turn. Today's `parse_benchmark.py` reads only the `[TURN]` line the engine writes for every turn, which these logs predate; the version that read their free-text lines is `app/parse_benchmark.py` at commit `cd11192`. To compare a new run with this table, count the same population: `python app/parse_benchmark.py voice.log --generated` reports only turns with a narrator call.

Two earlier errors, kept because the corrections are the useful part:

- Earlier revisions reported input-to-first-audio as ~2040ms with the LLM at 62% (~1264ms).
  That 1264 was never measured: it is 1844 minus an assumed 580ms pipeline, on the
  assumption that `[STREAM TTFA]` starts at player input. It does not. `t0` is set inside
  `narrate_stream()`, by which point steps 1-4 have already run, so subtracting the pipeline
  removed time that belongs in the total.
- The next revision reported 2.7s at p50 over n=46. It added 196ms to every turn, the median
  of all warm syntheses in the logs, instead of the measured synthesis of each turn's first
  sentence, which is slower (p50 326ms). It also used a different percentile method. The table
  above uses the measured first synthesis of every turn.

Full design reasoning in [app/ARCHITECTURE.md](app/ARCHITECTURE.md).

## Copyright

Copyright 2026 Martin Blomqvist. All rights reserved. No licence is granted to use, copy, modify or distribute this code. For licensing, contact Martin Blomqvist on LinkedIn: https://www.linkedin.com/in/martin-blomqvist
