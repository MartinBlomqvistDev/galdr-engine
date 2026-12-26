# CALLOUSED: Master Design Document v3.1

RPG Proof-of-Concept for GALDR Engine

---

## DOCUMENT HISTORY

- v2.7: Contained prologue structure §10 (5 nodes), human adaptations, settlement specs. Outdated: "The Ribs" (now Vestal), Ven system present, Scav-Silos present, Swedish terminology.
- v2.8: Severely outdated. Missing The Kern. Choke outdated. Ven system present. Settlement named "The Ribs" (now Vestal). Only 5 endings documented. Swedish terminology present.
- v2.9: Major overhaul. Integrates all design discussion sessions (White Sea, Singing Ruins ×3, World Discussion ×2, Choke). Writing chronology used for contradiction resolution. Missing prologue structure, human physiology.
- v3.0: Adds §PROLOGUE STRUCTURE (11 nodes, v3.0.0 canonical). Adds §HUMAN PHYSIOLOGY. Expands The Cleft settlement spec. Smart-dust calibration status documented. Prologue rewrite: pods occupied, Cleft intact at prologue end, decontamination moved to midpoint.
- v3.1: Prologue rebuilt as seven scenes around what the player chooses, ending in The Cleft. The 480 are the Maintenance Caste, and the last key completes the count at the midpoint. The Cleft, population and travel are described. Previous operators, the grid-reader and the calibration questions are removed. Endings revised.

**Writing Chronology (contradiction resolution — lowest to highest authority):**

1. White Sea Discussion
2. Singing Ruins Discussions (×3)
3. World Discussion (×2)
4. Choke Discussion
5. Prologue Discussion
6. The seven prologue scenes, and the decisions about The Cleft, population and travel

---

## WHAT WAS REMOVED

The following concepts no longer exist in CALLOUSED — not in the world, not in authoring notes, not in any file.

**Ven** — Removed entirely. No disembodied voices. No transmissions. No system narrator. Time is understood through absence.

**The Ribs** — Renamed to Vestal. All prior references superseded.

**Scav-Silos:** The name is gone. Small finds of tools and fragments have no name of their own. People say what the thing is. The Kern covers the rest of this design space.

**All Swedish terminology (forvaltar-saga, etc.):** Removed. English throughout. All content, prompts and dice strings are British English (en-GB), and so is the narrator's voice. Speech recognition is en-US.

**Previous operators, and the word OPERATOR:** Nobody has been inside the facility for 50,000 years. The player is the first. The facility's own text never uses the word, and no ending has it as a name.

**The grid-reader and the two-season estimate:** Nobody predicted anything. The walls are getting cold.

**Calibration questions:** The player is never asked who the character is.

**System lines when the game is saved or opened** ("Biometrics stabilizing. Neural backup synchronized." and "Biometrics confirmed."): They break the rule that the narrator is the only voice.

**The names Cleansing Protocol and decontamination:** What burns The Cleft is called the Surface Perimeter Reset, in the words of the facility's own screen.

**Lo giving themself up as a distraction:** The rule is gone. Lo can still die or be maimed for good by what happens.

---

## THE STORY'S REAL CORE

**Surface premise:** The Cleft is going cold, and its people disagree about what to do. Those who want to wait ask the player to find what is missing from the count, so that the heat comes back. If the player never told them about the count, they only ask for the heat. Those who want to leave ask the player to find a place where 200 people can live. The player decides what they are looking for.

**"The Ancestors" is a working name for this document.** The word is never spoken in the game. Nobody on the surface knows that anybody is asleep under the crater. When the player tells The Cleft about them, the sleepers get the word the player used. The Cleft takes it over, and after the midpoint it is heard in other places too. If the player never gives them a clear word, they are called "the sleepers".

**Actual premise:** What happens when someone built to survive is forced to decide who gets to live?

This is a steward story, not a hero story. The player is not the savior. They become the system.

**The thematic tension:** Artificial vs. Emergent.

| | Artificial | Emergent |
| --- | --- | --- |
| The system | Designed, optimized, stable | |
| The world | | Chaotic, alive, inefficient |
| The player | Built by the world — but compatible with the system | |

The player is the conflict.

**The Ancestors are not wrong. They are optimizing the wrong goal.** They have correct data (grid collapse within decades, biomes are artificial, surface populations are evolutionary drift from the Maintenance Caste). The Surface Perimeter Reset was not their conclusion. It was the system's startup logic, embedded 50,000 years ago, running exactly as designed when initialization finally completed. The math is right. The conclusion is monstrous. No one chose it. There is no villain to blame.

**Why they sleep, and why the facility has lasted:** They chose to sleep. They counted on the maintenance continuing, and it didn't. The facility has lasted because it is sealed, with its own air and no dust coming in.

**The Surface Perimeter Reset was not murder. It was a startup routine.** The Ancestors did not wake up and choose to destroy The Cleft. When the count was complete, the system ran its startup sequence while they were being woken: SURFACE PERIMETER RESET. ZONE CLEARANCE. INITIALIZATION PROTOCOL. It was designed 50,000 years ago to clear "biological contamination" from the perimeter before grid operations resumed. The Cleft was inside the perimeter. The system did not know the contamination was people.

**Lo represents meaning. The Ancestors represent survival.** Once Lo knows about them, Lo's worldview (tribes = real people, Ancestors = wrong) is emotionally correct but factually incomplete. If the system is destroyed, Lo's world survives, and then slowly dies as the grid fails. There is no clean side.

**The system does not deny access. It makes access non-viable.** There is no gatekeeper. The environment is the gate. The biomes are infrastructure that happens to be lethal. Their barrier effect on humans is secondary, not designed.

**The authentication is a census count.** The Maintenance Caste numbered 480. They revolted 50,000 years ago: they chose not to wake the leading ones, who were asleep under the crater, and they removed one unit from their own register. The system's startup sequence requires all registered units accounted for, 480 / 480. With one unit missing, the count reads 479 / 480 and startup waits. The count never covers the sleepers in the pods. There are far more than 480 of them.

**What is missing is the last key.** The Maintenance Caste threw it into The Kern to have it crushed, and left a warning on a data card: "479 units, not 480. Do not give them the last key." The Kern stopped grinding, and the key was left in the Hub. Whoever carries it counts as number 480. The count is completed at the midpoint, when the player carries the key down into the facility.

In the prologue the system finds the player and stops at AUTHENTICATION PENDING. It finds this player because this player showed up. Any descendant of the Maintenance Caste would have done. The player is not special. They were first.

**The 4-Phase Narrative Arc:**

| Phase | Player state | The lie | What breaks it |
| --- | --- | --- | --- |
| 1 — Ignorance | Hope, direction | "There is a solution that saves everyone" | Contradictions in Worker Logs |
| 2 — Doubt | Unease | "The Ancestors are just sleeping, not dangerous" | The system feels cold |
| 3 — Betrayal (midpoint) | Shock | "I can fix this" | The Cleft is destroyed. The system worked — it just wasn't built for us |
| 4 — Ownership | Weight, responsibility | — | "Which world deserves to exist?" |

---

## PROLOGUE STRUCTURE

**Files:** `packages/games/calloused/scenes/prologue/`
**Version:** 3.1 (this section records the v3.1 design; the scene files still hold v3.2.0 with 19 nodes and are rebuilt from it)
**Title:** "The Drop"
**Scenes:** 7
**Phase position:** Phase 1 (Ignorance / Hope). Ends with Ancestors alive, Cleft intact, census 479/480.

---

### Design Rules for the Prologue

- Ancestors are **sleeping in occupied pods**. Slow rise and fall of breathing. Fifty thousand years. Still alive.
- The Cleft is **intact** at prologue end. The Surface Perimeter Reset belongs at Phase 3 (midpoint), not here.
- The system detects the player but **cannot authenticate**. Census reads 479/480. Startup authorization suspended. The screen shows this as text, and the narrator reads the text out word for word. The facility has no voice.
- The player is not special. They were the one who showed up when the Breath stopped.
- The character is built from how the player plays, and the player never notices. The player is never asked who the character is. The narrator never names abilities, weights or playstyles.
- One player, with Lo as the only companion.
- Every choice is a way of being. Almost every one leans towards an ability, a playstyle or both, whether the check succeeds or fails.
- The narrator hands the turn over with a sound, a line from Lo or what is at stake, and never asks the same question twice in a row.
- In a room where the player can move around, each choice gets one try. Trying again gives nothing more.
- The player starts with a coat and a half-full water skin. Nothing else.

---

### Pressure Budget

Pressure never passes 6 in the prologue, and the prologue ends at 4 to 6. Lowering it always costs something. Every rise is told through the body.

