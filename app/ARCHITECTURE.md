# GALDR: Architecture Notes

Design decisions, tradeoffs, and the reasoning behind them. Meant to be read alongside the code.

---

## The central problem

Generative AI in interactive fiction has two failure modes:

1. **Too free**: chatbot mode. The AI wanders off-story, contradicts itself, breaks immersion the moment a player asks something unexpected.
2. **Too rigid**: choose-your-own-adventure mode. The author scripts every line. Works at small scale, collapses when players improvise.

GALDR's answer is a strict separation of concerns. The dramatist authors the story graph (nod-regi) and directs the AI's performance in each scene (prompt-regi). Dice and authored rules decide every outcome. The AI narrates the decided outcome and never decides it.

---

## Technical Design Patterns & Observability

Three patterns keep the pipeline before narration lean and testable. In the May 2026 profile, measured on code from before commit `74bff2f`, steps 1-4 took 669ms at p50, almost all of it the intent-matching LLM call. The dominant latency was Azure OpenAI first token (1842ms at p50). The streaming pipeline overlaps later synthesis with playback. The full profile and its date are in the root README.

### 1. Inversion of Control (IoC) & Dependency Injection
`GaldrEngine` depends on **Protocols** (`LLMService`, `TTSService`) and receives its services from the client that builds it: the voice loop, the server, the text runner or a test.
- **Why?** The mock service implements the same protocols, so tests and the text runner run deterministically without API calls. The intent model is passed in as `intent_llm`; without one the engine matches offline. Azure OpenAI, OpenAI with every server that has its API, Claude and the mock are the implementations today. A runtime profile chooses among them.

### 2. Telemetry-First Design
- `TurnResult` carries a `step_latencies` map with the time of intent matching, mechanics, the transition, the ambient and geofence lines, generation, the guards and speech.
- The turn result also reports the model tokens and speech characters the turn used. The journal records them. A client that speaks counts what it sends to its synthesizer, in the characters the provider bills: Azure's markup is counted, and a line read from disk or never sent because a player pressed a button is not. The server synthesizes a line only when a client asks for it, which is after the turn, so it counts that speech in the next turn.
- `TelemetryMiddleware` times every HTTP request, returns the time in `X-Process-Time-Ms` and logs a warning above 500ms.
- Every turn runs on a clock (`galdr.runtime.metering.TurnClock`) that starts when the input is done. The engine marks steps 1 to 4 and the narrator's first token; the voice loop marks the first speech chunk, its synthesis and the start of playback. The engine logs one `[TURN]` line of JSON per turn with the timing and the usage, never the player's words, and the journal records both. `parse_benchmark.py` reads only those lines.
- Each turn's usage counts the narrator's and the intent model's calls and tokens, cached tokens included, the speech characters and the seconds the recognizer listened. `galdr cost` prices a journal with the runtime profile each turn names, and the profile's budget guard can switch to a fallback profile during the evening.
- `galdr eval` (`galdr.runtime.evaluation`) plays labelled intent lines, generated turns and a fixed evaluation prompt against runtime profiles. It matches each line with `GaldrEngine.match_input`, which runs a turn's matching and nothing else, and writes the accuracy, the times, the usage and the cost per profile, with the narrator's answers shuffled for a blind test.

### 3. Strict State Machines
`GameState` is a Pydantic v2 model with `extra="forbid"` and `validate_assignment=True`. 
- Every mutation is validated at write time.
- The state is the single source of truth for a session. It serialises to JSON, a checkpoint restores it, and its dice go on from where the save left them. A save says which version of the game package it is from (`GameState.game_version`), and the engine refuses one from another major version, since the scenes and flags it speaks of may be gone or mean something else. In one from the same major version, a counter or flag that the game has gained since then gets its start value.

---

## One turn: `process_turn`

Every client sends an `InputEvent` (`say`, `choose`, or the `start` signal) to `engine.process_turn()` and gets a `TurnResult` back: the voice loop, REST, WebSocket, the text runner `galdr play` (`galdr/runtime/text_runner.py`) and the golden walker. None of the clients holds a turn rule. The text runner, the voice loop and the server share the order of an evening's turns (`galdr/runtime/evening.py`): what was said while a roll waited is played once the roll is made. A client whose players can cut the narrator short raises `Interrupted` in its sink: the turn stands, the narrator is asked for nothing more in it, and the sink still gets the written lines, of which it says the announcer's. Turns of one session run one after the other behind an `asyncio.Lock`. The order inside a turn isn't arbitrary:

```
1. Intent matching (or the chosen action id)
2. Skill check (if required)
3. Target's entry conditions, then the consequences
4. Node transition, on_enter once, every auto_next hop
5. Ambient line from the cache, geofence line for the node narrated
6. Prompt construction
7. LLM generation, streamed
8. Output guards per sentence, then speech
```

