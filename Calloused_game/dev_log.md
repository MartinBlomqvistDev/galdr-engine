# CALLOUSED / GALDR Engine: Development Log

Examensarbete technical diary. Every entry documents what changed, why, and what was learned or measured.
Format: `## YYYY-MM-DD — Title` → What / Why / Impact.

The entries from April and May 2026 are kept as written. The engine has been rebuilt since then, and the entries from December 2026 follow that work. Its current state is described in the root `README.md` and in the commit history.

---

## 2026-04-24 — Initial Live Test & Bug Triage

### Voice loop ran for the first time (The Lighthouse Keeper scenario)

**What:** First full end-to-end run of `voice_play.py` using Azure OpenAI (gpt-4o) + Azure AI Speech TTS/STT.

**Bugs found:**

1. **Double TTS billing** — `engine.process_input()` calls `tts.synthesize()` internally (Step 7 of the 8-step loop), AND `voice_play.py` calls `tts.speak()` again after getting the response. Two Azure Speech API calls per narration line.
2. **Double LLM on node transition** — `voice_play.py` called `engine.enter_node()` after detecting a transition, which triggered a second LLM generation for the same node that `process_input()` had already transitioned into.
3. **Language mismatch** — scenario was in Swedish, intended language is English.
4. **LLM hallucinated ending** — with a single "avskedet" end node and no `opening_text`, the LLM generated different endings on each run. No determinism.

**Fixes:**

- Introduced `_NullTTS` stub — engine receives `_NullTTS()` so its internal `synthesize()` returns `b""`. Voice loop handles all actual playback directly. Eliminates double billing.
- Removed `enter_node()` call after transitions. Voice loop now reads `current_node.opening_text` directly.
- Rewrote scenario in English as "The Lighthouse Keeper's Secret" (`app/scenarios/the_lighthouse_keeper.json`).
- Split single end node into two scripted nodes (`ending_understood`, `ending_mystery`), each with `opening_text`. LLM is never called on end node entry.

---

## 2026-04-24 — ElevenLabs Integration

### Replaced Azure AI Speech TTS with ElevenLabs for voice quality

**What:** Azure AI Speech (en-US-AriaNeural with SSML narration-professional style) had acceptable quality but robotic delivery. Integrated ElevenLabs API for higher-fidelity voice.

**SDK issue:** ElevenLabs Python SDK v2.44.0 removed `client.generate()`. Updated to `client.text_to_speech.convert()`.

**Free tier limitation:** ElevenLabs free tier blocks all premade library voices (Rachel, Aria, etc.). Workaround: user created a custom voice via ElevenLabs Voice Design tool. Custom voice ID stored in `ELEVENLABS_VOICE_ID` env var.

**Config:** `app/.env` → `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`. Loaded via `galdr/config.py` (`Settings` Pydantic model with `extra="ignore"`).

**Fallback logic in `voice_play.py`:** If `settings.elevenlabs_api_key` is empty, falls back to `AzureSpeechTTSService`. No code change required to switch.

---

## 2026-04-24 — Barge-In Implementation

### Player can interrupt narrator mid-sentence

**What:** Implemented concurrent TTS playback + Azure continuous STT. When player speaks while narrator is talking, playback stops and the recognized text is used as player input — skipping the separate listen step.

**Architecture:**

- `AzureSpeechTTSService.speak_with_barge_in()`: runs `SpeechSynthesizer` in a daemon thread, `SpeechRecognizer` in continuous mode on the default mic simultaneously. On recognized speech, stops synthesizer.
- `ElevenLabsTTSService.speak_with_barge_in()`: generates PCM first, then plays via sounddevice in a daemon thread, runs Azure STT in continuous mode. On recognized speech, calls `sd.stop()`.

**Echo / false positive bug:** Initial implementation used `recognizer.recognizing` (partial results). The mic picked up the speaker output and partial STT results fired mid-sentence, immediately canceling playback. Fixed by switching to `recognizer.recognized` (final complete utterances only). Trade-off: ~1-2s slower interrupt response, but no false positives.

**Arg order locked:** `speak_with_barge_in(text, params, stt)` — params before stt. This is the canonical order across both TTS services.

---

## 2026-04-24 — ElevenLabs Latency Optimization

### Lowered output format from mp3_44100_64 to pcm_16000

**What:** Changed ElevenLabs `output_format` from `mp3_44100_64` to `pcm_16000`.

**Why:** MP3 at 44.1kHz requires more bytes to generate, transfer, and decode. PCM at 16kHz is raw audio — no encoding/decoding step, smaller payload, lower end-to-end latency.

**Measured impact:** Not yet formally benchmarked, but PCM eliminates the MP3 decode step and reduces payload by approximately 70% (64kbps MP3 vs 16kHz×16bit×1ch PCM ≈ 256kbps raw, but short utterances generate much less total data). Primary gain is removal of the pydub decode step and smaller network payload.

**Trade-off:** 16kHz mono is lower fidelity than 44.1kHz stereo MP3. Acceptable for voice-only RPG; not acceptable for music. For higher quality: set `ELEVENLABS_OUTPUT_FORMAT=pcm_22050` or `pcm_44100` in `.env`.

**Config:** `galdr/config.py` → `elevenlabs_output_format: str = "pcm_16000"`. Overridable via `.env`. Samplerate is parsed from the format string at runtime by `_samplerate_from_format()` in `elevenlabs_service.py` — no hardcoded values.

---

## 2026-04-24 — Gemini Revert (Breaking Changes)

### Reverted three files rewritten by Gemini with breaking API changes

**What:** An external AI (Gemini) rewrote `azure_service.py`, `elevenlabs_service.py`, and `voice_play.py` with numerous breaking changes. All three files were restored to correct versions.

**Gemini's breaking changes included:**

- `AzureSpeechSTTService.__init__`: changed `key=` to `api_key=` (wrong parameter name)
- `AzureSpeechTTSService`: removed SSML, voice map, `speak()`, `speak_with_barge_in()`, hardcoded voice to AndrewNeural
- `AzureSpeechSTTService`: renamed `listen_from_mic()` to `transcribe_mic()` (broke voice_play call sites)
- `ElevenLabsTTSService`: removed `synthesize()` (Protocol contract crash), removed `speak()`, wrong barge-in arg order `(text, stt, params)` instead of `(text, params, stt)`
- `voice_play.py`: passed real TTS to engine (re-introduced double billing), used nonexistent `stt.transcribe_mic()`, wrong barge-in arg order, referenced nonexistent `settings.azure_openai_max_tokens` in generate_text call

**Lesson:** Never let an LLM refactor files without reviewing the diff against the working version. The Protocol interface contract (`synthesize()` returning `bytes`) is load-bearing — removing it causes immediate `AttributeError` at runtime.

---

## 2026-04-24 — Checkpoint System (Neural Sync)

### Implemented file-based save/load for CALLOUSED playtesting

**What:** Added checkpoint persistence so full playtests of CALLOUSED can be resumed without replaying the prologue.

**Files changed:**

- `galdr/core/nodes.py`: added `is_checkpoint: bool = False` to `NarrativeNode`
- `galdr/core/saves.py`: new module. `save_checkpoint()` serializes `GameState` to `app/saves/<scenario_id>.json` via Pydantic `model_dump_json()`. `load_checkpoint()` deserializes with `model_validate_json()`. `checkpoint_exists()` and `delete_checkpoint()` for startup logic.
- `voice_play.py`: on startup checks for existing save → voice prompt to resume or restart. On node entry where `is_checkpoint=True`: saves state + speaks "Biometrics stabilizing. Neural backup synchronized."

**Why Pydantic:** `GameState` has `extra="forbid"` and `validate_assignment=True`. Round-tripping through JSON via Pydantic guarantees the loaded state is structurally valid — no silent corruption.

**Usage in scenario JSON:** Add `"is_checkpoint": true` to any node. Example: the `surface_exit` node at the end of the CALLOUSED prologue.

---

## 2026-04-24 — Tribal Service Calibration

### Voice-driven D&D 5e stat generation for CALLOUSED prologue

**What:** New module `galdr/core/calibration.py`. Before the game starts, a narrator voice asks the player 4 thematic "Tribal Service" questions. An LLM interprets the answers and assigns the D&D 5e standard array (15, 14, 13, 12, 10, 8) to the six ability scores (STR/DEX/CON/INT/WIS/CHA).

**Why:** CALLOUSED characters should reflect the player's tribal background, not a menu. Voice-driven calibration stays in the "theater of the mind" contract — no screen, no selection UI.

**LLM prompt design:** System prompt enforces strict JSON output with exactly the standard array values. Temperature=0.2 to reduce creativity while allowing reasonable inference. `max_tokens=80` (just the JSON object). Regex extracts JSON from response in case the LLM adds surrounding text. If LLM returns invalid/non-standard values, `_enforce_standard_array()` re-ranks the stats preserving relative order.

**Integration:** Called in `voice_play.py` after name capture, before opening narration. Result stored in `state.character.stats`. Narrator confirms dominant stat: *"Calibration complete. Biometrics locked. Your strength runs deep."*

**Skipped on resume:** The checkpoint resume path bypasses calibration — `state.character.stats` is already set in the loaded save.

---

## 2026-04-24 — Fix: MP3 bytes parsed as PCM (buffer error on first speak)

**Error:** `ValueError: buffer size must be a multiple of element size` on `np.frombuffer(pcm, dtype=np.int16)`.

**Root cause:** `app/.env` still had `ELEVENLABS_OUTPUT_FORMAT=mp3_44100_64` from the previous MP3-based implementation, overriding the new `pcm_16000` default in `config.py`. ElevenLabs returned MP3 bytes; the service tried to interpret them as raw int16 PCM. MP3 has a file header and compressed frames — not a multiple of 2 bytes in the way int16 expects.

**Fix:** Updated `app/.env`: `ELEVENLABS_OUTPUT_FORMAT=pcm_16000`.

**Lesson:** When changing a config default, also update all `.env` files that have the old value hardcoded. The `.env` always wins over `config.py` defaults.

---

## 2026-04-24 — Fix: Player locked out during narration (no barge-in on speak())

**Problem:** Three `speak()` calls in the main game loop had no barge-in: opening narration (22s), node transition text, and LLM response text. Player could not interrupt any of them. Only the explicit choices prompt used `speak_with_barge_in`. From the player's perspective: locked in silence for 22 seconds, no way to act.

**Fix:** Added `narrate(tts, stt, text, voice) -> str` helper. Unlike `speak()`, `narrate()` calls `speak_with_barge_in` when available and returns captured speech. Every narration in the main loop now uses `narrate()`. Captured speech is stored as `pending_input` and used as the next player input — the player never has to repeat themselves after interrupting.

**Flow change:**

- Before: speak opening → speak choices → listen → speak response → speak choices → listen → ...
- After: narrate opening → (barge-in = skip + use as input OR wait) → narrate choices → (barge-in = input OR explicit listen) → narrate response → (barge-in = next input OR explicit listen) → ...

`speak()` is now reserved for system prompts (name capture, checkpoint messages, resume) where interruption has no meaningful target.

---

---

## 2026-04-27 — CALLOUSED Prologue Scenario Authored

### First playable CALLOUSED content

**What:** Authored `app/scenarios/calloused_prologue.json` — 5-node prologue following the structure defined in `calloused_master.md` §10.

**Node graph:** `silent_drop` → `blade_encounter` → [`adrenaline_crash` | `blade_wounded` → `adrenaline_crash`] → `surface_exit`

**Key decisions:**

- Calibration fires as a pre-loop step (via `calibration_enabled: true`), not as a navigable node. The Tribal Service questions happen before `silent_drop` narration plays. Narratively: the smart-dust reads you as you fall.
- `blade_encounter` has two actions (DEX DC 14, WIS DC 12) with different success/fail consequences. Dex failure = -6 HP; Wis failure = -4 HP. Both failures set `fatigued: true`.
- `blade_wounded` is a brief transition node — establishes injury state before the crash hits. Keeps the failure path feeling weighty without requiring a full recovery arc.
- `adrenaline_crash` has two actions: `rest_briefly` (CON DC 10, fail sets `rest_needed: true`) and `examine_pods` (free, gives Cryo-Pod Seal item). The Sleeper Silo reveal — hundreds of empty cryo-pods — is the prologue's main world-building beat.
- `surface_exit` is `is_checkpoint: true` and the only end node. Neural Sync saves here. Ends with Lo's silent appearance.

**Scenario authoring guide** (`Calloused_game/SCENARIO_AUTHORING_GUIDE.md`) was created in the same session to allow external AI assistants to author additional content without project context.

---

## 2026-04-27 — Streaming TTS Pipeline (Sentence-Level)

### LLM token stream → sentence splitter → per-sentence TTS → immediate playback

**What:** Replaced the sequential `process_input()` → full LLM response → full TTS → play flow with a streaming pipeline. First audio now starts when the first sentence is ready, not when the full response is synthesized.

**Files changed:**

- `galdr/utils/sentence_splitter.py` (NEW): async generator `split_sentences(tokens)`. Buffers LLM token stream, yields complete sentences on `.`, `!`, `?` followed by whitespace. Handles ellipsis correctly via negative lookbehind.
- `galdr/services/azure_service.py`: added `AzureOpenAIService.generate_text_stream()`. Uses `stream=True` on the Azure OpenAI client. Logs first-token latency and total stream latency separately for benchmarking.
- `galdr/core/engine.py`: added `process_input_stream()` and `_generate_response_stream()`.
  - `process_input_stream()` runs steps 1-4 (GPS, intent, mechanics, transition) synchronously and returns immediately. The LLM call is in `_generate_response_stream()`, which is a lazy async generator — no LLM request fires until the caller iterates it.
  - Key design: if the new node has scripted `opening_text`, the caller narrates that and discards the token generator. No LLM call is made. This saves the redundant generation that occurred in the old flow.
  - `_generate_response_stream()` records dialog to state in a `finally` block — fires whether the stream is fully consumed or abandoned.
  - Falls back to `generate_text()` if the LLM service has no `generate_text_stream` attribute (e.g., mock services).
- `voice_play.py`: added `narrate_stream(tts, token_stream, voice) -> str`. Logs TTFA at first sentence. Main loop now calls `process_input_stream()` instead of `process_input()`. On scripted opening_text transition, token_stream is discarded (no LLM call). On no-transition, `narrate_stream()` plays each sentence as it arrives.

**TTFA improvement (estimated):**

| | Before | After |
| --- | --- | --- |
| Time to first audio | ~5-8s (full LLM + full TTS) | ~0.8-1.5s (first sentence LLM + TTS) |
| LLM wasted calls | 1 per turn | 0 when opening_text exists |

**What streaming does NOT yet solve:**

- Barge-in during a streamed sentence: each sentence plays fully before the next starts. Mid-sentence interruption requires a different architecture (concurrent TTS + STT during streaming). Logged as next step.
- Barge-in interrupt latency (1-2s from `on_recognized`): separate issue from streaming TTFA. Requires VAD-based approach. Logged below.

**Content filter:** skipped per-chunk during streaming (chunks are too small for meaningful context). Full assembled text is logged. System prompts constrain output. Belt-and-suspenders filter on full response is a future addition.

**Lesson:** Lazy async generators are the right abstraction for this pipeline — the generator holds the LLM call but doesn't start it until iterated. Callers that don't need the LLM (scripted opening_text) pay zero cost.

---

---

## 2026-04-27 — Pressure, Lo Trust, and Full Act 1

### Pressure mechanic, Lo trust system, and first complete playable arc

**What:** Three simultaneous additions: engine mechanics, system prompt injection, and full game content.

**Pressure mechanic (`character.pressure`, 0–10):**

- Added `pressure: int = Field(default=0, ge=0, le=10)` to `Character` in `state.py`.
- Added `modify_pressure` consequence type to `nodes.py`.
- Injected pressure-driven narrator directives into `build_system_prompt()` in `prompt_regi.py`. Thresholds: 0-3 = normal, 4-6 = "narrator harsher, shorter sentences", 7-9 = "disorientation, sentences fragment", 10 = "COLLAPSE — force incapacitation beat". The LLM shifts register based on state. No hardcoded strings in narrator output — the shift happens through system prompt instruction.
- Why: CALLOUSED characters have Acoustic Vulnerability and Adrenaline Crash as biological flaws. Pressure tracks the cumulative physiological cost. Without it, all scenes have the same narrator weight regardless of what the player has been through.

**Lo trust system (`character.lo_trust`, 0–5):**

- Added `lo_trust: int = Field(default=3, ge=0, le=5)` to `Character` in `state.py`.
- Added `modify_lo_trust` consequence type to `nodes.py`.
- Added `lo_trust` condition type to `nodes.py` — actions gated by `{ "type": "lo_trust", "min": N }`.
- Added `pressure` condition type to `nodes.py` as well.
- Injected Lo status into `build_system_prompt()`: maps trust level (0-5) to a narrator directive string. At trust 0: "Lo has left — do not mention Lo". At trust 5: "rare, understated warmth". The narrator knows Lo's relationship state without being told in-scene.
- Why: Lo must never be cosmetic. If every action has the same relationship cost/benefit, players have no reason to invest in Lo. The trust system makes Lo's presence narratively load-bearing.

**Narrative contracts (applied to all new nodes):**

- Every node costs something (HP, pressure, flag, or resource).
- Information is unreliable — Worker Log fragment deliberately has internal contradictions ("479 units, not 480" — the Ancestors were hiding something).
- System prompts are now directive-style (bullet list) instead of prose. Concretely better for consistent LLM output.

**`calloused.json` — Full game v1.0.0 (13 nodes):**

- Prologue (5 nodes) merged with Act 1 (8 nodes) into a single playable arc.
- Act 1: glass crater crossing → wind shrine (Worker Log discovery) → The Ribs (trading hub) → The Broker (info trade) → Bunker Gate (Act 1 end).
- The Cryo-Pod Seal from the prologue is consequential in Act 1: accepted at the Ribs gate OR traded to The Broker for the map. Players who explored the silo are rewarded.
- The Worker Log fragment has unreliable information — "479 units, not 480" — foreshadows Act 2's revelation (the Ancestors miscounted something deliberately).
- The Gate Approach Map has an unlabeled second mark (ventilation shaft) — hooks Act 2.
- `bunker_gate` is the checkpoint end node. The hum from behind the gate is the Act 1 cliffhanger.

**Lo trust wired into Act 1:**