| Scene | Pressure | When |
| --- | --- | --- |
| crater_investigation | +1 | failed check at the vent |
| the_dark | +1 | always, the fall |
| the_dark | +1 | climbing the beams towards Lo |
| the_dark | +1 | failed `charge_at_it` or `find_the_panel`: the blow to the shin |
| the_dark | +1 | failed `slip_through` or `go_still` |
| cryo_room | +1 | failed count |
| cryo_room | +1 | pressing the button at a pod, or hitting a pod. The two count as the same thing |
| cryo_room | -1 | resting against the warm column, once. The player gets sleepy and the next check is harder |
| console_chamber | +1 | always, when the screen finds the player |
| the_ascent | +1 | always, the climb |
| the_ascent | +1 | failed push, failed tap, or staying at the top while Lo breaks the glass |
| lo_aftermath | +1 | failed run or failed wrist check on the way across the glass |
| lo_aftermath | -1 | tying up Lo's hands. It costs the lining of the coat |
| prologue_close | -1 | taking the father's warm place. He pays for it |
| prologue_close | up to 4 | the light out of the crater, if pressure is lower than 4 |

Three rises always come: the fall, the screen and the climb. The other rises can add up to 7, since only one attempt to get past the unit can fail, and the three ways down can take away 3. The ceiling holds the total at 6, and the light at the end lifts it to 4 if it is lower.

---

### The Seven Scenes

The tables give the check, what the choice leans towards (ability, playstyle) and what it leads to. Text in capitals and the line on the data card are fixed wording. A player who stays long in scenes 2 to 6 hears one line that points onwards. In scene 6 Lo goes home after eight turns without an answer.

**1. crater_investigation.** The crater floor, three days after the Eternal Breath stopped. The player and Lo are the first people ever to stand there. The Cleft is up on the rim, and people are out on the edge, watching. The player and Lo are close to the cliff, by the nearest of several vents. Lo has a spear.

*Purpose:* The player gets to know Lo and The Cleft before anything breaks. Talking to Lo is free, gives no trust and doesn't end the scene. After three questions Lo gets up and wants to get going.

| Choice | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Ask Lo about the Breath, The Cleft or The Choke | none | CHA, Listener | The scene goes on. |
| Feel the glass (`read_the_ground`) | WIS 8 | WIS, Anchor | The palm says the glass is whole. Success: the inner wrist feels that it is hollow underneath (`felt_the_void`). Failure: the player trusts the palm (`no_warning`). The glass holds for now and breaks at the next move. |
| Pull Lo away, only with `felt_the_void` | none | STR, Anchor | `lo_trust` +1. The glass breaks. |
| Stamp on the glass | none | STR, Flow | The glass breaks. |
| Walk out to the vent | CON 10 | CON, Flow | `walked_ahead`. Success: a faint hum from far below (`heard_the_hum`). Failure: the heat burns the face, pressure +1. The glass breaks either way. |
| Sit down beside Lo and wait | none | CHA, Listener | `lo_heard_you_go`. Lo says it is hollow, and the glass breaks as Lo reaches for the player. |

**2. the_dark.** A long fall through the glass and down past beams that slow it, to the floor of a tall corridor. The way back is blocked by fallen glass. A hiss passes over the thin skin at throat, face and wrists, and a line lights up on the wall:

```text
UNREGISTERED UNIT DETECTED.
MAINTENANCE CASTE INTAKE PROTOCOL.
BIOMETRIC LOGGING ACTIVE.
```

The text goes out. A thin line of daylight is left far up, too weak to see by. The floor is clean, with a groove worn into it. The player's own breathing comes back from the walls. Lo calls through the crack, and a whirring starts far off. The fall sets `fell_through`, pressure +1.

*Purpose:* The main lesson. The world is indifferent, not hostile. The whirring is a maintenance unit the size of a boot that has cleaned this corridor for 50,000 years. It doesn't know the player is there. However the player gets past, they always find out how small it is and that it was never after them.

| Choice | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Climb the beams towards Lo | none, always works | STR, Anchor | Pressure +1. The player gets high enough to hear Lo. The crack is out of reach. Lo tries to break the glass with the spear, explains why it can't be done and stays there. The scene goes on. |
| Slip past in the next pause (`slip_through`) | DEX 14 | DEX, Flow | The hardest check in the prologue. Failure: the player gets through badly, pressure +1. |
| Stand still until the pattern makes sense (`go_still`) | WIS 12 | WIS, Listener | Success: the main lesson in full. The circuit is fixed. Failure: the unit brushes the player's boot and rolls on, pressure +1. The player gets past without having understood it. |
| Attack (`charge_at_it`) | STR 12 | STR, Flow | Success: the unit is smashed, and the sparks show how small it was. Failure: a blow to the shin, pressure +1. |
| Look for a switch on the wall (`find_the_panel`) | INT 13 | INT, Anchor | Success: the unit stops and can be switched on again. Failure: a blow to the shin, pressure +1. |
| Make a sound down the corridor | none | Listener | The echo shows how small it is (`used_acoustic_nav`). The player can then walk past without a check. |
| Call up to Lo | none | Listener | Lo answers. It gives no clue about the unit. What the player calls is saved, and Lo can say it back in scene 6. The scene goes on. |

**3. cryo_room.** The player's hands stop shaking. This is the false calm of the adrenaline crash. The room holds long rows of glass pods with somebody asleep in every one, and they all breathe out at once. They have been lying there for fifty thousand years. Something hums. Depending on scene 2 the unit is polishing between the pods, stands switched off in the corridor or lies smashed.

*Purpose:* The reveal. The player moves around freely before the far door. The word "ancestor" is never used, and nobody mentions the count.

| Choice | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Count the pods (`catalog_the_pods`) | WIS 10 | WIS, Anchor | Success: there are far more than 480. Failure: `spiraled_in_crash`, pressure +1. It gives no trust, since Lo isn't there. |
| Follow the hum to a column between the rows | INT 12 | INT, Anchor | The column is the only warm thing in the room. Success: a pipe goes from it to every pod, and it keeps them alive. |
| Rest against the column | none | Listener | Once. Pressure -1. The player gets sleepy, and the next check is harder. |
| Pick up the unit, if it still runs | none | DEX, Flow | The player puts it down again. It can't be taken along. |
| Go up to a pod (`examine_one_pod`) | none | Listener | The sleeper's hands are smooth, without a single callus. The choices below open. |
| Walk straight to the far door (`move_to_the_far_door`) | none | Flow | The player leaves the room. |
| At the pod: palm on the glass | none | Listener | The palm feels cold. The inner wrist feels the slow breathing. |
| At the pod: press the one lit button | none | Flow | Nothing opens. A soft tone, the light changes color, pressure +1, and the facility has logged it. What the log means later is not decided. |
| At the pod: hit the glass or try to open it | none | Flow | The glass cracks a little and holds. It counts as pressing the button. |
| At the pod: take the disc on the outside (`take_the_disc`) | none | DEX, Flow | The disc has a number cut into it. |
| At the pod: leave it (`leave_it`) | none | Listener | Nothing changes. |

Calling or knocking costs nothing.

**4. console_chamber.** Three terminals in a half circle, one of them still lit. A data card lies on the console.

```text
MAINTENANCE INTERFACE ACTIVE.
AUTHENTICATION REQUIRED.
CENSUS DISCREPANCY: 479 / 480 MAINTENANCE CASTE.
STARTUP AUTHORIZATION SUSPENDED.
```

*Purpose:* The player learns about the count and the warning. The player can do everything in the room before leaving.

| Choice | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Read what startup does | INT 13 | INT, Anchor | Success: SURFACE PERIMETER RESET. ZONE CLEARANCE. INITIALIZATION PROTOCOL. Failure: the only word the player catches is RESET. |
| Compare the number with the room behind | none | WIS, Anchor | There are a lot more than 480 people in there, so it can't be them it is counting (`saw_479_terminal`). |
| Speak to the terminal | none | CHA, Listener | The answer comes as text on the screen. |
| Take the data card | none | DEX, Flow | Worker Log Fragment. A line is scratched into it by hand: "479 units, not 480. Do not give them the last key." |
| Put the card in the terminal | none | INT, Anchor | CARD NOT ACCEPTED. AUTHENTICATION REQUIRED. |
| Hit the casing | none | STR, Flow | The casing gets a dent. MAINTENANCE REQUIRED. |
| Pry a piece loose | none | DEX, Flow | A piece comes off. MAINTENANCE REQUIRED. |
| Leave | none | nothing | The screen changes. |

When the player turns away, the screen finds them. `system_detected_player`, pressure +1:

```text
CLOSEST MAINTENANCE CASTE DESCENDANT DETECTED.
AUTHENTICATION PENDING.
CENSUS DISCREPANCY: 479 / 480.
STARTUP AUTHORIZATION SUSPENDED.
```

The player gets one more turn and can answer, ask or hit the screen. It answers in written lines, such as UNIT 480: NO RECORD. The next step towards the door leaves the room.

**5. the_ascent.** Back through the room with the pods and along the corridor, through a cover in the wall and up the maintenance shaft to a hatch. The hatch lies under the crater glass, which is thin just there. A pod where the player pressed the button or hit the glass has a different light now. The climb always works and costs pressure +1.

*Purpose:* The way out. The player can do it alone or let Lo help.