Steps 1 to 4 are written to the session once, before anything is said. Then the engine plans the narration: an opening is read, a generated reply or a short outcome is streamed sentence by sentence through the output guards to the client's sink, and the scenario's listen line answers unmatched input where the scenario asks for it. When the narrator's first sentence is late, a live sink first hears the scenario's written wait line, once per turn. A narrator or speech failure after step 4 is logged and the turn still returns its result. The result reports the nodes entered, blocked transitions, guard events, checkpoints, the end, and the tokens and speech characters used; with a journal, every turn is also written as one JSON line (`galdr/runtime/journal.py`) that `replay_journal` can play back to the same state.

**Why the geofence after the transition?** The proximity line belongs to the scene being narrated. Computed before the transition, a new scene would get the line of the scene the turn left. The ambient line never waits for an outside service: it reads a cache that background fetches fill.

**Why intent matching before skill checks?** Intent matching tells us *which action* the player is attempting. The action definition carries the skill check type and DC. You can't resolve the mechanics before knowing what's being attempted.

**Why skill checks before the LLM?** The dice result is semantic input to the prompt: the AI narrates an outcome that is already decided. "You rolled a 17 against DC 15, with a 3-point margin" becomes "you barely managed it, describe the near-failure". If we generated first and checked dice after, the AI would have to be retroactively edited.

**Why state mutation before prompt construction?** The prompt includes inventory, HP, flags, and world state. It needs to reflect the state after the action.

**Why guards after the LLM?** The prompt shapes generation but the model can ignore it. The guards are deterministic and catch what slipped through, sentence by sentence before speech, and end a reply at the word cap on a sentence boundary.

---

## State-first design

`GameState` is a Pydantic model. Everything that changes the world (consequences, node transitions, inventory) goes through methods on `GameState` or `NarrativeFlags`. There's no direct dict manipulation.

This matters because:

- Invalid state is caught at write time
- The full state is serialisable to JSON at any point (session persistence is trivial)
- Tests can construct any state precisely without mocking
- A turn journal replays deterministically from the session's seed (`replay_journal`)

The tradeoff: Pydantic adds overhead on every mutation. At GALDR's scale the cost is small: in the May 2026 logs, dice, state mutation and the transition took about 1ms per turn.

---

## Intent matching

Exact first (no LLM): a digit is the place in the menu (1/2/3), then the action ID, then a whole line equal to one of the action's written `examples`, each ignoring case and surrounding punctuation. An exact match takes the action with the method `exact` and never calls the model; an example two available actions share names neither.

A written example of three words or more can also stand as a sentence of its own in a longer line, between two punctuation marks: "Wait, what? Is that me?" names the action whose example is "is that me" (`match_sentence`, the method `sentence`). It counts only for a line the intent model answered `none` or was not sure of, or where no model is asked, only when the line names one action that way, and not when the next words begin with a no.

Offline (no LLM): after those steps, content words. Punctuation is removed, words shorter than the language package's `min_prefix` (four letters) and its stopwords ("what" and "that" in `en-GB`, "egentligen" in `sv-SE`) never count, and a word hits a word of the action when either of the two starts with the other, so "wait" hits "waiting" but "searched" does not hit "searching". Hits on the label and id rank before hits on the description, and the best score must be unique, or nothing matches. A bare yes or no matches nothing. This priority order follows how players interact: most reach for numbers first, then keywords.

Online (with LLM): the language package's `matcher.intent_prompt` gives the speaker, the latest dialog lines, the player's line and one `matcher.intent_menu_line` per available action with its examples. Every line a player said goes in as a JSON string, so the prompt marks it as data and no quote or line break can end it early. The model answers a fixed schema, `{"action_id": ..., "confidence": ...}`, with `action_id` limited to the available ids and `none`; the adapters send the schema as structured output (`response_format` with `json_schema` on Azure and OpenAI, `output_config.format` on Anthropic). A model or server that ignores the schema may answer in text, so the parser also reads JSON inside a code block, JSON the token limit cut, and a bare id such as `go_still.` or one in backticks. A named action is taken; an explicit `none` keeps the player in the node without a roll. An answer that names no available action, or JSON that breaks the schema, is a miss: it is logged as an error and journalled as the guard event `intent_miss`, and the offline matcher decides, as it does after a failed call. The confidence is kept on the resolution and in the journal. The intent model is passed to `GaldrEngine` as `intent_llm`; without one the engine matches offline. The runtime profile's `roles.intent` names it, with its temperature and token limit, and `build_services` builds it; `null` there means the offline matcher alone. The engine never reads `.env` or a profile itself, so the same input takes the same path on every machine.

### In a fight

