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

**The game** (v4.1.0): a game package, `packages/games/calloused`, with 65 scenes over two evenings. The first is the prologue, 15 scenes. The second is the days at home, 28 scenes, and the way over the White Sea, 22 scenes. The text runner, the server and the voice loop play it. The narrator has a voice at Azure, which has not been tried in an evening with speech yet.

**Earlier prologue** (v3.2.0): 19 nodes in format 1, `app/scenarios/calloused_prologue.json`. The text runner, the server and the voice loop still play it.

The engine's test suite checks what the package's `proofs.yaml` demands of every way through the prologue, plays its ten written playthroughs and compares the narrator's prompts and messages with goldens byte for byte. The earlier prologue's graph, intent matching, pressure budget and ability scores have tests of their own.

What comes after the White Sea is in design.

---

## Running

From the repository root:

```bash
# Voice: the azure runtime profile, its keys in app/.env, and a microphone.
python app/voice_play.py --game packages/games/calloused

# Text, without keys or audio, on the mock narrator: the game, and the earlier prologue.
# With --group the evening is saved, and the next one begins the next time.
galdr play packages/games/calloused --seed 7 --group ours
galdr play app/scenarios/calloused_prologue.json --seed 7
```

See the root `README.md` for installation.

---

## Mechanics

- D&D 5e-flavoured skill checks decide an action's consequences before the LLM generates
- Pressure (0-10): how hard it has been on the player's body. The narrator is told in words from 3 and from 5. It never passes 6. The prologue ends at 4 to 6, and the nights at home bring it down to 2 and then 1
- Lo trust (0-5): starts at 3, and only what Lo sees the player do changes it
- What the player carries and what they have seen reach the narrator as sentences written in `state.yaml`
- Abilities come from play: what the player does adds weight to an ability, and at the end of the prologue the D&D 5e standard array (15/14/13/12/10/8) is dealt out by rank
- Checkpoint: the package has none. In the earlier prologue `prologue_close` is the one checkpoint, where the voice loop saves the session and says "Biometrics stabilizing. Neural backup synchronized."

---

## Voice

Narrator: `en-GB-RyanNeural` (Azure Speech). Speech recognition: `en-US`.

Each scene has an authored voice with tempo, reverb and, where it matters, pitch and emotion, which sets how the speech sounds. What the narrator says is steered by the scene's direction and by what the state tells it in words.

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
| `dev_log.md` | Development log since April 2026: design decisions, engine changes and benchmark results |
| `SCENARIO_AUTHORING_GUIDE.md` | How to author nodes, actions, conditions, consequences, and game packages |
| `PACKAGE_REFERENCE.md` | Every field of every game package file, generated from the schemas |
| `packages/games/calloused` | The game as a package |
| `app/scenarios/calloused_prologue.json` | The earlier prologue, format 1 |