| Choice | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Look down once more | none | WIS, Listener | `looked_back_down`. The scene goes on. |
| Push the glass up with the shoulder | STR 12 | STR, Flow | It breaks either way. Failure: a cut forearm, pressure +1. |
| Tap out where the glass is thinnest | INT 12 | INT, Anchor | It breaks either way. Failure: it breaks over the player's face, pressure +1. |
| Call Lo | none | CHA, Listener | Lo finds the player through the glass and breaks it from above. Staying at the top while it comes down gives pressure +1 and `lo_trust` +1. Climbing out of the way gives neither. |

Scene 6 needs to know whether the forearm or the face was cut, and whether Lo broke the glass.

**6. lo_aftermath.** Cracked glass lies between the player and Lo. Lo has cut both palms trying to get down through the crack, and has scratched marks where the glass holds. If Lo broke the glass from above, they are already together and the first table is skipped.

*Purpose:* First the player gets across to Lo. Then the player decides what Lo gets to know. Lo only knows what could be seen and heard from above, and what the player says. Telling Lo, lying or staying silent never changes `lo_trust`.

| Getting across | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Walk on Lo's marks | none | WIS, Listener | `lo_trust` +1. Next time it is urgent, Lo doesn't wait for an answer. |
| Run straight across | DEX 12 | DEX, Flow | Failure: a leg goes through, pressure +1. Later Lo stays closer to the player on bad ground. |
| Feel the way with the wrist | WIS 10, no check with `felt_the_void` | WIS, Anchor | Failure: the edge breaks, pressure +1. Lo saw how it was done and does the same next time. |

Every way gets there.

| What Lo gets to know | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Ask what Lo heard | none | WIS, Listener | Lo tells about the sounds and the people on the edge. The scene goes on. |
| Tie up Lo's hands | none | CON, Anchor | Pressure -1. It costs the lining of the coat, so the player is cold at night. It gives no trust. Lo's hands heal during the weeks in The Cleft that follow, more slowly if they were never tied up. The scene goes on. |
| Tell Lo about the sleepers | none | CHA, Anchor | The player gets three more turns to tell or show Lo the rest, and then Lo wants to go home. Lo can say the player's words back when The Cleft is gone. |
| Hold something back, or lie | CHA 12 | CHA, Flow | Success: Lo leaves it at that and the scene ends. Lo hears the truth from somebody else later. Failure: Lo asks again, and the player chooses once more without a new check. |
| Say nothing | none | CON, Listener | Lo decides that somebody keeps it clean, so there are people down there, and passes that on. The player gets one more turn, and then the scene ends. |

Lo can ask to keep the disc, the card or the piece if the player shows it. Then Lo has the only proof.

**7. prologue_close.** The same evening in The Cleft. Some want to move down to the glass, where it is still warm, and have started cutting steps. Some are packing. The rest want to wait for the Breath to come back. A woman with a chisel asks the player if the glass holds.

*Purpose:* What the player says shifts who listens to whom. The player can do several of these, and the last answer decides the last line of the prologue. Those who have left The Cleft survive the midpoint. The narrator never says that the answer made a difference.

| What the player answers | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Warn them about the glass | none | WIS, Anchor | More people pack. Those who are left stay up on the rim and are cold. |
| Show where it holds | INT 12, no check after walking on Lo's marks | INT, Flow | More people go down towards the glass, some of them the same night, by the right way or the wrong one. |
| Tell them what is down there | CHA 12, no check with something to show or if Lo already knows | CHA, Anchor | Believed: more people wait, since somebody down there might be able to start the Breath again. The player's word for the sleepers is saved and becomes their name, if it is four words at most. Otherwise a kid calls them the sleepers. Not believed: they think the player hit their head. |
| Say it is only a hole | none | CHA, Flow | Nothing changes between the camps until they see the light. |
| Let Lo answer | none | WIS, Listener | Those who trust Lo pack. Those who can't stand Lo stay. Lo is the one they hold responsible. |

Later the same night the player's father offers his place by the rock, where it is still a bit warm.

| The warm place | Check | Leans towards | What it leads to |
| --- | --- | --- | --- |
| Take it | none | CON, Flow | Pressure -1. He lies out by the edge. He is ill when the player comes home, and those who are ill have not been able to leave. |
| Give it back | none | CHA, Anchor | Pressure stays where it is. The player is cold, more so without the lining. He is well enough to leave if the others do. |

*Last image:* At night everybody stands at the edge. White light comes up out of the open hatch in the crater floor, and it lifts pressure to 4 if it is lower. The Cleft is intact, and `the_cleft_gone` is not set in the prologue.

---

## FROM THE PROLOGUE TO THE MIDPOINT

**Length:** The main story takes about ten hours, in chapters of one to two hours. A player who explores can play about twice as long.

Act one runs from the end of the prologue to the midpoint.

1. **About three weeks in The Cleft.** The player gets to know the people there. The camps want different things, and that is why the player leaves. See "The Weeks Before the First Journey" under The Cleft.
2. **The journeys.** The ways home close behind the player, so there is no going home in between. What the player meets of home is people who have moved away, things they have made, habits and sayings, debts and promises.
3. **Vestal falls, the Hub opens and the player finds the last key.** Vestal falls because of what the player has done on the journeys. It is understood only afterwards that this was the price of the key. Nobody says that it was the player's fault.
4. **One homecoming, shortly before the midpoint.** A lot has changed, partly because of what the player said and did. The player has the key and believes that it can save The Cleft. The homecoming lasts at least one night, so that people who get news of somebody who has moved away have time to leave.

**The midpoint:** The player carries the key down into the facility under the crater. The count becomes 480 / 480, the light comes on and the heat comes back. It sounds like a real ending. The narrator closes the story, and it goes quiet. Then the game goes on. The Cleft has burned above while the player stood down there, and the sleepers are waking. Lo is down there too, and has seen what the player did.

The midpoint always happens. The count reacts to whoever carries the key, so going down into the facility is enough, whatever the reason.

**Why the player goes down even without trusting the key:** The ones cutting steps down towards the heat have reached the hatch. Some of them went in to get warm and have not come back up. The player goes down to fetch them, with the key on them. Those who are down there are not at the rim when The Cleft burns, so they survive. How many they are depends on what the player told The Cleft in the prologue and on how far the steps got while the player lived there. If people believed the player about what is down there, more of them have gone. If the player said nothing, they are few.

**If the player gets rid of the key:** The count doesn't need the player. One of those who are waiting for the heat finds the key and takes it down to save everybody. The player and Lo hurry after and get there too late.

**Act two** begins when the player climbs up to show the others. What is left of The Cleft is the player, Lo, about twelve people who already lived elsewhere, those who had left in time, and those who had gone down into the facility.

---

## WORLD LAW

**Primary law:** Stability in one place creates instability elsewhere.

The planetary infrastructure was not destroyed. It degraded. Each biome represents a system still trying to fulfill its original function — without coordination, each creates pressure on the others.

There are no safe zones. Biomes cover the whole world as interlocking failure systems. Settlements exist only where two or more systems temporarily cancel each other out. No permanent access routes. Only temporary viability windows.

**Bleed Zones** are places where two systems make each other worse. They are dangerous, and worth exploring.

**World drift is misalignment, not decay.** Some things improve. Some fail. Nothing trends cleanly. The player should sometimes benefit from waiting. Uncertainty prevents optimization.

**Time is understood through absence.** What is no longer there. Who is no longer present. Routes that have closed. Settlements that have changed. No narration announces this. The player notices or does not.

---

## HIDDEN VARIABLES

### world_stability (0–100)

Starting value: 65
Passive decay: ~2–3 per rest cycle equivalent. The nights in The Cleft before the first journey don't count.
Player can accelerate or decelerate

**Thresholds:**

- 65–50 (Degrading): Ambient pressure +1 in biomes. Settlements mention instability.
- 50–35 (Straining): First named consequence. A route closes. Lo stops offering alternates.
- 35–20 (Failing): Named settlement consequence. Someone the player met is gone. Treaty ending requires action in this band.
- 20–5 (Collapsing): White Sea unpredictable in real-time. Lo reactive only.
- 5–0 (Terminal): Only Usurper, Severance, and Legend endings available.

---

### accumulation_load (0–100)

Kern-specific. It rises with what the player does in The Kern, with every journey, and every time the player rests, wherever that is. The nights in The Cleft before the first journey don't count. Every journey adds enough for Vestal to fall sooner or later, also for a player who never goes to The Kern. A player who pushes hard sees it fall after the third journey, a careful one after the fifth.

**Thresholds:**

- >60: world_stability drains +1 per rest cycle globally
- >80: drain doubles
- ~85: Main Event trigger (The Settling at Vestal)

Main Event result: permanent world_stability –5 to –8 regardless of outcome.