The word matcher has no say in an encounter, since it settles for the best score and a wrong guess there costs somebody a turn or a life. After the exact step a line goes to the place grammar (`galdr/story/combat_grammar.py`), pure functions from the line, the language package's words, the legal and barred choices and the names of everyone and everything in the fight. They give a choice, a question with the choices it stands between, that what the line names is not possible now, or nothing. A clause counts only when the words round its verb say that the speaker does it now, so a new way of saying "I might" is a line that does nothing and not a blow. It holds no word of any language and no action by name. Where several choices fit it asks and never picks, and what it asked waits in memory for the same seat's next line. Each seat's last target and device are kept in memory too, for "him" and "again", and so is whom they have just walked up to; a saved session begins without them, and the journal keeps what each line was read as.

A line that says what the speaker does if something happens is read as an order before anything else, where something can be ordered. "If he leaves I hit him" gives the order. "If he coughs I hit him" is refused with a word on what can be decided in advance, since a blow struck now cannot be taken back and a refusal costs nothing. Where nothing can be ordered such a line is read as any other.

What the grammar finds nothing possible in goes to the intent model as well, when there is one, and the refusal stands only when the model finds nothing either.

A line that declares two things becomes two turns. The first carries the rest of the line in `TurnResult.next`, which the driver plays as the next input, and the engine drops it with a word to the player when the turn has passed on by then. A question, a refusal, a line out of turn and a question about the state change nothing in the session. How many lines in a turn led nowhere is counted beside the session (`patience` in the encounter), and a turn that goes on without its player is in the journal as the choice that gave it up, with the method `patience`.

What the grammar can tell nothing of goes to the intent model, when there is one. That includes a line whose first half the grammar cannot tell, "I bandage Bo and hit the guard": the second half is not played in place of the first, but after it. The model answers one part at a time, `{"action": ..., "slots": {...}, "confidence": ...}`, each limited to an enum of what can be named, and never a choice. `combat_grammar.settle` then puts the parts through the same checks as a line, so the model cannot make a choice that is not legal, and cannot make a deadly blow of a line that says, in words the language package has, that it is not meant to kill. It is also asked when the grammar reads a blow, the rules have a gentler one to take its place, and the line holds words the grammar cannot tell, "I hit him, but gently". Then only its choice between the two counts.

The two-tier approach keeps the engine playable without a connection. Without the API, actions match offline and only written text is spoken: openings, and the fallback line in place of a generated reply. Dice, state and transitions keep working.

---

## The narrator's prompt

`galdr/regi/composer.py` composes the narrator's messages from data in three classes. Stable slots stay the same for the whole game: the language rule, the engine's invariants, the game's identity and rules, and the tone of each result tier. Scene slots stay the same within a scene: the cast present, with each member's direction and `cover` line, and the scene's heading, direction and word cap. Turn slots form the last user message: the player's line once and the decided outcome in words. Stable and scene slots make the system message, so the prefix a provider can reuse is byte-identical between turns in a scene; `validate_order` rejects a stable slot after a scene or turn slot. Every heading and fixed line comes from the language package. `never_reveal` never reaches the composer. Format 1 scenarios and game packages use the same composer.

## Game packages

A game package is a folder of YAML files that `galdr validate` checks and compiles to `build/compiled.json` (`galdr/pkg/`). The engine plays the compiled form and never the YAML. `galdr/pkg/game.py` gives each scene a node for the engine to walk, with its direction, voices, opening and actions, and without conditions or consequences. The package's rules are played by `galdr/rules/`. `PackageRules` decides which actions are offered, whether a scene can be entered and what an action does. Every write goes through the state store (`store.py`), which checks it against the declared type and bounds and never clamps on its own; conditions and values are evaluated in GEL; and the effect interpreter (`effects.py`) runs the effects through a registry of one handler per effect. Counters start at their `start` and flags at their `default`; a migrated game writes `flag_start: legacy_unset`, so its true-or-false and enum flags start unset as in format 1 until its dramatist approves the defaults. `game.py` refuses every part that this engine version cannot play yet; each refusal names the file and, inside an action, the action. `GaldrEngine` takes the package next to the scene view: the prompt is composed from the package, cast directions and `cover` lines included, and the guards read every member's `never_reveal`. `galdr migrate` (`galdr/pkg/migrate_v1.py`) writes a format 1 scenario as a package. Evening 1 of Fröväktarna, migrated when the tests run, matches its goldens byte for byte. The ability weights are whole numbers in tenths in the package; the store adds them to today's character as the floats format 1 uses. Over 1000 seeded walks, evening 1 crystallizes the same scores either way. CALLOUSED's package, `packages/games/calloused`, was written as a package from the start. `galdr play` (`galdr/runtime/text_runner.py`) plays a package, its compiled file or a scenario file as text, with its own lines from the game's language package. So do the voice loop and the server.

## Encounters

