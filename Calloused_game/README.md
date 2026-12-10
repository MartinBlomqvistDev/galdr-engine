# Calloused

A voice-first interactive story built on the GALDR Engine. No screen. No GUI. Just sound.

---

## Premise

Player and Lo are on the Glass Crater floor. Three days since the Eternal Breath stopped. They came to look. The obsidian buckles; the player falls through into the Ancestor Facility below. Lo is left at the crack above.

Below: a ceramic maintenance unit running its 50,000-year circuit, indifferent; a cryo room of sleeping Ancestors, still breathing, all occupied; a terminal blocked at 479/480. The facility has been mid-startup for fifty thousand years, waiting for the last registered surface unit to complete the census count. When the player stands at the terminal, the system detects them. It cannot authenticate. The count stays at 479/480.

The player climbs out via a maintenance shaft. Lo is at the crack, waiting.

Surface premise: find the Ancestors, get them to fix the failing grid. Actual premise: what happens when someone built to survive is forced to decide who gets to live?

This is a steward story, not a hero story. The player becomes the system.

---

## Status

**Prologue complete** (v3.2.0): 19 nodes, full RPG mechanics, diegetic stat emergence, voice-only playback.

The engine's test suite covers the prologue's graph, intent matching, pressure budget, the diegetic stat system and byte-for-byte goldens of the narrator's prompts and messages. The prologue is also a game package, `packages/games/calloused`, which `galdr migrate` wrote from the scenario file. The narrator gets the same prompts, byte for byte, from the package as from the scenario file. Both use the engine's original prompt, frozen in `app/galdr/regi/legacy_calloused.py` (`narrator_input: legacy` in the package), until CALLOUSED moves to the prompt composer.

Act 1 (overland travel to The Cleft, Lo as guide) is in design.

---

## Running

From the repository root:

```bash
# Voice: the azure runtime profile, its keys in app/.env, and a microphone.
python app/voice_play.py --scenario app/scenarios/calloused_prologue.json

# Text, without keys or audio, on the mock narrator: from the package or the scenario file.
galdr play packages/games/calloused --seed 7
galdr play app/scenarios/calloused_prologue.json --seed 7
```

See the root `README.md` for installation.

---

## Mechanics

- D&D 5e-flavoured skill checks decide an action's consequences before the LLM generates
- Pressure (0-10): tracks psychological state; changes the narrator's register at 4, 7 and 10
- Lo trust (0-5): companion relationship; Lo leaves at 0
- Inventory: the narrator gets the list of items the player holds and is told never to invent another; no output guard checks it
- Diegetic stat emergence: every action carries `stat_weights`; weights accumulate across the prologue; D&D 5e standard array (15/14/13/12/10/8) assigned at prologue close by rank
- Checkpoint: `prologue_close`, the prologue's end, is its one checkpoint. The voice loop saves the session there and says "Biometrics stabilizing. Neural backup synchronized."

---

## Voice

Narrator: `en-GB-RyanNeural` (Azure Speech). Speech recognition: `en-US`.

Each node has authored `VoiceParams`: emotion, tempo, reverb. Two-layer tonality: the authored voice sets the acoustic delivery (TTS); game state (pressure, lo_trust, flags) shapes the LLM's narrative register.

---

## World notes

The 479/480 count is a surface census: registered descendants of the Maintenance Caste on the surface. It is not a pod count. The cryo facility holds hundreds of separate Ancestors; two completely distinct populations.

The Cleansing Protocol is not murder. It is a startup routine embedded 50,000 years ago, designed to clear biological contamination from the facility perimeter before grid operations resumed. The system did not know the contamination was people.

There is no villain. The math is right. The conclusion is monstrous.

---

## Files

| File | Purpose |
|------|---------|
| `calloused_master.md` | Master design document (world, narrative arc, factions) |
| `dev_log.md` | Development log from April to May 2026: design decisions and benchmark results |
| `SCENARIO_AUTHORING_GUIDE.md` | How to author nodes, actions, conditions, consequences, and game packages |
| `PACKAGE_REFERENCE.md` | Every field of every game package file, generated from the schemas |
| `app/scenarios/calloused_prologue.json` | Canonical prologue scenario, format 1 |
| `packages/games/calloused` | The prologue as a game package, written from the scenario by `galdr migrate` |