- Asking about the Ancestors: +1 trust.
- Following Lo's crossing route: +1 trust.
- Letting Lo handle the Ribs gate: requires trust ≥ 4, gives +1.
- Walking in silence during crater_morning: neutral (no cost, no gain — respecting Lo's space).

---

## 2026-04-27 — Act 2 Midpoint: The Cleansing Protocol

### The forvaltar-saga's point of no return

**What:** Authored 6 new nodes extending `calloused.json` from Act 1's `bunker_gate` through the midpoint. `calloused.json` promoted to v2.0.0. Now 19 nodes covering Prologue → Act 1 → Act 2 midpoint.

**New node arc:** `bunker_gate` (retrofitted) → `shaft_descent` → `ancestor_corridor` → `activation_chamber` → `authority_recognized` → `cleansing_protocol` → `cleft_silence` (checkpoint, new end node).

**Personal stakes — Ven:**

The midpoint required a named victim whose death lands as something more than a statistic. Ven is the Cleft's grid-reader — introduced in `crater_morning` via Lo's mention ("Ven gives it two seasons. Maybe three"). Ven appears again in `ancestor_corridor` as a live comms voice, reading tectonic data, unknowingly directing the player toward the relay reset. She says "be careful" and the channel closes. In `cleft_silence`, her frequency disappears without announcement. Not dead signal — the frequency itself stops existing. Absence does the work.

This follows the exact same pattern as Lo's permadeath contract: one moment of weight, then silence. The narrator never says "Ven is dead."

**The recognition reveal:**

When the player places their hand on the reader plate (`activation_chamber` → `authority_recognized`), the system returns: SURFACE POPULATION CENSUS: 479 UNITS. DELTA FROM REGISTERED COUNT: -1. DISCREPANCY RESOLVED. The 479 from the Worker Log ("do not tell the Admins the count... 479 units, not 480") resolves here. The player IS the hidden unit. The Ancestors weren't missing a number — they were missing a person. That person was always the player. The system was never broken. It was waiting.

Players who found the Worker Log in Act 1 feel this land twice. Players who didn't find it get a mystery instead of a callback. Both valid.

**The Ancestors' math:**

`cleansing_protocol` surfaces the protocol text verbatim: GRID EFFICIENCY DELTA: +23%. THERMAL CLEARANCE: INITIATED. The Ancestors are not villains with motives — they are engineers running an optimization. The horror is that their math is right. This is what `calloused_master.md` §0 calls the real conflict: "Their conclusion is monstrous. But their math is right."

**Lo trust impact:**

`cleft_silence` applies `modify_lo_trust: -2` on entry. The trust drop represents the irreversible damage to the relationship — Lo doesn't know the player activated the system yet, but the world the player made no longer contains The Cleft. Players who invested in Lo (trust 4-5) arrive at trust 2-3 (wary, not gone). Players who never built trust (1-2) lose Lo at the midpoint. Investment has consequence.

**Pressure at midpoint:**

The `cleansing_protocol` → `cleft_silence` sequence applies `+3` then `+2` pressure. A player who entered Act 2 with pressure above 5 will hit the disorientation register (7-9) during the most important scene in the game. Narrator fragments. Reality slips. This is correct — this is what Acoustic Vulnerability and physiological debt feel like at the moment of maximum cost.

**Scenario authoring rules applied:**

- Every node costs something: shaft_descent → bunker infiltration flag, ancestor_corridor → optional flag, activation_chamber → pressure, authority_recognized → pressure +2, cleansing_protocol → pressure +3, cleft_silence → lo_trust −2 + pressure +2 + two flags.
- Information plants: Ven first mentioned in crater_morning, live in ancestor_corridor, gone in cleft_silence. Worker Log fragment ("479 units, not 480") planted in Act 1, resolved in authority_recognized.
- Directive-style system_prompts throughout.
- No numbers read aloud.

---

## 2026-04-27 — Prologue Completion + Lo Confrontation

### Full playable arc through Act 2 opening

**What:** Extended `calloused.json` to v2.1.0 (21 nodes). Three additions: prologue multi-resolution polish, Lo confrontation scene, Act 2 opening node.

**Prologue — third resolution paths added:**

- `blade_encounter` now has 3 paths: DEX (move fast and low, DC 14), WIS (listen and map, DC 12), STR (use body mass to get under the blade's arc, DC 12). All physical approaches covered. STR path is grounded in CALLOUSED's human evolution — the player is short, dense, heavy-boned. Their body geometry is the tool.
- `adrenaline_crash` now has 3 paths: CON rest (DC 10), free examine pods (Cryo-Pod Seal), INT catalog (DC 11 — use cognition to override the crash). INT success also gives the Cryo-Pod Seal via a different route. INT failure adds pressure (spiraling instead of focusing).

**Lo confrontation (`lo_confrontation`):**

The scene where lo_trust is tested in dialogue rather than state consequence. Four paths:

1. **Truth** (lo_trust ≥ 1, no check) — full confession. Trust -1. Lo stays.
2. **Deflection** (lo_trust ≥ 1, CHA DC 12) — technically true, incomplete. Success: Lo uncertain, no trust change. Failure: Lo reads it, trust -1.
3. **Silence** (lo_trust ≥ 1, no check) — Lo reads the silence as an answer. Trust -1.
4. **Surface alone** (lo_trust = 0) — Lo is not there. Player emerges to an empty crater. No confrontation possible. Worse than any of the above.

Players who never invested in Lo (trust ≤ 2 → dropped to ≤ 0 at `cleft_silence`) lose Lo before this scene fires. The confrontation is only available if the relationship survived the midpoint damage.

**`act2_open` (checkpoint, end node for now):**

"The crater is the same. The obsidian is the same. The only thing missing is The Cleft. And Ven. And whatever you thought you were doing here." Checkpoint. Empty actions until Act 2 content is authored.

---

## 2026-04-27 — Cleaning Bot Reframe + Passive Authentication

### blade_encounter rewritten; activation_flee added (22 nodes total)

**What:** Two structural additions to `calloused.json`.

**`blade_encounter` — cleaning unit, not a guard:**

Full rewrite. The threat is a maintenance cleaning unit still running its circuit after 50,000 years. Infrastructure, not intent. This resolves the "no robot gatekeeper" design tension: the unit is not hunting the player — it is on a timer, following a path, doing the only thing it knows how to do. Consistent with "environment is the gate."

Four resolution paths:

1. **DEX** (DC 14) — slip past in the dark. Success: through. Failure: blade wounds → `blade_wounded`.
2. **WIS** (DC 12) — read the pattern, time the gap. Sets `understood_the_pattern` flag.
3. **STR** (DC 12) — charge at it. Success: stops the unit. Narrator delivers the punchline straight: "a cutting wheel no larger than a fist. 50,000 years of maintenance. Stopped." Comedy emerges from deflation, not winking.
4. **INT** (DC 13) — locate the service interrupt on the wall, shut the unit down cleanly. Sets `shut_down_the_unit` flag.

Opening text: acoustic horror. No names. Pure sound — "a low mechanical sound, rhythmic, close to the floor, moving in a pattern."

**`activation_flee` — proximity authentication:**

New node. Player's third option at the console: turn back, don't touch it.

The system authenticates from proximity detection before the player reaches the corridor. "CLOSEST MC DESCENDANT DETECTED. PROXIMITY AUTHENTICATION INITIATED." The system did not ask. It did not need to.

This is worse than having chosen: the player tried to walk away and the system treated nearness as consent. All three activation paths converge on `authority_recognized` — the system gets its operator regardless.

Node specs: `on_enter` pressure +1, single action forward (additional pressure from `activation_flee` consolidates into the same `authority_recognized` pressure spiral as active paths).

**Validation:** `Scenario.load_from_file()` — 22 nodes, clean.

---

## 2026-04-28 — BiomeContext Zone Layer

### Ambient biome context injected into every system prompt

**What:** Added `BiomeContext` Pydantic model to `nodes.py`. Optional field on `NarrativeNode`. Injected as Layer 2b in `build_system_prompt` — sits between scenario context and node-specific direction.

**BiomeContext fields:**

- `name` — display name injected as prompt header
- `description` — one or two sentences of environmental atmosphere
- `pressure_base` — ambient pressure contribution from the environment (informational for narrator; actual pressure mutations are still explicit node consequences)
- `ambient_tags` — flavor words the LLM can draw from
- `encounter_hints` — possible threats/events the narrator can reference without authoring them

**Three biomes defined across all 22 CALLOUSED nodes:**

| Biome | Nodes | pressure_base |
| --- | --- | --- |
| Glass Crater Basin | silent_drop, surface_exit, crater_morning, obsidian_crossing, wind_shrine, ribs_visible, cleft_silence, lo_confrontation, act2_open | 1 |
| The Ribs | ribs_gate, ribs_interior, the_broker | 0 |
| Ancestor Facility | blade_encounter, blade_wounded, adrenaline_crash, bunker_gate, shaft_descent, ancestor_corridor, activation_chamber, activation_flee, authority_recognized, cleansing_protocol | 2 |

**What this means in practice:** Every LLM call now includes the biome layer. A narrator describing the obsidian crossing gets "UV, dust, sinkhole" as ambient context. A narrator in the facility gets "hum, sealed, 50,000-year silence, maintenance unit still on circuit." No authored encounter required — the LLM can draw on these as texture.

**Validation:** `Scenario.load_from_file()` — 22 nodes, all biomed, clean.

---

## 2026-04-28 — VAD Barge-in (sounddevice energy threshold)

### Replaced Azure continuous recognition with sounddevice VAD for barge-in interrupt

**Problem:** Both TTS services (`AzureSpeechTTSService`, `ElevenLabsTTSService`) used Azure continuous recognition for barge-in. Azure fires `on_recognized` only after a complete utterance is processed — ~300-500ms after speech onset. TTS kept playing throughout that window.

**Fix:** `galdr/utils/vad.py` — `record_until_silence(on_speech_start)`.

Flow:

1. sounddevice monitors mic in 20ms blocks
2. When RMS > 0.015 (speech onset): calls `on_speech_start()` immediately — TTS stops within ~20ms
3. Includes 200ms pre-roll (captures start of utterance that triggered the threshold)
4. Records until 800ms of silence → utterance complete
5. Returns PCM int16 bytes
6. Azure STT transcribes the captured bytes via `_transcribe_pcm_sync`

**Interrupt latency improvement:** ~20ms (one audio block) vs ~300-500ms (Azure recognition latency). This is the `[BARGE-IN] interrupt→transcribe` log line.

**Both services updated:**

- `AzureSpeechTTSService._speak_barge_in_sync` — replaces Azure continuous recognition with sounddevice VAD
- `ElevenLabsTTSService._play_barge_in_sync` — same; ElevenLabs is the primary service

**New on `AzureSpeechSTTService`:** `_transcribe_pcm_sync(pcm_bytes, sample_rate)` — accepts raw PCM int16, wraps in Azure PushAudioInputStream, returns transcribed text. Logs `[STT←vad]`.

**Threshold tuning:** `energy_threshold=0.015` works in quiet rooms. Raise to 0.03-0.05 if TTS bleeds into mic through speakers. Configurable as a kwarg.

---

## 2026-04-28 — Prompt System Refactor (prompt_regi → prompt_director)

### Renamed module, added dice narrative and context message builders

**What:** `galdr/core/prompt_regi.py` deleted. Replaced by `galdr/core/prompt_director.py`. The 8-layer `build_system_prompt()` function is unchanged in structure but two new functions were added.

**`build_dice_narrative(result: SkillCheckResult) -> str`:**

Translates a mechanical dice result into directorial language the LLM receives rather than raw numbers. Five quality tiers:

| Tier | Condition | Prompt instruction |
| --- | --- | --- |
| spectacular | crit success (nat 20) | "OUTSTANDING result — surpasses all expectations" |
| spectacular | margin large | "impressive result" |
| solid | clean pass | "competent, confident result" |
| narrow | margin ≤ 1–2 | "almost went wrong but made it at the last moment" |
| failure | failed | "credible failure — not embarrassing, task too difficult" |
| disaster | margin very negative | "serious failure with consequences" |
| disaster | crit failure (nat 1) | "dramatic, almost comic failure — something goes VERY wrong" |

The LLM receives quality tiers, not raw numbers. The dramatic tier carries the weight; the raw numbers are included for grounding only. No number is ever read aloud in narrator output.

**`build_context_messages(state: GameState, max_history: int = 10) -> list[dict]`:**

Converts dialog history from `state.get_recent_context()` to standard LLM message format (role/content dicts). Caps at 10 turns by default. Used by the engine to pass conversation history to the LLM alongside the system prompt.

**Why:** The dice narrative function decouples mechanical resolution from narrative presentation. Previously the engine had to write directorial instructions inline at each skill check site. Now it calls one function and passes the result to the LLM.

---

## 2026-04-28 — Benchmark Log Parser

### CLI tool for extracting latency stats from voice loop logs

**What:** New script `app/parse_benchmark.py`. Parses GALDR voice loop log files and reports per-metric statistics. Usage: `python parse_benchmark.py benchmark_01.log` or `cat log | python parse_benchmark.py -`.

**Metrics tracked** (regex-matched against log lines):

| Metric | Log tag |
| --- | --- |
| TTFA (input → first audio) | `[STREAM TTFA]` |
| Pre-LLM overhead (steps 1–4) | `[STREAM]` |
| LLM first token | `[LLM STREAM] first_token_ms=` |
| LLM total stream | `[LLM STREAM] total_ms=` |
| ElevenLabs TTS synthesis | `[EL TTS]` |
| Azure TTS synthesis | `[TTS]` |
| LLM call (non-streaming) | `[LLM CALL]` |

**Output:** n, min, mean, p50, p95, max per metric. Appends a target check: p95 < 500ms → PASS / MISS with percentage of turns under the threshold.

**Why:** The examensarbete requires real latency numbers from 10 benchmark runs. This script makes it one command against collected log files rather than manual parsing.

---

---

## 2026-05-12 — Prologue Rebuilt as Canonical Scenario + auto_next Engine Support

### calloused_prologue.json v1.0.0 (11 nodes) replaces all prior prologue content

**Context:** 2+ week gap since last entry. Session resumed from context summary. The prior `calloused.json` had accumulated two versions of the prologue — the original 5-node arc (`silent_drop → blade_encounter → adrenaline_crash → surface_exit`) and a second, completely separate 11-node prologue authored in `calloused_prologue.json`. The latter was substantially more developed in every dimension.

**`calloused_prologue.json` — what makes it the canonical version:**

- 11 nodes: `crater_threshold → facility_descent → the_dark → dark_wounded → cryo_room → console_chamber → proximity_auth → recognition → crater_surface → lo_aftermath → prologue_close`
- Full prologue arc in one file: Glass Crater surface → drop → cleaning unit encounter → cryo room → console/activation → decontamination sequence → Lo confrontation
- `the_dark` has 4 skill paths (DEX/WIS/STR/INT) with strong thematic differentiation. WIS success is the "first moment of understanding" — the player realizes the unit is on a circuit, not hunting them. The system indifference theme established here.
- `console_chamber → proximity_auth → recognition`: the proximity authentication horror — the player tries to leave, the system reads proximity as consent. "CLOSEST MC DESCENDANT DETECTED. PROXIMITY AUTHENTICATION INITIATED." Replaces the flawed `activation_chamber` node in the old calloused.json (which had the opening_text bug "You put yours down." pre-empting player choice).
- `lo_aftermath`: 4-path confrontation (truth / deflect / silence / stand alone) — much richer than `lo_confrontation` in the old file. `stand_alone` only fires if lo_trust = 0. `blame_the_system` has a CHA DC 12 check; success leaves Lo uncertain, failure drops lo_trust −1.
- `prologue_close`: flag-conditional system_prompt — 5 different narration variants depending on which lo_aftermath path resolved. No hardcoded ending text.
- No dead ends, no empty action arrays on non-terminal nodes. `prologue_close` is a clean terminal.

**`calloused.json` — deleted by the author.** The entire old scenario file was removed. `calloused_prologue.json` is now the active test scenario.

**Issue found and noted:** `recognition` `opening_text` reads "The reader plate is warm" regardless of activation path. For players who came via `proximity_auth` (never touched the plate), this is factually wrong. Not fixed yet — low priority.

**`auto_next` — engine gap found and fixed:**

`facility_descent` and `dark_wounded` both use `auto_next` with `auto_delay_seconds`. Neither the engine nor `voice_play.py` had any handling for this field. Without the fix: both nodes would reach the `else: [Listening (Sandbox)]` branch and wait indefinitely for player speech that had nowhere to go.

**Fix: `voice_play.py` main loop, new branch before existing action prompting logic:**

```python
elif not current_node.actions and current_node.auto_next:
    await asyncio.sleep(current_node.auto_delay_seconds)
    state.current_node_id = current_node.auto_next
    response = await engine.enter_node(state.session_id)
    # narrate opening of auto_next target, handle checkpoint, continue
```

Key design choices:

- Branch fires only when `actions` is empty AND `auto_next` is set — does not silently swallow nodes that have both (shouldn't exist, but defensive).
- Directly mutates `state.current_node_id` (valid: `GameState` uses `validate_assignment=True`, not `frozen=True`).
- Calls `engine.enter_node()` on the target node — fires its `on_enter` consequences and returns scripted `opening_text`. Same path as normal node entry.
- `continue` skips `process_input_stream` (no player input, no LLM call needed).
- Checkpoint save logic included: if the auto_next target is `is_checkpoint: True`, saves and speaks the Neural Sync line.

**Prologue validation (pre-test):**

```text
Node count: 11
Errors: none
Consequence types: add_item, modify_hp, modify_lo_trust, modify_pressure, set_flag, set_time, visit_location
```

All consequence types confirmed supported in `nodes.py`. All node references valid. No dangling targets.

**Run command:**

```bash
cd app
python voice_play.py --scenario scenarios/calloused_prologue.json
```

---

---

## 2026-05-12 — Playtest 1: Engine Works, Audio Broken

### Two test runs — engine flow confirmed, audio/barge-in fundamentally broken

**Test run 1 findings:**

Engine progression was correct — calibration, auto_next transitions, node flow all worked. TTFA on LLM streaming measured at 884ms (target met). However:

- **ElevenLabs TTS latency**: 5-18s per narration block before first audio. Full synthesis before playback. `chars=260 → 16s`, `chars=430 → 18s`.
- **Choice prompt unlistenable**: "What do you want to do? You can Move through — fast, on the next pause. You can Stop. Listen until the pattern makes sense.." — a paragraph of text read aloud for every action set.
- **Out-of-character input accepted**: the player asked an out-of-character question; the engine processed it and advanced the story.

**Fixes applied after run 1:**

- Added `narrate_sentences()`: split opening_text by sentence, speak each separately → first audio in ~1s.
- Choice prompt changed to: "What do you do?" (no action listing). Design decision: this game doesn't read choices.
- VAD guard period (0.35s sleep before VAD opens) + raised threshold (0.04 vs 0.015) to reduce speaker bleed false positives.
- `stop_event` added to `record_until_silence()`: VAD exits immediately when audio finishes, no 10s wait.

**Test run 2 findings (after fixes):**

Worse. The sentence-splitting fix introduced a new critical failure:

- **Severe audio glitches**: clicking, broken words, no full sentences audible. Described as "clicking around broken up pieces of words."
- **Root cause**: `narrate_sentences()` called `narrate()` per sentence. Each `narrate()` call opens a new `sd.InputStream` (for VAD) while `sd.play()` (OutputStream) is active. On Windows WASAPI, rapidly cycling concurrent input+output streams causes buffer underruns and audio artifacts.
- **`sd.stop()` kills both streams**: When barge-in fires, `on_speech_start=sd.stop` stops both OutputStream AND InputStream. VAD callback stops mid-capture. `done_event` may not be set, causing `done_event.wait()` to block for full timeout.
- **No barge-in**: Guard period + threshold too aggressive OR stream conflict preventing reliable detection. Speaker bleed still a risk on speakers.

**Fixes applied after run 2:**

- `narrate_sentences()` changed to `speak()` per sentence (no VAD per sentence). Eliminates the concurrent stream conflict entirely.
- Choice prompt changed to `speak("What do you do?", ...)` + `stt.listen_from_mic()`. Barge-in removed from this path.
- All narration paths now: `speak()` → audio finishes cleanly → `stt.listen_from_mic()` for input. No concurrent input+output streams.
- Sandbox path cleaned up.

**Architecture lesson**: On Windows with speakers (not headphones), concurrent `sd.play()` (OutputStream) + `sd.InputStream` causes glitches. The barge-in design requires headphones OR a different architecture (WebRTC-style echo cancellation or dedicated hardware VAD). For thesis testing: use headphones OR accept that barge-in is disabled.

**Current barge-in status**: Effectively disabled in narration paths. Not a thesis blocker — the core pipeline (STT → engine → LLM streaming → TTS) works. TTFA 884ms confirmed. Barge-in is a UX enhancement, not a correctness requirement.

**What still needs a test run**: The fixed flow (speak per sentence → listen) has not been tested yet.

---

---

## 2026-05-12 — Prologue v2.0.0: Design Alignment with calloused_master.md v2.9

### Major narrative and mechanical revision of calloused_prologue.json

**Context:** `calloused_master.md` reached v2.9 with significant design consolidation — Ven removed, The Ribs renamed Vestal, authentication redesigned as census count, Lo formally defined as world-state mirror. The v1.0.0 prologue pre-dated these decisions. Six areas of misalignment required correction.

**Changes applied:**

#### 1. Pressure arc recalibrated — Gold Zone (4-6) as target at lo_aftermath entry

v1.0.0 worst-case pressure path: 0 → 1 (descent) → 4 (dark DEX fail +3) → 5 (cryo catalog fail) → 7 (console study) → 9 (proximity_auth +2) → 13→capped (recognition +4) = 10. Arrival at lo_aftermath: max/collapsed.

v2.0.0 worst-case: 0 → 1 (descent) → 2 (dark fail +1) → 3 (cryo catalog fail) → 4 (proximity_auth +1) → 6 (recognition +2) = 6.

Changes:

- `the_dark` failure consequences: all paths reduced from +2-3 to +1. HP loss unchanged. The injury is the physical consequence; the soul is not yet broken.
- `console_chamber` `study_the_interface`: removed pressure +1 on success. Understanding the interface without understanding what it starts is not yet a cost.
- `proximity_auth` on_enter: +2 → +1.
- `recognition` on_enter: +3 → +2. `run` action: removed +1 (running out is the only option; adding pressure here is wrong).
- `crater_surface` on_enter: removed +2 pressure entirely. The player is OUT. The horror has already landed in recognition. Surfacing is not a new accumulation.

#### 2. Lo — world-state mirror, not emotional presence

v1.0.0: Lo "watches" the player, "does not rush them." Implies concern and attention directed AT the player. v2.9: Lo's behavior reflects world-state, not the player's emotional state.

Changes:

- `crater_threshold` system_prompt and opening_text: Lo faces the horizon, not the player. "Lo's attention is on the world — the changed pressure, the wrong silence — not on the player." Opening text changed from "Lo watches" to "Lo faces the horizon. They do not look down."
- `crater_surface` system_prompt: "Lo is accounting for what the world is now." Added note that Lo's eyes go to the horizon, not to the player, when they surface.
- `lo_aftermath` system_prompt: major rewrite. "Lo's behavior reflects the state of the world, not the emotional state of the player. The Cleft is gone. That is a world fact. Lo is processing what the world is now, without it. Lo does not perform grief." Opening text: "Not toward the sky where The Cleft was — toward you. Lo's attention is the same quality it gives to terrain. Reading what is there."
- `crater_surface` on_enter: removed `lo_recognizes_you` flag (implies a personal moment). Replaced with `lo_registers_world_change`.

#### 3. Worker Log 479 contradiction — Phase 1 plant added

v1.0.0: 479 count appears in cryo_room lore_hints (invisible to player) and in console_chamber lore_hints (also invisible). The contradiction was authored but never surfaced in play.

v2.0.0: The contradiction is now discoverable. `catalog_the_room` INT DC 11 success: narrator reads a terminal aloud — "SURFACE POPULATION CENSUS: 479 / 480 REGISTERED UNITS. STARTUP PENDING: DISCREPANCY UNRESOLVED." Sets `saw_479_terminal` flag. In `recognition`, if this flag is set, the system resolving to 480 lands differently — player makes the connection without narrator prompting.

This is Phase 1's first contradiction: there was supposed to be 480. The player is the 480th. The player completing the count is the Phase 1 hope. The system running its startup routine is how the hope ends.

#### 4. Recognition — startup routine framing strengthened

Added "FACILITY INITIALIZATION: STEP 7 OF 9" to the screen sequence. The player is not triggering a weapon. They are completing a startup sequence that has been stuck on step 6 for 50,000 years. The system is doing what it was always going to do once someone completed the census.

System prompt updated: "This is a startup routine. It is 50,000 years old. It is running exactly as designed. No one chose this outcome. There is no decision being made right now. The system does not know what The Cleft is. The horror is in the bureaucratic language. In the word STANDARD."

#### 5. "Not special — just first" — console_chamber reinforced

Opening text changed: "The reader plate is shaped for a human hand. Not yours specifically. Any hand. You are the one who is here." System prompt expanded: "The player is not special — they were simply the first one to arrive. The system has been waiting for anyone with the right biology. It has been waiting for 50,000 years."

#### 6. WIS path in the_dark — primary lesson emphasized

System prompt added: "WIS success (PRIMARY LESSON): the system does not know the player is here. It is not hunting. It is working. This is what the whole game is built on." The WIS path is now explicitly foregrounded as the most important teaching moment in the prologue.

Version: `calloused_prologue.json` promoted to v2.0.0.

Global system_prompt: Added "The system does not know about the player." — the game's thesis as a single sentence, injected into every LLM call from the first node.

---

---

## 2026-05-20 — Prologue v3.0.0: Full Canonical Rewrite

### Prologue rebuilt from scratch against Prologue_Discussion_GPT.md spec

**Context:** v2.0.0 prologue still contained two artifacts inherited from very early drafts: a "hatch" (implies a door the player opens — wrong; player falls through the ground) and a "grid-reader" (invented by an LLM assistant, never existed in the world). Additionally, the maintenance unit was still framed as a blade threat rather than a tiny floor-scrubber, and `dark_wounded` still applied HP damage from the blade framing.

`Prologue_Discussion_GPT.md` is the canonical v3.0 specification document. It was not read during the v2.0.0 rewrite. This entry covers the full realignment.

**Structural changes — entry mechanism:**

- Player and Lo investigate the stopped Eternal Breath on the crater floor together.
- Ground buckles under the player's weight — obsidian cracks. Player falls through into the Ancestor Facility below. Lo left on top at the crack.
- No hatch. No door. No voluntary descent. The fall is the inciting incident; not a failure state.
- `crater_investigation` (renamed from `crater_threshold`): both actions (`read_the_ground` WIS DC 8, `call_to_lo` free) lead to `the_fall`. The fall is unavoidable by design.
- `the_fall` auto-transitions to `the_dark` after 4 seconds.

**Maintenance unit reframe — the most consequential design change:**

v2.0.0 had a "blade" framing — ACoustic horror described as "a low mechanical sound, rhythmic." `dark_wounded` applied `modify_hp: -6` (blade wound).

v3.0.0: The unit is a knee-high ceramic floor-scrubber running a 50,000-year cleaning circuit. It is not a threat. It does not know the player exists. The comedy of `charge_at_it` (STR success) is the point: a hyper-dense heavy-boned body launching at full force at what turns out to be an ancient Roomba. Sparks briefly illuminate the hallway. The player just pulverized a floor-polisher.

- `dark_wounded`: removed `modify_hp` entirely. Only `modify_pressure: +1` and `set_flag: bruised_by_unit`. Opening text: "Something low and solid hits your shin at full speed. THUD." The injury is a bruised leg, not a cut.
- `slip_through` (DEX) and `go_still` (WIS): both now have `failure_node: "cryo_room"` — they NEVER route to `dark_wounded`. Only `charge_at_it` (STR) and `find_the_panel` (INT) can fail into `dark_wounded`.
- WIS success is the PRIMARY LESSON node: the player stops, maps the pattern, realizes the machine does not know they are there. "The world is not hunting you. It is working." This is the game's thesis delivered through action, not narration.

**Pods — occupied:**

v2.0.0 had cryo-pods described as "empty." Wrong — the Ancestors are ALIVE, sleeping in their pods, breathing. Phase 1 is "Ignorance/Hope." The horror of the startup routine destroying The Cleft belongs to Phase 3 (midpoint). The prologue ends with: pods occupied, Ancestors breathing, The Cleft intact on the horizon, the census at 479/480.

**The Cleft:**

Remains intact at prologue close. `the_cleft_gone` is NOT set during the prologue. Decontamination/startup remains the Phase 3 midpoint event. The prologue is Phase 1 — the world is stable, the player is just the first person to stand at the door.

**Lo at crater_surface:**

v2.0.0: "Lo responds immediately... Movement across the obsidian, fast. Lo finds you." Canonical spec: "Lo is right where you left them, frantically looking down the crack." Fixed: Lo is at the crack, crouching, looking down when the player surfaces. Lo does not run across the basin.

**Pressure budget matrix (final):**

| Node | Delta | Trigger |
| --- | --- | --- |
| `the_fall` | +1 | always |
| `dark_wounded` | +1 | charge_at_it or find_the_panel fail |
| `cryo_room` | +1 | catalog_the_pods WIS fail |
| `proximity_auth` | +1 | always |

Maximum pressure at `lo_aftermath` entry: 4 (Gold Zone floor). Design target: Gold Zone 4–6.

**Nodes renamed:**

`crater_threshold` → `crater_investigation`. `facility_descent` → `the_fall`. `recognition` → `the_ascent` + `crater_surface` (split into two distinct moments). Removed `recognition` node entirely.

**Scenario version:** `calloused_prologue.json` promoted to v3.0.0.

**`calloused_master.md` promoted to v3.0:** Added §PROLOGUE STRUCTURE (full 11-node map, pressure budget matrix, design rules). Added §HUMAN PHYSIOLOGY (Dermal Carapace, Acoustic Vulnerability, Adrenaline Crash). Expanded The Cleft settlement spec. Smart-dust calibration status documented (pending diegetic implementation in `the_fall`).

---

## 2026-05-20 — Benchmark 01: First Live Run of calloused_prologue.json

### Full prologue run completed — audio pipeline confirmed, three issues found

**Run command:**

```powershell
venv\Scripts\python app\voice_play.py --scenario scenarios/calloused_prologue.json 2>&1 | Tee-Object app\benchmark_01.log
```

**What worked:**

- All 11 nodes traversed without engine crash.
- Auto-next transitions (`the_fall` → `the_dark`, `dark_wounded` → `cryo_room`) fired correctly with correct delays.
- Intent matching: a free-form account of the encounter correctly matched `tell_lo_what_you_found`.
- Steps 1–4 overhead: 532–1350ms across all turns.
- TTS warm calls: 90–600ms per sentence.
- Checkpoint saved at `prologue_close`.

**Issue 1 — TTS cold start (5270ms):**

Both Azure synthesizers (`_speaker_synth`, `_bytes_synth`) lazy-initialize on first call. First synthesis: 5270ms. Subsequent calls: 90–600ms. The cold start landed on the first narration the player heard — worst possible placement.

**Fix:** Added `warmup()` method to `AzureSpeechTTSService`. Calls `_get_speaker_synth()` and `_get_bytes_synth()` at startup to initialize WebSocket connections before first player interaction. Called in `voice_loop()` immediately after `_build_tts()` via `run_in_executor`. Log tag: `[TTS WARMUP] synthesizers ready in Xms`.

**Issue 2 — No `[STREAM TTFA]` data:**

All 11 prologue nodes have `opening_text`. The LLM narration path (`narrate_stream`) never fires — all narration is scripted. `parse_benchmark.py` reported zero TTFA data points.

**Root cause:** `[STREAM TTFA]` logs inside `narrate_stream()`, which only runs when a node has no `opening_text`. The prologue is 100% scripted — by design for consistency across benchmark runs. But this means thesis RQ1 (TTFA measurement) requires at least one LLM-narrated path.

**Fix:** Added `terminal_resistance` node with no `opening_text`. When a player tries to force, smash, or override the `proximity_auth` terminal, the action `try_to_force_the_terminal` routes to `terminal_resistance`. The LLM generates the system's cold bureaucratic non-response. `[STREAM TTFA]` fires here. This is also narratively correct — the terminal does not react to violence; it logs a non-conforming input and continues waiting.

**Issue 3 — proximity_auth stuck player for 3 turns:**

`proximity_auth` had a single action: "Leave." Player tried to smash the terminal three times. Engine correctly refused to match the attack to "leave." The third attempt eventually matched through fuzzy intent fallback.

**Fix:** Added `try_to_force_the_terminal` action to `proximity_auth`. Routes to `terminal_resistance`. Players who attack the terminal now get a valid narrated response path.

**`[STREAM TTFA]` metric note:**

The timestamp logs when the first sentence TEXT is ready from the LLM stream — before TTS synthesis runs. True time-to-first-audio = `[STREAM TTFA]` + TTS synthesis latency for sentence 1 (Azure warm: 90–600ms). `parse_benchmark.py` labels this "input → first audio" which is technically inaccurate. The metric measures LLM pipeline latency up to first sentence extraction. For thesis: reframe as "LLM-to-first-sentence latency" — the most controllable part of the pipeline.

---

## 2026-05-20 -- narrate_stream Pipeline Fix

### Sentence-level synthesis was not pipelined -- each sentence blocked until complete

**Problem found in benchmark_02:** `narrate_stream` called `speak()` per sentence. `speak()` synthesizes then plays, both blocking. Sentences played one at a time with full TTS latency between each (~2-5s gap on Azure). The synthesis pipeline built for `narrate_sentences` was never applied to the streaming path.

**Fix:** Rewrote `narrate_stream` to mirror `narrate_sentences`: synthesize sentence N+1 concurrently with playback of N using `asyncio.create_task`. After fix (benchmark_03): inter-sentence synthesis 86-676ms, played without gaps.

**Architecture note:** Both `narrate_sentences` (scripted text) and `narrate_stream` (LLM token stream) now use the same synthesis pipeline pattern. The only difference is input source: a static list vs an async sentence splitter over a live token stream.

---

## 2026-05-20 -- STT Silent Exit Fixed

**Problem:** `recognize_once()` timeout returned `""`. Main loop hit `if not user_input: break` -- silently ended the session with no user feedback.

**Fix:** Changed `break` to `continue` with a re-prompt: `await speak(tts, *_input_prompt())`. Session no longer exits on missed STT detection.

**Secondary bug found:** After re-prompt, the code did `continue` which restarted the loop -- which spoke the prompt AGAIN before listening. Player heard the prompt three times in a row before being allowed to respond.

**Fix:** After re-prompt, listen immediately. Only `continue` (loop restart) if the second listen also returns empty. Maximum two prompts before re-listening.

---

## 2026-05-20 -- Input Prompt Delivery Variation

**Problem:** "What do you do?" was delivered with identical voice parameters every time. Monotonous.

**Fix:** `_INPUT_PROMPTS` list with 6 entries, all with the same text but different `VoiceParams` (varied emotion, style, tempo, reverb). Selected randomly on each delivery via `_input_prompt()`. Examples: `tempo=0.72, reverb=0.25` (slow, atmospheric) vs `tempo=0.93, reverb=0.03` (quick, dry). Same words, varied register.

---

## 2026-05-20 -- Diegetic Calibration: Facility Intake Protocol

**Problem:** Calibration questions were interview-style ("What does your tribe use you for?") -- felt like a character creation screen, not a 50,000-year-old machine.

**Fix 1 -- Questions rewritten as terminal input prompts:**

```text
OPERATOR DESIGNATION. State sector. State assigned function.
LOAD CAPACITY. State maximum recorded output. Kilograms or equivalent.
COMMAND INDEX. State number of personnel under direct control.
UNAUTHORIZED MEMORY. Declare any knowledge of surface conditions or external systems absent from your official briefings.
```

The system expects formatted database fields. The player gives human surface-dweller answers. The mismatch is the experience.

**Fix 2 -- Post-calibration feedback de-gamified:**

Previously: "Calibration complete. Biometrics locked. Your strength runs deep." -- revealed the dominant stat directly.

Now: "Registry entry sealed. Operational profile locked." -- the facility processed the player. The player does not know what it found. Log still records full stats for debugging.

**Implementation note:** `calibration_node: "facility_scan"` in the scenario triggers mid-loop calibration via `voice_play.py` auto_next handling. `calibration_enabled: false` at scenario level (pre-name-capture calibration disabled). The diegetic path fires on `facility_scan` auto_next branch.

---

## 2026-05-20 -- Prologue Expansion: 14 to 17 LLM-Streamed Nodes

### Three new exploration nodes added to increase TTFA data density

**Problem:** Only 3-4 TTFA measurements per benchmark run (from `dark_probe`, `pod_close_look`, `terminal_query`, `terminal_resistance`). Thesis needs 20+ for meaningful p50/p95.

**Nodes added:**

| Node | Trigger | Content |
| --- | --- | --- |
| `cryo_corridor` | "Walk the full length" from `cryo_room` | LLM narrates the scale of hundreds of breathing pods in cold blue light. One specific anomaly mid-walk. |
| `shaft_look_down` | "Look back before you close the panel" from `the_ascent` | LLM narrates the facility geometry from above -- the cryo room glow below, the hum still audible. Weight of departure. |
| `lo_face` | "Look at Lo's face before you answer" from `lo_aftermath` | LLM narrates Lo's expression and body language in the beat before the player speaks. Leads directly to `prologue_close` with tell/nothing consequence. |

All three have no `opening_text` -- LLM generates on arrival. Each fires `[STREAM TTFA]`. Potential TTFA data points per run: 7+ (up from 4).

**`cryo_room` and `lo_aftermath` also converted to LLM-generated** (opening_text removed). Reason: hardcoded opening_text was wrong for multiple entry paths -- see below.

---

## 2026-05-20 -- State Management: Narrative Flags Injected into System Prompt

### Conditional narration now driven by structured state, not dialog parsing

**Problem:** `cryo_room` opening_text always said "Your legs lock. Hands shake. You sink to one knee." regardless of how the player navigated the corridor. A player who charged the cleaning unit and stomped it flat had no adrenaline crash -- they had a STR kill. The scripted text was incoherent.

Same issue in `lo_aftermath`: "The bruise is already darkening through your leathery skin" -- but only `dark_wounded` players have a bruise. Players who slipped past the unit cleanly heard Lo describe an injury they never received.

**Root cause:** `build_system_prompt()` injected HP, pressure, lo_trust, and inventory into the LLM context -- but not `narrative_flags`. The flags (`bruised_by_unit`, `destroyed_the_unit`, `understood_the_pattern`, etc.) existed in state but the LLM had no access to them.

**Fix 1 -- Layer 5b added to `prompt_director.py`:**

```python
active_flags = {k: v for k, v in state.narrative_flags.flags.items() if v}
if active_flags:
    flag_lines = "\n".join(f"- {k}: {v}" for k, v in active_flags.items())
    parts.append(f"\n## Narrative State\n{flag_lines}")
```

All truthy flags are now injected as a `## Narrative State` block in every system prompt. False flags are omitted (default state, adds noise).

**Fix 2 -- `cryo_room` and `lo_aftermath` converted to LLM-generated (opening_text removed):**

System prompts updated to reference flags directly:

- `cryo_room`: "Check Narrative State flags: bruised_by_unit: true -> body's debt. Hands shake. Legs lock. / destroyed_the_unit: true -> keyed-up, adrenaline with nowhere to go. / slipped_past_the_unit or understood_the_pattern: true -> controlled entry."
- `lo_aftermath`: "Check Narrative State flags: bruised_by_unit: true -> Lo notices the leg. Bruise darkening through the carapace. Lo says 'You're dragging your leg.' / No injury flag -> Lo's scan finds nothing beyond the landing. Lo does not invent a bruise."

The LLM reads structured data, not its own conversation history. Lo only notices a bruise when there is one.

**Side effect:** Both conversions add TTFA data points. Total potential TTFA measurements per run is now 9+.

---

## 2026-05-20 -- Benchmark Results (02-05)

### TTFA data collected across 4 runs, voice A/B testing

**Voices tested:** en-US-RyanMultilingualNeural (02), en-IE-EmilyNeural (03), en-GB-SoniaNeural (04, 05), en-AU-NatashaNeural (rejected immediately -- 04), en-NZ-MollyNeural (04 end), en-US-DavisNeural (current).

**TTFA measurements collected (benchmarks 02-05):**

16 total measurements. p50 approximately 1600-1700ms. All above 500ms target.

Breakdown by run:

- Benchmark 02: data before pipeline fix -- long gaps between sentences (2-5s each), pipelining not working.
- Benchmark 03: pipeline fix confirmed. Sentence synthesis 158-676ms. First clean TTFA data.
- Benchmark 04: 3 measurements. Calibration ran old questions (edit made after run started). Content filter triggered on player profanity in calibration answers -- fallback to default stats.
- Benchmark 05: 3 measurements (2040ms, 2356ms, 1844ms). New calibration questions worked. No content filter. Stats: strength=15, constitution=14, charisma=13 from "10,000 kilograms" / "Everyone."

**TTFA interpretation for thesis:**

`[STREAM TTFA]` logs when the first complete sentence is extracted from the LLM token stream. This is LLM-first-sentence latency, not true time-to-first-audio. True TTFA = `[STREAM TTFA]` + Azure TTS synthesis for sentence 1 (warm: 86-650ms). At current measurements, true TTFA is approximately 2-3s p50. The bottleneck is Azure OpenAI first-token latency (~1.5-2.5s), not the synthesis pipeline.

**LLM stream total durations:** 27-38s for terminal_resistance responses (max_response_length=80 words, approximately 8-10 sentences). Pipelining keeps inter-sentence gaps at 86-650ms despite total stream duration.

---

## 2026-05-20 -- the_ascent: Hardcoded Unit Reference Removed

**Problem:** `the_ascent` opening_text said "Somewhere in the dark the cleaning unit is on its circuit -- you know the timing now." If the player stomped the unit flat (`destroyed_the_unit: true`) or shut it down via the service panel (`shut_down_the_unit: true`), the unit is gone. The scripted line was factually wrong.

**Fix:** Removed `opening_text` from `the_ascent`. System prompt now checks Narrative State flags:

- `destroyed_the_unit: true` -> corridor is quiet, nothing on circuit, player navigates freely
- `shut_down_the_unit: true` -> quiet, panel still tripped
- Neither -> unit still on its circuit, player navigates by timing

This was the last remaining scripted text in the prologue that contradicted reachable game state. All factually state-dependent narration is now LLM-generated from flags.

---

## 2026-05-20 -- Remove Name Capture and Meta-Welcome

**Problem:** voice_play.py opened with "Welcome to GALDR... Traveler." and asked "What is your name?" before entering the scenario. Both violate the design document:

- No system narrator voice (Ven was removed; the world does not welcome anyone)
- Name capture is character-creation-screen energy -- the world does not ask your name
- `crater_investigation` already has an opening_text that plunges the player into the scene: "Three days since the Eternal Breath stopped..."
- The meta-welcome would play immediately before that line, doubling the introduction

**Fix:** Removed name capture entirely. Removed welcome speaks. Default character name is "Traveler" (was "Aventyrare" -- broken encoding on Windows console). The startup calibration block now only fires if `calibration_enabled: true`; the surrounding meta-speaks ("Answer the Registry's questions truthfully") removed. The diegetic v2.1 calibration design fires mid-game at `facility_scan` and needs no startup framing.

**Result:** Game starts on first audio line of `crater_investigation`. No meta-layer between player and world.

**Also fixed:** Console banner em dash caused `?` encoding on Windows. Changed to ASCII-safe `G.A.L.D.R. // CALLOUSED`. Default character name changed from Swedish "Aventyrare" to "Traveler" -- fixes broken `?` in session log lines. Voice reverted from en-US-DavisNeural (rejected) to en-GB-SoniaNeural.

---

## 2026-05-20 -- Benchmark 06: 8 TTFA Measurements, 24 Total

### n=24 distribution across benchmarks 01-06

Benchmark 06 was the first run with the full set of fixes (UTF-8 logging, markdown stripping, flag-based narration). 8 TTFA data points collected, bringing the total to 24 across all 6 benchmark runs.

**Distribution (n=24 total):**

| Metric | n | min | mean | p50 | p95 | max |
| --- | --- | --- | --- | --- | --- | --- |
| TTFA (LLM first sentence) | 24 | 817ms | 1986ms | 1894ms | 3672ms | 4405ms |

**Interpretation for thesis:**

The 500ms target is not met and was not expected to be met for cloud LLM. `[STREAM TTFA]` measures time from player input received to first complete sentence extracted from the LLM token stream. True time-to-first-audio = TTFA + TTS synthesis for sentence 1 (Azure TTS warm: p50~196ms, p95~450ms). True TTFA p50 therefore approximately 2.1s.

Bottleneck: Azure OpenAI first-token latency (~1.5-2.5s). This is network + model inference, not the GALDR pipeline. The pipeline overhead (steps 1-4: GPS, intent match, mechanics, transition) is 300-1100ms at p95, contributing roughly 10-15% of total TTFA.

**Thesis framing:** Reframe RQ1 from "meets 500ms target" to "characterizes achievable TTFA for cloud-LLM voice-first interactive narrative" -- a descriptive result, not a pass/fail.

---

## 2026-05-20 -- LLM Intent Matcher Prompt Rewritten to English

**Problem:** `_match_action_llm` in `engine.py` sent the intent matching prompt in Swedish. When a player said "headbutt it," the LLM received a Swedish prompt asking for an action match. The semantic bridge between English player speech and English action IDs was broken.

**Fix:** Rewrote prompt to English, with explicit synonym hint:

```text
The player said: "headbutt it"

Available actions:
- ID: charge_at_it | Label: Charge at it | Description: ...

Which action best matches the player's intent?
Consider synonyms and creative phrasings (e.g. 'headbutt' matches 'charge at it').
Reply with ONLY the action ID, or 'none' if nothing matches.
```

**Also fixed:** Offline fallback yes/no heuristics -- removed Swedish words ("ja", "okej", "visst", "nej", "vägra", "lämna") and replaced with English equivalents.

---

## 2026-05-20 -- Swedish Purge

**Problem:** Systematic Swedish found across: `ambient/weather.py` (all WMO code descriptions), `ambient/daylight.py` (phase names), `ambient/context.py` (docstrings), `galdr/__init__.py` (module docstring), `api/routes.py` (default character name "Aventyrare"), `core/engine.py` (default character name), `core/state.py` (default character name), `tests/test_state.py` (all test data).

**Files fully rewritten to English:**

- `weather.py`: WMO codes 0-99 mapped to English descriptions. "klar himmel" -> "clear sky", "blåsigt" -> "strong wind".
- `daylight.py`: phase names "night", "dawn", "morning", "midday", "afternoon", "dusk".
- `context.py`: docstrings.
- Default character name: "Aventyrare" -> "Traveler" across all three files.
- `test_state.py`: complete rewrite, all test data in English.

**Files deleted:**

- `app/play.py` -- Ekokammaren terminal PoC, scenario deleted.
- `app/tests/test_playthrough.py` -- tested the deleted Ekokammaren scenario.

---

## 2026-05-20 -- Markdown Stripping in TTS Pipeline

**Problem:** LLM sometimes returns markdown formatting -- asterisks for bold/italic (`**word**`, `*word*`), backticks, heading markers. Azure TTS reads these literally: "asterisk word asterisk."

**Fix:** Added `_MD_NOISE` regex to `galdr/utils/sentence_splitter.py`:

```python
_MD_NOISE = re.compile(r'\*{1,3}|_{1,2}|`|^#{1,6}\s*', re.MULTILINE)
```

Applied at all TTS entry points: `split_sentences()` strips before yielding each sentence. `voice_play.py` `speak()` and `_split_text_sentences()` call `_clean_text()` using the same pattern. Triple asterisks, double asterisks, single asterisks, underscores, backticks, and markdown headings all stripped before synthesis.

---

## 2026-05-20 -- Windows Console UTF-8 Encoding Fixes

**Problem 1:** Logger strings in `azure_service.py` and `elevenlabs_service.py` contained Unicode arrows (`->` was `→`, `<-` was `←`) and em dash (`--` was `--`). On Windows console with cp1252 encoding, these rendered as `?`.

**Fix:** `replace_all` on all three characters across both service files. Also fixed em dash in `engine.py` logger string.

**Problem 2:** Windows console default encoding (cp1252) can't render em dashes in authored scenario content when printed to console.

**Fix:** Added to `voice_play.py` before `logging.basicConfig`:

```python
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
```

This runs before `logging.basicConfig`, which uses `sys.stderr` as the default stream. Em dashes in action labels, descriptions, and authored content now render correctly on Windows.

---

## 2026-05-20 -- Automated Test Suite: 76 Tests Passing

### Six test modules cover graph integrity, intent matching, sentence splitting, pressure budget, and prompt director

All tests written and passing (76/76) as of this entry. Two root-cause bugs found during testing:

**Bug 1 -- pressure budget key mismatch:** `test_pressure_budget.py` used `effect.get("value", 0)` but the prologue JSON uses `"amount"` key for `modify_pressure` consequences. All pressure calculations returned 0 until fixed. Key is now `effect.get("amount", effect.get("value", 0))`.

**Bug 2 -- ellipsis split behavior documented:** The sentence splitter regex `(?<=[^.][.])` intentionally excludes ellipsis from sentence boundaries. `test_ellipsis_no_split` was written with wrong assertions (`len == 2`). Fixed to assert `len == 1` -- "The unit... it stops." is yielded as one sentence, split only by the remainder handler.

**Test modules and coverage:**

| Module | Tests | Covers |
| --- | --- | --- |
| `test_scenario_graph.py` | 9 | Node references, reachability, start/end validity, self-loop guard |
| `test_intent_matcher.py` | 22 | Exact ID, digit index, keyword, adversarial inputs, yes/no heuristics |
| `test_sentence_splitter.py` | 24 | Markdown cleaning, sentence splitting, chunked token streams |
| `test_pressure_budget.py` | 3 | BFS over all prologue paths, Gold Zone validation, no COLLAPSE |
| `test_prompt_director.py` | 17 | Flag injection, pressure directives, Lo trust, layer ordering, encoding |

**Coverage boundary documented:** "panel" alone returns None from the offline intent matcher. `find_the_panel`'s label is "Search the wall -- there must be a shutoff" -- the word "panel" does not appear. The action ID compound token is not split. Single-word-from-ID matching requires the LLM path.

**Pressure budget result:** All 154,440 paths walked. Pressure range at `lo_aftermath`: 1-5. Gold Zone (4-6) confirmed. COLLAPSE (10) unreachable.

---

## 2026-05-20 -- the_ascent Flag-Based Narration Confirmed Working

**Confirmed in playthrough:** After `destroyed_the_unit` flag was set (player charged the cleaning unit and stopped it), a second pass through `the_ascent` produced narrator text that correctly noted the corridor was quiet and nothing was on circuit. The cleaning unit was not mentioned as active.

This is the intended behavior: all state-dependent narration in the prologue is now driven by `## Narrative State` flag injection into the system prompt, not hardcoded `opening_text`.

---

## 2026-05-21 -- Acoustic Layer Fix: VoiceParams Wired to SSML

**Problem:** `_build_ssml()` in `azure_service.py` generated identical SSML for every node -- `rate="0.9"` hardcoded, no `mstts:express-as` tag. `VoiceParams.emotion` and `VoiceParams.tempo` existed in the data model and were passed in, but neither was read. All nodes sounded identical regardless of authored `emotion` or `tempo`.

**Fix:** Rewrote `_build_ssml()` to accept `emotion` and `tempo` parameters:

- Added `_EMOTION_STYLE` class dict mapping engine emotion strings to Azure mstts style names:
  - `"whisper"` -> `"whispering"`
  - `"nostalgic"`, `"warm"`, `"calm"` -> `"narration-relaxed"`
  - `"cold"` -> `"newscast"` (excluded from narrator; kept for future NPC use)
- `emotion` drives `mstts:express-as` tag injection when a mapping exists. Unmapped emotions (e.g. "neutral") produce no style tag -- Azure default delivery.
- `tempo` drives `prosody rate="{tempo:.2f}"` tag.
- Added `xmlns:mstts` to SSML root element (required by Azure for mstts tags to parse correctly). Fixed `xml:lang` to `en-GB` (was `en-US` -- mismatched SoniaNeural's locale).
- Updated all three callers (`synthesize`, `speak`, `speak_with_barge_in`) to pass `params.emotion, params.tempo`.
- Log lines updated to include emotion and tempo.

**Also fixed:** `reverb_processing_enabled` default in `config.py` was `False`. Changed to `True`. Reverb post-processing (scipy fftconvolve, ~2-8ms at 16kHz) is now on by default. Disableable via `REVERB_PROCESSING_ENABLED=false` in `.env`.

---

## 2026-05-21 -- VoiceParams Authored for All Prologue Nodes

**Problem:** All prologue nodes had `emotion="neutral"` except `the_dark` (whisper) and `cryo_room`/`cryo_corridor` (nostalgic). With the acoustic layer now wired, the remaining 12 nodes sounded identical -- flat, no tonal variation.

**Design standard:** Human narrator. Matt Mercer / Critical Role as the benchmark. No robotic delivery. The narrator must feel present, not artificial. Removed "cold/newscast" from all narrator nodes -- Azure newscast style sounds broadcast-robotic. Tension is carried by whisper, not coldness.

**Two-layer tonality:** Layer 1 = authored `VoiceParams` per node (TTS acoustic delivery, static dramatist intent). Layer 2 = game state (pressure, lo_trust, flags) injected into system prompt (LLM narrative register, dynamic). Both layers now operational.

**Changes applied to `calloused_prologue.json` v3.1.0:**

| Node | emotion | tempo | reverb | Character |
| --- | --- | --- | --- | --- |
| `the_fall` | whisper | 0.82 | 0.45 | Impact. Dark. Disoriented. |
| `facility_scan` | neutral | 0.85 | 0.50 | Ancient machine voice. Deep reverb. |
| `dark_wounded` | whisper | 0.85 | 0.35 | Hurt, low, humiliated. |
| `dark_probe` | whisper | 0.85 | 0.35 | Careful, listening. |
| `console_chamber` | nostalgic | 0.90 | 0.30 | Weight of 50,000 years. |
| `pod_close_look` | nostalgic | 0.95 | 0.20 | Intimate. One face through glass. |
| `proximity_auth` | whisper | 0.82 | 0.30 | The system sees you. |
| `terminal_resistance` | whisper | 0.85 | 0.30 | Cold indifference meets futility. |
| `shaft_look_down` | neutral | 0.88 | 0.40 | The weight of leaving. |
| `the_ascent` | neutral | 0.95 | 0.10 | Climbing toward open air. Dry. |
| `lo_face` | warm | 0.88 | 0.05 | Surface. Reunion approaching. |
| `prologue_close` | warm | 0.88 | 0.08 | The question that won't be named. |

Nodes confirmed good as-is (no changes): `crater_investigation`, `crater_surface`, `lo_aftermath`, `cryo_room`, `cryo_corridor`, `the_dark`.

---

---

## 2026-05-21 -- Voice Switch: en-GB-RyanNeural

**Rationale:** en-GB-SoniaNeural was the working voice through benchmark 06. Auditioning male voices post-VoiceParams wiring. en-GB-RyanNeural selected.

**Selection criteria vs Calloused:** Deep, measured, slightly weathered. Credible for a narrator who has seen civilisation collapse and is describing it without editorialising. Responds well to whisper style (used heavily in dark/wound nodes). GB accent adds distance -- not American, not neutral. The world of MC is not contemporary.

**Other candidates auditioned:** en-AU-WilliamNeural (slightly warm, less gravity), en-GB-OliverNeural (younger register, less weight).

**Change:** `voice_id` in scenario or TTS init updated to `en-GB-RyanNeural`. All authored VoiceParams carry forward unchanged -- emotion/tempo/reverb apply identically.

---

## 2026-05-21 -- Benchmark 07: Audio Pipeline Bugs

**Context:** First full playthrough with RyanNeural + authored VoiceParams. Three bugs surfaced immediately.

**Bug 1 -- whisper style inaudible:** `dark_wounded` and `dark_probe` have `style="whisper"`. Azure renders this near-silent on RyanNeural at 16kHz mono output. Diagnosed as SSML style tag interaction with the synthesis rate at low tempo. Workaround: `reverb` post-processing brings the signal up; `tempo=0.85` provides enough amplitude at this voice. Confirmed playable in session.

**Bug 2 -- reverb bypass:** `reverb_processing_enabled` defaulted `False` in `config.py` despite the `.env` guard existing. Changed default to `True`. Reverb (scipy fftconvolve, ~2-8ms overhead at 16kHz) is now on by default and can be disabled via `REVERB_PROCESSING_ENABLED=false`.

**Bug 3 -- VoiceParams fields missing from interfaces.py:** Engine-level `VoiceParams` lacked `tempo` and `pitch_shift`. `_node_voice()` in `voice_play.py` was pulling these from node data but the dataclass dropped them silently. Added both fields (`pitch_shift: float = 0.0`, `tempo: float = 1.0`) to `VoiceParams` in `galdr/services/interfaces.py`.

---

## 2026-05-21 -- Benchmark 07: Swedish Generation + Layer 1 Fix

**Incident:** cryo_room node (`tokens_in=1344`) generated Swedish output. The narrator began speaking Swedish; the Azure TTS attempted to pronounce it. Layer 8 contained "ENGLISH ONLY" but was insufficient at high token counts on the swedencentral endpoint.

**Root cause:** Azure GPT-4o on `swedencentral` has a regional prior toward Swedish under dense context. Layer 8 rules are processed last -- by that point the model's generation direction is already set. A constraint at the end of a long prompt is less effective than one at the start.

**Fix:** Added LANGUAGE constraint as the very first text in Layer 1 (before the narrator identity line):

```text
LANGUAGE: English only. Every single word of your response must be English.
Never use Swedish or any other language under any circumstances.
```

Layer 8 "ENGLISH ONLY" rule kept as backstop. Confirmed fixed in benchmark 08 -- no Swedish generated across all nodes including cryo_room at `tokens_in=1344+`.

**Benchmark 07 results summary:**

- TTFA mean ~2005ms, p95 ~2700ms (target: p95 < 500ms -- MISS, but baseline expected at this stage)
- LLM total stream 41-49s (7-13 sentences at Azure TTS latency -- correct, `total_ms` includes playback)
- Issues identified: Swedish generation, axe hallucination, response length overruns, random listen prompt voice

---

## 2026-05-21 -- Benchmark 08: Inventory Guard, Word Limits, Listen Prompts, Lore Fix

### Inventory guard

**Problem (from benchmark 07):** LLM invented an axe the player did not have. Inventory block listed items but had no boundary assertion.

**Fix:** Added explicit directive to Layer 5 of system prompt:

```text
The player ONLY has the items listed above. Never invent, grant, or reference any item not in this list.
```

### Word limit tightening -- three-layer approach

**Problem:** terminal_resistance was generating ~13 sentences against a "two to four sentences" system_prompt instruction. shaft_look_down generating ~9 sentences against "two sentences."

**Approach:** Single-layer fixes were insufficient. Required three layers working together:

1. **JSON limits reduced**: shaft_look_down 60→40, terminal_resistance 80→55→45, the_ascent 60→50, cryo_room 90→70
2. **Layer 8 strengthened**: "Maximum X words" → "HARD LIMIT: X words maximum. Count carefully. Stop before reaching this limit. Fewer words is better."
3. **Layer 3 injection**: `[N WORDS MAXIMUM]` appended directly to the scene block so the limit appears visually adjacent to the "two sentences" instruction -- most effective placement.

### Listen prompt voice anchored

**Problem (from benchmark 07):** `_INPUT_PROMPTS` was a random pool of 6 phrase/voice presets with random selection. tempo=0.72 was appearing on nodes the dramatist had scored differently. Random voice delivery broke authored emotional continuity.

**Fix:** Removed `_INPUT_PROMPTS` list and `_input_prompt()` function entirely. Removed `import random`. Replaced all three call sites with:

```python
await speak(tts, "What do you do?", _node_voice(current_node))
```

Listen prompts now use the same voice as the node they belong to -- dramatist intent is preserved.

### 479/480 census vs pod count lore fix

**Problem (from benchmark 07/08):** Player correctly noted "it's not 479 active pods -- there are thousands of ancestors down here." LLM was conflating the MC surface census count (479/480 registered descendants) with the cryo pod population (hundreds of separate Ancestors). The cryo_room biome lore_hints placed the census number in the same context block as the pod room.

**Fix:**

- Added CRITICAL DISTINCTION directive to cryo_room system_prompt: 479/480 = surface census of MC descendants (people like the player). Pods hold hundreds of separate Ancestors. Two distinct populations. Never conflate.
- Rewrote cryo_room biome lore_hint to explicitly separate the two counts.
- Clarified console_chamber lore_hint to reinforce surface vs Ancestor distinction.

**Benchmark 08 results:**

- TTFA mean 1832ms, p95 2368ms (MISS on 500ms target -- expected; target is aspirational for current architecture)
- Swedish generation: confirmed absent across all nodes
- Listen prompt voice: consistent with node voice throughout
- Word counts: 10-15% over limits on some nodes (narrator logging added after this run; will measure in benchmark 09)

---

## 2026-05-21 -- Codebase Trim + Parse Enhancements

### Dead code removal

- **`narrate()` function** (`voice_play.py`): Defined but never called. Main loop uses `narrate_sentences` and `narrate_stream` exclusively. Removed entirely.
- **`stt` parameter from `narrate_sentences`**: Accepted but never used in body. Removed from signature and all three call sites.
- **`import random`**: Only used by the removed `_INPUT_PROMPTS` pool. Removed.

### Narrator dialogue logging

**Problem:** No way to see what the narrator actually said during a benchmark run. Word count analysis impossible without transcript.

**Fix:** Added `[NARRATOR]` log lines to both narration paths:

- `narrate_sentences`: logs the full joined text immediately after sentence split, before playback
- `narrate_stream`: accumulates tokens into `_spoken` list, logs after stream drains (both the fallback path and the pipelining path)
- Pattern: `[NARRATOR] {full text spoken}`
- `parse_benchmark.py` now captures these with `_NARRATOR_PAT` and reports word count stats (min/mean/p50/p95/max in words) and a full dialogue transcript.

### Pre-synthesis during auto-delay

**Problem:** Auto-next transitions waited for the full delay, then called `enter_node`. For LLM nodes (e.g. dark_wounded → cryo_room, 3s delay) this serialised a 3s delay with a full LLM call time.

**Fix:** Advance `current_node_id` and create `enter_task` before `asyncio.sleep`. LLM call overlaps with the delay window:

```python
# Before
await asyncio.sleep(current_node.auto_delay_seconds)
state.current_node_id = current_node.auto_next
response = await engine.enter_node(state.session_id)

# After
state.current_node_id = current_node.auto_next
enter_task = asyncio.create_task(engine.enter_node(state.session_id))
await asyncio.sleep(current_node.auto_delay_seconds)
response = await enter_task
```

For scripted opening_text nodes: task resolves nearly instantly, no measurable benefit. For LLM nodes with short delays: full LLM latency saved.

### parse_benchmark.py enhancements

Added narrator word count reporting and full dialogue transcript output:

- `parse_narrator_words()`: counts words per narrator turn from `[NARRATOR]` log lines
- `report_words()`: prints word count stats (n/min/mean/p50/p95/max) in same format as latency table
- `build_transcript()`: extracts `[NARRATOR]` and `[USER INPUT]` lines into ordered dialogue pairs
- `print_transcript()`: prints full PLAYER/NARRATOR dialogue for post-run review and debugging
- `--no-transcript` flag: suppress transcript output when only stats are needed

---

---

## 2026-05-22 -- Diegetic Character Building: Stat Emergence from Prologue Play

### Stats assigned by actions taken, not calibration questions

**Problem with question-based calibration:** Immersive as diegetic fiction, but functionally still a character creation screen: the system asks, the player answers, stats are assigned from a single LLM inference over four responses. No persistent behavior signal. Post-thesis design goal: replace entirely.

**Implementation:**

- `NodeAction` in `nodes.py`: added `stat_weights: dict[str, float]`. Example: `charge_at_it` gives `{"strength": 2.5}`, `go_still` gives `{"wisdom": 2.5}`, `find_the_panel` gives `{"intelligence": 2.5}`.
- `Character` in `state.py`: added `stat_accumulator: dict[str, float]`. Accumulates weights across all prologue actions regardless of skill check outcome. Choosing to charge is a strength signal whether the stomp lands or not.
- `engine.py`: weight accumulation runs after the skill check branch in both `process_input` and `process_input_stream`.
- `Character.crystallize_stats()`: sorts all six stats by accumulated weight descending (tie-break: alphabetical). Assigns D&D 5e standard array (15, 14, 13, 12, 10, 8) in rank order. Clears accumulator.
- `prologue_close.on_enter`: last consequence is `{"type": "crystallize_stats"}`. Stats lock at end of prologue.
- `calibration_node` set to `null`. Calibration disabled.

**Stat weight coverage (key assignments):**

| Stat | Primary actions |
| --- | --- |
| STR | `charge_at_it` (2.5), `try_to_force_the_terminal` (1.5) |
| DEX | `slip_through` (2.0), `move_through` dark_probe (0.5) |
| CON | `move_to_the_far_door` (1.5), `turn_to_leave` (1.5), `surface` (1.0) |
| INT | `find_the_panel` (2.5), `study_the_terminal` (2.0), `catalog_the_pods` (1.5) |
| WIS | `go_still` (2.5), `read_the_ground` (2.0), observation/patience choices |
| CHA | `tell_lo_what_you_found` (2.0), `call_to_lo` (1.5), `speak_to_the_system` (1.5) |

**Scenario version:** `calloused_prologue.json` promoted to v3.2.0.

**Test suite:** 66 tests across 7 classes in `tests/test_diegetic_stats.py`. Covers: `NodeAction` stat_weights parsing, `Character.crystallize_stats()` standard array assignment and tie-breaking, accumulation logic, consequence type dispatch, engine integration with mock dice, TTS chunk merging unit tests, full scenario stat_weights coverage. All 66 pass. Async tests use `asyncio.run()` wrappers (pytest-asyncio not installed).

---

## 2026-05-22 -- TTS Budget Optimization: Single-Block Scripted Synthesis + Stream Chunking

### narrate_sentences simplified; _MIN_TTS_CHARS raised to 200

**Previous architecture:** `narrate_sentences` split scripted `opening_text` into sentences, merged short ones (80-char threshold), then synthesized N+1 while playing N. Correct for long texts. With v3.0 prologue design, scripted `opening_text` only exists on 5 of 22 nodes; those texts are 1-3 sentences. Pipelining adds complexity with no measurable benefit.

**New `narrate_sentences`:** Sends full text as one TTS call. One round-trip, one audio block. Azure TTS handles 2000+ chars per call; longest prologue `opening_text` is ~300 chars. Warm synthesis latency: 200-400ms, same as the old first-sentence cost.

**Removed dead code:** `_split_text_sentences`, `_merge_chunks`, `_SENT_SPLIT` constant.

**`_MIN_TTS_CHARS` raised from 80 to 200 (LLM-streamed content only):**

80 was set to collapse atmospheric fragments ("Not human. Flat. Cold." = 3 calls) into one chunk. 200 typically collapses a full LLM paragraph. TTFA increases by at most one sentence boundary. Subsequent chunks are longer, fewer TTS round-trips. Cost unchanged (per character, not per call).

**Budget context:** Azure Neural TTS costs ~$0.004/1000 chars. ElevenLabs costs ~$0.30/1000 chars. The only meaningful budget lever is service choice; call count is irrelevant at per-char pricing. These changes improve audio quality and reduce connection overhead, not spend.

---

## 2026-05-22 -- Benchmark 09 Analysis: Three Issues Found

### Intent misfire, LLM em dashes, scanner anthropomorphization

**Issue 1 -- Intent misfire at proximity_auth:**

A line asking to look around, go back and know what the place was matched `try_to_force_the_terminal` instead of `leave`. Player received STR +1.5 accumulation instead of CON +0.5. Character emerged from prologue with str=13 instead of int=13. Root cause: the LLM intent matcher reads the question about the place as exploratory aggression; `leave` has weaker signal than `try_to_force`. Not yet fixed.

**Issue 2 -- LLM em dashes in narration:**

All LLM-generated nodes used em dashes ("The air -- dry, cool -- fills your lungs"). Azure TTS reads them as pauses, not punctuation. Sentences fragment at each dash.

**Fix:** Added `Never use em dashes in narration.` to `global_system_prompt`.

**Issue 3 -- Scanner anthropomorphization:**

`cryo_room` LLM output: "Why does it feel... aware?" — implies the maintenance unit has interiority. Violates core design (the unit does not know the player exists). The `the_dark.system_prompt` directive "It does not know the player is here" was insufficient.

**Fix:** Added to `the_dark.system_prompt`: "NEVER suggest the maintenance unit is aware, curious, or sentient. It is a floor-scrubber. It cannot perceive the player. Do not write lines like 'it seems to sense you' or 'why does it feel aware'. It is indifferent. It is working."

---

## 2026-12-18: Voice switch to en-GB-Ollie:DragonHDLatestNeural

**Listening test:** the crater opening and one generated narration from a playtest, read by today's chain (en-GB-RyanNeural at 16 kHz with reverb), the same voice at 24 kHz without reverb, three Azure HD voices and fourteen ElevenLabs voices. The final comparison, at equal loudness, set two Azure HD voices against ElevenLabs Brian. en-GB-Ollie:DragonHDLatestNeural was chosen, and en-US-Davis:DragonHDLatestNeural was also judged good enough. The old voice at 24 kHz without reverb was not.

**Change:** the Azure narrator is en-GB-Ollie:DragonHDLatestNeural. Synthesis returns 24 kHz PCM instead of 16 kHz, and the voice loop plays at the synthesizer's own rate. The SSML is unchanged: Ollie accepts the `mstts:express-as` styles, and a sentence at rate 0.80 ran 6.22 s with the narration-professional style against 6.06 s without it and 4.80 s at rate 1.00 (median of three calls each), so the tempo holds. Reverb applies as before.

**Latency:** one sentence at a time from the laptop, seven calls per voice. Ollie's first audio chunk arrives after 142 ms (p50), close to the old voice, but the whole sentence takes 710 ms against 113 to 242 ms for en-GB-RyanNeural over two runs. The voice loop waits for the whole first sentence before it plays, so first audio grows by roughly half a second until playback starts on the first chunk.

**Cost:** Azure HD lists 22 USD per million characters against 15 for the neural voices (read 2026-11-27). The runtime profiles' price rows use 22.

---

## 2026-12-18: Playback starts on the first audio piece

**Why:** with en-GB-Ollie:DragonHDLatestNeural the voice loop waited for each chunk's whole synthesis before it played. A 461-character opening took 6.5 to 7.5 s to synthesise, and a short first sentence 0.76 to 0.92 s. Azure sent the first piece after 126 to 208 ms, in pieces of about 90 ms of audio, about 4.5 times faster than they play; to play without a gap, no run needed more than 27 ms of audio in hand.

**Change:** `AzureSpeechTTSService.synthesize_stream` yields the PCM in the pieces Azure sends. The voice loop starts a chunk once 100 ms of its audio is in (`PREBUFFER_MS`) and writes each later piece to the speaker as it arrives. The next chunk's synthesis starts when this one's ends, while it still plays. Scripted text plays the same way, as one chunk. The reverb runs on from piece to piece (`StreamingReverb`) and matches the whole-chunk reverb to within one 16-bit step. The `first_synthesis` mark is now the first chunk's first audio. Synthesizers without `synthesize_stream` play each chunk whole, as before.

## 2026-12-18: An evening played again from its journal

**Why:** a latency measurement needs many generated turns under the same conditions, and every one of them used to need a player at the microphone. The turn clock starts when the recognizer returns the line, so the player's voice is not part of the measured span.

**Change:** `voice_play.py --lines-from JOURNAL` hears the player's lines from a turn journal in order instead of the microphone (`JournalSTT`). It starts a new session with the journal's dice seed and ends after the last line. The intent model, the narrator, synthesis and playback run as on the evening, so the new journal's turns measure the same span. The save file is neither read nor written, and `--journal` may not name the journal the lines come from.

---

## 2026-12-18: The expression language

**Why:** conditions and `{{ }}` holes in a package were plain text that only the bridge's clause patterns understood, and nothing checked what a hole would let reach the narrator (plan, step 5.1).

**Change:** `galdr.expr` holds GEL: a lexer, a Pratt parser, a type checker and an evaluator. It has whole numbers, true and false, text, enums, ids and `none`, the operators, `if then else`, `all`, `any` and `count`, and a closed list of functions. A rule's parameters, quantifier variables, `self` and named roll results are bare names that may not shadow a namespace; there is no `local.`. Derived values such as an actor's `bloodied` are folded into the typed tree, so the evaluator never looks a definition up. Every failure is an `ExprError` with a code and a column, and 10 000 random strings raise nothing else.

The compiler type-checks every expression and hole of a package against its declarations, with the names its place reads: `speaker`, `actor` and `addressee` in an action, and `check.odds_permille` and `check.band` only in its outcomes. A flag can now be `text` or `actor`, and a text flag marked `player_text` must have `max_words`. A secret never goes where a model reads. Player text never goes there either, and it is set only in a variable with the same mark. `export` in `state.yaml` and `reads` in `game.yaml` let a later package read an earlier one's state as `memory.<package>.<name>`, marks included.

**Not yet:** the engine does not evaluate expressions in play, and holes are not filled in. The bridge plays the same clauses as before and refuses text and actor flags, `reads`, a `set` value that is an expression and a hole anywhere a model or a listener would meet it. `fixture_ship` holds no expression yet; CALLOUSED's four type-check and evaluate on the start values. 995 tests pass and 6 skip.

---

## 2026-12-18: Templates and dice strings

**Why:** a language package's texts were filled by a pattern that knew one form, `{{ slot.name }}`, and wrote every value with `str()`, so a list, an actor or an enum had no way of being said in the package's language. Nothing tried a written line with a player's words against the guards either (plan, step 5.2, gap 3 and decision 34).

**Change:** `galdr.expr.templates` checks and renders a template through GEL. A hole is said by its type: text as written, a whole number in digits, an actor or cast member by name, an enum value through the language package's new `enum_words` and a list with its `list_join`. A hole that cannot be said, such as true or false, is refused with its column, and a line that renders blank gives no segment. Every language package text now renders this way and reads only `slot.<name>`. In a game package, player text is said only in a `line` effect with a written `fallback`; `render_line` tries such a line against the safety floor and the scene's `forbidden_topics`, says the fallback on a breach and returns the breach as a guard event for the journal. `galdr.expr.dice_grammar` reads `NdS` with `khK` or `klK`, and the compiler refuses a broken `roll.dice` with the column where it breaks.

**Not yet:** nothing in play renders a game package's template, since the bridge still refuses templates and `line` effects; the fallback and its guard event wait for the effect interpreter (step 5.3). No language package holds `enum_words` yet, because no enum is said in a text. 1039 tests pass and 6 skip.

---

## 2026-12-18: Declared state and the effect interpreter

**Why:** a package was played by translating it into format 1 conditions and consequences, so only the clauses and effects format 1 knew could play, and a write outside a counter's bounds was clamped without a word (plan, step 5.3, decisions 18, 20 and 34).

**Change:** `galdr.rules` plays a package's own rules. `StateStore` knows only what `state.yaml` declares and has one write gate: an undeclared name, a wrong type, a value outside the bounds or player text longer than its `max_words` raises, and only a counter's `overflow: clamp` on `set` and `add` clamps. `RulesContext` is what GEL and the effects read and write in a turn, and `effects.py` runs the effects through a registry, one handler each, among them `for_each`, `roll`, `check` inside effects and `line` with its fallback and guard event. The engine asks `PackageRules` what an action offers, whether a scene can be entered and what happens; the nodes it walks no longer carry conditions or consequences, and `bridge.py` is gone. Format 1's `set_flag` without a value now means true, as a condition without one always did. A new effect, `keep_line`, keeps the first words of the line a player said, up to the flag's cap and cut at a word boundary, with the speaker in an actor flag. The journal keeps the whole line. `galdr mask` empties players' words for publishing, and `galdr replay` replays a masked turn on the kept flag and speaker and says the words were skipped.

**Not yet:** true-or-false and enum flags still start unset, and `pressure`, `lo_trust`, the ability weights, visits and the time of day still live on today's character and world (step 5.4). Counter and flag renderings are built but reach no prompt until step 7. Triggers, hooks, `confirm`, `direct`, `reads`, skills and advantage still stop the load. A nested `check` and a `roll` effect are not journalled as draws until keyed dice come in step 6. CALLOUSED and evening 1 of Fröväktarna match their goldens through the interpreter. 1064 tests pass and 6 skip.

---

## 2026-12-18: CALLOUSED's counters, flag start values and unread fields

**Why:** CALLOUSED's two counters, `pressure` and `lo_trust`, were fields on the engine's character, so every game carried them and a package could only declare them with CALLOUSED's bounds. A flag's declared `default` was never applied, and the character and world kept fields nothing read (plan, step 5.4, decision 18).

**Change:** the character holds name, ability scores, hit points and inventory. `pressure` and `lo_trust` are the session's `counter.pressure` and `counter.lo_trust`, declared in a package like any counter with its own bounds; format 1 keeps the same two names with its old bounds, and an older save moves them off the character when it loads. `level`, `personality_traits`, `backstory`, a location's `discovered_secrets` and `npcs_met`, and the world's `global_flags` and `quest_log` are gone. A flag now starts at its `default`. `flag_start: legacy_unset` in `state.yaml` keeps format 1's unset start, `galdr migrate` writes it, and CALLOUSED's package keeps it: with defaults, `take_fragment` would be offered at the terminal from the start, which changes the game. `PackageRules.renderings` gives what the narrator may be told about the state, a flag only through its narrator text, `false` included.

**Not yet:** the engine enforces neither the collapse at pressure 10 nor Lo's departure at trust 0; the legacy prompt still asks the narrator to play the collapse, and triggers come in step 7.4. Renderings reach no prompt until the composer reads them in step 7.4, and the legacy composer still prints the keys of the flags that are set. The ability weights and visits still live on today's character and world until the ruleset becomes a package in step 6. CALLOUSED and evening 1 of Fröväktarna match their goldens. 1068 tests pass and 6 skip.

## 2026-12-19: Rulesets as packages, one check resolver and a random number port

**Why:** the six abilities, their bounds, the modifier, the standard array, the tier limits and the natural 20 and 1 were written into the engine's code, three documents described the tiers in three ways, and a resumed session rolled its first dice again because a save kept no dice state (plan, step 6).

**Change:** a ruleset is a package in `packages/rulesets`. `galdr-classic@1.0.0` holds the skill check format 1 has always rolled: a d20 plus the ability modifier against a DC, five tiers from margin limits, and a natural 20 or 1 that decides every roll. `srd521@1.0.0` holds the checks of the SRD 5.2.1 under CC BY 4.0, with its attribution: ability checks with skills and proficiency, saving throws, advantage and disadvantage, contests, group checks, and naturals that decide only when the game sets `naturals_on_checks: crit_tiers`. Each ruleset carries its own cases with fixed faces, and the tests play them. `resolve_check` resolves every check under the game's ruleset and gives its odds and the id of their odds band; the language packages hold only the band's word. `galdr validate` types every check against the ruleset, its kind, ability, skill, `dc`, advantage and outcome keys, and stops when the game's language lacks a word for an ability, tier or band of the ruleset; a game may add or change those words in its own `lang/<locale>.yaml`. Dice come through one port: `keyed` derives each face from the seed and the draw's place in the session, so a check with advantage shows the same first die as without it, and `stream` draws from the session's generator as format 1 does. A save keeps the draw count and the generator's state. The tier and difficulty text in the authoring guide and ARCHITECTURE is generated from `galdr-classic`, and the boundary test now refuses any ruleset's ability name in the engine.

**Checks:** 10,000 seeded rolls give the same faces, totals and tiers under `galdr-classic` as the old skill check, and the odds match for every score and DC. CALLOUSED's goldens are unchanged under `stream`, and the mock replay of a recorded evening goes to the same nodes with the same matches, tiers and draws. Every tier limit is tested, margin -10 included.

**Not yet:** a package's checks roll with no proficiency and at level 1, since actors come in step 7; contests and group checks stop the load until then. Format 1 still has two branches per check, success and failure; a package goes to one target per tier. The ability weights are still the character's floats. A draw is not yet journalled with its key and source.

## 2026-12-19: A party of player characters and targets on actor effects

**Why:** the session held one character, so a package with several player characters in `party.yaml` rolled every check with the same scores and put every hit point, item and crystallization on the same character. `party.yaml`'s abilities, hit points and creation method were read by nothing (plan, step 7.1).

**Change:** the session holds a party: each player character by its id from `party.yaml`, with the scores and hit points the file gives and the ruleset's default for the rest. A game without `party.yaml`, format 1 included, has one player character. `grant`, `damage`, `heal` and `crystallize` take a `target`: `speaker`, the default, or a player character's id; a target that names neither stops the load. A check rolls with the speaker's scores, and an ability weight is the speaker's own. A ruleset's creation method has an id, and `galdr validate` checks `party.yaml`'s `creation`, ability names and scores against it. An older save with one character loads as a party of one. fixture_ship has a `party.yaml` with one player character.

**Not yet:** with more than one player character a turn needs a seat to know its speaker; a line without one stops at the effect that acts on the speaker until seats come in step 7.2. Opponents from the cast have the actor contract but take part in no check, so contests and group checks still stop the load. A condition reads the speaker's weights and names no other actor.

## 2026-12-19: Seats, meta commands, match any and group saves

**Why:** a package with several player characters could not tell who spoke or whom a line was for, a player had no way to hear the last turn again or ask what could be done, an action that should take whatever was said still went through the matcher, and a save kept the whole dialogue history, a player's own words included (plan, step 7.2, decisions 32, 34, 36 and 39).

**Change:** a seat resolves to its player character by id, name or spoken alias, so `Hanna: ...` in the text runner speaks for Hanna. A line talks to a present cast member named in it, else to the one its seat last talked to, else to the one who last talked to the table, and GEL reads that member as `addressee`; the seats remember this in memory only. In a game composed from the outcome, the engine answers "repetera" and "en gång till" by saying the last turn again and "meny" by naming three available actions at a time, with "fler" for the next. A meta command is no turn: it counts nothing, matches nothing and enters no history. A lone "vänta" gets the scene's rule for unmatched input. An action with `match: any` takes any line that is not empty when it is the speaker's only available action, without an intent call; the compiler stops the field on an action with `confirm`, one that can reach a check, and one with `call`, and the lint skips it. A written line with a player's words enters the history with the marker `prompt.player_text` in place of the words, and a generated sentence that repeats the marker is replaced by the fallback line. A group save holds the party in a common part and each package's session under its id, with no dialogue history; a loaded session starts with an empty one.

**Checks:** fixture_ship is played from start to end with 3 and with 4 seats. CALLOUSED's goldens, the mock replay of a recorded evening and the scenario save are unchanged: CALLOUSED is composed by the legacy prompt, which neither probes meta commands nor reads `match: any`, and its save is the scenario save, which keeps its history.

**Not yet:** no runner writes a group save yet, so only the tests use it. `reads` and `memory.` still stop the load. An action cannot yet be limited to certain addressees, so the clarifying question when none is found comes with that limit in step 7.4. A line without a seat in a party of several still has no speaker.

## 2026-12-19: Speaker tags and the cast outside the scene

**Why:** a generated answer was one segment in the narrator's voice, so a reply in which a character speaks was read by the narrator, and nothing stopped the model from voicing a character who was not in the scene (plan, step 7.3, gap 8, decisions 31, 32 and 35).

**Change:** in a game composed from the outcome, the engine reads speaker tags as the answer streams, `[styrman] Ni kommer sent.`, and says each run as its own segment in that cast member's voice; a tag split between two pieces of the stream is still read. Untagged text and a tag that names no cast member are said by the first member in the scene's `present`. A tag for a member who is not present, the narrator included, is not said and is journalled as `off_stage`. A written line for a member outside `present` is said in that member's voice. A voice in `voices.yaml` takes `min_delay_ms`, which playback honours from step 10. The compiler stops two present cast members whose spoken names begin with the same word. The bridge no longer writes the format 1 `default_voice`, which nothing read.

**Not yet:** CALLOUSED is composed by the legacy prompt and keeps one segment per answer. The composer does not yet tell the model which tags it may use; that comes with the turn slots in step 7.4.

## 2026-12-19: Triggers, hooks, confirmation and the narrator's turn

**Why:** a package could declare triggers, hooks and actions that ask for a yes, but the bridge refused them, and the narrator was told what happened without the visible state, the party or whom a line was for (plan, step 7.4, decisions 32 and 39, REGI-12).

**Change:** after each turn the engine runs the `after_turn` hook and then the triggers of the scene the turn ended in, in order. A trigger that moves the session on enters the next scene as an action does, and that scene's triggers are read in turn, up to `limits.trigger_chain`; a scene can thus choose its way on without input. A trigger with `once` fires once for the group in the whole save: its key, the package's id, the scene's full id and the trigger's id, is kept in the session and saved with it, so neither a new visit nor a resumption fires it again. `on_session_start` runs when a session starts and `on_scene_enter` before each scene's `on_enter`. An action with `confirm` is read back with `engine_lines.confirm` and runs on a yes from the seat that took it; a no or "vänta" leaves it undone, and the line stays said. An action with `addressees` must be said to one of them: when the rules of decision 32 name none and two or more are present, the engine asks whom with `engine_lines.which_addressee`. The narrator's turn now starts with the visible state as `state.yaml` renders it and each player character with a hurt band in words, and the outcome names whom the line was said to. In a scene where more than one cast member is present, the scene lists its speaker tags and each line in the history carries its speaker's name.

**Checks:** CALLOUSED's goldens, the migrated evening 1 goldens, the mock replay of a recorded evening and the scenario save are unchanged. Evening 1 has one voice per scene, so the tag list and the named history stay out of its prompt.

**Not yet:** what `on_session_start` says is not said. A scene a trigger passes through on its way says no opening; only the last scene entered does. CALLOUSED's collapse at pressure 10 and Lo's departure at lo_trust 0 are not written as triggers.

## 2026-12-19: Rooms, exits and the way back

**Why:** in the recorded playtests, 14 lines tried to go back to a scene the player had left or been thrown out of, and no scene could be returned to unless the dramatist had written an action for it (plan, step 7.6, decision 38).

**Change:** `game.yaml: rooms` lists the rooms, each with a spoken name and aliases, and a scene names its room in `location` and the rooms it leads to in `exits`, each with the scene it arrives in. After the meta commands and before the matcher, the engine tries whether a line is a walk, without a model: one of the `meta.back` phrases leads to the room the group came from, and one of the `meta.go` phrases with a room's name leads to that room, when it is among the exits. A walk to a room outside the exits gets the scene's rule for unmatched input, and a room's name in a line that is not about going moves no one. Any seat can walk the group, and the whole group goes. Walking runs no action's effects and no check; a way that needs a check stays an action. Going back undoes nothing. A revisit runs the scene's `on_enter`, fires no `once` trigger again and gets a short generated arrival, since a written opening is said only on the first visit. The lint warns about a scene where every action leads on. fixture_ship has a deck to walk to from the quay and back.

**Checks:** CALLOUSED's goldens, the migrated evening 1 goldens, the mock replay of a recorded evening and the scenario save are unchanged. CALLOUSED's 19 scenes have no rooms or exits yet: giving them some changes where CALLOUSED can go.

**Not yet:** a written text for a revisit, and a party that splits up.

## 2026-12-21: Several players, walks and answers in the order they went

**Why:** small packages written to play the seats, triggers, questions and exits of the previous entries together showed turns that crashed with more than one player, moved the group on a line that was no walk, told a turn in another order than it went, or could not be replayed.

**Change:**

- With several player characters, the intent model's request names the speaker, a trigger and the `after_turn` hook act on the seat that took the turn, and a scene without a written opening is told at the start. An effect on the speaker where nobody has spoken yet, as in `on_session_start`, stops the load.
- A yes runs only the action that was read back, and the question is dropped when the group leaves the scene. An answer to whom a line is for may be just the name. A `meta.retract` word anywhere in the answer is a no, and "vad sa du" leaves the question waiting. An action limited to certain cast members is not taken by a line to someone else, and `available_when` may read `addressee`.
- A line walks the group only when it says that the group goes. A question, a negation, a line to a cast member about someone else and the name of the room the group stands in go on to the matcher, and an available action's own example is taken before a walk. A room outside the exits is reached through an available action that leads to a scene there: the line goes to the matcher, and the action's check decides.
- A turn is told in the order it went: a trigger's `line` before the scene its `goto` leads to, and a walk back as an arrival. A `route` is followed before `after_turn` and the triggers, which then belong to the scene where the turn ended. A trigger whose target is closed keeps its `once` and does not stop the triggers after it, and a chain longer than `limits.trigger_chain` is logged and journalled with the chain. A scene with a `besok_` counter reads its opening on the first visit.
- The journal holds each question the engine asked and the answer, and `galdr replay` takes walks, answers and addressees from the record, masked or not.
- A group's characters follow into its next package with their scores, hit points and items, and one who sits a package out stays in the save. A loaded session starts with no question waiting.
- A failed or stopped speech stream ends the answer. The output guards read a tagged answer without its tags, and the fallback line is said by the first member present, also when a whole answer was given to someone who is not there. A written line's marker replaces only the player's words in the history.
- The lint for a scene where every action leads on counts an outcome tier without effects as staying, and both sides of an `if`.

**Checks:** CALLOUSED's goldens, the migrated evening 1 goldens and the scenario save are unchanged, and 320 seeded playthroughs of CALLOUSED on mock services, half from the scenario file and half from the package, give the same narrator requests, segments, dice and state as before.

**Not yet:** no runner writes a group save. A line without a seat in a party of several has no speaker, so an effect on `speaker` stops at it. A scene a trigger passes through counts as visited though its opening was not said.

## 2026-12-22: The prover: galdr prove and galdr test

**Why:** a dramatist could check that a package compiles, but learned only at the table that a scene could not be reached, that a trigger sent the group round for ever or that a rule could not be worked out. The two test files that walk CALLOUSED belong to one game, and a new game would have needed its own (plan, step 8, TESTER-09, TESTER-10, TESTER-16, MODELL-30).

**Change:**

- The written opening of a scene that a trigger sends the group through at once is read the first time the group stops there. The previous entry listed it as not done.
- `GaldrEngine.resolve_input` holds steps 1 to 4 of a turn, and the telling comes after it. The rule book holds where the dice come from: in play always the session's own, and no profile, package or option for play can set them.
- `galdr prove` walks every way a package can be played on the engine's own rules, in every state a rule can tell apart and with every tier a check can give. It judges `proofs.yaml`, gives the exact odds of each check and reports errors and warnings with the shortest way to each. What the walk may not have met is called open and never impossible.
- Four personas then play whole evenings with seeded dice. A run that fails is written as a journal, and `galdr prove --replay` plays it to the turn that fails.
- `galdr test` plays a package's playthroughs with forced dice and written narrator replies, scores the lines players may say and resolves the ruleset's own cases. A line is read through the same steps as in play. A runtime profile calls a model only when it is named.
- `galdr validate` reads `proofs.yaml` and `tests/` and checks every scene, action, variable and expression in them.
- `tests/test_packages.py` validates, proves and tests every folder in `packages/games`, so a new game needs no test file in the engine.

**Checks:** 1410 tests in 68 modules pass with evening 1's folder named; without it 1403 pass and 7 are skipped. CALLOUSED's goldens and the migrated evening 1 goldens are unchanged, and 320 seeded playthroughs of CALLOUSED on mock services, half from the scenario file and half from the package, give the same narrator requests, segments, dice and state as before. fixture_ship has 9 of 9 proofs proven. Evening 1 has 11 states and no errors, and every scene is reached. CALLOUSED has 28 states and no errors. Two of its actions can never be taken: `take_fragment` in terminal_resistance, which waits for a flag that starts unset, and `stand_alone` in lo_aftermath, which needs Lo's trust to be 0. 15 of its actions can be repeated without end, each adding to an ability weight; none of them moves the pressure or gives an item.

**Not yet:** CALLOUSED has no `proofs.yaml`, so its pressure rules are still tested by `test_pressure_budget.py` and `test_scenario_graph.py`. The walk plays no line that nobody is named for and no evening for fewer players than the party holds, and the report says so. After `crystallize` it takes a character to have any score of the creation array. Encounters, combat personas and Heroic Inspiration come in step 9.

## 2026-12-22: Encounters: the mode runner

**Why:** the engine could play scenes and single checks and had no turn order, no rounds and no opponents, so a fight had to be written as a chain of scenes. Step 9 of the plan builds combat in parts, and this first part is what the others stand on: an encounter where the combatants can only pass goes from its start to its last round and back into the scenes (plan 9.1, decisions 40 and 41).

**Change, encounters:**

- `srd521` has three new kinds of files: a mode (`modes/combat.yaml`), named rules (`rules/turns.yaml`) and the actions of the modes (`actions.yaml`). They are data that the ruleset's loader checks: names, types, and that no loop of states can run on without an `await` or an `advance`.
- A game package has `encounters/<id>.yaml` and `content/statblocks.yaml`, and `statblock` on a cast member. The effect `start` begins an encounter.
- `galdr/story/runner.py` plays it. Player characters roll initiative and others have a fixed one. Ties go to the higher Dexterity and then to a journalled draw. An exit's effects run before its `goto`.
- While an encounter is played, the scene's actions, triggers, walks and `after_turn` rest, and only the player whose turn it is has a menu.
- A cast member with a stat block keeps its hit points between encounters and in the save. It stands on the party's side without being in `party`, so what heals the group does not heal it.
- The journal holds the dice an encounter rolls, where it stands and how it ended, and a replay compares them. A save in the middle of an encounter resumes there, and one that no longer fits the package says why.
- `galdr prove` takes an encounter to end by each of its exits and plays it on real dice in its random evenings. What the walk meets only beyond an encounter leaves a proof open until a random run has met it too.
- An encounter is one turn with the turn that began it, so a trigger that begins one does not fire again when it ends.
- `galdr validate` also stops what this engine version cannot play. It said OK before, and the game stopped when it was loaded.
- A save with a player character the game no longer has goes on without that character.
- `fixture_ship` plays under `srd521` and has an encounter with two customs men. CALLOUSED stays on `galdr-classic`.

**Change, four faults found in step 8:**

- A menu condition that reads `speaker.name` does not hold until somebody has spoken. It stopped a game with several player characters at its start.
- `galdr play` asks who says a line when a group of several leaves out the name, and no turn is played.
- The table hears the fallback line when the narrator's request cannot be composed. It heard nothing.
- `galdr validate` stops a function the engine cannot play yet, wherever it stands.

**Checks:** 1,531 tests in 71 modules; 1,524 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. 320 seeded evenings of CALLOUSED, half from the scenario file and half from the package, give the same words, rolls and states as before the step, apart from two new empty fields in the state. `galdr prove` on `fixture_ship`: 468 states, 9 of 9 proofs proven, and the encounter begun 148 times in random play and always ended by its last round. CALLOUSED still gives 28 states, 0 errors and 17 warnings.

**Not yet:** nobody can attack, move or end an encounter early, so in play `fixture_ship`'s victory and defeat are never reached, and the report of `galdr prove` says so. The table is not told whose turn it is (9.5), and a player who speaks out of turn gets the scene's ordinary answer to unmatched input (9.6). A game cannot change the words of a mode's actions. The engine has no rest yet, so that a rest does not heal a cast member is tested as healing every player character. `surprised` stands in no step of the plan, and Fyrstationen needs it (9.7).

## 2026-12-22: Attacks, damage, conditions and devices in an encounter

**Why:** an encounter could be begun, but everyone in it could only pass. This part gives both sides something to do in one and gives the rules what an attack needs (plan 9.2).

**Change, the ruleset `srd521`:**

- `actions.yaml` has attack, attack to knock out, use a device, dodge and pass. An action has slots, a cost and effects, and the menu offers it once for every combination that is legal.
- `rules/attack.yaml` and `rules/damage.yaml` hold the attack roll against the armour class, critical hits, immunity, resistance, vulnerability, massive damage and what happens at 0 hit points. `rules/turns.yaml` holds initiative, surprise and death saves.
- `conditions.yaml` holds the ten conditions of decision 7 and four states of the rules' own: dead, stable, surrendered and dodging. A condition says what it does to a roll, what it brings with it and what ends it.
- Four options for a game: `death_saves`, `massive_damage`, `nonlethal_melee` and `npc_death_at_zero`, where a creature that `yields` gives up and is out of the fight.
- `tests/rules.yaml` runs the rules on made-up actors with forced dice, 77 cases, and `galdr test` plays them for every game that uses the ruleset.

**Change, the engine:**

- `galdr/rules/conditions.py` adds up what the conditions do to a roll. The engine holds no condition and no action by name.
- `content/items.yaml` holds weapons and devices. A device can have charges, which are saved, and actions of its own. The `spoken_aliases` of an item, a player character or a cast member are understood as its name is.
- An opponent with a weapon attacks someone on the other side, by a draw that the journal keeps. This stands in for the tactics tables.
- `surprised` in an encounter's file says when a side is taken by surprise.
- A role's proficiencies count in every check, in scenes too. They were read by the compiler and never by a roll.
- The narrator is told what the rules decided, in words and without numbers, and `galdr play` prints the same after the turn. What opponents do when a trigger begins a fight is told after the scene's opening, and an exit's written lines come after what ended the fight.
- A creature can have a name of its own in an encounter, and `galdr validate` warns when two have the same.

**Change, `fixture_ship`:** Hanna has a boathook and a flask, and the customs men have batons. A beaten customs man gives up. The fight ended by victory 12 times, by defeat 57 times and by the round limit 94 times when the prover's personas played it 163 times.

**Change, faults found when the part was reviewed:**

- `galdr prove` could call a proof proven that did not hold, when an encounter's exit made a check while the fight's conditions still stood. The combatants are now gone before an exit's effects run.
- `galdr prove` stopped with a traceback when an encounter's menu could not be worked out. It now reports the turn and the way there.
- A second blow that was not meant to kill killed someone already knocked out.
- A creature without a written proficiency bonus had the party's bonus instead of that of level 1.
- `galdr validate` accepted `{{ slot.vem.name }}` in a device's words, a cost higher than there is to pay and a condition that ended itself. Each of them is now refused.
- A device could set hit points above the maximum or below 0, which stopped the turn.

**Checks:** 1,689 tests in 73 modules; 1,682 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. 320 seeded evenings of CALLOUSED, half from the scenario file and half from the package, give the same words, rolls and states as before the part, and its compiled package has the same content hash. Nothing has been played with a model or read aloud.

**Not yet:** nobody can move, keep a distance or act outside the turn (9.3), a creature does not choose whom to attack (9.4), and the table is not told whose turn it is (9.5). A player character at 0 hit points or dead can still act in the scenes after a fight. The 5 that surprise takes from a fixed initiative follows the plan and has not been checked against the SRD's text.

## 2026-12-22: Zones, movement and opportunity attacks in an encounter

**Why:** everyone in an encounter stood in one place and reached everyone else, so there was nothing to gain by moving and a bow was no different from a knife. This part gives an encounter places to stand in and gives distance a meaning (plan 9.3).

**Change, the engine:**

- An encounter's file can have `zones`, each with a name and the zones next to it. Every combatant has a `zone` it begins in and the player characters have `start_positions`, as an id or as an expression on the state of the game. Without zones an encounter plays as before.
- `galdr/rules/spatial.py` counts the steps between zones and keeps who is in melee with whom. The effects `place` and `engage`, which were in the format and refused, now play in a ruleset's rules and in a device's actions, with `distance()`, `engaged_with()`, `zone()` and the collection `zones`.
- A ruleset names its range bands and how far each kind of weapon reaches, and a weapon can name a band of its own with `range`.
- An action can have `legal_when`, a condition for each reason it may not be possible. Such a choice is not on the menu. A player who asks for it is told why, nothing is rolled or spent, and no model is asked for the answer.
- The narrator is told who went where, and every turn who stands in each zone.

**Change, the ruleset `srd521`:**

- A player character can move to the next zone, or withdraw there at the price of its action. A zone further away, a second move in a turn and a move by someone who is held each have their reason.
- Whoever leaves melee without withdrawing gets an attack from each opponent it leaves that can act and see, has a melee weapon and has its reaction left. The attack is resolved in the turn of the one who moves, before the move. Player characters make no such attacks yet.
- A shot has disadvantage while an opponent in melee with the one who shoots can act and see.
- An opponent that reaches nobody goes one zone towards the nearest of the other side before it attacks.
- `tests/rules.yaml` has 93 cases, 16 of them new.

**Change, `fixture_ship`:** a second encounter, over three zones: the quay, the gangway and the deck. A playthrough has Hanna and her opponent meet on the gangway, fight, part, meet again on the quay and end it there.

**Checked against the SRD:** the 5 that surprise takes from a fixed initiative is the SRD's own rule (5.2.1, p. 184), so it is no longer listed among the departures. The entry above says that it had not been checked.

**Change, faults found when the part was reviewed:**

- "I go to the deck", said two zones away, moved the player to the zone between, since only what was possible took part in the matching. What is not possible now takes part too, and the answer says that it is too far.
- "What is the snooper doing?" was taken for an attack out of reach. A question is no longer taken for a choice where something is out of reach or too far away.
- With two weapons out of reach, "I hit the guard" threw the bottle at the guard instead of giving the reason.
- A creature that had died was named among those who stand in a zone. It is now named with its condition.
- `galdr validate` accepted `none` as the zone someone begins in or is moved to, which stopped the turn.
- A device whose slot reads another slot could stop the turn, since a compiled package holds the slots by the alphabet.
- A weapon that reaches into the next zone made its attack as if from close by, and got an opportunity attack on someone it still reached.

**Checks:** 1,770 tests in 74 modules; 1,763 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. 320 seeded evenings of CALLOUSED, half from the scenario file and half from the package, give the same words, rolls and states as before the part, and its compiled package has the same content hash. `galdr prove` on `fixture_ship`: 9 of 9 proofs proven, 0 errors and 0 warnings; the fight on the gangway was begun 247 times in random play and ended by victory 73 times, by defeat 9 times and by the round limit 165 times. Nothing has been played with a model or read aloud.

**Not yet:** a player character's turn ends when its action is taken, so whoever wants to move does it first, and nobody can strike and then step back. Player characters make no opportunity attacks (9.8), a creature does not choose whom to attack or where to stand (9.4), and moving and attacking are two lines from the player until the grammar of combat can read them as one (9.6). There is no way to break free of a grapple, which nothing in a game gives yet.

## 2026-12-22: Tactics tables, a clock and a game's own fights

**Why:** whoever had no player hit someone in reach by a draw and otherwise walked to the nearest, so every opponent fought alike, and only the ruleset said how a fight goes. Each game now sets that in its own files, without engine code (plan 9.4).

**Change, the engine:**

- `content/tactics.yaml` holds tactics tables, and a stat block names one. A table is rows tried from the top, each with a condition, a target (`nearest`, `lowest_hp`, `highest_hp` or `any`) and steps. A step is always one of the choices on the actor's own menu, so nobody does what the rules would not let it. Between equals a keyed draw decides, and the journal keeps it. No model chooses a move.
- A table serves both sides: a cast member at the party's side aims at the opponents, and they can aim at them.
- An encounter can have a `clock`, effects that run as each round begins, with written lines. It can have actions of its own, with a check or without, and exits only it names, which the effect `exit` leads to.
- `rules.yaml` in a game's folder changes the ruleset for that game: what a turn holds, when it goes on, who is out of the fight, actions, menus, rules, conditions, range bands and whole modes with their turn order and what counts as winning. An entry replaces the ruleset's or is added to it. The whole is checked as a ruleset is, and a name that replaces nothing and that nothing uses stops the load.
- `galdr prove` goes through an encounter with a clock or actions of its own round by round. A condition only the fight can answer may go either way, and the proof then says what it hangs on. It warns of an encounter that no random evening came out of.

**Change, the ruleset `srd521`:** the table `default`, the action `multiattack`, and two options: `turn_ends_with_action`, which can let a turn go on after the action, and `opportunity_attacks`, which can leave those out.

**Change, `fixture_ship`:** the customs men, the snooper and the mate each go by a table. The mate counts down the rounds of the fight on deck and fights at the players' side, a call can end the fight on the gangway, and a shove is an action in the game's own `rules.yaml`.

**Change, faults found when the part was reviewed:**

- An action a game had written for its creatures struck their own side, since `enemies` meant one thing on the menu and another when the action was done.
- A clock that felled the last of a side in the first round did not end the fight, and its line for a new round was said before the narrator had told of the round before.
- A turn in a fight that stopped with an error left the player in charge of the creature. The session is now put back as it was before the turn.
- `galdr test` and `galdr prove` read a game's files in another order than `galdr play`, so the same seed gave other draws.
- `rules.yaml` could give a turn a part of its own that nobody ever got, and a misspelt name could pass for one that was used.
- `galdr prove` called two things proven that were not: one that broke when a condition from the fight made a check fail, and one that broke when a mode gave an action back within the turn. It also said nothing of an action that nobody could aim, and stopped on a condition that reads who acts when several players are at the table.

**Checks:** 1,932 tests in 77 modules; 1,925 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. 320 seeded evenings of CALLOUSED, half from the scenario file and half from the package, give the same words, rolls and states as before the part, and its compiled package has the same content hash. `galdr prove` on `fixture_ship`: 9 of 9 proofs proven, 0 errors and 0 warnings. In random play the fight on deck was begun 149 times and ended by victory 67 times, by defeat 11 times and by the round limit 71 times. The fight on the gangway was begun 239 times and ended by the call 87 times, by victory 29 times, by defeat 3 times and by the round limit 120 times. Nothing has been played with a model or read aloud.

**Not yet:** a game cannot give a combatant numbers of its own, such as mana or morale, or add to or take from an attack roll or an armour class other than by advantage and disadvantage. Contests and group checks do not play in a rule, a rule cannot ask a player something halfway, nobody joins or leaves a fight in the middle, there are two sides, and a table cannot aim at a friend. The abilities, the skills, the die and the outcome tiers are the ruleset's, so a game with others needs a ruleset of its own.

## 2026-12-22: Who is down or dead after a fight

**Why:** a player character can come out of a fight at 0 hit points or dead, and the evening went on as if nothing had happened. What happens then is the author's to write, and the engine warns when it is forgotten.

**Change, the engine:**

- A scene, a hook, an exit and a proof can read `speaker.hp`, `hp_max` and `has(speaker, 'dead')`, so an action can be closed to someone who is down, or opened because somebody has died. Outside a fight `has` takes only a condition that outlasts one.
- `galdr prove` warns when random play came out of a fight with someone down or dead and a scene then lets them act as before, with nothing in the exit, the scene or a hook that reads it.
- In a game that reads this, the walk takes every way out of an encounter once for each way the player characters can come out of it. A way no random evening met leaves the proof open and is named in its note. A game that reads none of it is walked as before.

**Checks:** 1,953 tests in 78 modules; 1,946 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. The 320 seeded evenings of CALLOUSED are the same as before the part, and so is its content hash. The report of `galdr prove` on `fixture_ship` is the same, line for line; with the healing taken out of one of its exits it gives the warning.

**Not yet:** no effect brings the dead back or gives a player a new character, and the hit points and conditions of a cast member cannot be read in a scene. When a scene deals damage in a game that reads hit points, what the walk did not meet stays open, since it tries only some of the numbers a fight can leave.

## 2026-12-22: Numbers of a game's own and what is added to a roll

**Why:** a game could change every rule of its fights and still only count in hit points, armour class and parts of a turn. Mana to pay with, armour that wears down and courage that runs out each need a number of their own.

**Change, the engine:**

- `numbers` in `rules.yaml` gives everyone in a fight numbers with a name, a start, limits and words. An action can cost one, a rule, a tactics table and an encounter's clock can read and change one, and a number that is `lasting` follows a player character into the next fight. A scene can give a lasting one back.
- The narrator gets the word when a number comes to another of them, and never the number.
- A condition can add to a roll or take from it, once for each level, and so can a weapon and the `plus` of a check in a rule. A condition can also change the armour class. The ruleset `srd521` uses none of it.
- The narrator is now told whether a roll in a rule was made or failed. A failed one used to be told as something that happened without a roll. It is also told what an opponent does with an action the game has written, by the action's `told` or its label.
- `galdr prove` counts what a condition can add to a roll or take from it when it works out which tiers can come.
- A playthrough can check what someone has of a number.

**Change, `fixture_ship`:** the customs men have courage. A shout can wear it down, and whoever has none left gives up.

**Checks:** 2,006 tests in 79 modules; 1,999 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. The 320 seeded evenings of CALLOUSED are the same as before the part, and so is its content hash. Every proof of `fixture_ship` is proven.

**Not yet:** a scene cannot read a number, a bonus is a whole number and not dice, and the difficulty of a check in a rule is written out. The prover does not follow what a number comes to, so a condition on one can go either way in the walk.

## 2026-12-22: The announcer, the roll that waits and inspiration

**Why:** in a fight the narrator told both what happened and how it felt, and a table that listens has no log to look back at. A blow that missed could sound like one that landed. A player also had to choose without knowing how good the odds were.

**Change, the engine:**

- `announcer` in `game.yaml` turns on a second voice that says what the rules decide before the narrator tells it: the turn order, whose turn it is, who strikes at whom, hits and misses, wounds and conditions. The words are in the language packages for `sv-SE` and `en-GB`.
- A roll the player has chosen to make is read back with the odds in words, and then it waits. The player can stop it, let it go or ask to hear it again. No die is drawn before that. A game chooses between a short silence, a spoken yes and no wait at all.
- Under `srd521` a scene can give Heroic Inspiration, and a player spends it while the roll waits to roll with Advantage.
- The narrator never gets a number. A player who asks what the die showed hears it from the announcer.
- A new output guard stops a sentence where a blow lands although every roll missed, or where somebody dies in a fight nobody has died in.
- `galdr prove` lists each roll with its odds, without and with inspiration, and names the places that can give it again and again. `galdr validate` warns about a game that gives it where no roll waits.
- A game can list sounds of its own, and the turn's result says where among the lines each is to be played: the dice, and the start of a player's turn.
- A playthrough can say what is said while a roll waits, and what the announcer says.

**Change, `fixture_ship`:** the announcer is on, and whoever writes in the ship's log gets inspiration.

**Checks:** 2,143 tests in 84 modules; 2,136 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. The 320 seeded evenings of CALLOUSED are the same as before the part, and so is its content hash. CALLOUSED has no announcer.

**Not yet:** the voice loop and the server still play scenario files only, so the wait is a line in the text runner and not a silence that is timed. No client plays the sounds. The guard looks for words and lets a paraphrase through. A group check cannot be made in a scene, so nobody has spent inspiration on one.

## 2026-12-22: The map of a game, and faults found by playing the announcer

**Why:** a game's scenes and the ways between them stand in many files, and nothing showed them together. The announcer had been tested part by part, and four reviews then played it in games written to break it.

**Change, the map:** `galdr edit` draws a game's scenes and encounters in the browser with the ways between them. It follows the files as they are saved, and shows what the narrator is given on each way.

**Fixes, at the table:**

- A roll that waited while a fight's clock or its exit was being played could stop the turn with an error, or lose lines. Each line now carries the number it was said in, so what the table has heard is known wherever the line ends up.
- What a clock does to somebody is said when it happens and not after what followed it. A `damage` or a `heal` in a scene is said too.
- A fight that the game itself ends is said to be over. Someone a natural 20 gets on their feet hears that it is their turn.
- A player who asks what the die showed hears whose roll it was when it was not their own.
- "Yes" with more after it lets the roll go, and the rest is played. Another player's "wait" inside a longer line is played after the roll.
- The guard no longer stops "nobody dies here" or "hits only air", nor a hit in a turn where something else did harm.
- A journal of a session that was saved while a roll waited can be replayed.

**Fixes, for the author:**

- What a game's own rules announce or sound is checked where it stands, with the game's own words.
- `galdr validate` warns of a line for the announcer that nothing says, and of anything said in `on_session_start`, which runs before anybody listens.
- `galdr prove` finds inspiration given inside a `for_each` in a fight, and does not count a rule that only takes it away. A random evening that stops at a roll replays to the same place.
- A playthrough that gives a tier rolls with the advantage its player spends.

**Checks:** 2,244 tests in 86 modules; 2,237 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. The 320 seeded evenings of CALLOUSED are the same as before, and so is its content hash.

**Not yet:** the words for conditions and wounds have one form, so in Swedish they fit "vakten" and not "trollet" or "vargarna". An encounter's own action cannot read how its check went by odds.

## 2026-12-23: CALLOUSED's new prologue, and one prompt for every game

**Why:** the prologue has been written again, for the prompt that every other game gets. The engine's original prompt was kept for CALLOUSED alone. The new prologue also remembers so much of what a player does that `galdr prove` could not go through every way it can be played.

**Change, the game:** `packages/games/calloused` is the new prologue, version 4.0.0, with 15 scenes, proofs and five written playthroughs. The earlier one, 19 nodes, stays in `app/scenarios/calloused_prologue.json`, since the voice loop and the server load scenario files only.

**Change, the prover:**

- What a random evening has met proves that a scene can be reached and an action taken. The report names the evening that met it first, with its seed and turn.
- A `never` or an `at` that is still open when the walk of the whole game has to stop gets a walk of its own. It tells apart only what can change the answer. A break it finds counts only when the engine has played the same way for real.

**Change, the engine:**

- Every game gets the same composer. The original prompt, the field `narrator_input`, a scene's `legacy` block and `--keep-hints-as-comments` are gone. A scenario file that says `narrator_input: outcome` still loads.
- In the earlier prologue the written lines, the rolls and what they change are the same as before. What the narrator is asked is new: the player's line stands once and the outcome in words. The narrator is no longer told of pressure, Lo's trust or any number there.
- A save from another major version of a game's story is refused.
- A client reads a changed flag in the author's words and never sees its key.

**Change, the map:** a scene that only speaks when somebody comes in was called empty. The map now shows those lines, and what can happen in a scene.

**Checks:** 2,290 tests in 86 modules; 2,283 pass and 7 are skipped without the game files kept outside the repository, and all pass with them. The new prologue's five proofs all hold. Of 180 random conditions tried on it, none that a walk of its own proved was broken in the random evenings played against them. In 160 seeded evenings of the earlier prologue everything but the requests to the narrator is the same as before.

**Not yet:** the new prologue has not been played through by its author with a real narrator, and the blind comparison of the narrator's answers has not been run on it.

## 2026-12-23: Five ways to a proof that does not hold

**Why:** `galdr prove` could call a condition proven that a game can break, in a game small enough to walk to its end. No game in the repository does any of these things.

**Change:** the walk of the whole game now tells apart what these need:

- The hit points that scenes take and give in a game without fights.
- Whether `has()` is asked of somebody. Asked of nobody it stops the turn, and what the turn had done by then stays.
- Whether a place has been visited, where something writes its visits. That write also stops the turn as long as nobody has been there.
- What a rule in `rules.yaml` reads when a scene calls it: hit points, conditions, and a field that decides whether it sets another one.
- Who is dead, where healing follows a fight. The walk took it that everyone got back up. It does not read which of the ruleset's options keep everyone alive, so in such a game a proof on hit points has to leave out the dead, as in `pc.hp == 0 and not has(pc, 'dead')`.

**Checks:** each has a test that fails without its change. What the walk follows in the four packages in the repository is the same as before. 2,294 tests in 86 modules.

## 2026-12-23: What a player says in a fight

**Why:** in a fight the engine read a line as it does in a scene: the words shared with the menu, and the best score wins. "Jag slår vakten" could be too far from the menu's words to count, and a line that fitted two choices was read as nothing.

**Change:** a line in a fight has a grammar of its own, in `galdr/story/combat_grammar.py`:

- It looks for the action, whom it is aimed at, what with and where to, and knows them by the names the game gives. "Den skadade", "närmaste" and "honom" work too.
- When several fit it asks: "Vem menar du, vakten eller Ek?" The answer can be a name alone, or say more: "Ek, men inte för att döda".
- A line does something only when its words say that the speaker does it now. "Jag kanske slår vakten", "slå vakten, Lina" and "jag är nära att slå honom" do nothing.
- "Jag slår honom, men inte för att döda" is never a deadly blow. Nor is any other line that says so in words the language package has.
- "Jag springer ner i gropen och slår på nödstoppet" is played as two things, one after the other. The second is read against how things stand after the first.
- Somebody who speaks when it is another player's turn hears whose turn it is. "Hur mår jag" and "vems tur är det" are answered in words, without numbers.
- An intent model is asked only when the grammar can tell nothing of a line. It names the action and each thing in it, one at a time, and what it says is checked as a line is.

A game gives its own actions words with `verbs`, and creatures more than one name with `spoken_aliases`. An action of the ruleset's that a game writes again keeps the words it leaves out. `galdr test` plays lines in a fight from `combat` in `tests/intents.yaml`. The seven lines the plan sets for this step are in the test package `engine_room`, and all are read without a model.

**Checks:** each part has tests that fail without it. 190 lines were also written and labelled before the grammar was read: 78 of 130 in Swedish and 30 of 60 in English came out right. Of those that were meant to do something it read only 28 of 78 and 9 of 36. Nearly all it missed did nothing, and those go to the intent model when there is one. A few did a thing nobody asked for, or killed where the line said to spare. They are corrected, and both languages have more words. The same lines now give 95 and 47, which says nothing of lines nobody has seen. CALLOUSED plays the same as before the change in 320 seeded evenings, 160 with the earlier prologue and 160 with the package's, down to what the models are asked. 2,594 tests in 88 modules.

**Not yet:** the model has only been tried with a stand-in that gives fixed answers. Lines without a verb, such as "the hammer right in his chest", and nicknames the game has not given are not read. No fight has been played aloud by people, so the words in the language packages are a first set.

---

## 2026-12-23: Fyrstationen, a whole game with a fight in it

**Why:** encounters, zones, the announcer and the reading of lines in a fight had been tried one at a time, in packages made for the tests. No game had been played from its first scene to its last with all of them at once and nothing in the engine written for it.

**Change:** `packages/games/fyrstationen` is a short Swedish game for three. A crew boards a navigation beacon that has gone dark, forces a hatch and meets the maintenance machines in the engine room. It has a quay, a hatch, a fight in two zones and an end that depends on how the fight went. The rules are the SRD's with five outcome tiers of the game's own. What it needed of the engine is there for every game:

- A game says in `tiers` in its `rules.yaml` how a check can go.
- The holes in a scene's written texts are filled in, `direct` gives the narrator an instruction from the rules, and `damage` and `heal` can be worked out.
- A persona in `proofs.yaml` is a tactics table that plays a fight as often as the file says, and the file says how often the fight may be won, lost or cost a life.
- `galdr prove` forgets what nothing ahead of a place can read, so it walks further on the same number of states.
- A short sentence in another language is stopped by the words the language package lists as foreign.
- Seats keep the order of `party.yaml` when a game is played from its compiled file.

More is read of what players say in a fight. "I run up to the suit and hit it" hits the suit. The second half of a line is not played in place of a first half that cannot be told. When a blow comes with words the grammar does not know, the intent model says whether it is the gentle one.

**Checks:** the fight was played 2,000 times by each of two personas. The one that plays as the fight is meant to be played, with somebody going for the emergency stop, wins 71 %, loses 23.7 % and runs out of time in 5.35 %; somebody is left dead in 12.1 %. The one that only strikes wins 3.3 %. Two seeded fights in `fixture_ship`, one to each way they can end, are kept line for line. 160 lines per language were written before the changes to the grammar were read. Without a model it does the right thing for 41 of 120 Swedish lines that ask for something, as many as before, and for 34 of 120 English ones, against 28. It does a wrong thing for 6 of the Swedish ones, against 7, and the rest are questions or do nothing. CALLOUSED plays the same as before in 320 seeded evenings, down to what the models are asked. 2,804 tests in 93 modules.

**Not yet:** nobody has played Fyrstationen aloud. The voice loop and the server still load scenario files, so it is played with `galdr play`. The personas never spend Heroic Inspiration. A creature cannot be immune to a condition, as both machines are in the SRD.

---

## 2026-12-23: What a player decides in advance

**Why:** opponents struck at whoever left a melee, and player characters could not. Asking a player in the middle of somebody else's turn would stop the fight every time an opponent moved.

**Change:** a player says in their own turn what their character does if someone leaves: "Om han sticker slår jag honom." The engine answers "Okej. Om snokaren ger sig av slår du till med båtshaken." The turn goes on as if nothing was said. When the opponent leaves, the blow is struck before it is gone, and it takes the character's reaction. Nobody is asked anything then.

- The order is about one opponent or about whoever leaves, and a character has one at a time. It stands until there is another, or the fight ends.
- "Jag slår honom, och om han går slår jag igen" is a blow and an order. The order is taken first, since the blow can end the turn.
- "Om han hostar slår jag honom" is refused, with a word on what can be decided. The blow is not struck now.
- What cannot be done when the moment comes costs nothing: the character is down, blinded, in another zone or has no reaction left.
- The moment, what it costs and which actions can be ordered are data in the ruleset (`orders` in `actions.yaml`, the effect `moment` in a rule). A game changes them in its `rules.yaml`, adds a moment of its own or leaves them out. The option `pc_reactions: off` turns them off.

**Checks:** a man in the harbour of `fixture_ship` now runs for the deck when he has been hit, and a kept playthrough has Hanna order a blow and strike him as he goes. The random player of `galdr prove` gives an order one time in five when it can. 42 lines in Swedish and English are in the tests, those that must not be taken for an order among them.

**Not yet:** there is one moment, somebody leaving. A condition with the verb first, "går han så slår jag honom", is read as a blow now. No order has been given aloud.

---

## 2026-12-23: Dice on the table

**Why:** some groups want to roll for themselves. The engine drew every die, so a real one on the table counted for nothing.

**Change:** `announcer.physical_dice` in `game.yaml` lists the kinds of check the players roll. When such a roll has been let go the announcer asks: "Hanna, slå en tjugosidig." Hanna says "fjorton", hears it repeated, and the turn goes on. With advantage or disadvantage the announcer asks for two dice and the one that counts. The engine still rolls damage, the turn order and everything for those nobody plays.

- A number that is not on the die is asked for again, and so is a line with something else in it than a number. Only words the language package lists may stand beside the number, since a face heard wrong cannot be taken back once the outcome is said.
- Silence never rolls the die. "Slå du" has the engine roll it.
- Once the die has been asked for, "vänta" stops nothing and inspiration cannot be spent. A number said before the question only lets the roll go, since the player does not know yet whether to roll one die or two.
- The journal keeps each face and that a player declared it (`source: declared`), and a replay comes to the same evening. `galdr validate` warns about a check of a listed kind that no action leads to, since the engine rolls that one.
- In a playthrough, `dice` holds what the players say when they are asked.

**Checks:** 76 new tests. One plays a copy of `fixture_ship` where the players roll their own attacks. The game itself keeps the engine's dice, or every playthrough of it would have to say each number.

**Not yet:** only `galdr play` can ask for a die until the voice loop plays packages. Damage, contests and group checks stay with the engine. No die has been read aloud to a microphone, so how often a number is heard wrong is not known.

---

## 2026-12-23: Rest and levels

**Why:** hit points only went down. A game could heal by hand with `heal`, and `party.yaml: level` was the level for good.

**Change:** `srd521` has a short and a long rest, which a scene calls as it calls any rule of the ruleset. A short rest spends hit dice, a long rest gives all hit points and hit dice back and wakes whoever was at 0. The effect `level_up` raises the whole party, one level or up to the one it names. `progression.yaml` in the ruleset holds the proficiency bonus of each level and how many hit points a level adds.

- The hit dice are a number like the ones a game can add in its `rules.yaml`, so a ruleset can have such numbers too. The engine knows no hit dice, only a number that lasts between scenes.
- A rule can be marked `outside_encounters`, and a clock or an action in an encounter that calls it stops validation. Otherwise a game could let a round heal everyone.
- `galdr validate` warns when a scene gives a level each time somebody enters it.
- `galdr prove` tells two states apart by the hit dice left and the level, as long as a rest or a level is ahead.
- In `fixture_ship` the group can rest on the quay and is at level 2 when the ship leaves it.

**Checks:** 33 new tests and four cases for the ruleset. The seeded fights of `fixture_ship` give the same result as before, and so do 160 seeded evenings of CALLOUSED from its scenario file.

**Not yet:** a player cannot choose how many hit dice to spend, a level brings no new abilities, and charges on a device do not come back with a rest.

---

## 2026-12-23: How a fight is told

**Why:** one turn in a fight can hold the player's blow and four opponents' turns, and the narrator told all of it in one reply after the announcer had said it all. A slow or local model cannot keep up with a reply to every turn.

**Change:** `narration` in `game.yaml` sets how a fight is told. With `combat: hybrid` the narrator answers what the player did before the announcer goes on to the opponents, and then tells what they did in a second reply. With `npc_narration: written` the second part is said in lines the author wrote on the stat blocks, and with `combat: written` the first part too. `limits.combat_words` caps a reply in a fight. A runtime profile can ask for written lines, and `local` does. A game without `narration` is told as before, CALLOUSED among them.

- The first request is given the session as it was before the opponents acted. With the state from the end of the turn it would have told the narrator that somebody was unconscious before the announcer had said so.
- The guard against a false hit reads the two parts apart, so a miss by the player is not hidden by an opponent's hit.
- How a turn is told is fixed when it begins. The budget guard can switch profiles while a roll waits, and the lines already heard are dropped by number.
- Several lines for one outcome are taken in turn and no die is drawn for them, so the same seed gives the same fight however it is told.
- What a player's standing order did among the opponents' turns is told by the narrator also when the rest of that part is written.

**Checks:** 42 new tests. 40 seeded fights in `fixture_ship` over 114 player turns made 114 model calls as before, 204 with `hybrid`, 114 with written lines for the opponents and 8 with written lines for everything.

**Not yet:** the second request is made only when the announcer has said the opponents' part, so the first reply comes sooner and the whole turn takes longer. No real model has been tried with it.

---

## 2026-12-23: A voice for each speaker

**Why:** a turn told the client the name of whoever spoke and nothing about the voice, so the voice loop read every line in the voice of the scene. The announcer and the cast would have sounded alike, and a Swedish game would have been read by an English narrator.

**Change:** each segment carries the voice it is spoken in. A package binds a voice to its name at each speech provider in `voices.yaml`, and Azure and ElevenLabs ask for that name. `build_services` takes the language of what is spoken, as it did for what is heard. `galdr validate --profile eu` stops a voice without a name at the profile's speech provider, and at the one its budget guard would switch to.

- There were two models of a voice, one in the engine and one in the services, and the server's way of speaking dropped tempo, pitch and reverb on the way between them. There is one now, so the browser client hears a scene at its own tempo.
- Azure is asked for a pitch only in a voice with a binding. CALLOUSED is played from its scenario file, where some scenes have a pitch that nothing has used, and the voice loop sounds as before.
- The unused voice-activated interruption is gone from both speech services, with `vad.py`. Decision 30 replaces it with a button.

**Checks:** 11 new tests. The request to Azure for a scenario's line is compared letter by letter with the one from before.

**Not yet:** the voice loop still plays scenario files only. ElevenLabs gets no tempo or emotion.

---

## 2026-12-23: Packages are played by voice

**Why:** the voice loop took scenario files and one player. A package has a roll that waits for its player, lines said meanwhile, several seats and voices of its own, and only the text runner knew what to do with them.

**Change:** `python app/voice_play.py --game packages/games/fyrstationen --profile eu` plays a package. The order of an evening's turns now lives in `galdr/runtime/evening.py`, which the text runner and the voice loop share.

- While a roll waits, the loop listens for the game's `window_ms` and lets the roll go when nobody speaks. Waiting for a player's own die, or for a yes the game insists on, it listens without a limit.
- The game's language package says which language is listened for and spoken. A scenario file in English is still heard as `en-US` and spoken as `en-GB`.
- With several player characters and one microphone the loop asks who spoke, in the new line `engine_lines.which_speaker`. If the answer names nobody it asks once more, and then lets the line go.
- A package decides in its `turn_policy` when the group is asked what it does. The loop asks before each turn only in a scenario file.
- A voice without a name at the profile's speech provider stops the game before it starts. CALLOUSED's package has no such names yet, so on Azure its prologue is still the scenario file's.
- `--scenario` is now also called `--game`. A package's own budget ceiling counts here too.

**Checks:** 14 new tests with a scripted microphone and a synthesizer that keeps what it says. The ship is played from the first line to the last with one, three and four players, and the voice loop and the text runner are given the same lines and draw the same dice. Nothing has been spoken aloud: no real speech service has played a package.

**Not yet:** a package is not saved when it is played by voice. A button for each player comes next, so that nobody is asked who spoke. How well Azure keeps to a wait of 1.2 seconds has not been tried.

---

## 2026-12-23: A group's evening is saved and goes on

**Why:** a package played by voice was not saved. An evening that broke off was gone, and a group could not keep its characters from one game to the next.

**Change:** the voice loop saves a package after every turn in `app/saves/groups/<group>.json`. `--group` names the group, and `galdr play --group` plays on from the same file.

- The next evening the loop asks whether to go on. After a yes it says the scene's opening again, as the session makes it now. In an encounter it also says how the player characters are and whose turn it is.
- Silence or an unclear answer is asked about once more and then counts as a yes, so that nobody loses an evening by not being heard. A scenario file still takes anything but a yes as a no.
- Saving after every turn also means that nothing said can be taken back by starting the program again.
- The characters follow the group between packages. When a package is begun anew they come back as they first came to it, and the earlier file is kept beside the new one.
- A save that cannot be read is moved aside when the group chooses a new game. A file that cannot be written is logged as an error, and the evening goes on.
- "Avsluta" now ends the evening also when the loop has asked who spoke. The new line `engine_lines.quit` says that the game is saved.

**Checks:** 13 new tests. An evening on the ship is divided at three places, one of them in the middle of a fight. Each divided evening draws the same dice as the unbroken one and leaves the same save, apart from ids and times.

**Not yet:** the narrator's history is not saved, so the model starts the next evening from the scene and the state alone. The server does not save packages, since it does not play them.

---

## 2026-12-23: A button for each player

**Why:** with one microphone and several players the loop had to ask who spoke, and nobody could say anything until the narrator was done.

**Change:** `python app/voice_play.py --game <package> --buttons` gives each player a button: a key, a pedal or a USB button that sends one.

- The evening begins with a roll call. Each player presses and says whom they play, and the last one only presses. The buttons are given out again every evening and are not saved.
- A press opens the microphone for that player, and silence closes it. The loop no longer asks who spoke.
- A press while the narrator speaks stops the speech within about 50 ms of audio, stops the synthesis and opens the microphone. What the announcer says is always said in full. What the narrator would have said after it is dropped, and the model is not asked for it.
- A press while a roll waits holds the roll until the player's line is read. A press without a word lets the roll go.
- An opening that was cut short still counts as read. "Repetera" says all of it.
- With one player every key works, also in a scenario file.
- The new lines are `engine_lines.roll_call_button`, `roll_call_last` and `roll_call_bound`. The engine hears of a cut through the exception `Interrupted`, which a client's sink raises.

**Checks:** 15 new tests with scripted players. The ship is played to its end with three and with four of them. One test cuts ten seconds of audio and sees the speaker go quiet before the microphone opens. No real button, microphone or speech service has been used.

**Not yet:** the keyboard says when a key goes down and not when it is let go, so silence closes the microphone in every case. Whether 1.2 seconds is long enough to decide and press has to be tried at a table. No sound tells the players that the microphone is open.

---

## 2026-12-23: Written lines are spoken once and kept, and a voice can wait

**Why:** an opening and the announcer's lines are the same words every evening, and each evening paid for them and waited for them again. In the May logs about 60 % of the spoken characters were written lines.

**Change:**

- The voice loop keeps the audio of written lines in `app/speech` (`galdr/runtime/speech_cache.py`). A line is synthesised the first time it is said and read from disk after that. The file is named after everything that decides how the line sounds, which each synthesizer lists itself: the text, the voice, its settings, the model and the audio format.
- Nothing the narrator model writes is kept, nor a line that inserts a player's words. A line that failed or was cut short is made again the next time.
- `audio.keep_written_lines` in the runtime profile turns it on. It is on in every profile that speaks through Azure. An hour of speech takes about 170 MB, and the folder can be emptied at any time.
- A turn's `tts_characters` no longer counts what was read from disk, nor what nobody heard because of a press, so the evening's cost is what the provider charges for.
- `min_delay_ms` on a voice in `voices.yaml` now works: in a turn that answers a player, the voice is heard at the earliest that long after the line. An answer that took longer is not held back. The journal writes the holding as `timing.held_ms`, apart from the latency.
- Azure's stream raises `SynthesisError` when a synthesis fails. The voice loop logs it, plays what came and goes on, as before.

**Checks:** 14 new tests, most of them with a synthesizer that makes audio without a speech service. The ship is played twice, and the second evening asks the synthesizer only for what the narrator writes. No line has been made by Azure or ElevenLabs through the cache.

**Not yet:** a line that a speech service has read badly is kept too. The log names its file (`[TTS KEPT]`), and the line is made anew when that file is deleted.

---

## 2026-12-23: The recognizer knows what the game is about

**Why:** a speech recognizer guesses at names it has never heard, and it ends a line at the first pause, also in the middle of a speech.

**Change:**

- Before every line the voice loop tells the recognizer what may well be said: the player characters, the cast members present, the rooms, the items, in a fight everyone in it and its zones, and the phrases the engine answers by itself ("vänta", "med inspiration", "en gång till"). The engine makes the list (`engine.expects`), and Azure gets it as a phrase list. The ship gives 77 names and phrases. A scenario file is heard as before.
- `speech.recognition.silence_ms` in the runtime profile sets the silence that ends a line, and `free_line_silence_ms` the longer one for a line a scene takes as it is (`match: any`). The Azure profiles set the second to 2 seconds and leave the first to Azure.
- The warm-up opened no connection, it only made the synthesizers. It now opens both.

**Checks:** 8 new tests, with a stand-in for Azure's recognizer that keeps the phrases and the silences it was given.

**Not yet:** whether the phrase list helps in Swedish, whether 2 seconds suits a speech, and what the open connection saves on the first line all need a real call to Azure. The latency is counted from when the recognizer hands over the line, not from the last word said.

---

## 2026-12-23: The game's sounds are heard among the lines

**Why:** the engine has noted since step 9 where the die and the ship's bell belong in a turn, and no client played them.

**Change:**

- The audio is a file in the package, `sounds/<name>.wav`, named after the sound in `voices.yaml: system.cues`. `galdr validate` stops at a file that belongs to no sound, is empty or is not 16-bit PCM. The files are not part of the package's hash.
- The engine tells a sink that plays sounds when the telling comes to one, and the voice loop begins it at once (`galdr.runtime.sounds`). The narrator is asked and the next line is synthesised meanwhile, and the next line waits until the sound has ended.
- A press on a button stops the sound, and those that would have followed are left out. Nobody is listened to over a sound.
- A sound without a file is printed with what it should sound like, so an evening on the console shows where the sounds stand.

**Checks:** 11 new tests, one of them against the order the turns themselves say.

**Not yet:** no game ships a sound file. Nothing tells the players that the microphone is open. The browser client plays no sounds.

---

## 2026-12-23: What has been decided is saved before it is told

**Why:** a review of the voice loop found seven ways in which a group's save could lose something or stop the evening. In the worst one a player who heard a roll fail could close the program and have it back.

**Change:**

- A turn is saved when it has been decided, before its first line is said, and again when it has been told.
- A roll that can no longer be stopped is saved with the turn that asked for it. The next evening the engine asks for the same roll, and what was already told stands.
- A group that quits at the roll call has not begun, so nothing is saved, and an earlier save is left as it was.
- A save that cannot be read during the evening is logged, and the evening goes on. The next turn tries again.
- A package that is begun anew gives its characters back as they first came to it. A fight that waits in another package now keeps the wounds it was left with.
- A save from an earlier version with the same major number gets the start value of every counter and flag the game has gained since then.
- A character in the save that cannot be read is asked about like any other broken save, and the file is set aside on a yes.

**Checks:** 12 new tests, in `test_evening_saves.py`.

**Not yet:** what others said while a roll waited is forgotten when the program is closed before the roll. The scenario file saves at its checkpoints, as before.

---

## 2026-12-23: The evening goes on when speech fails, and every press is answered

**Why:** the same review found that an error from a speech service, the speaker or the microphone ended the evening with a traceback, that a lost connection counted as silence and let a waiting roll go, and that presses by two players could silence lines nobody had heard.

**Change, when something fails:**

- A line that cannot be made or played is logged and left out. One piece of a reply that fails no longer costs the rest of it.
- A recognizer that fails is asked again a second later, with the same time to answer in, and a waiting roll goes on waiting.
- In a run with `--lines-from` the budget guard's switch no longer opens the microphone. The journal's lines are heard to their end.
- An ElevenLabs format that is not PCM is refused when the profile is read. It would have been played as noise.
- A line that was cut short as its synthesis began could be heard at the start of the next one, and be kept on disk that way. Azure is now asked before anything can stop it.

**Change, with buttons:**

- When a second player presses while the first one is listened to, the roll waits for both.
- A press that is left over from a question, from another turn or from before the game began no longer silences what comes after it.
- A press stops a sound that ends a turn. A sound before an announcer's line is heard to its end, as the line is.
- On Linux and macOS two keys pressed at once are both read, and a function key is one key.

**Change, in what is written down:**

- "Upprepa" had the narrator's words made as a written line and kept on disk. They no longer are.
- The log holds how many characters were said and heard, and not the words. The turn journal is where they can be read.
- `tts_characters` counts what was sent to the synthesizer, with the markup Azure bills. A reply that was cut short counted in full before.

**Checks:** 28 new tests, in `test_speech_failures.py`; all but three of them fail on the code before. The stand-in for Azure's synthesizer stops only what it has been asked for, as the SDK does.

**Not yet:** nothing tells the players that nobody can be heard. The loop does not look for a new speaker when the one it had is gone.

---

## 2026-12-23: A fight in written lines leaves nothing out and says nothing twice

**Why:** the review also went through how fights are told. With `combat: written` an action such as putting out a lantern, or passing, was carried out without a word. The blow that ended a fight in another scene was said by the announcer and then told again by the narrator.

**Change, with `combat: written`:**

- The announcer names an action that no other line came of, before anybody else acts.
- When the fight ends in another scene, the narrator is asked for the arrival there. A scene with an opening has only its opening.
- Several lines for one outcome are counted through the encounter. Two players who hurt the same guard in one round no longer hear the same line.

**Change, with `combat: hybrid`:** a check in an encounter's own action is answered before the opponents act, also when it failed and nothing came of it. The forty fights in the guide's comparison still make 204 model calls: nobody takes such an action in them.

**Change in the documents:** the package reference named line keys that `galdr validate` refuses, and the guide left out two places where `listen_line` is said.

**Checks:** 12 new tests, in `test_fight_narration.py`. The six that cover what was wrong fail on the code before, and the other six hold what was right.

---

## 2026-12-23: The server plays packages for several groups, and the browser client is new

**Why:** the server loaded scenario files only, synthesized every turn whether anyone listened or not, and sent recorded speech to the language model's client. The browser client was written for an earlier game, in Swedish and with that game's name in it. Sessions were never cleared, and anyone who could reach the port could spend money.

**Change:**

- Each session has an engine, a budget and a save of its own (`app/galdr/api/tables.py`). REST and WebSocket lead to the same turn as the text runner, with the same quit phrases, empty lines and question about who spoke. Several phones can sit at one table and are told of every turn.
- A group names itself, and its evening is saved at every turn as in `galdr play --group`. A group that comes back is asked whether to go on. If it opens its evening on another phone, the first connection is closed, so no save has two writers.
- Speech is synthesized when a client asks for a line. It is sent as a WAV file at the synthesizer's own rate and kept for the next phone that asks. Recorded speech goes to the profile's recognizer.
- `MAX_CONCURRENT_SESSIONS` is a limit now, and `SESSION_IDLE_MINUTES` closes sessions that nobody plays.
- Without `ACCESS_TOKEN` the server answers its own computer alone. With one, every request needs it.
- A group can bring its own keys for the evening to a server without any, on a profile with `residency: eu`. They stay in memory. A log record that would hold one gets `[key]` in its place.
- The browser client has no words of its own. The title and the language come from the game and the rest from the language package (`client`). It has buttons for the scene's actions, for a roll that waits and for who spoke, reads aloud when asked, and has a button to hold while speaking. The story is a live region for screen readers.
- `process_input`, `process_input_stream` and `enter_node`, which synthesized a whole turn in one block for the old server, are gone from the engine, and so is the OpenAI client's transcription. Every caller sends its input to `process_turn`.
- A scenario file's description is no longer sent to clients. In CALLOUSED it retells the whole prologue.

**Checks:** 63 tests in `test_tables.py`. One plays twelve lines through the text runner, REST and WebSocket and compares the result of every turn. Another plays an evening on invented keys and looks for them in the save, the answers and the log. The client was tried in a browser at phone and desktop width, in the light and the dark theme, with stand-ins for the voice, the recognizer and the microphone.

**Not yet:** nothing has been tried against Azure or on a real phone. A browser gives a page the microphone only on `localhost` or over `https`. The page does not play the game's own sounds. Speech asked for after the evening's last turn is not counted in its cost. All groups share one token.

---

## 2026-12-23: Several phones share a table, and nobody is thrown out

**Why:** a group that opened its evening on a second phone closed the first one's connection, and the two could throw each other out in turn. A review of the new server also found speech that was cut short, costs that were not counted and questions that hid what had happened.

**Change in the server:**

- Whoever types the name of a group that is playing comes to its table. The name is the same in small and capital letters. A group on its own keys is joined with the page's link, or with the name and the same keys.
- Replies are numbered. A phone that has been away gets the replies it missed. One that does not take a reply within five seconds is disconnected, so that it comes back and asks.
- A line said while a roll waited, by nobody the game knows, no longer hides how the roll went: the roll is told first, and then the question who spoke.
- A recording is recognized to its end. The recognizer stopped at the first pause, and half the line was played. It also gets the phrases the engine expects, as in the voice loop.
- Each group has a synthesizer of its own. A line a player says no longer waits for the speech that player's phone asked for. Lines get the reverb the voice loop gives them.
- A package with a voice that has no name at the speech provider is not read aloud. Before, such a voice was read by the provider's default narrator.
- The seconds a recognizer listens are counted in the evening's cost. A group that stops and comes back within twelve hours keeps its cost, and the fallback profile if the budget guard has switched.
- The page's files are served by name and with a content security policy. A group's keys are gone five minutes after its evening has ended.

**Change on the page:** it shows the line it asks about, keeps the question until somebody has answered, and forgets typed keys as soon as the evening is open. A link to another table works in a page that is already open.

**Checks:** the tests of the server now play several clients at the same moment, switch the budget guard, and hang up in the middle of a turn. `test_page.py` runs the browser client in Node against the server: an evening on two screens where one loses its connection, reading aloud, the access token and a group's own keys. It is skipped where Node is missing. 37 faults were put into the server and the page, one at a time. The tests fail for 36 of them. The last one shows only when a reply arrives in the moment between connecting and catching up.

**Not yet:** nothing has been tried against Azure or on a real phone.

---

## 2026-12-23: A group can play when one of them cannot come

**Why:** a game for four could only be played by four. An evening with friends falls when one of them is ill, and the game's `players: {min: 3, max: 4}` meant nothing.

**Change:**

- `--away NAME` in the text runner and the voice loop, and a box on the server's page, say whose player is away this evening. The announcer tells the group that the character is along without a player.
- In an encounter the character acts by a tactics table of its own, `tactics` in `party.yaml`, with the menu its player would have had. It is never waited for, its rolls do not wait either, and a check it makes there is made with its own numbers.
- Nobody can speak for the character. With one player left every line is that player's, and nobody is asked who spoke.
- A fight or a roll that was saved while it waited for somebody who is now away goes on when the group comes back. A turn that stopped at a die is finished with those who were there when it began, so what the table has heard of it stands.
- `galdr prove --away NAME` proves such an evening, `away` on a fight in `proofs.yaml` plays it many times without a player, and a playthrough with fewer seats than characters leaves the rest without one, if they have a table. `galdr validate` warns of a character who has no table.

**Checks:** 55 tests in `test_away.py`, and the page's boxes in `test_page.py`. A game where everybody is present plays as before, and so does CALLOUSED, which has one player character.

**Not yet:** outside the fights nobody plays the character. A player who has to leave in the middle of an evening is away only from the next start.

---

### Swedish sentences the language guard took for another language

**The fault:** the guard stops a sentence of eight words or more that holds almost none of the language's common words. The Swedish list was so short that ordinary sentences fell outside it, such as "Därför måste lårarna vara tomma innan båten kommer." The players then heard the fallback line instead of the narrator.

**Change:** the Swedish pack lists 136 common words instead of 39. None of the new ones is a common English word.

**Measured** on sentences of eight words or more: of 4,025 in the Swedish game documents 51 were stopped before and 6 now. Of 1,289 English ones in the repository's documents 1,222 were stopped before and 1,218 now.

---

## 2026-12-24: A Swedish player can tell a character to stop

**The fault:** "Sluta" alone ended the evening in every Swedish game. It is also what players say to a character who is doing something they want stopped, and then the program closed in the middle of the scene.

**Change:** the Swedish pack's quit phrases are now "avsluta", "avsluta spelet", "vi avslutar", "vi avslutar för i kväll" and "vi slutar för i kväll". Five more questions read out what the group can do: "vad ska vi göra", "vad ska jag göra", "vad gör vi nu", "vad finns det att göra" and "vad har vi för val".

**Not changed:** the British pack has the same word, "stop", among its quit phrases. CALLOUSED is played with that pack.

---

## 2026-12-24: A quit word counts after a name too

**The fault:** in a game with several player characters every typed line starts with a name. "Tora: avsluta" was read as something Tora said in the story, and the game went on. The server did the same with such a line when the client sent no seat. In answer to the question about a saved evening, the line only got the question again.

**Change:** `galdr play` and the server look for the quit phrase in what comes after the name. A line that the client sends with a seat is read as before.

---

## 2026-12-25: The narrator is told how to mark who is speaking

**The fault:** the games were played through on Claude, with Sonnet 5.5 as the narrator and Haiku 5.5 as the reader of intents. In the Swedish game the narrator wrote out who was speaking in 117 of 181 answers, "Berättaren: Graça: Nej.", and all of it would have been read aloud in the narrator's voice. The history showed the lines with names, the prompt listed tags without saying what they were for, and the line in the language packages that explains them, `prompt.output_format`, was never sent. Three more faults came from how a turn was put to the model. A cast member's written answer stood in the history before the line it answered, so the model let the same person answer again. An outcome that led to a new scene was told with that scene's cast, who spoke before the players had come there. And the word cap stood far from the end of the prompt: it cut 97 of the 181 answers.

**Change:** `direction.version: 2` in `game.yaml`. Every passage and every line in the history begins with a speaker's tag, what the turn has already said is given after the player's line, an outcome before a written opening is told in the scene it happened in, and the word cap stands last. In three evenings with 82 answers no name was written out and the cap cut five. `one_voice: true` is for a game where the narrator tells what everybody says: only the narrator has a tag. Without `version: 2` the prompt is what it was.

**Playing freely:** seven tables then played without a script, 50 to 70 lines each. In a fight the narrator answered the question of whether the robot had a stop button with a red one under a flap. The game has no such button, so the player pressed it for eight turns while the narrator said that nothing was settled yet. With `version: 2` the narrator is therefore told never to make up what the players could use, and a line that is none of the game's actions no longer gets the rule against telling a success or a failure. It gets what can be done in the scene, the instruction to say what stands in the way, and in a fight whose turn it still is.

---

## 2026-12-25: The table can answer for the group, and ask what there is to do

**The fault:** three tables played again with the new briefing. A player said that the group should go out and fasten the lines, and the engine asked "Gå ut och fäst linorna, stämmer det?". The next player to speak said yes, and so did the one after. Each was asked again, because only the one who took the action could confirm it and saying the action again counted as taking it anew. The table spent four turns on one door. Two tables also asked what they could do, in sentences longer than the phrases in the language package, and the narrator answered with a description instead of the choices.

**Change:** anyone at the table can say yes to an action with `by: party`, and taking a read-back action again is a yes. A no still counts only from the one who was asked. A question that holds a menu phrase followed by a word such as "här" or "härifrån" gets the menu when it takes no action and names nobody present. The words are in the language packages as `meta.menu_after`. The rule for a line that is none of the game's actions now says that everybody stays where they are, since the narrator had walked a player to a room the game did not move them to.

---

## 2026-12-25: What the narrator remembers of a turn

**The fault:** ten free evenings were read line by line against the requests that produced them. A line that the engine had refused stood in the history without the refusal, so the next answer told it as done. Earlier lines had no names, and a table of four became one voice. "The latest eight turns" were eight single lines, often two turns. Everything in the state was given as news in every request, and the hum in the floor came back in nearly every answer. When a trigger moved the group to the next scene the player's line got no answer at all. In the Swedish game every line was marked as said to Ruth on the radio, also when one player asked another. And a sentence that a guard stopped became "Förlåt, jag tappade tråden." in the middle of a good answer; one of the stopped sentences was ordinary Swedish and three were ordinary English.

**Change:** a stopped sentence is left out, and the fallback line is said only when nothing of the answer is left. This holds for every game. The language check knows more small words in both languages. With `direction.version: 2` the history counts whole turns, has the players' names and holds what the engine answered; the state says what is new and what is already known; a line is answered before a trigger moves the group on; the answer after a written line has 25 words at most; and a line that calls on another player is said to nobody else. The narrator is told never to speak of itself or of what it has been told, and never to take back what has been read out.

**The intent model** is told that a line often holds a remark, a question and something the player does, and to choose the first thing the player does.

---

## 2026-12-25: A turn in a fight that does not get stuck

**The fault:** in four free evenings of the Swedish game the fight took more than forty of the 70 or so lines, and three of the evenings ended in it. The robot stood a zone away, twelve blows were answered with "du når inte dit härifrån", and nobody said where to go. "Jag är klar" did not end a turn. "Jag väntar tills den svänger bort, och då dyker jag in" did, because of the word "väntar". The intent model was given the names of the actions and none of their written lines, and named the right one under the floor again and again. "Akta dig!" from another player got "Vänta, nu är det Malte som står på tur." And "Nja, en lina i mig, så jag inte flyger iväg" was heard as a no because it holds the word "inte".

**Change:** a refusal says where to go first, when there is a zone that helps. An encounter can set `patience`: the player hears what they can do after so many lines that led nowhere, and after so many more the turn goes on. Several ways of saying that one is done now give up the turn, and a wait for something is read by what comes after it. The intent model gets up to four of each action's lines and who stands where. What the others say to each other in someone's turn is heard and not answered. A second half that the player had no time for is mentioned before the next one is called, by name, and only when it was something else. A line the clock has written is said before what it leads to.

**A no** is heard in how an answer begins, outside fights as well, and what follows it is read as a line of its own. The seeded CALLOUSED evenings are unchanged.

---

## 2026-12-25: A line the model is half sure of

**The measurement:** the intent model names an action and says how sure it is, and everything under 0.85 was thrown away. The two games' own test lines, 178 of them, were read again with other limits. At 0.80 the English game went from 50 to 55 right of 56, with one line taken for the wrong action, and the Swedish one from 116 to 117 of 122. Below 0.80 nothing was won. In a fight it is different. Of 42 fight lines that reached the model, it was sure of nine and right about eight. Twelve more lay between 0.60 and 0.85, seven of them right and five wrong: too many to throw away, and too uncertain to spend a turn on. Asking the model in other words, or letting it think first, changed little.

**Change:** `min_confidence` is 0.80 in the Claude profiles. A new field, `roles.intent.fight_confidence`, holds the limits in an encounter: from `take` a match is played, from `ask` up to that the game asks "Slå Ek med värjan, stämmer det?", and the player's yes runs it. The same thing said again is a yes too, and anything else is read as a line of its own. What the line said after that is played once the first half has been.

**The narrator** gets three changes in a game with `direction.version: 2`. A line that is none of the game's actions could make it take back what it had told. A player who remembered Lo saying that the walls were getting cold heard that Lo never had, and one who had crawled most of the way to the next vent heard that they hadn't moved. It now says no only to a result the player claims. The list of what can be done is no longer read out as a menu. And when a written line has told how a roll went, the result is left out of the request.

**The budget guard** counts an evening's first minutes as at least 30, instead of 15. Three simulated evenings, which go faster than people speak, had been switched to the cheaper narrator within the first quarter of an hour, when each had cost 4.3 kronor.

---

## 2026-12-25: Walking between rooms, and a line that names its action

**The fault:** in four new evenings of the Swedish game 65 lines named a room while the group stood in one, and five of them moved it. "Vi drar till ryggen" held none of the phrases for going. "Vad var det? Vi går till masten" was stopped by the question in front of it. The narrator, who did not know the ways out, then said that there was no way to a room next door. The rooms were in no menu and the intent model never heard of them. In a fight a name in a line could make a possible blow impossible: "Håll i dig, Viggo! Jag skjuter en bult rakt i ryggen på den" got "Det går inte just nu."

**Change:** a line about going is read one sentence at a time, the language packages have many more ways to say it, and the first room after the words for going is the one. The rooms near stand last among the choices, for a player who asks, for buttons and for the intent model. Who wants to go somewhere that is not near hears where they can go, and it is no turn. With `direction.version: 2` the narrator is told which rooms the group can walk to. "Vad kan vi göra?" is answered before any model is asked. It got the likest action before.

**In a fight** a line that the words find nothing possible in is read by the intent model before it is refused. The encounter's own actions are said first when somebody asks what they can do. "Resten hann du inte med" comes right after the player's own blow. It used to come after the robot's turn and sounded as if it was about the robot.

**A line that names its action:** some lines the intent model says none to hold an example word for word among other sentences. In twenty free evenings that was 23 of 586, and read one by one they all meant what the example said. Such a sentence now takes its action when the model has found nothing sure. Many of the examples had been written from those same evenings, so the figure is no measure of how often it helps in a new one.

**The narrator** is told never to answer for a player, never to tell something on the list of choices as done, and to say a thing again in the same words when somebody asks to hear it again. In the English game it had let a player pick up a card that the engine still had on the table. When a written line has told what happened, "det sker" is left out of the request as well.

---

## 2026-12-25: A no that was taken for a yes

**The fault:** seven new evenings with a real model were read line by line, four in Swedish and three in English. The engine asked "Gå hem till bogseraren för i dag, stämmer det?" and another player answered "Nej nej, inte för i dag! Vi ska bara hämta kraftcellen och sen direkt tillbaka hit". The question stayed with the one who had been asked, the rest of the line named the same action again, and the group went home. A player who said no themselves and then something close to what had been asked could get the same yes.

**Change:** what the whole party does can be refused by anyone at the table. What comes after a no is played as a line of its own and is never a yes to the question before it. The same action said again counts as a yes only in a line without a negation: "Nej, vi går inte ut på skrovet" names it and refuses it. For what one player does, another player's no still leaves the question with the one who acts.

**In a fight** a sentence before the blow could make it impossible by naming a friend. "Skönt, Tora är vaken! … Jag drämmer till honom med rörtången igen" got "Det går inte just nu", since Tora cannot be hit. A sentence that only tells of somebody the action cannot be aimed at is now left out of it. One where the speaker does something, such as "Jag siktar på Tora. Jag slår", still belongs to the blow.

**The narrator** had a bolt cutter slide out of a man's hand to the floor, and he attacked with it later in the same turn. In a fight it is now told that nobody drops what they hold unless the game says so. A quotation the model leaves open at the end of an answer is closed before it goes into the history.

---

## 2026-12-25: A yes from anyone, and answers that end where they should

**The fault:** seven more evenings with a real model were read line by line, four in Swedish and three in English. The engine asked "Larma registret, stämmer det?" and got five yeses in a row from three players. Each of them came from another player than the one just asked, so each was read as a new wish to raise the alarm and got the question back. The table gave up. A player who had said yes and then asked something got the question again too, and one who answered "Nej, inte allihop, Malte och Nadja går ut" heard "Gå ut på skrovet allihop, stämmer det?" once more.

**Change:** another player who takes the action with a yes in the line has answered the question, and does it themself. A bare "ja" from somebody else still leaves it with the one who was asked. What is asked after the sentence with the yes takes nothing back. When the rest of a line that said no is read as the very action it stopped, the action is let go.

**Cut answers:** 43 of 386 answers lost their last sentence to the word cap, 33 of them for less than a tenth too many words. It was often the sentence that answered the player, such as the one that said where the door was. The last sentence may now take the answer up to a quarter over the cap. The narrator is still asked for the same number of words.

**Said twice:** a cast member's written line and then the same line from the model. A sentence that repeats what has been said in the turn is left out, and nothing is said in its place. A model that began its answer with a remark about its instructions had it read out in the narrator's voice. Such words before the narrator's first tag are left out.

**The narrator**, in a game with `direction.version: 2`, is told that a line in a fight which is no action hits and moves nobody. It had let a boat hook catch a woman's knee from another part of the room. When the group comes back to a room, the narrator gets what the player said and is asked for what can be seen and heard there. It had read out the list of what the players knew. It is told not to say who a line was meant for. "Är det min tur än?" is now answered.

---

## 2026-12-25: CALLOUSED's prologue after nine evenings with Claude

**The faults:** three model players with a manner each, one curious, one reckless and one vague, played the prologue against Claude in three rounds, and every answer was read. The narrator let Lo talk as if Lo had stayed at home, gave Lo a rope, took back that fifty thousand years had passed, made up text for the screen, and brought up the hum in nearly every answer. One player told Lo about the sleepers while still up on the glass, and then heard from Lo that nothing had been said. In the last scene the whole village turned out to have heard a hum for years.

**Change:** the scenes' directions and the state's narrator texts say where things are and what is true: who is where, that the card lies on the console until it is taken, that the corridor is clean, what has happened and in which room. The game asks for `direction.version: 2` and one voice, and the word cap is 40. There are 136 new examples, most of them things the players said, and `tests/intents.yaml` holds 89 lines. Telling Lo up on the glass counts, during the climb and on the way across. Lo waits for six turns before going home where it was four. When the kid has asked who the sleepers are, the last scene stays for up to three more turns, since it used to end in the middle of the answer. No written line has changed, and four labels are clearer.

**The figures:** in the first round 116 of 176 lines took no action, and one player had not come to the end in 75 lines. In the second it was 53 of 124 and in the third 68 of 147, and all six evenings reached the end, in 33 to 53 lines. It is one evening of each kind in each round, so the figures show a direction and no more. The faults found in the third round are fixed too. The vague player then played one more evening, with Sonnet reading the lines as well as narrating, and 9 of 36 lines took no action. Asked about the same 36 lines, Haiku, which reads them in the `claude` profile, was sure enough of an action for 21, which leaves 15 without one. That is the share of the third round, so the better figure is the reader's and not the game's.

**The recorded walks** in `app/tests/golden/calloused` are written again. Twelve walks take every action, the two new ones among them, and see both outcomes of every check.

---

## 2026-12-25: Whom a blow is for, and who does it inside the verb

**The faults:** five, found in one evening of a Swedish game where a model played the players. Four were in the grammar that reads a line in a fight before any model is asked.

- "Then I take the hammer again, it worked on Bo. I hit the guard" was taken for a blow at Bo. "The hammer now! I hit the guard" was asked about. A second sentence that says whom the blow is for now settles it.
- Asked which of two was meant, a player answered "Ruth! I shoot the line at her". The bolt gun was fired. An answer that goes on to say what is done is now read as a line of its own.
- "Her" was taken for a man, because he was the last one aimed at. The new field below is for that.
- "Då skjuter jag linan" was not understood. After "nu", "då" and "sen" a Swedish verb comes before "jag", and a verb of several words then has "jag" inside it.
- A player heard that there was no time for the rest when the rest only said the same thing again. When the model has read the first half of a line, the second half is now read with that choice in mind.

A sixth turned up on the way: "Bo, you're mad! I hit the guard" was asked about, as if both had been named.

**A new field:** `pronouns` for a player character, a cast member, a stat block and a combatant, such as `[she, her]`. "I hit her" is then never aimed at somebody who has other words. "I hit so that he lets go of her" is about two people. There the last one aimed at is still meant. Without the field "her" means what it did before.

**Why:** a wrong action is worse than a question. The player names one person, hears that another was hit and cannot take it back.

**Checked:** 475 different lines from the played fights were read before and after the change. Each was read with everybody placed in one zone after another and with different people aimed at last. That made 4284 readings. 111 readings changed, for 13 lines, and each line was looked at. Ten are now read as the player meant, or closer to it. Two are neither better nor worse. One is worse: "Nu skjuter jag linan tvärs över gången, precis framför Ruth och Elias" was meant to hit nobody and used to be left to the narrator. Now it is taken for a shot at one of them, as the same line with "Jag skjuter" already was.

---

## 2026-12-25: Lines in a fight that did something the player had not said

**The faults:** the grammar takes 245 of the lines from the played fights by itself, without asking a model. All of them were read one by one. Most do what the player said. These did not:

- "Over my dead body!" was a blow, since the Swedish word for "dead" is also a verb for killing.
- "Easy, Bo, hold your arm still. I bandage the shoulder" was read as the speaker tearing loose. An order to a comrade was left out before too, as long as the name came first. Now a word such as "easy" can come before the name.
- "I shoot the line across the corridor. Bo, you don't have to do this!" was a shot at Bo. A name with "you" after it is somebody the speaker talks to, and is no longer taken for the target.
- "I hit the gun so that she drops it" hit the man who was aimed at last. The first of "he", "she", "him" and "her" after the verb now says who is hit.
- "I kick the robot in the screen! Take your order and stuff it" signed the order on the screen, since the second sentence has more of that action's words. A verb now goes before what the next sentence hints at.
- "Bo, you look after Ann later! I tighten the line round the robot" was done to Bo. The names in the sentence that says what is done now go before those in an earlier one.

**Changed since the entry before this one:** "I hit so that he lets go of her" now hits him. It used to mean whoever was aimed at last.

**Checked:** the same 475 lines and 4284 readings as before. 63 readings changed, for seven lines, and each was looked at. The blow at the gun hits the woman who holds it. One line is asked about, or goes to the last one aimed at when there is one. The other five are now left to the model. One of them is the bandage, since nobody was hurt in the test. With a wounded comrade the grammar takes that line by itself, and the bandage goes to the wounded one.

**Left:** "I burn off the thickest cable" is taken for a blow at the robot, because the Swedish package has "burn off" among the verbs for firing a weapon. "Then I go up and take his weapon, if he has one" is taken for an order in advance. "I shoot the line across the corridor, right in front of them" is still taken for a shot at one of them.

---

## 2026-12-25: Lo gives the same answer wherever they are told

**What changed:** the player can tell Lo about the people under the glass before the two are together again, up the shaft or across the cracked glass. Lo's written answer, "What, now?", was only read in `lo_aftermath`, and a player who had told Lo earlier never heard it. Now `tell_lo_through_the_glass` and `tell_lo_across_the_glass` end with the same line, word for word.

**Checked with Claude:** nine openings were played, five by way of the shaft and four across the glass. The line was read once in each, and Lo never said afterwards that it had not been mentioned. In six it came straight after the telling. In the other three it came too early, after a hint.

**A hint is not the telling:** "You're not gonna believe what's down here" made Lo ask "They're down there now?" before the player had said a word about people. The descriptions of the three actions now say that a line has to mention people, and the example "you won't believe what's down there" is gone. Eleven hints were read twice in each of the two places by Haiku, the model that reads the lines in the `claude` profile. It took 36 of the 44 for the telling before the change and 27 after it, so most of the fault is still there. Lines that do tell were read twice as well, thirteen in the two places together. All 26 were understood before, and 25 after. Sonnet read each line once with the new texts. It took one of the 22 hints for the telling and missed two of the thirteen.

**On the ledge:** "Stop cutting! You're right on top of them, there's people sleeping under there" was taken for a warning about the glass, or for no action at all. `tell_them` and `tell_them_with_proof` have two more examples. Three such lines were read twice each. None of the six counted as telling before, and four do now.

**Tests:** two new playthroughs, `tells_in_the_shaft` and `tells_on_the_glass`, check the line, and two lines for the ledge are in `intents.yaml`. The recorded walks 17 and 72 are written again, since Lo is told early in both.

---

## 2026-12-25: Out of reach, and "if we can"

**The faults:** three fights in the Swedish game were played with Claude after the fixes above. Nobody was hit by mistake, and the tool was the one the player had named. Two of the faults led to changes in the repository.

- A player wanted to treat a comrade who stood in another zone and heard only "Det går inte just nu". The `where` of the target slot asked for the same zone, and what `where` rules out is never explained. With the distance in `legal_when` the player hears that the comrade is out of reach and where to go first. `fyrstationen` had the same fault in its medgel and is changed the same way.
- "Jag går fram till dig och kollar vad det står på skärmen nu, om man kan trycka bort den där arbetsordern" was taken for an order in advance. "Om jag kan" was already among the `sayings`, words that sound like a condition and are not. Now "om man kan" and "om vi kan" are there too, with "får", "når" and "hinner", and in English "if we can", "if we can reach" and "if we may".

**Tests:** two lines in each language in `test_combat_grammar.py`, one that is carried out and one with a real condition, and a line in `fyrstationen` for the comrade out of reach.

---

## 2026-12-26: The morning after, and the way over the White Sea

CALLOUSED goes on where the prologue ends. The package has 50 new scenes, 65 in all.

- **The days at home, 28 scenes.** The village has seen the light in the crater and wants to know what it is. The heat is gone, and people decide one by one whether to stay. The player can help with the steps, the goats, the rope and the ice, or leave as soon as Lo's hands have healed.
- **The White Sea, 22 scenes.** Lo and the player cross a plain of salt that does not hold everywhere. Four things happen on the way: one calm stretch, one meeting and two dangers, never two dangers in a row. The dice decide which ones and in what order. The player can die there, and the journey then begins again from the morning they left.

**Written arrivals:** where one day ends and the next begins, the narrator used to add two sentences of its own between two written ones. A scene with `arrival: written` leaves that moment to its written lines.

**Lines said once:** three of Lo's answers by the wall could be heard word for word several times. Each is now said once.

**The voice:** every narrator voice of the package is bound to one at Azure. Nobody has listened to it in an evening yet.

**Checked:** three written playthroughs of the second evening, one of them with a death in the tanker, and 116 new player lines, which the offline matcher reads right. Random play went through the whole game 200 times. No turn failed. 194 of the runs reached the other side of the White Sea, and the other six ran out of the 200 turns an evening was given.

**Not settled:** the game now has more states than one walk of `galdr prove` can keep, so each condition in `proofs.yaml` gets a walk of its own. The report calls all five proven, in just under six minutes on a laptop with `--states 1500 --runs 25`. The prover has known faults, listed under Pending / Next, so that is not certain yet. The ends of both evenings can be reached.

**Left:** whether every action can be taken is open. Six of them were never taken in the 100 random evenings of that run. The animal on the ice is settled with checks, since the ruleset CALLOUSED uses has no fights.

---

## 2026-12-26: One evening after another

A package could list several evenings in `game.yaml`, but only the first was ever played. A scene with `end: evening` now ends an evening without ending the story. The group's save says which one is next, and it begins the next time they play. Flags, counters, belongings, wounds and the places visited go along. The conversation the narrator was told of does not. The text runner, the voice loop and the server all do this, and so does the replay of a journal.

The triggers of the next evening's first scene are read as it begins, so a game can open on one of several mornings.

A playthrough in `tests/playthroughs` can begin in a later evening or a named scene, with flags and counters set. `galdr validate` stops at an evening's end that nothing follows. `galdr prove` walks the evenings in their order and says how far it came in each.

---

## 2026-12-26: Proofs for long games, who is in a fight, and charges that come back

- **Random play alone:** `galdr prove --no-walk` plays a game at random without the walk, for a game with too many states. `--run-turns` says how long an evening may take. The report counts how the runs ended and gives the shortest way to whatever broke, with its seed and what was said.
- **Conditions in long games:** the walk that settles one condition on its own needs fewer turns. It forgets what the next scene sets anew, knows that nobody has taken a turn in a scene just entered, and plays only one of several actions that come to the same for the condition.
- **Fights at the right level:** a trial in `proofs.yaml` can give the characters' level and ability scores. They gain the levels as in play.
- **Who is there:** a combatant in an encounter can have a `when`, read once as the encounter begins. One file can then serve a fight whose opponents depend on what the group has done.
- **Charges that come back:** a device can name the rest that fills it, with `recharge: long_rest` or `recharge: short_rest`. What each rest fills is written in the ruleset's rest rules, so a game can change it or add a rest of its own.

---

## Pending / Next

- **CALLOUSED by voice:** nobody has played the package with speech yet. Its `voices.yaml` names a voice at Azure that nobody has listened to in an evening.
- **The wait with Claude:** not measured with voice. The only measured figure, 2.9 s at p50 from input to first audio, comes from the setup of May 2026 with gpt-4o and Azure AI Speech (44 generated turns, benchmarks 03 to 09).
- **Speaking over the narrator:** not built. It needs headphones or echo cancellation, since the microphone also hears the loudspeakers. With `--buttons` a press already cuts the narrator short.
- **Scenes that start by GPS position:** not built. In a game that turns on `sources.geo`, a position sent to the server gives the narrator a line about how near the place is and sets the reverb. It starts no scene, and the voice loop sends no position.
- **Faults in `galdr prove`:** it can call a condition proven that does not hold. Small random games, where each condition was also checked by a walk of the whole game, showed three cases. One is an `at` condition on something that was settled before its scene was reached. Another is a check with no outcome written for one of its tiers. In the third, a `never` that reads `scene.player_turns`, the two walks disagree, and the cause is not known. Until they are fixed, `proven` means that no way to break the condition was found.
- **Proofs for long games:** a walk in `galdr prove` keeps at most 20 000 states. CALLOUSED has more, and so can a game with levels and rests over several evenings. A condition can then be settled by a walk of its own. One that hangs on many flags can still be left open. `--no-walk` finds faults in such a game but cannot show that something never happens.