A mode is a small state machine in the ruleset's own files, and an encounter is a game's use of it. `packages/rulesets/srd521/modes/combat.yaml` holds the states of a fight: who acts next, who waits for a player, when it is over. `galdr/rules/modes.py` checks it when the ruleset loads: every loop of states must pass an `await` or an `advance`, so a mode cannot run on by itself, and every loop must be able to reach an `advance`, since only that makes the rounds pass. `galdr/story/runner.py` plays it. `begin` puts the combatants up and goes from state to state until one of them waits for a player's choice or an exit is reached; `act` takes the choice and goes on. `limits.steps_per_turn` is a second stop at run time; the compiler refuses a limit the mode's longest turn would break. After `max_rounds` the encounter leaves by `timeout` whatever the mode says.

The encounter is part of the session (`GameState.mode`), so it is saved, resumed and journalled like everything else. While it is played, `PackageRules` offers the mode's actions to the seat whose turn it is and nothing to the others, and the scene's triggers, walks and `after_turn` rest. Seen from the scenes an encounter is therefore one long turn: it begins in one and ends in one, with the exit's effects first and then its `goto`, which is tried like any other. The combatants and their conditions are gone before those effects run, so a check in an exit is a scene's check. When a trigger began it, `EncounterState.fired` holds the triggers that had fired, so neither they nor the hook have the same turn twice. The hit points of a cast member with a stat block have one place in the session (`cast_hp`), which scenes and encounters both read and write. Those of a creature that is only in the encounter are kept with the encounter and go when it ends.

What happens in a fight is data too. `actions.yaml` holds what an actor can do, each action with slots (`weapon`, `target`), a cost and effects. The runner offers it once for every combination of its slots that fits and that the actor can pay for, so the menu is the list of legal moves, and a choice's id says all of it: `attack/batshake/tullare_1`. A combination that makes sense but fails the action's `legal_when`, such as a blow at someone too far away or a second move in one turn, is left out of the menu, and `runner.barred` gives it with its reason. A player who asks for one is answered with the reason from the language package: no die is rolled, no model narrates, and the journal holds the choice as the turn's match, so that a replay gives the same answer. Someone without a player goes by a tactics table (`galdr/rules/tactics.py`): the first row with at least one step on the actor's own menu is done, a step that cannot be done is skipped, and a journalled draw named `choice` settles between equally good targets. So nobody does what the rules would not let it, and no model chooses. `rules/attack.yaml` and `rules/damage.yaml` say what an attack does: the roll against the armour class, the damage through immunity, resistance and vulnerability, and what 0 hit points mean for a player character and for a creature. They are written with the same effects and the same GEL as a game's own, and `RulesContext` runs them. The engine knows what an attack roll is, and it keeps hit points and the two counters of death saves, but it holds no action and no condition by name.

A game changes any of it in a `rules.yaml` of its own, whose entries replace the ruleset's by name or are added to them. `Ruleset.changed_by` lays them over the ruleset and `game_ruleset` gives what is played, checked as a whole by the same checks as a ruleset on its own. Each part of a `Ruleset` remembers the file and place it came from, so a fault is reported where it stands, also when the game's change makes the ruleset's own file fail. The part a game has written is compiled with the package and is in its content hash.

A game can also give everyone in a fight numbers of its own (`numbers` in `rules.yaml`, `OwnNumber`), such as mana or morale. An action costs one as it costs a part of the turn, and rules read and set one as a field of an actor. What someone begins with is worked out when it is asked for, from what no fight changes, and only a number that has changed is saved: with the combatant, or with the player character when it is `lasting`. A session saved before the game had the number therefore goes on. The number itself is in the turn's effects, and the narrator is given one of the number's words when it comes to another. `galdr prove` does not follow what a number comes to, so in the walk a condition on one can go either way.

What the narrator hears of a fight is a list of facts in words, collected as the rules run. Beside attacks, wounds and conditions it is told whether any other roll in a rule was made or failed, and what an opponent did with an action the game has written, by the action's `told` or else its label.

A player character whose player is away for the evening is in `GameState.away`. The runner plays its turn where it would have waited for a choice, by the table `party.yaml` names, and the announcer's desk takes the character as nobody at the table, so none of its rolls wait. The seat of an input is checked against `GameState.seated` before the turn is played. `Evening.said_meanwhile` gives a client the inputs that need no player, among them what lets a resumed session go on when it waits for somebody who is now away. The journal keeps who was away with every turn.

An encounter can also have a clock, effects that run as each round begins, and actions of its own, which stand last on the player's menu. Both may change the game's flags and counters, which a ruleset's rules may not, since a ruleset knows no game. The effect `exit` ends the encounter by a named exit when the effects beside it have run. What the clock says is said after the narration of the turn that ended the round. If a turn in a fight stops with an error, the session is put back as it was before the turn.