Unique axis: affects world_stability through TIME (what you don't prevent), not through direct action.

---

### carbon_load (0–100)

Choke-specific subtype. UNDER DEVELOPMENT.
Recovery: Char zones, biome edge, reduced movement.

---

### oxygen_level (0–100)

Choke-specific subtype. UNDER DEVELOPMENT.
Recovery: descent only.

---

### pressure (0–10) — Player physiological/cognitive/environmental load

- 0–3: Controlled. Clear narration.
- 4–6: THE GOLD ZONE. Primary design target.
- 7–8: Overload. False confidence. Narrator emotionally wrong. Dangerous paths sound viable.
- 9: Breakdown edge. Reality slips.
- 10: COLLAPSE. Forced failure. No roll.

**How it is told:** Up to 6 the narrator gets the facts right. From 7 the narrator is sure of things it shouldn't be. The player never hears a number. The body tells it, with a clear warning now and then.

**Lowering it:** Pressure can be lowered, and it never goes down for free. Something else always pays.

**Death:** The player can die. It comes from misjudgment, overconfidence or bad timing, and never from chance alone.

**Food, water and belongings:** Food and water are felt, never counted. There is no inventory. When the player asks, the narrator tells what they still carry.

---

## BIOMES

Five biomes total. Three locked. Two under development.

---

### BIOME 1: WHITE SEA
**Status: v1.0 LOCKED**

**Function:** Geological mass redistribution. Upward pressure force. The ground moves.

**Biome law:** Stillness kills slowly. Movement kills unpredictably.

**Settlement proximity:** Vestal (boundary — see Settlements)

**World relationship:** White Sea upward geological force + Kern inward convergence pressure = temporary stability at boundary. Primary structural counterforce to The Kern.

**What the danger is:** Under the crust there is freezing water, and nobody has found the bottom. Whoever stands still sinks into the salt, and it holds on to them. The player sees both already at the edge.

**Finding the way:** The player listens. Solid ground answers with a dull sound, hollow ground a moment late, thin crust sharply. Distance can fool the ear.

**Tankers and vaults:** There are many of them, never just one. The tankers were built to steady the ground. One of them going under while the player sleeps in it is a main event. A collapse can kill, or open a vault. The crews in the vaults knew that they were buying time for others. Some had their families there.

**The hard choice:** The tanker goes down at night, while the player and Lo are asleep in it. Further down a vault has opened, and there is something in it about the 480. The player can try to get down there and back up, or get out with Lo while it can still be done. If the player keeps away from the tanker, it goes down next to them instead. A player who stays down there to look for more, after Lo has shouted once, dies. The journey then starts again from the morning they left home. That is the only thing in the game that can be done over.

**What it says about the two questions:** The vault holds what the crew knew about the count: 480 for every day, cut into the wall, and then 479 and "LEAVE IT AT THAT." On the far side is Vestal, which can't carry more people than already live there. Last winter nine people had to leave, because the houses on their side had started to slide.

**The price:** It depends on how the player went about it: an injury, something they carried, or something about Lo. The player can tell why it was that and nothing else.

---

### BIOME 2: THE SINGING RUINS
**Status: v1.0 LOCKED**

**Function:** It was a city. Nobody designed it to make noise. Now the wind moves through what is left, and the buildings answer.

**Biome law:** Prediction is the threat. The Ruins respond to pattern.

**The Ruins People:** They were trapped there by wind and walls of sound until recently. By now they are so used to the noise that the silence outside would undo them.

**Sound windows:** Now and then the wind drops, and for a moment sound tells the truth.

**Silence:** The player can bring the Ruins to silence. What they find along the way says how.

**Early visits:** The player can walk in early, but can't stay long.

---

#### The Slipform

The Slipform is an airborne animal. It doesn't chase. It learns how the player moves and gets there first. It strikes when the player repeats a movement in the open. The player always feels or sees it before it strikes. Vary movement to break prediction.

**Two exposure types:**
- Prediction exposure: movement-based. Immediate strike risk when pattern repeats.
- Position exposure: stillness-based. Slow approach. Different danger, different timing.

**Confidence model:** Pattern-tracking based on repetition. Breaking prediction resets confidence but does not guarantee safety.

---

#### Signal Language (6 types)

**Clean Pull:** Lo pulls steadily one way. Safe to follow.

**Micro-Mismatch:** Something doesn't line up. The player has begun to drift.

**Air Pressure Shift** — Sudden pressure change, no directional information. Something nearby changed state. Source unknown.

**Reactive Space:** Environment responding to presence. You have been logged. Not yet acted upon. The Slipform is building a prediction. Vary movement now.

**Overload:** The player can't tell the directions apart and is losing control.

**Silence Pocket:** Dead zone in the signal field. No resonance. No prediction possible here. Brief safe ground. Pressure goes down here, but the player hears nothing coming.

**Rules for signals:** Never invent a new signal. At most two at a time. Always something the body feels and the player can act on.

---

#### Contact Corruption

Casual touch does not ground. Drifting begins.
Intentional full-body grounding stops drift and resets contact corruption.

---

#### Narrowing — 5-Phase Authoring Law

Canonical scaffold for all Ruins encounters. All authored sequences must follow this structure.

**Phase 1:** Safe mismatch. No punishment. Player learns signals exist.
**Phase 2:** Loss → interruption by grounding → clarity. NOT a tutorial. Grounding must interrupt failure, not be introduced as a tool before failure occurs.
**Phase 3:** Slipform presence, non-lethal. Player understands what they are navigating.
**Phase 4:** Changing pattern shakes it off. It comes closer, but it can't strike yet.
**Phase 5:** First moment a strike can land.

---

#### Core Loop (locked)

> Maintain a correct mental map under corrupted acoustic input.

1. Player moves → drift accumulates
2. Subtle inconsistencies appear (echo mismatch, airflow offset, repeated micro-misalignment)
3. Player chooses: ground (safe info, unsafe moment) or continue (faster, risk misalignment)
4. Repeated movement in the open → Slipform risk, worse while misaligned
5. Player corrects → rebuilds map
6. Repeat under increasing pressure

**Primary design rule:** The world is always correct. The player misinterprets it.

**Tone target:** Tense but readable — not hard but fair. Difficulty comes from imperfect information and decision timing, not hidden rules.

---

#### Grounding — Authoring Rules

**Passive contact ≠ active grounding.** Walking along a wall, brushing a surface, or trailing a hand does not cancel drift. The brain still trusts sound over touch during continuous movement. Drift continues.

**Active grounding requires:** stopping or near-stopping movement, applying deliberate pressure, committing attention to physical feedback.

Trigger phrases that ground: "I stop and press against the wall", "I brace myself", "I steady myself and feel the surface", "I crouch and stabilize."

Trigger phrases that do NOT ground: "I brush the wall", "I run my hand along it", "I follow the wall forward."

**Cost (always indirect — never resources or cooldown):**

- Movement stops or slows heavily
- Environmental awareness narrows — Slipform tracking degrades
- Momentum is lost — world continues evolving, threats reposition

**Result:** Grounding is safe information in an unsafe moment. It is never blocked and always accurate. It is never free.

**Frequency target:** Frequent and tactical — part of movement rhythm, not a panic button. Good play looks like: short burst, ground, confirm, move again.

**Climbing:** Ordinary climbing always works, at a cost. DEX only when the player rushes, jumps, slips or is attacked.

---

#### Slipform — Trigger Conditions (locked)

Slipforms strike when the player repeats the same movement in exposed space (not inside, not vertical).
- Lost direction (drift active) makes it worse.
- Standing still doesn't bring a strike. It brings the Slipform closer.

They do not patrol. They do not apply ambient pressure. They are the consequence of repeated movement in the open.

**Outcome when triggered:** One decisive event — major pressure spike, forced reposition, or orientation scramble. Not chip damage. Not repeated attacks.

---

#### Failure Ladder (locked)

Failure escalates state, not just outcome. Each tier removes control, adds cost, narrows options.

**Tier 0 — Control (baseline)**
Pressure 3–5. Player has options. Feel: "tense but manageable."

**Tier 1 — Slip (minor failure)**
Triggers: small drift misread, late grounding, minor positioning mistake.
Effects (1–2): slight reroute, pressure +1, lose optimal path.
Feel: "that wasn't clean." Fully recoverable through skill.

**Tier 2 — Disruption (real mistake)**
Triggers: ignoring drift signals, overcommitting to sound, grounding too late or too long.
Effects (2–3): hard reposition into different corridor / level, pressure +2, Slipform enters play space, environmental clarity drops.
Feel: "oh fuck — this got worse." Player still has agency, but under pressure.

**Tier 3 — Cascade (loss of control begins)**
Triggers: repeated mistakes, panic movement, failure while already disrupted.
Effects (2–4): map invalidated (major disorientation), pressure 7–8, multiple threats active (Slipform + terrain), forced movement (fall / shift / displacement), grounding harder to use effectively (contextual, not blocked).
Feel: "I'm not in control anymore." THIS IS THE DREAD ZONE. Tier 3 must be playable — not instant collapse.

**Tier 4 — Collapse (terminal failure)**
Triggers: pressure 9–10, no viable path, failure to recover from Tier 3.
Effects: total spatial loss, narrator factually unreliable, movement reactive only.
Resolution: Ruins People intervention. Must feel like failure, not help.

**Post-collapse consequences (always apply):**

- Major reposition (progress lost)
- Pressure baseline stays elevated (6–7 minimum entering next section)

Plus 1–2 of: tool/resource loss, Lo trust drop (–1), route permanently altered, new hazard introduced.

**Escalation memory:** After Tier 2–3, the next mistake escalates faster and recovery is harder. Failure does not reset cleanly.

**Telegraph requirement:** Player must feel escalation before collapse arrives — worsening sound, Lo hesitation, narrator instability, environment tightening. Collapse must never feel sudden.

---

#### Consequence Selection Model

Do not randomize consequences blindly. Use tiered + contextual selection.

**Severity tier** is set by the failure level (Tier 1 = minor, Tier 4 = collapse).

**Category** is weighted by context — what the player was doing when they failed:

- Moving → position consequence (reroute, reposition)
- Grounding too long → exposure consequence (Slipform repositioned)
- Ignoring signals → state consequence (pressure spike)
- World-level mistake → world consequence (route altered, new hazard)
- Lo-related → Lo consequence (trust drop, behavioral shift)

**Selection:** 1 primary (matches failure type) + 1 secondary (weighted). Never fully random. Always attributable.

---

### BIOME 3: THE KERN
**Status: v1.0 LOCKED**

**Function:** Mass redistribution / waste sequestration / planetary error-correction sink. The world's digestive system.

**Biome law:** Every helpful action creates future risk.

**Identity:** Before degradation: flow infrastructure, no traversable terrain. Now: 50,000 years of unprocessed material = the terrain itself. Pressure-gradient driven. No machinery needed. Physics persists over geological time.

**Unique axis:** Player is the primary cause of danger. In every other biome, the biome is the threat. In The Kern, the player's own accumulated actions are.

**Physical composition:** Debris of other biomes physically present. Choke carbon. White Sea geological mass. Ruins structural fragments.

**Unknown stratum:** At the Hub's deepest layer. Pre-dates the current planetary system. Never explained.

---

#### Player Verbs (5, canonical)

**TEST:** Light interaction before committing. Reveals stability. Costs time. Increases accumulation_load.

**COMMIT:** Fast movement. No information. High risk. Adds load.

**CUT:** Force new path. Major load increase. Permanently alters future terrain for player and others.

**REDISTRIBUTE:** Shift load elsewhere. Local stability + global risk. High-skill play.

**WAIT:** Observe. Pattern clarity increases. Global load continues accumulating.

---

#### Signal Language (6 types, physical-only)

**Set:** The ground tightens and stops moving. Stable, for now.

**Creep** — Slow shifting edges + tension lines. Delayed movement building. Not happening yet. Will.

**Shear** — Grinding textures + directional stress. Two layers moving against each other.

**Sink Memory** — Layered scars + compressed patterns. This ground has changed before. It knows how.

**Reject** — Unstable clusters + mixed textures resisting integration. System cannot process cleanly. Chain reactions likely.

**Lock** — Sudden stillness after movement + new structure forming. Your action has committed. Cannot be undone.

---

#### Event Structure

Accumulation_load triggers. The load decides when the events come. It rises with what the player does and with every rest.

**Entry:** Safe exploration phase. Teaching environment. No stakes yet.

**Minor Event 1 — "First Shift" (~30 load):**
Terrain reacts after player passes through it. No punishment. No blame. Teaches the core rule: your past actions shape the path forward.

**Minor Event 2 — "Someone Else Pays" (~60 load):**
Route collapse or NPC harm tied to an earlier player path. Not explicitly blamed on the player. Just consequence, visible, carrying no explanation.

**Main Event — "The Settling" (~85 load):**
Occurs at Vestal. Kern convergence overwhelms White Sea counter-pressure. Vestal's stability is destroyed. See Vestal NPC section.

---

#### Carriers (behavioral group, not faction)

Always moving. Follow material flows. Create and abandon paths. Avoid stability zones.

**Function:** Guide accumulation, enable traversal, cause long-term instability.

**Subtypes:**
- Runners: Fast, commit-heavy, destabilizing. Short-term path creation, long-term damage.
- Balancers: Redistribute-focused, system-aware. Still cause damage — just distributed.

**Relationship to Vestal:** Mutual dependence and mutual harm. Neither can exist cleanly without the other.

**During The Settling:** Carriers move out. They do not try to save Vestal. They knew.

**Carrier Encounters (sequential — teaching curve, NOT alternative paths):**

*Encounter 1 — The Crosser:* Observational. Player watches a Carrier navigate. Learns Carrier logic from movement alone. The path the Crosser takes becomes a failure point in a later sequence.

*Encounter 2 — The Trade:* Moral temptation. A faster, unstable route is offered. Immediate gain. Future consequence. No explicit warning.

---

#### The Hub

**Access:** Only aligns after The Settling. The cascade from Vestal's collapse changes the pressure map. Before The Settling: inaccessible.

**The last key:** The Kern was where the world ground down its waste. The Maintenance Caste threw the key in to have it crushed. The mill stopped working, and the key was left in the middle of the Hub. See The Story's Real Core and From the Prologue to the Midpoint.

**Structure:**

*Layer 1 — The Recognizable:* Compressed debris from other biomes. Player identifies objects from places they have been.

*Layer 2 — The Record:* Most complete Vault. Correction logs embedded in the material. The grid's attempts to fix itself, preserved in physical form.

*Layer 3 — Still-Functional Node:* Last active correction mechanism. Still processing something pre-cataclysm.

Player choices at Layer 3:
- Leave it alone
- Extract it
- Attempt reactivation

All three create different consequences. None are clean.

*Unknown stratum (deepest):* Pre-dates the current system. No explanation. Never given one.

---

### BIOME 4: THE CHOKE
**Status: UNDER DEVELOPMENT**

*Discussion ongoing. All content below reflects current design state and is subject to revision.*

**Function:** Biochar production via incomplete combustion. Carbon sequestration through controlled burn. When functioning correctly: not CO2 release.

**Biome statement:** "The fire is not wrong. You're standing in the wrong place."

**The 35% O2 Paradox:**
In The Choke, atmospheric oxygen is approximately 35%. The rest of the surface has ordinary air. High oxygen = hotter fires = more complete combustion = CO2, not char. The system was designed to hold burn temperature in a specific range. Degradation = temperature desynch = net carbon release.

**Core tension:** The correct response to fire in The Choke is almost never suppression.

---

#### Human Adaptation (50,000 years at 35% O2)

- Lean, low-fat body composition
- Slower resting breathing rate
- High CO2 tolerance
- Smaller, denser lungs
- Larger irises
- Heat-resistant skin
- Structural particulate filtration

**CRITICAL:** Choke-natives cannot tolerate 21% O2. Going underground (lower O2 pressure) = hypoxic crisis. Their adaptation locks them out of the underground burn chambers. In the outskirts the air is mixed. People from there manage most places, but they can't go down into the deep chambers.

**Above-canopy exposure stages:**
- Stage 1: Euphoria
- Stage 2: Dysfunction
- Stage 3: Seizure / collapse

**Player advantage (non-native):** Player's unspecialized biology is the access key underground. Choke-natives cannot go deep. Player can.

---

#### Signal Language (6 types, UNDER DEVELOPMENT)

**Char** — Ground darkened, texture changed. Biochar forming correctly. Good ground.

**Resin Build** — Sticky, viscous pressure on surfaces. Fire approaching wrong temperature range.

**Crawler Convergence** — Movement patterns in the canopy. Slag-Crawlers redirecting. Follow them.

**Vent Bloom** — Sudden pressure from below. Vent active. UNDER DEVELOPMENT.

**Dead Air** — Total stillness. No particulate movement. Precursor to Carbon Lock.

**The Crack** — Structural fracture in biochar substrate. Load-bearing failure imminent.

---

#### Player Verbs (5, UNDER DEVELOPMENT)

**HOLD POSITION** — Don't move. Wait for cycle.
**PUSH THROUGH** — Commit. High risk.
**FOLLOW THE CRAWLERS** — Defer to Slag-Crawler movement patterns.
**CONTROLLED EXPOSURE** — Partial entry into fire zone.
**VENT-TRIGGER** — UNDER DEVELOPMENT.

---

#### Fauna (UNDER DEVELOPMENT)

**The Slab** — 6m arthropod. Indifference dread. Does not register the player as significant. That is the horror.

**The Draft:** 3m dragonfly. Impaired dread. It comes down through the canopy when the player is light-headed from the air. The player knows they should move, and part of them doesn't believe it.

**The Stitch:** Emergence dread. Dozens emerge after Carbon Lock. Not visible until already present. The player has to keep completely still until they have passed.

---

#### Slag-Crawlers

Revelation flag: **knows_crawlers_deployed**

Not natural fauna. Designed. Deployed as an emergency measure when plant sequestration failed. Maintenance infrastructure. Still doing their job.

---

#### Underground Burn Chambers

Built by the Maintenance Caste. Approximately 50,000 years old.

Choke-natives cannot go deep — their 35% O2 adaptation makes low-O2 environments hypoxic. The chambers have been sealed from the surface population for generations, not by intention but by biology.

**Underground navigation:** Acoustic. Hearing the burn cycle through rock. Unique to underground Choke. Does not overlap with The Kern's signal language.

---

#### Behavioral Groups (UNDER DEVELOPMENT)

**Cycle Walkers** — Move with the burn cycle. Anticipatory. Know when to be where.
**Crawler Guides** — Work with Slag-Crawlers. Intermediary function.
**Lung Burners** — UNDER DEVELOPMENT.

---

#### Lo in The Choke

Lo is from the outskirts of The Choke. Lo is an expert here. Lo knows fire and cycle correctly. Lo does not go wrong within the biome.

**Lo's vulnerability:** Above the canopy, and deep underground. In The Lung event, above-canopy exposure affects Lo first. Lo goes light-headed before Lo notices. The player has to get them down, and Lo lets them. Player may need to navigate without Lo's guidance during this window. At the deep chambers Lo waits at the threshold. Only the player can go down.

**What Lo did (withheld from the player until they get there):** Lo put out a fire to save one person, knowing that it had to burn. The ground became dangerous, and the village paid for it. Lo is not allowed to come back.

**Carbon Lock — Lo's role (UNDER DEVELOPMENT):**
Dead Air precursor → Lo moves INTO the fire (correct response) → player decision: FOLLOW / OVERRIDE / LET GO.
Lo can be maimed at Carbon Lock if player overrides.

---

#### 5 Anchor Events (UNDER DEVELOPMENT)

1. **The Lung** — Above-canopy event. Lo's vulnerability. Player without expert guidance.
2. **The Guide** — UNDER DEVELOPMENT.
3. **The Long Wait** — UNDER DEVELOPMENT.
4. **The Dead Corridor** — UNDER DEVELOPMENT.
5. **The Carbon Lock** — Main event. Dead Air → Lo moves into fire → FOLLOW / OVERRIDE / LET GO.

---

#### Learning Arc

Beat 1: Player suppresses fire → worse outcome.
Beat 2: Wrong burn temperature → ash, not char.
Beat 3: Carbon Lock → char forming correctly. Lo: "This is good ground."

---

#### Hidden Ending: The Clearing

This is the ending for the player who has learned the fire. The player authorizes a burn themself.

Requires: **submit_burn_authorization** flag + additional conditions (UNDER DEVELOPMENT).

---

### BIOME 5: GLASS CRATER
**Status: UNDER DEVELOPMENT**

**Role:** Aftermath biome. A scar. Graveyard of function.

**Core identity:** A place defined by what happened, not what is happening. The system here did not degrade — it ended.

**Core mechanic direction:** Surviving collapse, not understanding system. Player navigates consequence, not cause.

**Dangers:** Unstable ground, glass that cracks, pockets of heat left over from the Breath.

**Settlement proximity:** The Cleft (UNDER DEVELOPMENT — see Settlements)

---

## HUMAN PHYSIOLOGY

50,000 years of biome pressure on the Maintenance Caste's descendants. Three major adaptations across the surface population. Everybody on the surface has calloused hands. Apart from that, populations near specific biomes carry specific traits. The Cleft has always lived on even heat, so the player's body is not adapted to any of the dangerous areas. That helps a little everywhere, and nowhere very much.

---

### Dermal Carapace

Dense, thickened skin over load-bearing surfaces: hands, forearms, soles, outer shoulders. Everybody on the surface has it. The sleepers are older than that, and their hands are smooth.

Calloused hands are unreliable, never numb. They are good at pressure and contact and poor at small changes. The narrator's line for it: "Your hands don't lie. They just don't tell you enough." The thin skin at the inner wrist, throat and face feels what the palm misses.

**Gameplay consequence:** Player touch-based perception favors uncalloused contact. Full-body grounding in the Ruins requires deliberate commitment — not habit.

---

### Acoustic Vulnerability

Sustained exposure to the Singing Ruins' resonance field causes lasting auditory drift. Ruins-proximate populations show degraded signal discrimination — too much pattern-matching compensation has overtuned the noise filter. They move through the Ruins by contact and habit, not signal reading.

**Gameplay consequence:** Player is not adapted — fresh signal sensitivity is an advantage and a vulnerability simultaneously. The Ruins will affect the player more acutely on first exposure. Recovery is faster precisely because there is no pre-burned-in compensation to unlearn.

---

### Adrenaline Crash

After extreme physiological stress — sustained pressure, major exertion, near-death — the body shuts down involuntarily. Not collapsing. Not unconsciousness. A full-body reset: hands stop shaking, vision clears, movement becomes deliberate. Lasts minutes. What follows is calm that does not match the situation.

**Design note:** The crash is not a weakness. The world treats it as normal. It is not treated as dramatic. Lo has seen it before. The only danger is what the player might decide in that window of false calm.

---

## PEOPLE AND TRAVEL

### Population

The numbers are estimates made for the game. Each area is counted as 200 km across.

| Area | People | How they live | Why that many |
| --- | --- | --- | --- |
| The Cleft | 200 | one village in the cliff | Even heat and goats, but limited room. |
| The Choke | 2,000 | about ten villages on old burnt ground | Most plant life, and so most food. The fire decides where people can live. |
| Vestal | 250 | one village on the boundary | The place can't carry any number of people. |
| The Kern | 300 | groups of 10 to 20, always moving | What people leave behind becomes dangerous, so nobody stays. |
| The Singing Ruins | 400 | groups of 20 to 30, far apart | Many people make a lot of noise. |
| White Sea | 100 | on the way across, or along the edge | The ground moves. Nobody lives there. |
| The edges between the areas | 500 | small outposts | Goods change hands where two areas meet. |

Together that is just under 4,000 people, about one per 40 square kilometers. The 480 in the count are far fewer than the people on the surface.

### Travel

Goods go from hand to hand at the edges, and almost nobody crosses a whole area. About one person leaves The Cleft every two or three years. That means about twelve of them are alive somewhere else, and everybody at home knows their names. Lo is one of the few who have crossed an area in the other direction.

**The order is free:** The player chooses which area to go to, and no area is closed. The edge of every area can be managed by anyone and has something worth finding. It gets harder further in. The player can always turn round, leave the area and come back to it later, but that means making the whole journey again. The way home to The Cleft is the exception: it stays closed until the homecoming. The Kern can be visited at any time too. Only the Hub, where the key is, stays shut until Vestal has fallen.

**Warnings:** Lo knows the edge of The Choke and the area they crossed on the way to The Cleft. The rest Lo knows from hearsay. People in the outposts know the area closest to them, and somebody who has moved from The Cleft can warn the player too. A warning is always right that a place is dangerous. Hearsay can be wrong about why. Lo advises against going and comes along anyway.

**Why almost nobody travels:** People know their own place and very little about the next one. What keeps them alive at home is no help anywhere else. The Ruins People could not stand the silence outside. Nobody goes from area to area for a living.

**Why the player can:** The player's body is not adapted to any of the dangerous areas, which helps a little everywhere (see Human Physiology). The same goes for everybody from The Cleft, but they have hardly ever had a reason to go. Lo has crossed an area before and knows what it takes. Now home is getting cold, and somebody has to. The player is not chosen.

**A journey is a chapter of its own:** It takes about half an hour to play. The player and Lo get ready, meet events drawn at random and face one hard choice. Every journey has a price that stays, such as an injury. A playthrough has four to six journeys, and more for a player who goes back to an area. The last one goes to the Hub, when Vestal has fallen. There is no fast travel. On foot an area of 200 km takes about two weeks on good ground, and the ground is seldom good.

**What holds the story together:** The main moments of the story follow how many journeys the player has made, whichever areas they chose. Between the first journeys they come from two sides in turn. The first is about home, such as somebody who has moved away from The Cleft. The next is about the count, and why one unit was struck from the register. What happens in each of them is not written yet. Then Vestal falls, the player finds the key, and the homecoming follows. Every area has something to say about the same two questions: what is missing from the count, and where 200 people can live. Lo and a few other people come back, and the places remember what the player did. Time passes with every journey. The Cleft gets colder, and more people leave.

### Out in the World

**Seeking people out:** The player can seek out people for help, and perhaps trade. Getting to a settlement is sometimes grueling, and it is the player's choice.

**What exploring pays in:** New routes, knowledge that helps, a few rare tools, and places that remember what the player did.

**People who come back:** Lo is the deepest relationship in the game. A few other people come back again and again, with lives of their own.

**How free it is:** Each area has a written frame: what is there, what is never there, what is dangerous and what can be found. Inside it the player goes wherever they want. The LLM fills in details that have no consequences, and what it has said stays true.

**Short fights:** A fight out in the world lasts two to four turns. It has a clear reason and a price: an injury, pressure or something the player loses. It ends when somebody gives in, flees or gets scared. It uses the checks and the pressure that already exist.

**What happens on the way:** The events of a journey are drawn at random from three piles: something calm, something dangerous and somebody to meet. Two dangers never come right after each other. The hard choice comes last.

---

## SETTLEMENTS

Settlements exist only where two or more planetary systems temporarily cancel each other out. The Cleft is the exception (see The Cleft). No settlement is permanent. No settlement is safe.

**Settlement design rules:**
- No faction names
- No profession labels
- Only repeated behaviors
- Social tension = survival disagreement, not ideology
- Roles emerge from behavior, never defined
- Player is not special. Same species. Less locally optimized. Behavioral flexibility is the advantage. The body only helps by not being adapted to one area.
- Settlements change through absence — missing people, closed stalls, altered routes — not through exposition

---

### VESTAL
**Status: v1.0 LOCKED**

*Formerly: The Ribs. All prior references superseded.*

**Location:** Boundary between The Kern and the White Sea.

**Stability mechanism:** White Sea upward geological force + Kern inward convergence pressure cancel each other at the boundary = temporary stability.

**Main Event consequence:** When accumulation_load reaches ~85, Kern convergence overwhelms the White Sea counter-pressure. The two systems that held Vestal in equilibrium now work together against it.

---

#### Vestal NPC — Combined Reader / Debt

**Behavioral signature:** Always presses palm flat to ground before stepping. Others wait and follow.

**Connection arc:**

First time player uses TEST: this person glances, then mirrors the gesture. No verbal acknowledgment.

Later: they TEST first. Player follows.

**Minor Event 1:** Player can save them from a small collapse. Not framed as significant. Easily missed.

If saved: they are in Vestal when player returns. Small behavioral acknowledgment. No verbal recognition.

**Main Event (The Settling):** They hesitate, trying to reconcile what they feel with what they expect. The terrain is altered by the player's accumulated load. They trust the ground the player changed. They die.

**Aftermath:** When player uses TEST in Vestal after The Settling, there is no feedback. Or delayed feedback. Or false feedback. The verb becomes grief.

*This NPC fuses Reader (recognition through repeated contact) and Debt (structural causality — saved once, killed by accumulation). Recognition and causality arrive simultaneously.*

---

### THE CLEFT
**Status: UNDER DEVELOPMENT**

**Location:** Adjacent to Glass Crater. The settlement sits at the crater rim — built into the cliff walls, partially underground, using the crater's residual geothermal gradient for heat.

**People:** About 200. They keep goats. The player was born and grew up here, and everybody knows them. The player's father lives here. He is the old man with the goat in the last scene of the prologue, and he has no name in the text. Lo moved here some years ago, and people disagree about Lo. Some trust Lo, others can't stand them.

**Since the Breath stopped:** People sleep in shifts against the warmest wall and have begun to lie closer to the rock. There are three camps. Some are cutting steps down towards the heat, some want to wait until the Breath comes back, and some want to leave.

**Traces of The Cleft in other places:** People who have moved from there, things they have made, habits and sayings, debts and promises. All four kinds turn up during the game.

**Stability mechanism:** The Eternal Breath (geothermal thermal venting) pushed enormous heat out through the vents and turned the crater floor to glass. Nobody could come near. It created a negative-pressure buffer that kept larger fauna away from the rim settlement. It had always been there. To the people it was everyday life: the heat they slept against and a sound they had stopped hearing. Nobody ever asked why it was there, so nobody knows what to do now. It stopped three days before the prologue begins.

**The exception:** The Cleft stood on one system, and that system has stopped.

**Relationship to the Ancestor Facility:** Until the prologue The Cleft does not know what is below them. By the end of it the player may have told them, and everybody has seen light come up out of the crater floor. The facility is about 50,000 years old. The Eternal Breath masked all acoustic and thermal signatures from below. The walls are already getting cold. That is the crisis.

**Fate:** Destroyed at Phase 3 (midpoint) by the Surface Perimeter Reset, the first step of the facility's startup routine. The Cleft was inside the perimeter. The system did not know the contamination was people. Nobody in The Cleft could have known that it was coming. This is not a villain's act. It is a startup routine.

**Design rule:** The Cleft's destruction must land as tragedy, not twist. Phase 1 establishes attachment (Lo, recognition). Phase 2 introduces doubt (system feels cold). Phase 3 delivers the event. Players who have been paying attention will have felt it coming. Players who were not will feel it as ambush — both responses are correct.

**Living there first:** Before the first journey the player spends about three weeks in The Cleft, about an hour of play, and learns the way around, who sings badly and who can't stand Lo. It gets colder all the time, and the narrator skips the days when nothing happens. The player decides when it is time to go.

**What survives:** Everyone who was not at the rim when the sequence ran. Those who had left The Cleft survive, and what the player said and did decides how many they are. The player's father can be one of them. Nobody gets to know this before the fire. The player and Lo survive because they are down in the facility. The census of survivors is the opening condition of Phase 4.

#### The Weeks Before the First Journey

**They are not used to being heard:** The Breath has roared for as long as anybody can remember, and people in The Cleft have talked over it all their lives. Now it is quiet, and they forget that everybody can hear them. The player gets to know them by the sounds they make. At the homecoming there are fewer sounds, and nobody has to list who has left. Out in the world the player recognises people from home because they talk too loudly.

**A day:** In the morning somebody pulls at the player's foot, because it is somebody else's turn by the wall. On most days two things happen at the same time. The player goes to one of them and hears about the other at the evening meal. At night the player feels the wall with the wrist, and the warm part has shrunk. Five days are played. The third and the fourth follow each other, and the rest are spread over the three weeks.

| When | What happens | What the player can do | If the player isn't there |
| --- | --- | --- | --- |
| Day 1, everybody | **The morning after the light.** The glass round the hatch broke up during the night, and it goes on cracking while it cools. The way Lo marked is gone, and nobody dares to walk there. Everybody stands at the rim and wants to know what the player saw. | Show the disc, the card or the piece. Tell them about the count. Say what the light is. Go down with Lo and try the glass. If the player reads the card out loud, they only wonder who wrote it. Nobody mentions the key. | |
| Day 2, one of two | **The steps.** The woman with the chisel hangs on a rope and cuts steps, and the player holds the rope. The rope is her own, not the one by the goat pen. She strikes three times, stops and listens to the rock. | Cut for a while. Look for a crack that saves work. Ask what she wants down there. | Somebody else holds the rope, and she gets half as far. |
| Day 2, one of two | **Whose goats they are.** Those who want to leave want their goats with them. There are forty-one, and nobody agrees on whose is whose. They ask the player to decide. | Share them out: eighteen go with those who are leaving. Say that the goats stay: they leave without any. Open the pen and see where they go: they go to the man who sings. | Those who are leaving get eleven. |
| The night after, everybody | **The round along the wall.** The woman who wakes people has lost her voice, so the player does it and counts them. One blanket is empty. After the fire the player counts those who are left in the same way. The narrator does not point it out. | Look for the woman who packs. Say that somebody is missing, or that they are all there. She leaves openly on the third day either way. | Somebody else goes round. |
| Day 3, everybody | **The first ones leave.** Whoever moves away gives back what they have borrowed. The woman who packs takes the big pan, and the man who sings thinks that it is his. | Give something back. Decide who gets the pan. Ask them to stay: they leave anyway. Carry something for them part of the way. Shout something after them. It is saved, and somebody says it to the player much later. | She takes the pan. |
| Day 4, one of two | **The rope is gone.** People say that Lo was up before everybody else. The younger brother has hidden it, because the older one wants to go down to the warmth and he doesn't want to be left behind. He never thought that Lo would get the blame. | Tell people what happened. Hang the rope back without a word. Take the blame. Get the brothers to talk to each other. | The rope is back in the evening, and people think it was Lo. |
| Day 4, one of two | **The one who went on.** With eighteen goats those who left have gone on. With eleven or none, most of them turned back, and three went on anyway. One of the three once lent the player a knife, so there is always somebody out there who heard what the player shouted. The woman who packs is alone out there. The player and Lo go and look for her. | Bring her home. Give her water and help her on her way. | Two others bring her home. |
| Day 5, one of two | **The ice.** The water has frozen, and hardly anybody has seen ice before. They all want to slide on it. | Bet on who gets furthest. Keep count. Break up the water for the others. | Somebody has a sore tailbone at the evening meal. |
| Day 5, one of two | **The animal below the goats.** A big animal has lain down against the rock where it is still warm, and it is asleep. The Breath used to keep them away. | Scare it off. Help to drive it away, which is a short fight that can't kill the player. Let it be, which is what Lo wants. | It stays there, and a few days later it is gone. |
| The morning they leave | **The way out.** The path goes past everybody, and they ask for things as the player goes by. Those who are waiting want what is missing from the count, or just the heat. Those who want to leave ask for a place for two hundred people. The player's father comes last, and he gives the player his bowl. | Answer them, or not. | |

The farewell on the path comes before the lines in the White Sea journey that are already written.

**The first morning depends on the prologue:** After a warning more people are packing. If the player showed where the glass holds, two people come home who went down in the night and had almost got there when it started to crack. One of them has hurt a foot if the player remembered the way wrong. If the player was believed, more people want to wait, and they use the player's word for the sleepers. If not, they ask once more. If the player said it was only a hole, they wonder why. If Lo answered, they go to Lo, and those who can't stand Lo keep away. If the player never answered, the woman with the chisel asks again.

**Leaving early, and staying:** A player who wants to leave early comes straight to the morning when Lo's hands have healed. What was skipped happens without the player. After the fifth day nothing new happens. The turns by the wall get shorter, and one morning the player's father has put the player's boots out. The player still decides when to go.

**The people:** None of them has a name. The narrator says what they do, as in the prologue.

| Who | Heard as | Gets out in time if |
| --- | --- | --- |
| The player's father | talks to the goat when he thinks nobody can hear | he is well and something gets him to leave. He looks after a goat for a man who has moved away and owes him two. If the player took his warm place in the prologue he is ill, and the player can give it back on the first evening. Then he gets well |
| The woman with the chisel | three strokes and a pause | she goes down to the warmth whatever the player does |
| The woman who wakes people | "Budge up", in the middle of the night | she hears that her son is alive |
| The man who sings | the same song, wrong in the same place, while he milks | he gets word from his sister, who has moved away with two goats. She sings the same song |
| The woman who packs | unties everything and starts again, every evening | the player helps her on her way on the fourth day |
| Two brothers | quarrel and think that they are whispering | the older one goes down to the warmth, and the younger one goes too if they have talked |

**Why somebody can't stand Lo:** The woman who wakes people had a son at home. He heard Lo talk about The Choke and went there, and she has heard nothing from him since. She still has his blanket. She doesn't talk to Lo, but Lo gets exactly as long by the wall as everybody else. The player can find the son on a journey.

**What gets people to leave in time:** What the player answered in the prologue, news of somebody who has moved away, and what the player did at home. If the goats were shared out, more people can leave. If the player held the rope, the steps get further, and more people reach the warmth. When the player brings news home from a journey, those it concerns leave the same night.

**Also decided:**

- They can't just light fires. Almost nothing grows on the rim, and the dried goat dung is only enough for the food.
- The light from the hatch shines every night. After a few nights nobody bothers to get up and look.
- The player recovers from the fall during the first days, and pressure goes down. Somebody else lies out by the edge in the player's place.
- Nobody dies at home before the fire. People get ill and tired.
- Nobody in The Cleft knows anything about the fire, and nobody says anything that sounds like a warning.

---

### THE CHOKE VILLAGES
**Status: UNDER DEVELOPMENT**

About ten villages on old, stable char. One of them lies beside a shallow burn chamber. Everyone there knows not to go deep. The player can.

---

### THE VENT
**Status: TBD**

**Location:** UNDER DEVELOPMENT.

**Current question:** Keep, rename, or cut entirely. The Vent was originally a geothermal access point settlement — a community built around a stable, directional thermal output. With The Kern and White Sea covering the geological pressure design space, and The Cleft covering the "geothermal-adjacent rim settlement" space, The Vent's niche is unclear. Decision pending after Choke and Glass Crater development completes.

---

## THE COMPANION — LO

Lo is the player's only companion. Lo is they/them and carries a spear. Only the narrator speaks, and the narrator says Lo's lines, the way a game master does. Lo is not a guide. Lo is a world-state mirror. Lo is not all-knowing and is never in the way.

**Where Lo comes from:** The outskirts of The Choke. Lo moved to The Cleft some years ago. When the player asks why, Lo says half of the truth: "I came part of the way with some people trading char. They went home, and I kept going." Lo doesn't say that anything is wrong. The other half is under Lo in The Choke.

**Core rule:** Lo's behavior reflects the state of the world and how far Lo trusts the player, not the emotional state of the player.

**Lo trust scale:** 0 to 100 inside, felt as five steps. The prologue counts in steps, 0 to 5, and starts at 3. A change of 1 in this document is one step.

**What changes it:** Only what Lo sees the player do, never talk. Being kind to Lo gives no trust either.

**How it moves:** Trust grows fast when the player stays steady under pressure and follows Lo when it counts. It falls slowly, when the player keeps causing danger that could have been avoided. High trust makes Lo's warnings earlier and clearer. It never makes Lo right about everything.

**One defining moment:** The sound says safe, and Lo says stop.

**Lo behavior by world_stability:**

- High: Lo anticipates. Makes choices before player asks. Proactive.
- Mid: Lo follows more. Fewer proactive actions. Responsive.
- Low: Lo hesitates. Delayed reactions.
- Critical: Lo reactive only. Reacts late, and is sometimes wrong.

**Lo's mistakes:** They never kill the player or anybody else unless the player could have done something about it.

**Lo's signs in the Ruins:** Lo's body says five things: stop, change direction, wait, go, wrong. Late in the game, with high trust, moving together becomes smooth. Decisions stay risky.

**Losing Lo:** Lo can die or be maimed for good by what happens.

**Lo in The Choke:** Expert, from the outskirts. Lo's instincts here are correct. Lo's vulnerability is above the canopy and at the deep chambers, where Lo can't follow.

---

## PLAYER PLAYSTYLES

Three behavioral playstyles. Accumulate through observed behavior. No menu choice. Player is never told their type. Three hidden counters, one for each playstyle, start in the first scene.

**Anchor:** Stabilizes. Tends toward The Steward ending.
**Flow** — Moves through. Tends toward Usurper ending.
**Listener** — Waits and receives. Tends toward Treaty ending.

**Rule:** Exceptions must exist. Behavioral predisposition can be resisted. No clean lock until late game.

**Contradiction requirement:** Meaningful endings require players to act against type at least once.

**After the prologue:** Abilities are set by the prologue. Later choices under pressure keep shaping them.

---

## ENDINGS

Total distinct experiences: counted again when The Choke and Glass Crater are finished.

Branching is a main feature. Choices open and close whole parts of the game, and some of it is only seen the second time.

---

### Base Endings (5)

**A: The Steward**
The player took the world apart to understand it. The understanding cost more than the world could absorb. But the player knows. Tends toward: Anchor.

**B — Usurper**
The player moved into the space left by what failed. Not rebuilding. Occupying. A new equilibrium, unstable, theirs. Tends toward: Flow.

**C — Treaty**
Negotiated outcome. Something preserved. Something surrendered. Requires action in world_stability band 35–20. Tends toward: Listener.

**D — Severance / Retreat**
The player left. Some things survive without the player in them.

**E — Collapse / Legend**
The player broke something that cannot be fixed. Becomes story. Cautionary or mythic depending on final framing.

---

### Hidden / Rare Endings (7)

**The Maintenance Returns**
The still-functional node at Hub Layer 3 is successfully reactivated. Something broken for 50,000 years begins working again. The player will not live to see what it does.
Conditions: UNDER DEVELOPMENT.

**The Inheritance**
Something passes from the player to a specific person. Not the world. What they inherit, they may not want.
Conditions: UNDER DEVELOPMENT.

**The Weight of Lo**
This one is about grief. Requires that Lo is gone: dead, lost or left behind. The weight is not Lo's.
Conditions: UNDER DEVELOPMENT.

**Lo Goes Home** (working name)
This one rewards closeness. Lo goes home to The Choke to answer for what happened there, and asks the player to come along. Requires the highest trust, and that the player has never used Lo.
Conditions: UNDER DEVELOPMENT.

**The Clearing**
The ending for the player who has learned the fire. See The Choke.
Conditions: UNDER DEVELOPMENT.

**The Correct Math**
All variables balance. The player found the equilibrium. It is technically perfect and it is unbearable.
Conditions: UNDER DEVELOPMENT.

**The Balance**
Rarest ending. Requires acting against behavioral type repeatedly and correctly across multiple biomes. The world does not improve. It holds.
Conditions: UNDER DEVELOPMENT.

---

### Failure State

**The Burial**
Not counted as an ending. A final screen. The player did not fail at the game. The player did not survive the world.

---

## TIME AND WORLD STATE

The narrator is the only voice. It never reports the state of the world from above. No system voice. No radio transmission layer.

**Time communicated through:**
- Settlement change (missing people, closed stalls, altered routes)
- Route loss
- Lo behavioral shift
- What is no longer there

**Rest events** deliver specific world consequences. Named places. Named people. Routes that were open.

---

## TECHNICAL NOTES

**Engine:** GALDR (async AI orchestration, voice-first, no LangChain)
**Voice:** STT en-US. TTS pipeline. All interaction voice-only.
**State:** Pydantic v2. All mutations fail loudly.
**Dice:** D&D 5e-flavoured skill checks gate all state mutations before LLM generation. A failed check changes the story too, and the narrator tells it.

**Written by hand:** The main people, what each settlement is like, the key scenes and the arc of every relationship. The LLM fills in chance meetings, talk on the road, rumors, reactions and small local events.

**Abilities:** Built silently from the player's choices in the prologue. There is no calibration step.

---

*CALLOUSED Master v3.1*
*Biomes locked: White Sea, Singing Ruins, The Kern*
*Biomes under development: The Choke, Glass Crater*
*Settlements locked: Vestal*
*Settlements under development: The Cleft, the villages in The Choke*
*Settlements TBD: The Vent*
*Prologue: the seven scenes in this document. The scene files still hold v3.2.0.*
*Endings under development: all hidden endings*