`conditions.yaml` says what a condition does to a roll, seen from the one who rolls or from the target, and which conditions it brings with it. `galdr/rules/conditions.py` adds them up when a check is made: any number of advantages and any number of disadvantages cancel to one plain roll, as the SRD says. A game's own condition can also add a number to a roll or to an armour class, once for each of its levels, and so can a weapon or the `plus` of a check in a rule. The ruleset uses none of these. A condition can end at the start or the end of someone's turn, and the runner ends it there. The encounter keeps everyone's conditions, death saves and what is left of the turn (`CombatantState`). When it ends only those marked `lasting` stay, which today is death.

Where everyone stands is kept with the encounter: a zone for each combatant and a list of the pairs in melee. `galdr/rules/spatial.py` counts the steps between zones and holds the two changes a rule can make, `place` and `engage`; a combatant that moves is out of melee with everyone it leaves. The rest is the ruleset's: `range_bands` in `ruleset.yaml` names how many steps a weapon reaches, `rules/move.yaml` gives the opponents their opportunity attacks, and `rules/attack.yaml` puts two in melee and gives a shot from there disadvantage. Those attacks are resolved inside the move that draws them, so no reaction ever waits for a player. An encounter without zones has every distance 0 and nobody in melee, so none of this comes up in it.

A player character reacts by a standing order, so that nobody is asked in another's turn. `orders` in `actions.yaml` lists the moments a player can say in advance that their character does something at: which menu can be ordered, which slot whoever sets it off fills and what it costs. A rule says that the moment is there with the effect `moment`, and `move.yaml` does so before the mover is gone. `galdr/rules/standing_orders.py` lists what can be ordered now and carries it out, inside the turn of the one who sets it off: it spends the reaction, tells that the order goes off and runs the action's own effects. What cannot be paid for or done then is left undone and costs nothing. An order takes nothing of the turn it is given in, so it is given without a roll or a word from the narrator. It is kept on the one who gave it (`CombatantState.order`), one for each, until another takes its place or the encounter ends. The menu does not list the orders, since they are said and not chosen from a list. A game can have moments of its own, or none, in its `rules.yaml`.

A turn's facts (`TurnResolution.facts`) are the same events in the language package's words, without a number. They go into the narrator's request in place of the line that says no roll was made, so the model tells of the blow the rules have already dealt. When a trigger begins an encounter and an opponent acts before any player, those facts are kept apart (`trigger_facts`) and told on their own, after the opening of the scene they belong to. The written lines of an exit (`closing`) come after the narration of what ended the encounter.

## The announcer and the roll that waits

In a game with `announcer` in `game.yaml` a second voice says what the rules decide. Its lines are collected with the written lines while the rules run (`TurnOutput.lines`), so each stands where it happened, and they are said before the narrator's reply. Every fact the narrator is given has a line of the announcer's under the same key, and a test keeps the two lists alike. The words come from the language package. The narrator gets the facts and never a number.

A player who hears the odds should be able to change their mind, so nothing may be rolled before they have answered. A turn is therefore played up to its first roll. There `read_back` (`galdr/rules/announcer.py`) says the action and the band of the odds and raises `Waits`. The session goes back to where the turn began, and the engine keeps the line, the action it was matched to and what has been said so far. The result carries `window`, and the client sends the next line, or the signal `window_closed` when nobody has said anything. When the roll is let go the same turn is played again from its start on the same dice, and what the table has already heard is left out. Each line carries the number it was said in (`SpokenLine.number`), since the lines that close a turn are moved behind the narrator only when the turn is over. A stopped roll has drawn nothing and changed nothing. What a line in the window means is read in `galdr/core/window.py`, before the engine's own commands and the matcher. The journal keeps how each line was taken, so a replay needs no clock.

A game with `narration` has its turns in an encounter told in two parts. The runner notes how far the turn had come when somebody no player plays, or the round's clock, took over (`TurnOutput.own`), with a copy of the session as it was then. The engine plans the replies from that: the player's facts and that copy go into the first request, so it cannot give away what the announcer has not said yet, and the rest into the second. The guard against a false hit or death reads each part by itself. Where the others' part is written, `tell` adds the creature's own line after the announcer's and no second request is made. Where all of it is, `act` has the announcer name an action that no line came of, and a turn that ends the encounter in another scene asks for the arrival there without the facts. Which of several lines comes next is counted in the encounter's state. How a turn is told is fixed as it begins (`Desk.narration`), because a turn that waits for a roll is played again from its start and the lines already heard are dropped by number.

A game can let its players roll dice of their own (`announcer.physical_dice`). A roll of a listed kind then waits twice: after its read-back, and until its player has said what the die shows (`ask_die`). The face takes the place of the engine's in `resolve_check` and no die is drawn, so the engine's next draw is the same whatever the players rolled. The turn is played again from its start here too, with every face said so far kept in `Desk.faces`. Silence never ends this second wait.

What can be spent on a roll is the ruleset's. `actor.fields` in `ruleset.yaml` names what a player character has or not, and `actor.spent_for_advantage` which of them gives advantage. A rule sets such a field, and a scene calls the rule. The engine has no name for any of it.

Rest is built in the same way. The hit dice are a number in the ruleset's `rules/rest.yaml`, one that starts at the character's level and lasts between scenes, and a short and a long rest are rules a scene calls. `outside_encounters` on a rule keeps it out of the fights. `level_up` is an effect of the engine's own, since it changes what the ruleset reckons from: the character's level, which `progression.yaml` turns into a proficiency bonus and more hit points.

A sound (`cue`) takes a place among the lines too. `TurnResult.cues` holds the name of each and how many segments are said before it. A client that plays speech as it comes gets the sounds only with the finished result.

## The prover

`galdr prove` plays a package on the engine itself and not on a model of it (`galdr/prove/`). `GaldrEngine.resolve_input` holds steps 1 to 4 of a turn, everything that decides where the game stands, and the telling comes after it. `ProofEngine` calls the first without the second, on a copy of the session, and a chooser decides what each check and roll gives. Because the rules, the triggers and the routes are the game's own, there is no second set of rules that can drift from the first.

The exhaustive walker (`walker.py`) goes the shortest ways first from the start of the evening. In each state every seat takes every action on its menu, walks to every room among the exits and says a line that means nothing there, with every tier a check can give. Two sessions are the same state when they stand in the same scene, the same `once` triggers have fired and everything a condition can read is the same; `reads.py` works that out from the compiled expressions. Hit points and the conditions that outlast a fight tell states apart only in a game that reads them outside its fights (`standing.py`); there every way out of an encounter is taken once for each way the player characters can come out of it, and in a game without fights the hit points its scenes take and give are followed as they are. What a rule in `rules.yaml` reads is no expression of the package, so a rule that a scene calls counts as reading all of how the player characters are when it names hit points or conditions and sets a field that is read. `has()` asked of nobody and a write to the visits of a place nobody has come to stop the turn, so those tell states apart too. A counter that conditions only compare with constants is told apart only as far as they can tell, so a counter that grows for ever still gives a finite walk. After each new state the narrator's request is composed too. A request that cannot be composed is the error `no_reply`, since the table would hear only the fallback line, and composing it again with a `secret` variable at its other values shows whether the request depends on it. The way to a state is a shortest one, and every finding is reported with it. An encounter is not played: the walk puts it up, as one state, and goes on from it by each of its exits, whether or not its rules can reach that exit from there. One with a clock or actions of its own is gone through round by round (`fights.py`), since those can change what the scenes read; a condition on the fight itself may then hold or not, and the walk goes both ways, and an own action's check is also tried with the conditions the fight can give. What a player character can spend on a roll tells states apart only where a condition reads it or reads the odds; a check is then taken both with it spent and without. Ways through fewer encounters go before shorter ones, so what has only a way through an encounter has none round it. Such a thing settles no proof until a random run, which plays its encounters, has met the same; the proof is open, and its note names the exits. A turn is played in at most `MOST_WAYS` ways before its next roll is played at its ends only. When the walk may not have met everything, because it was cut, a turn stopped with an error, a roll was played at its ends or a rule reads a player's own words freely, what it did not meet is called open and never impossible (`Walk.unseen`).

A walk keeps at most 20 000 states. At the first state it has no room for it ends, without going on from the rest of those it kept (`Limits.early`, which the command uses unless `--states` is given): it is cut then, whatever it would still meet, and going on from all of them can take many minutes. Each `never` and `at` that a cut walk left open is then walked for on its own (`slices.py`). It is the same walker on the same engine, and only the names the condition reads, and what those are set from, tell states apart. Flags, counters, visited scenes, the turns in a scene and the `once` triggers that have run can be forgotten. A condition that reads something forgotten goes both ways, by the same three-valued logic as a condition on a fight, and a value or a condition in an encounter is never guessed: what it reads is kept, and the walk begins again. Whatever the game can do is therefore among the ways of this walk, so a condition it does not break is proven. A break it finds may need something the game cannot do. The way is played again with nothing left out until the first supposition that is wrong; the names that show it wrong are kept, and the walk begins again. When none is wrong and the engine breaks the condition on the same way, it is broken. When the engine stops with an error there instead, the condition is open and the report lists the error with its way. All walks for one condition share a budget of 30 000 turns, and what is not settled by then is open.

The random walker (`random_walker.py`) goes first and plays whole evenings, encounters included, through `process_turn` on the mock services, with the session's own seeded dice. It keeps the first run and turn that came into each scene and took each action. That is a witness: it proves a scene reachable or an action alive where the walk leaves that open, and no finding calls something missing that a run has met. A persona is a rule for what to do next: take anything, take what has been tried least, talk past the scene, or do the same thing again. The share of a persona's runs that reach an end is the odds of that end for a table that plays like it. A run that meets an error, a narrator that cannot be asked, an endless trigger chain or a broken invariant is written as a turn journal, and `galdr prove --replay` plays it to the same failure.

`galdr test` (`playtest.py`) runs what the package itself holds under `tests/`: playthroughs with forced dice and written narrator replies, and lines that are read through `resolve_input` as in play and scored. The matcher's answer holds an action and a confidence and no other field, so no line can set a difficulty or a tier.

`galdr edit` (`galdr/edit/`) draws a package as a map in the browser. `reading.py` reads the YAML files one by one with the package's own loader and schemas, so the map can be drawn from a package that does not compile; a file that cannot be read keeps its last readable version. `asking.py` plays one turn on the prover's table and records the messages the engine composes for the narrator, so the page shows the real prompt and no copy of its rules. `server.py` listens on 127.0.0.1 only, and the page asks it every 0.7 seconds whether a file has changed. No model is called, and the only files written are the box positions in `.editor/<part>.layout.json`.

## Skill checks and narrative quality

A check resolves under the game's ruleset (`galdr/rules/checks.py`): a d20 plus the ability modifier, and the proficiency bonus where the ruleset gives one, against a difficulty class. The ruleset is data in `packages/rulesets/` (`galdr/rules/rulesets.py`), so the engine holds no ability or tier name of its own. Under `galdr-classic`, the rules format 1 has always played, the tiers are:
<!-- ruleset galdr-classic@1.0.0 tiers -->
- `spectacular` (success): a natural 20, or a margin of 10 or more
- `solid` (success): a margin of 5 to 9
- `narrow` (success): a margin of 0 to 4
- `failure` (failure): a margin of -10 to -1
- `disaster` (failure): a natural 1, or a margin below -10
<!-- /ruleset -->

`srd521` holds the checks and the combat rules (Encounters above) of the SRD 5.2.1: pass or fail, saving throws, skills with proficiency, advantage and disadvantage, contests and group checks, and a natural 20 or 1 decides nothing unless the game sets `naturals_on_checks: crit_tiers`. The tiers go into the prompt as directorial language. The prompt gives the tier in words only, never the roll's total or the DC.

Under `galdr-classic` a natural 20 and a natural 1 decide the tier whatever the modifiers. A natural 20 from a character with a modifier of -3 still produces a spectacular outcome: the dice gods intervened. This is a deliberate theatrical choice.

Every die comes through one random number port (`galdr/rules/rng.py`). `keyed` dice derive each face from a hash of the session's seed and the draw's place in the session, so a check with advantage shows the same first die as without it; `stream` dice draw from the session's random generator, as format 1 always has. A save keeps the draw count and the generator's state, so a resumed session does not roll its first dice again.

---

## Guardrails

Two layers:

**Layer 1: prompt-level (pre-generation).** The prompt lists no forbidden topics. A cast member's `never_reveal` is never sent; the model gets the `cover` line instead. The scene's own direction says what must not be revealed.

**Layer 2: output guards (post-generation).** `galdr/regi/guards.py` checks every generated sentence before it is spoken, never a written opening: the safety floor by stem from the language package (self-harm, sexual violence, sexual abuse of children; a game can add stems and never remove one), the scene's forbidden topics by their content words, word-for-word overlap with `never_reveal` and with the system message, numbers the author did not write, a sentence in another language, an outcome told after input that resolved no action, a hit or a death the announcer has not said, and the word cap at a sentence boundary. A stopped sentence is replaced by the language package's fallback line once per reply and journalled as a guard event. The guards match words. A paraphrase passes, which is why `never_reveal` stays out of the prompt. A correct sentence can also be stopped.

The split exists because prompt instructions are probabilistic (the LLM can ignore them) while the guards are deterministic. Hard safety requirements need the deterministic layer.

---

## Voice and geofence

`VoiceParams` on each node defines pitch shift, tempo, emotion and reverb level. Every segment of a turn carries the voice of whoever says it, so the announcer and each cast member keep a voice of their own, and it is passed to TTS with every synthesis. A package binds each voice to a name at each speech provider (`voices.yaml`), and the language package says which language is spoken. A scenario file names no provider's voice and is read by the synthesizer's own narrator. Azure Neural TTS turns emotion into an SSML style where the voice has one and tempo into the prosody rate. It uses the pitch only for a voice that has a binding, so a scenario file sounds as it always has. ElevenLabs reads the binding, else the runtime profile's voice, and nothing else but the reverb. Reverb is applied as post-processing via scipy fftconvolve on the raw PCM.

Playback runs at the sample rate each synthesizer states. With `audio.keep_written_lines` in the runtime profile, the voice loop reads written lines from `app/speech` once they have been spoken (`galdr/runtime/speech_cache.py`). The synthesizer's `recipe` lists everything that decides how a line sounds, and a hash of it names the file. The narrator model's words, also when they are repeated, and written lines that insert a player's words always go to the synthesizer. A voice's `min_delay_ms` holds audio that is ready until that long after the player's line, and the journal writes the holding (`timing.held_ms`) apart from the latency.

A game's sounds (`voices.yaml: system.cues`) are files in the package's `sounds` folder. The engine tells a sink that plays sounds (`PlaysSounds`) when the telling comes to one, and `galdr.runtime.sounds` plays it while the narrator is still being asked. The next line waits until the sound has ended.

A service that fails never ends an evening by voice. A line that cannot be made or played is logged and left out. A recognizer that fails raises `RecognitionError`, and the loop asks it again a second later: silence lets a waiting roll go, and a failure is not silence. The log says how much was said and heard, never the words.

Before each line the voice loop asks the engine what may well be said (`engine.expects`): the names a player can say where the session stands and the phrases the engine answers by itself. Azure gets them as a phrase list. The engine also says when the scene takes the next line as it is, and the recognizer then waits out longer pauses.

`geofence.py` calculates the Haversine distance to the GPS anchor of the node being narrated. With `sources.geo` on and a position sent over REST or WebSocket, the distance gives the narrator a proximity line from the language package (`prompt.geo.arrived` inside the radius, `prompt.geo.approaching` while the signal is above the threshold) and the reverb passed to TTS. The thresholds are game data under `sources.geofence`. GPS triggering is planned and not built: no position activates a node or advances the story. The voice loop sends no position. Linear reverb falloff was chosen over exponential because outdoor performance is unpredictable and linear is easier to tune during field testing.

---

## The server

`Tables` (`galdr/api/tables.py`) holds a table for each session: an engine of its own with its own budget, the evening, the clients that listen and the latest lines that can be read aloud. REST and WebSocket are two ways to the same table. A turn goes through `Table.hear`, which does what the text runner does with a line: a phrase from `meta.quit` saves and closes the session, an empty line only lets a waiting roll go, and a line whose speaker is unknown is asked about instead of played. Every client at the table is told of every turn. Replies are numbered, and a client that has been away asks for those after the last one it got. A client that does not take a reply within five seconds is disconnected, so that it comes back and asks. When a line said while a roll waited has no known speaker, the roll is told first and the question comes after it. A test plays the same twelve lines through the text runner, REST and WebSocket and compares the `TurnResult` after each.

No speech is made until a client asks for a line by its number. The answer is a WAV file at the synthesizer's own rate, with the reverb the voice loop gives it, and a line that several phones ask for is synthesized once. Each session has a synthesizer of its own, since one makes a line at a time. The next line a player says gives up the speech that player's phone was waiting for. Recorded speech goes to the runtime profile's recognizer and never to the language model. A recording is recognized to its end, pauses included, with the phrases the engine expects.

`MAX_CONCURRENT_SESSIONS` limits how many sessions there are, and one that nobody plays is closed after `SESSION_IDLE_MINUTES`. A table whose evening is over takes no room and is kept for five minutes, so that its last lines can be read aloud. A group has one table: whoever opens its name while it plays comes to that table, so two tables never write the same save. Names that differ only in capitals are the same group, as they are the same file on Windows and macOS.

The budget guard follows the group: a group that stops and comes back within twelve hours goes on with the same cost, and on the fallback profile if the guard has switched. The line a scenario says while the narrator is late (`wait_line`) is left out, because a reply is sent whole.

A group's own keys (`GroupKeys`) live in its table and are gone when the table is closed. While the group plays, its name only opens the table for somebody who has the same keys; other phones use the page's link. They are never written to the journal or the save. A log record factory replaces them in everything that is logged while they are held, also in the messages of a provider's library (`galdr/api/access.py`). Such a group plays only on a runtime profile with `residency: eu`, and on none of the server's own keys.

---

## What's deliberately missing

**No database.** Sessions live in memory. Saves are JSON files written atomically by `saves.py`, and turn journals are JSONL files. A scenario file is saved at its checkpoints. A package is saved in a file per group that holds the player characters once and each package's part under its id. It is written when a turn has been decided, before any of it is told, and again when it has been told, so nobody can take back what they hear by closing the program. A roll that can no longer be stopped is kept with the turn that asked for it, and it waits the next evening too (`GaldrEngine.waiting_turn`).

**No accounts.** The server has one access token, which everyone who plays on it shares (`ACCESS_TOKEN`). Without it the server answers only its own computer, and it refuses a request that names another host, comes from another site or says that a proxy has passed it on. A server behind a proxy needs the token anyway, since a proxy need not say so. The page's own files are served by name, with a content security policy that allows nothing but this server. A session is reached by its UUID, so whoever has the token and a session's link sits at that table.

**No visual editor.** A dramatist writes a scenario as JSON (format 1) or a game package as YAML (format 2). `galdr validate` reports every issue with its file and line. `galdr schema` exports JSON Schemas for completion in a text editor.
