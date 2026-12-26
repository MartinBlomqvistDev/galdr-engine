# GALDR Engine: Scenario Authoring Guide

**For anyone who writes or extends a GALDR scenario.**
This document is self-contained. You do not need any other project context to write or extend a GALDR scenario.

---

## What This Is

A GALDR scenario is a **directed graph of nodes** stored as a single JSON file in `app/scenarios/`. Each node is a scene. The player moves through the graph by taking actions. The AI narrator generates dialogue within each scene, but the graph topology (what exists, what leads where) is fixed by the author.

**The author controls:** what exists, what the player can do, where choices lead, when state mutates.
**The AI controls:** how narration sounds: word choice, texture, emotion. Dice and the author's rules decide every outcome before the AI narrates it.

Scenarios are loaded by Python class `Scenario` (Pydantic v2). Every field name below matches the Python model exactly. An unknown or misspelled field stops the load with an error that names its path, for example `nodes.the_dark.actions.0.targt_node`; required fields that are missing also cause a load error.

---

## Game Packages (format 2)

The JSON scenario format described in the rest of this guide is format 1, which every client plays. Format 2 is a game package: a folder of YAML files that the engine validates and compiles. The text runner `galdr play`, the voice loop and the server play both. CALLOUSED's prologue is a package, `packages/games/calloused`; its earlier version, `app/scenarios/calloused_prologue.json`, is format 1. Every field of every file is listed in [`PACKAGE_REFERENCE.md`](PACKAGE_REFERENCE.md), which is generated from the schemas in `app/galdr/pkg/schemas.py` and therefore always matches them.

| File | Holds |
| --- | --- |
| `game.yaml` | id, version, `engine_api`, ruleset and its options, language, players, modes, start scene, evenings, the narrator's identity and rules, how a fight is told (`narration`), turn policy, sources, limits, budget, and the earlier packages whose exported state it reads (`reads`) |
| `state.yaml` | declared counters and flags (true or false, an enum, text or an actor) with bounds, start values, `secret`, `player_text`, `export`, and what the narrator is told about them (hidden unless written); hooks |
| `party.yaml` | roles with their proficiencies, and player characters with their hit points, armour class and starting items |
| `cast.yaml` | every cast member by id; `narrator` is required; `never_reveal` goes only to the output guard and needs a `cover` line that the model gets instead; `statblock` names the block of one who has hit points |
| `content/statblocks.yaml` | what the creatures of the encounters are in the rules: side, hit points, armour class, initiative, abilities, weapons, the attacks of a Multiattack, the tactics table that steers them, the damage types they are immune, resistant or vulnerable to, and the written lines said of them in a fight |
| `content/items.yaml` | the weapons and devices someone in the game can carry: a weapon's damage, a device's charges and what it does |
| `content/tactics.yaml` | what anyone no player plays does on its turn in an encounter, as tables of rows tried from the top |
| `encounters/<id>.yaml` | one encounter per file: the mode it is played in, who is in it, how many rounds it lasts at most, what happens as each round begins, what the players can do in it beside fighting and where each exit leads |
| `rules.yaml` | optional: how the game's checks and encounters differ from the ruleset's, as outcome tiers, rules, actions, menus, conditions and modes that are added or put in place of the ruleset's |
| `voices.yaml` | an abstract voice per id with its tempo, pitch, reverb, the speech service's `emotion` and `style`, and a binding per provider |
| `sounds/<name>.wav` | optional: the audio of a sound that `voices.yaml` names |
| `scenes/<evening>/<scene>.yaml` | one scene per file: title, present cast and a voice per member for this scene, direction, written opening, actions or a `route` onward, an entry condition, the scene's own turn policy, triggers, entry effects |
| `lang/<locale>.yaml` | overrides of the language package's keys, and words for ids of the game's own, such as `reason_words.<id>`; the engine's invariants cannot be overridden |

A package with something from another work in it, such as a stat block from the SRD, also has an `ATTRIBUTION.md` that says what comes from where, under which licence and what is changed. It is for whoever reads the files; the engine does not read it. `packages/games/fyrstationen` has one.

Rules for the YAML in every file:

- Only `true` and `false` are booleans. `on`, `off`, `yes`, `no`, `y`, `n`, `True` and every other word stay text, so `end: yes` is an error, not a yes.
- Numbers are plain decimals. Dates such as `2026-11-27` and times such as `1:20` stay text.
- A key appears once per mapping. Anchors and aliases (`&name`, `*name`) and tags (`!!binary`, `!custom`) are not allowed. A key is text or a whole number; write `"true":` in quotes when the key is the word.
- Ids are lowercase ASCII letters, digits and `_`, starting with a letter.
- A scene is referred to as `evening/scene`, or as `scene` from another scene in the same evening folder.
- Every file starts with its `schema` line, such as `schema: galdr/scene@2`.
- An unknown field, a wrong type or a missing field stops the load with the file, the line and, for a misspelt field, the closest field name.

The compiler then resolves the references between files and lists every broken one with its file and line: the start scene and each evening's start (which lies in that evening's folder), a scene's `id` against its file name, `present`, opening speakers and `line` effects against `cast.yaml`, every `goto` and every scene's `route` against the scenes, a scene's `voices` against `voices.yaml`, `set` and `add` against declared flags and counters (a literal gives a bool flag `true` or `false` and an enum flag one of its values; any other value is an expression), every expression and `{{ }}` hole against the names it can read (see Expressions below), each package under `reads` against a folder of that name next to this one, each cast member's `voice` against `voices.yaml`, each character's `role` against `party.yaml`, and a language override against the game's language and the engine's language package for it: an overridden key must be one the engine reads, and its text may use only that key's template slots. `proofs.yaml` and the files under `tests/` are checked the same way: every scene, action, variable and expression in them must exist and fit. They are no part of the compiled package, so a changed test never changes the content hash. A package holds only these files and its `ATTRIBUTION.md`; any other file, including the parts later engine versions read (anything in `content/` but `statblocks.yaml`, `items.yaml` and `tactics.yaml`), stops the load, so nothing looks as if it were in play when it is not. The result is `build/compiled.json`, the form the engine plays; it never reads the YAML. Its `content_hash` is the SHA-256 of the compiled content, so the same source gives the same hash on every machine, and comments or the order of keys do not change it.

The `galdr` command does this and more. Run it from `app/` as `python -m galdr.cli`, or as `galdr` once the project is installed:

- `galdr validate <package>` checks a package, prints every issue with its file and line, and on success writes `build/compiled.json` and prints the content hash. Given an engine language package folder such as `packages/lang/sv-SE`, it checks that instead. With `--profile eu` it also stops a voice without a name at the speech provider of that runtime profile, or of the profile its budget guard switches to. It also prints lint warnings, which stop nothing: one for an action without `examples`, and one for a scene where every action leads on to another scene however it ends, so that the group cannot do anything there and stay. An outcome tier with no effects written keeps the group in the scene, and an `if` leads on only when both `then` and `else` do.
- `galdr prove <package>` walks every way the package can be played and prints a report; see Proofs and tests below. It exits with 1 unless every way was walked, every proof is proven, nothing is an error and no random run failed.
- `galdr test <package>` plays the package's own playthroughs, matches the lines players may say and resolves the ruleset's own cases; see Proofs and tests below. It exits with 1 when something did not give what it must.
- `galdr edit <package>` opens a map of the package in the browser: every scene and every way between them. It follows the files, so a scene saved in an editor or by a coding agent shows up on the map by itself, and a file that is half written keeps what it last held until it can be read again. Pick a scene or a way to see its text, what the narrator would read in that turn, and what is wrong with it. The page is in Swedish. It writes no package file; where you put the boxes is kept in `.editor/` in the package folder. `--port` picks another port and `--no-browser` only prints the address.
- `galdr schema <kind>` prints the JSON Schema of a file kind for completion in an editor; `galdr schema --all <dir>` writes every kind, and `galdr schema --reference` prints the field reference.
- `galdr play <game>` plays a package folder, its `build/compiled.json` or a format 1 scenario file as text at the keyboard. Each line is one turn; `Name: line` speaks for a seat. In a game with several player characters a line without one of their names is no turn, and the runner asks who says it; the end words and the questions the engine answers itself, such as "vad kan vi göra", need no name. `--seed` sets the dice, `--profile` picks the runtime profile (`mock`, the default, needs no keys; see Runtime Profiles below), `--show-direction` prints every request the narrator gets, `--mock-reply` gives the mock narrator its words and `--journal` writes every turn to a JSONL file, each turn with the runtime profile it ran on. A profile's budget guard runs here too, with the game's `budget.max_sek_per_evening` as the ceiling when the game has one, and its switch is written as `engine_lines.play_budget_switch`. Without a `--mock-reply` the mock says `engine_lines.play_mock_reply` in the game's language. The runner's own lines (the title with the seed, the options, what the engine decided and the end) come from the game's language package under `engine_lines.play_*`, so a Swedish game is played without an English line from the engine; a quit word from `meta.quit` ends the session.
- `galdr replay <game> <journal>` plays each session of a turn journal again on the mock services, with the session's dice seed, and stops at the first turn whose matched action, dice, effects or scenes differ from the record; it exits with 1 when a session differs. What the engine read out of a line, an action, a walk to another room, whom it talked to or a no to a question, is taken from the record and not read again. A masked turn is replayed without its words (Player text below).
- `galdr mask <journal> <out> --language <locale>` writes a copy of a turn journal without the players' words, for publishing.
- `galdr cost <journal>` prices every turn of a turn journal with the runtime profile the turn names, VAT included, and prints the cost by narrator, intent model, synthesis and recognition, the forecast for the evening against the budget, and any switch the budget guard made. `--profile` prices turns that name no profile, such as journals written before metering; `--ceiling` gives the game's ceiling.
- `galdr eval --profile <name> --out <folder>` plays evaluation sets against one or more runtime profiles (repeat `--profile`). Every profile is loaded and its services built before the first run, so a missing key or package stops the command before any profile has been paid for. `--intent` is a JSONL file of labelled lines (`id`, `node`, `text`, `label`, the action id or `none`, and optionally `uncertain` and `seat`); each is matched in a fresh session on its node, without a roll or narration, and scored against its label. `--turns` is a JSONL file of turns (`id`, `node`, `text`), each played as one turn in a fresh session on its node with the same dice for every profile. Both need `--game`. `--prompt` is the fixed evaluation prompt (`app/tests/fixtures/eval_prompt_sv.txt`), whose turns go straight to the narrator. The folder gets `results.json` with the accuracy over all lines and apart for the lines marked uncertain and the rest, the intent and first-token times, the tokens and the cost of the model calls with VAT (speech is never priced, since nothing is spoken) per profile and per row, `blind.md` with every profile's answers under shuffled letters, and `blind_key.json`, which says which profile wrote which letter. The sets and the output hold players' lines in full; keep them out of the repository.
- `galdr migrate <scenario.json> <package>` writes a format 1 scenario as a package folder, all nodes in one evening (`--evening`, default `evening1`), then compiles it and checks that the engine can play it. It takes the format 1 types that the earlier CALLOUSED and Fröväktarna use, the conditions `flag` and `lo_trust` and the consequences `set_flag`, `set_time`, `visit_location`, `modify_pressure`, `modify_lo_trust`, `add_item`, `crystallize_stats` and `modify_hp`, and stops with the node, the action and the type at anything else, so nothing is dropped without a word. `global_system_prompt` becomes `direction.identity` word for word; `system_prompt` becomes the scene's `direction`; each node voice becomes a voice and each speaking character a cast member; `stat_weights` become `add` on `counter.vikt_<ability>` in tenths; a format 1 flag set to text becomes an enum whose first value `unset` is where it starts; each node's `description` and the scenario's `description` and `author` stay as comments. An action's `description` becomes its `narration` and its `examples` stay empty, so every migrated action gets the lint warning until the dramatist writes some. A node's `context_hint` and biome go into the direction as text, with the lore and loot hints. A nonzero `pressure_base` on a biome never changed the state, so it stops the migration, as it does for CALLOUSED's earlier prologue. `geo_lat`, `geo_lon`, `geo_radius_meters`, a written `wait_line` and an empty `listen_line` or `fallback_line` (silence) have no place in a package and stop it too. A folder that already holds files is written into only with `--force`.

The smallest package that validates is `app/tests/fixtures/packages/skeleton`: `game.yaml`, `cast.yaml` with the narrator, `voices.yaml` and one empty scene.

Every word the engine itself says, prompts or matches lives in an engine language package, `packages/lang/<locale>/lang.yaml` in the repository; `en-GB` and `sv-SE` ship. The engine's key registry (`app/galdr/pkg/lang.py`) fixes which keys a package holds and which template slots each text may use, written `{{ slot.name }}` and said by the template engine (Templates and dice below). A missing key stops the load, nothing falls back to another language, and a key the engine does not read is reported as unknown with the closest key. A game changes a text in its `lang/<locale>.yaml` under `override`, by dotted key such as `engine_lines.listen`; the engine's invariants (`prompt.invariants.*`) cannot be overridden. The intent model's prompt is `matcher.intent_prompt` with the slots `speaker` (the seat that spoke, or the player character), `history` (the latest dialog lines before this one, as many as `turn_policy.history_turns`, each a `prompt.history_line`, or `matcher.intent_no_history` when there are none), `text` (the player's line) and `menu` (one `matcher.intent_menu_line` per available action, whose `examples` slot is `matcher.intent_examples` when the action has examples and empty otherwise). Every line a player said goes in as a JSON string, quotes and line breaks escaped, so the prompt can mark it as data.

The narrator's prompt is composed from the package and the engine language package, in three classes. The system message holds the stable slots, which stay the same for the whole game: the language rule (`prompt.language_rule`), the engine's invariants (`prompt.invariants`, without the one against numbers when `turn_policy.numbers_aloud` is true), `direction.identity`, `direction.rules` and the tone of each result tier (`prompt.tiers`); then the scene slots, which stay the same within a scene: every member in the scene's `present` as an item that starts with `- ` and its name, followed by its `direction` and its `cover` line, and the scene's heading with its `title`, its `direction` and the word cap (`max_words`, else `limits.max_words`; a lower one for a fight, `limits.combat_words`, stands last in the turn). The heading and the word cap are there in every scene, also one without direction. The last user message holds the turn: the player's line once with the actor's name and the decided outcome in words, never a number. Every heading and fixed line comes from the language package, so a Swedish game gets a Swedish prompt and an English game an English one from the same engine. `never_reveal` is never part of any prompt; the model gets the `cover` line. The game's rules come before the scene, and after the scene's direction comes only its word cap. The turn also holds the visible state, as `state.yaml` puts it into words, and each player character with how hurt they are; where more than one cast member is present, the scene lists the speaker tags the model may use.

Write `version: 2` under `direction` in a new game. The narrator is then told to begin every passage with its speaker's tag, and the cast's lines in the history carry the same tags in place of names, in every scene. What was said after the player's line in the same turn, such as a cast member's written answer, is given after that line with the note that it has been said, so the narrator goes on from it. An outcome that comes before a scene's written opening is told in the scene it happened in, with that scene's cast and direction, and the word cap stands last in every turn. The narrator is told never to make up a thing, a button, a way or a person the players could make use of. A line that is none of the scene's actions is answered with what the scene has: the narrator gets the labels of what can be done there, tells what the player notices when they try something, is told which rooms the group can walk to from there, and in a fight is told whose turn it still is and that the line hits and moves nobody. When the group comes to a room it has been in before, the narrator gets the player's line with the arrival.

Version 2 also decides what the narrator remembers. `turn_policy.history_turns` counts players' lines, each with everything said after it, where version 1 counts single lines. A player's earlier line stands under the character's name. What the engine answered a line with stands after it, such as "Gå ut, stämmer det?" or that something can't be done now, so that a refused line isn't told later as if it had been done. The state comes in two parts: first what the turn changed, then what the players already know, with the instruction to mention it only when the line is about it. After an action that has been told in written lines the narrator gets 25 words at most, and it is told that only this action has happened when the line said more. When a trigger moves the group on, the player's line is answered first, in one or two sentences, in the scene they are leaving. A line that calls on another player character, or on somebody who isn't in the scene, is said to nobody present: "Viggo, ser du något?" isn't a line to Ruth. A new scene forgets who was talked to in the last one.

Without the field, or with 1, the history has names, the prompt has no rule for tags, a written answer stands in the history before the line it answers, and such an outcome is told in the scene the players come to. Models then tend to write out who is speaking, and the voice reads it aloud.

In a game where the narrator is the only voice and tells what the others say, write `one_voice: true` as well. The scenes still list everybody who is there, with their directions, but only the narrator has a tag.

`packages/games/fixture_ship` is a small Swedish package in the repository that shows the format and grows with the engine.

Every generated sentence passes the output guards before it is spoken, sentence by sentence and never on a written opening or line (the one exception, a written line that inserts player text, is under Templates and dice below). In order: the safety floor (the language package's `guards.safety_floor_stems`, each stem matching a word that starts with it, so `självmord` also catches "självmordet"; a game adds stems with `safety_floor_stems` in its `lang/<locale>.yaml` and can never remove one); the scene's `forbidden_topics`, each caught when a sentence holds every content word of the topic in any form; words in a row from a cast member's `never_reveal`, which never reaches a model (as many as `guards.overlap_words`, or the whole text when it is shorter); `guards.direction_overlap_words` words in a row (12 in both language packages) from the narrator's own system message, which is the prompt leaking, a longer run so that a short line the direction gives to be read out, such as the text on a screen, may be said; any number unless `turn_policy.numbers_aloud` is true or the number is written, as written, in the game's identity, rules or the scene's title, direction or opening (a number after `=`, `<` or `>`, such as `lo_trust = 0`, is a mechanic value and does not count); a sentence of at least `guards.language_check.min_words` words with too few of the language's marker words, or one of any length that holds at least two of `guards.language_check.foreign_words`, the common words of other languages, and more of them than of marker words; when the player's input resolved no action, a sentence that holds both a content word of one of the scene's action labels in any form (shortened as a forbidden topic's words are, so the label "Bryt upp luckorna" also catches "Luckan") and a stem of `guards.contradiction.resolved`, such as "Luckan glider upp."; and, in a game with an `announcer`, a sentence that says somebody was hit or died when the dice said otherwise (The announcer below); and a sentence with `guards.overlap_words` words in a row from a line that has been said in the same turn, such as a cast member's written answer, or a shorter sentence that is all there in one. Last comes the word cap: no sentence begins once the scene's `max_words` is reached, and one that would take the answer more than a quarter over it is not said. A stopped sentence is left out, the language package's `engine_lines.fallback` is said when nothing of the answer is left, and each stop is a guard event in the turn's result and journal (`safety_floor`, `forbidden_topic`, `never_reveal`, `direction_overlap`, `numbers`, `language`, `unresolved_outcome`, `contradiction`, `repeated`, `word_cap`). Nothing is said in place of an answer that only repeated what had been said. When the model stops without ending its answer, the sentence it was writing is never said either: the answer ends at the sentence before, as with the word cap, and the fallback line is said when nothing was. In a scene with several cast members the model may hand a stretch of its answer to one of them with a speaker tag, such as `[styrman]`: the guards read the sentence without its tags, and the fallback line is said by the first member in `present`, also when the whole answer was given to someone who is not there. What the model writes before a first tag that is the narrator's is a remark about its task and is not said (`before_tag`). A stop of the model is a guard event too: `token_cap` when the narrator's token limit (the word cap in tokens, scaled by `narration.tokenizer_percent` and never below `narration.token_floor`) cut the answer, `refusal` when the model or the provider's filter refused, `model_stop` for any other reason the provider gives. The guards catch word choice and not meaning: a paraphrase of a secret passes, which is why `never_reveal` stays out of the prompt, and a correct sentence can be stopped by mistake.

Outside sources are off by default and a game turns each on in `game.yaml` under `sources`: `daylight` (the phase from sunrise and sunset at the players' position, or from the local clock without one), `weather` (needs a position) and `geo` (the players' position against a scene's place). Where each daylight phase begins is game data under `sources.phases`, and the geofence's thresholds under `sources.geofence`; the words come from the language package (`prompt.ambient`, `weather`). The outside services are asked in the background with the position rounded to two decimals, their answers are cached for the runtime profile's `ambient.cache_seconds` and a request is given up after its `ambient.timeout_seconds`, and a turn never waits for them: a slow or failing service is a warning in the log and the line leaves the weather out.

A scene can say more about how it is played. The first member in `present` speaks the scene's generated narration, and `voices` gives a member another voice from `voices.yaml` in this scene only, such as a whispering narrator in a dark room. `route: {goto: scene, pause: seconds}` moves the players on without input once the scene has been entered, after the pause; a scene with a route has no actions. After each turn the `after_turn` hook runs and then the `triggers` of the scene the players stand in, at the end of any `route`. What a trigger says before its `goto` is said before the next scene's opening, and a trigger whose next scene cannot be entered does not run; it is tried again after the next turn, and the triggers after it are still read. `enter_when` is a condition the scene must meet before anyone can enter it; a move into it that fails is reported and the turn stays where it was. `unmatched_input` and `outcome_on_scripted_entry` override the game's `turn_policy` for this scene. A scene that reads no opening is told as an arrival by the narrator, also when written lines have just said how the players came there. `arrival: written` leaves it at those lines; when nothing written was said on the way, the narrator still tells the arrival. A `save` effect in `on_enter` makes the scene a checkpoint, and its `line` is what the voice loop says after saving.

`game.yaml: rooms` lists the rooms of the game world, each with a spoken `name` and `spoken_aliases`, as for cast members. A scene says which room it is in with `location`, and `exits` maps each room the group can walk to from here to the scene it arrives in; the compiler checks that the scene lies in that room. A line that is one of the language package's `meta.back` phrases, such as "gå tillbaka", leads to the room the group last came from when it is among the exits. A line with one of the `meta.go` phrases and a room's name, such as "vi går upp på däcket", leads to that room when it is among the exits. When the line names several rooms it is the first one after the words for going. A room that is not among the exits is reached by an action: when one the speaker can take leads to a scene in that room, or has the room's name in its label, the line goes on to the matcher, and the action's check decides whether the group gets there. So "vi går ner i källaren" can take the action that breaks open the cellar door, and a failed check leaves the group where it is. Without such an action the player hears where they can go, "Härifrån kommer ni till däcket.", and it costs no turn; in a scene with nowhere to go the line gets the rule for unmatched input. The rooms the group can walk to stand last among the choices, for a player who asks what they can do and for a client with buttons ("Gå till däcket", with the id `walk.` and the scene). The intent model is given them too, with their `spoken_aliases`, so a line without any of the words for going, "ut i friska luften med oss", can be a walk. A room's name in a line that is not about the group going moves no one. That is a sentence with a question word, or with a negation before the words for going, one about someone else who goes, one that tells a cast member to go, and one that names only the room the group stands in; each goes on to the matcher. The words that decide it are the language package's `matcher.no_walk`, `matcher.group_words` and `matcher.other_words`. The probe runs after the meta commands and before the matcher, and asks no model. When it finds a room that is not near and there is an intent model, the model reads the line before the player is told where they can go. An action's own example, said word for word, takes that action before the probe. Any seat can walk the group, and the whole group goes. Walking runs no action's effects and no check: a way that needs a check stays an action and is not listed as an exit. Going back undoes nothing; the state and everything said stand. A revisit is an ordinary entry with the scene's `on_enter`, a trigger with `once` does not fire again, and a scene with a written opening gets a short generated arrival instead, since the opening is said only once: the first time the group stops there, so a scene a trigger sends the group on from at once keeps its opening for later. The lint warns about a scene where every action leads on (decision 38).

The engine plays a package from its compiled form, and plays its rules as written: GEL decides which actions are offered (`available_when`) and whether a scene can be entered (`enter_when`), and the effect interpreter runs `on_enter`, an action's `do` and the outcome of its check. A package plays when it keeps to what this engine version holds; anything else stops the load with an `err.not_playable` issue that names the file and, inside an action, the action. The ruleset is a package in `packages/rulesets`: `galdr-classic@1.0.0`, the skill check format 1 has always rolled, or `srd521@1.0.0`, the checks of the SRD 5.2.1 with saving throws, skills, proficiency, advantage, contests and group checks, and the rules of a combat (Encounters below). `galdr validate` types every check against the game's ruleset: its kind, ability and skill must be the ruleset's, a check against a difficulty needs a `dc`, advantage needs a ruleset that has it, and each outcome is one of the kind's tiers or the group `success` or `failure`; a tier without its own list takes its group's. An option the game sets must be one the ruleset declares, and the game's language must have a word for every ability, tier and odds band of the ruleset, in the engine's language package or the game's own `lang/<locale>.yaml`. Contests and group checks roll with or against actors, so they stop the load until actors are played. `dice` chooses where the dice come from: `keyed`, a hash of the session's seed and the draw's place in the session, or `stream`, the session's random generator as format 1 rolls it, for games whose goldens were recorded that way. Before the die is rolled the engine counts the check's odds, which the outcome reads as `check.odds_permille`, and their band as `check.band`. A scene's written opening is read segment by segment, each segment in the name and the voice of the cast member who speaks it, and each goes into the dialog history under that name; the speech synthesized for a whole turn in one block is still in the voice of the scene the turn ends in.

Every write goes through the state store, which knows only what `state.yaml` declares. A write to an undeclared name, a value of the wrong type, a counter written outside its `min` and `max`, or player text longer than its `max_words` stops the turn with the name. `set` and `add` on a counter first apply its `overflow`: `clamp`, the default, keeps the value inside the bounds, and `error` stops the turn. Counters start at `start`, flags at their `default` and actor flags at `none`. With `flag_start: legacy_unset` in `state.yaml`, which `galdr migrate` writes, a true-or-false or enum flag starts unset instead, as in format 1: `flag.x` holds once it has been set true, `not flag.x` once it has been set false, and a condition that reads an unset flag does not hold. `counter.pressure` and `counter.lo_trust` are declared counters like any other; they are the names format 1 gives its two counters. A few names live where today's character and world keep them until the ruleset becomes a package in step 6. An ability weight `counter.vikt_<ability>` counts in tenths, so 3 adds 0.3 to the ability's weight. A visit `counter.besok_<location>` marks the place visited, and the counter's `label` is the place's name in the state and in the reported effect (`galdr migrate` writes format 1's `location_name` there, and stops on a place given two names). `flag.time_of_day`, an enum, is the world's time of day; under `legacy_unset` it starts as `morning`.

A flag reaches the narrator only through the `narrator` text for its value, `true` and `false` included, and a counter only through the first of its bands whose `when` holds. The narrator never gets a key.

The effects that play are `set` (a literal or an expression), `add`, `grant` with an item's `name` and `description`, `damage` and `heal` with an `amount`, a whole number or an expression such as the total of a `roll`, `crystallize`, which ranks the ability weights, `goto`, `save`, `line`, `if` with `then` and `else`, `for_each` over a list (`{for_each: {in: party, as: pc, do: [...]}}`, with the item a bare name inside `do`), `roll`, whose named result the effects after it read, `check`, a check inside effects with the same outcomes as an action's, `keep_line` (Player text below), `direct`, which tells the narrator something for this turn (`{direct: {text: "The lamp flickers."}}`), `start`, which begins an encounter, `level_up` (Rest and levels below), and `exit`, which ends one from its clock or from an action of its own (both under Encounters below). A `goto` in an outcome is tried before that outcome's effects: when the target's `enter_when` does not hold, the move is reported, the turn stays where it was and none of the outcome's effects run. A `goto` inside `if`, `for_each` or a nested `check` is tried after the effects. A `goto` in `on_enter` stops the load, since a scene moves on by `route`. `grant`, `damage`, `heal` and `crystallize` act on their `target`, a player character's id, and without one on the player character who took the turn, also in a trigger, in `after_turn` and in the next scene's `on_enter`. The `target` of `damage` and `heal` may also be a cast member with a `statblock`, whose id must therefore not be a player character's. When the game starts nobody has taken a turn: in a game with several player characters, one of these effects without a `target`, a check or an ability weight in `on_session_start`, in `on_scene_enter`, or in the `on_enter` of the first scene and the scenes its `route` leads to stops the load. Each change is reported in the turn's result and journal in the language package's words, and a secret or player text is never named in a report. `reads` waits for the save files of a later step.

Ruleset names, abilities, skills and outcome tiers are checked against the ruleset once rulesets are packages.

### Expressions

Conditions, a `set` or `add` value that is not a literal, a roll's `plus` and every `{{ }}` hole are written in GEL, the engine's expression language. The compiler type-checks each one and reports an error with its file, line and column. GEL has whole numbers, `true` and `false`, text in single or double quotes and `none`, the actor that is no one. The operators are `+`, `-`, `*`, `//` and `%` on whole numbers (there are no fractions), the comparisons `==`, `!=`, `<`, `<=`, `>` and `>=`, which do not chain, `in` and `not in`, `and`, `or` and `not`, and `if c then a else b`. `all(x in party: ...)`, `any(...)` and `count(...)` run over a list. The functions are `min`, `max`, `clamp`, `abs` and `len`, and those that ask the world: `mod(actor, ability)` (the ability modifier), `prof`, `proficient`, `has`, `has_item`, `visited`, `distance`, `engaged_with`, `zone` and `cover`. Of the last group this engine version plays `visited` everywhere, and `mod`, `has(actor, condition)`, `distance`, `engaged_with` and `zone` where something is read in an encounter: in a device's actions, a tactics table, an encounter's clock and own actions, and `rules.yaml`. Outside the fights `has` plays too, for a condition that outlasts one, and of a player character `name`, `hp` and `hp_max` can be read there (After a fight below). Any other call stops validation with `err.not_playable`, in `proofs.yaml` too. An expression is at most 2000 characters, 256 parts and 32 levels deep.

A name is a path in a namespace or a bare name. `flag.<id>` and `counter.<id>` are the package's state, `scene.id` and `scene.player_turns` the scene being played, and `memory.<package>.<name>` what an earlier package exported. In an action `speaker`, `actor` and `addressee` are bound. Each is `none` while nobody has spoken or nobody is spoken to, and a condition that then reads its `name` does not hold. An action's outcomes can also read `check.odds_permille`, the chance the check had in thousandths (0 to 1000), and `check.band`. A quantifier's variable and a named roll result are bare names inside their rule; there is no `local.`, and a bare name may not take the name of a namespace, `party` or a name already bound. Text compared with an enum flag or an id is checked against its values, so a misspelt value is an error with the closest one.

A `set` value is a literal when it is `true`, `false`, a whole number or, for a bool or enum flag, a bare id. Any other value is an expression, so literal text is quoted inside the YAML string: `{set: {flag.name: "'Aran'"}}`, while `{set: {flag.guide: speaker}}` stores the actor who spoke.

A flag can be `text` or `actor` as well as true or false or an enum. A text flag marked `player_text` holds a player's own words, saved word for word up to its `max_words`, which it must have. Secrets and player text never reach a model: either one in a counter band's `when`, or in a `{{ }}` hole in a narrator text, a direction, a cover, an action's label, examples or narration, or a `direct` effect, stops validation. A written `line` effect may say player text when it has a `fallback` (below); a secret in any written text stops validation too. A secret value goes only into a secret variable, and player text only into a `player_text` flag. `export: true` on a flag or counter lets a later package read it when that package names this one under `reads` in `game.yaml`. Reading a name that is not exported stops validation, and an exported secret or player text stays marked in the reading package.

### Templates and dice

A `{{ }}` hole holds one expression, and the template engine says its value: text as written, a whole number in digits, an actor or a cast member as its `name` (`none` as nothing), an enum value through the language package's `enum_words`, and a list joined with its `list_join` (`Ines, Pia and Bo`). The enum's words are looked up by the enum's name and then by its last part, so `{{ actor.hp_band }}` finds `enum_words: {hp_band: {unhurt: unhurt, ...}}`. True or false and a roll's result cannot be said, and an enum without a word for each of its values cannot be said either; each stops validation with its column. Write `{{ if flag.door == 'open' then 'open' else 'shut' }}` to say a choice in words. A line whose template renders to nothing, or to blanks only, gives no segment.

A template that inserts player text belongs in a `line` effect with a `fallback`: written words, without player text, that are said instead when the rendered line breaks the safety floor or one of the scene's `forbidden_topics`. The breach is journalled as a guard event (`safety_floor` or `forbidden_topic`) with the rendered line as its sentence. A `line` with player text and no `fallback` stops validation, and so does a `fallback` on a line without player text. An opening and a save line have no fallback, so they cannot insert player text.

The language packages' own texts are templates too, and they read only `slot.<name>`, the values the engine gives each text, such as `{{ slot.name }}` in `engine_lines.resume`. A slot a text does not have, or any other name, stops the load.

A roll's `dice` is a dice string: `NdS` rolls N dice of S sides, and `kh` or `kl` with a number keeps that many of the highest or lowest, so `2d20kh1` is advantage and `2d20kl1` disadvantage. Lower case, no spaces, no leading zeros, 1 to 100 dice of 2 to 1000 sides, and fewer dice kept than rolled. A modifier is not part of the string; `plus` adds it. A broken dice string stops validation with the column where it breaks.

Written text is said through the template engine in play: an opening and a line aloud, an action's label and examples to the player and the matcher, and its narration, a narrator text and a `direct` effect to the narrator. An opening is filled as the scene is entered, before the player character has done anything there, and an action's narration as it is chosen, before its effects run. An opening segment that renders to nothing is not said. A narrator text that renders to nothing is not told. A save line holds no template. Neither do a direction and a cover: they stay the same through a whole scene, so that the model's provider can reuse that part of the prompt. What changes from turn to turn goes in a narrator text in `state.yaml` or in a `direct` effect.

### Player text

`keep_line: {text: flag.<id>, speaker: flag.<id>}` in an action's `do` or outcomes keeps the line the player just said. Its first words, up to the text flag's `max_words` and cut at a word boundary, go into a text flag marked `player_text`, and the player character who said it into an `actor` flag: the seat's character, else the party's only character, else `none`. A text flag that is not `player_text`, a speaker flag that is not an actor, or a `keep_line` in `on_enter`, a trigger or a hook stops validation. A `player_text` flag without `max_words` stops validation too (decision 34); there is no default.

The journal keeps the whole line (decision 20), and the answer when the engine asked a question before the action ran. `galdr mask` empties both for publishing, with every written line that inserted it and every guard event that quotes it, unless the line is exactly one of the language package's `meta.quit` phrases or its yes and no words, punctuation and case aside. `galdr replay` plays a masked turn without its words: the reported change of a `keep_line` names the flag and the speaker, so the kept line is compared on those, and the replay says that the words were skipped.

### Voices

`voices.yaml` holds the voices, and `voice` in `cast.yaml` says which one each member speaks with. Every line is spoken in the voice of whoever says it:

```yaml
schema: galdr/voices@2
system:
  announcer: {tempo: 1.05, bind: {azure: {voice: sv-SE-HilleviNeural}}}
voices:
  narrator: {tempo: 0.95, reverb: 0.05, bind: {azure: {voice: sv-SE-MattiasNeural}}}
  marta: {pitch: 0.1, bind: {azure: {voice: sv-SE-SofieNeural}, elevenlabs: {voice: the-voice-id}}}
```

`bind` is the voice's name at each speech provider: `azure` for Azure AI Speech and `elevenlabs` for ElevenLabs. Azure uses `tempo`, `pitch` and an `emotion` it has a style for. `pitch: 0.1` raises the voice by 5 percent. ElevenLabs uses only the binding. `reverb` is added on this machine, when the runtime profile has `audio.reverb`. `min_delay_ms: 3000` holds a voice back: in a turn that answers a player it is heard three seconds after the line at the earliest, and an answer that took longer is not held. Give a scene its own `voices` to have a voice wait only there. The language that is spoken and listened for is `tts.language` and `stt.locale` in the language package.

`galdr validate <package> --profile eu` finds every voice without a name at the profile's speech provider. The voice loop does the same before it starts, and plays no game with such a voice.

`python app/voice_play.py --game <package> --profile eu` plays the game by voice. While a roll waits, the loop listens for the game's `window_ms`, and silence lets the roll go. With one microphone and several player characters it cannot hear who is speaking, so it asks when the line needs a player: "Vem var det som sa det, Hanna eller Bo?".

The recognizer is told which names to listen for: the player characters, the cast members present, the rooms, the items and, in a fight, everyone in it and its zones, each with its `spoken_aliases`. It also gets the phrases the engine answers by itself. Write the names as the players will say them, and give what they say for short as an alias. Two cast members in the same scene's `present` can't have spoken names that begin with the same word. A name that begins with one of the language's small words, such as "the woman with the chisel", is a description and is compared as a whole, so she can stand next to "the woman who wakes people".

#### A button for each player

`--buttons` gives each player a button: a key, a pedal or a USB button that sends one. The evening begins with a roll call, in which each player presses and says whom they play. After that a press opens the microphone for that player and silence closes it, and nobody is asked who spoke. A press while a roll waits holds the roll until the player's line has been read; a press without a word lets it go.

A press while the narrator speaks cuts the narrator short. The announcer is never cut short, so what the rules decided is always heard. An opening that was cut short still counts as read, and "repetera" says all of it. A written line in the narrator's or a character's voice can be cut short too, so let the announcer say what the players must hear (`announce`), or put it early in the opening. With one player every key opens the microphone.

#### Saving an evening

The voice loop saves a package at every turn, before the outcome is told, in `app/saves/groups/<group>.json`. `--group` names the group and is `table` when it is left out. `galdr play --group <name>` uses the same file, so an evening begun by voice can go on at the keyboard. The next time, the loop asks whether to go on. On a yes it says the scene's opening again, as the session makes it now, and in an encounter also how the player characters are and whose turn it is. Silence or an unclear answer gets the question once more and then counts as a yes. The dice go on from where they were.

A roll that its player could still stop is not there the next evening. A roll that could not be stopped is: a character who has to resist something makes that roll when the group comes back, and what had already happened in the turn stands. The line that led to it is in the save until the roll has been made. When a new version of the game keeps the same major number, a save from an earlier one still works, and a counter or flag it did not have gets its start value.

The player characters belong to the group: they follow it from one package to the next as they were last saved. A group that begins a package anew gets them back as they first came to that package, and the file as it was is kept beside the new one, as `<group>.before-<date>-<time>.json`. The group's evenings in other packages are left as they were, wounds included. The narrator's history is not saved. The model starts the next evening from the scene and the state alone.

#### Several evenings

A group can stop anywhere and go on another day. A story that is written to be played over several evenings lists them in `game.yaml`, in the order they are played, and every evening but the last has a scene that ends it with `end: evening`:

```yaml
# game.yaml
start: hamnen/kajen
evenings:
  - {id: hamnen, start: hamnen/kajen}
  - {id: till_sjoss, start: till_sjoss/morgonen}
```

```yaml
# scenes/hamnen/natten.yaml
schema: galdr/scene@2
id: natten
title: Natten
opening: [{narrator: Ni somnar i hytten.}]
end: evening
```

What the scene says is told, play stops, and the group's save says which evening is next. When the group comes back and wants to go on, the next evening begins in its first scene as if they had just come there: `on_enter` runs, the opening is said, a `route` is followed and the scene's triggers are read. A trigger can therefore send the group on to one of several mornings, and the opening of the scene they leave is then not read. Nobody has said anything yet, so a trigger that begins an encounter waits for the first turn, and so, with several player characters, does one that acts on whoever spoke, as `damage` without a `target` does. In the game's first scene all triggers wait for it. Flags, counters, kept lines, the characters with their wounds and belongings, the places visited and the `once` triggers that have fired are as the group left them. The turns in the scene count from zero, and there is no room to go back to. `on_session_start` runs only when the game begins.

`end: true` ends the story, in whichever evening it stands. A group that comes back after that begins the game anew. If a later version of the game turns that scene into `end: evening` and adds an evening, a group that had stopped there goes on with it.

An evening's `start` lies in the folder with the evening's id, but its scenes may lead into other folders. A scene therefore belongs to every evening that can come to it, and `galdr validate` works that out by following every way on from each evening's first scene. A scene with `end: evening` that only the last evening comes to is an error, since no evening follows. When an earlier evening can come to it too, it ends whichever evening the group is on; in the last one that is the end of the story, and `galdr validate` warns of it. It also warns when nothing in an evening leads on to the one after it. In a game with several evenings the first one starts where the game does, and a scene's id is used once in the whole game, whatever the folder.

#### When somebody cannot come

`players: {min: 3, max: 4}` in `game.yaml` lets three play a game with four characters. The group says who is away as the evening begins: `--away Kestrel` in `galdr play` and the voice loop, a box to tick on the server's page. The announcer says that the character is along without a player, and the narrator is told so in every turn. Nobody can speak for the character, no question is put to it, and the rolls it makes never wait. In an encounter it acts by a tactics table of its own, `tactics` in `party.yaml`:

```yaml
# party.yaml
pcs:
  kestrel: {name: Kestrel, role: smed, tactics: hammaren, items: [stridshammare]}
```

The table is written as the opponents' are (Tactics tables below), but it chooses from the menu the player would have had, devices with `item` and the encounter's own actions included. Like any player character it can be hurt and die. In a game with encounters a character without `tactics` cannot be left without a player, and `galdr validate` warns of it. Heroic Inspiration that is passed on goes past a character whose player is away.

Who is away is asked for every evening and is not carried over from the last one. A fight, or a roll that could not be stopped, may have been saved while it waited for somebody who is now away. It then goes on by the table as the group comes back. A player who drops out in the middle of an evening is only away from the next time the game starts. Outside the fights nobody plays the character, so write no way forward that only one of them can open.

### Encounters

An encounter is a fight or another scene played in turns. A game whose ruleset has a mode for it can hold encounters: `srd521` has `combat`, and `galdr-classic` has none. In a combat a player character can attack, attack to knock out, use a device, dodge or pass, and in an encounter with zones also move and withdraw. What anyone without a player does is written in tactics tables. All of it can be set by the game, in its own files: who fights and how they choose, what the clock does, what else the players can do there, and the rules themselves.

```yaml
# encounters/dodlage.yaml
schema: galdr/encounter@2
id: dodlage
mode: combat
combatants:
  - {ref: styrman}                    # a cast member with a statblock
  - {ref: tullare, id: tullare_1, name: tullaren Holm}     # a stat block, once for each
  - {ref: tullare, id: tullare_2, name: tullaren Ek}       # time it is there
surprised:
  party: counter.larar >= 1           # read once, as the encounter begins
max_rounds: 4
exits:                                # one for each way the mode can end
  victory:
    goto: kvall1/dacket
    do:
      - {set: {flag.tullen_har_gatt: true}}
      - line: {cast: styrman, text: "Låt dem gå. De kommer inte tillbaka i kväll."}
  defeat:
    goto: kvall1/kajen
    do:                               # or they would stand there with no hit points
      - heal: {target: hanna, amount: 8}
      - heal: {target: styrman, amount: 8}
      - line: {cast: styrman, text: "Så, upp med dig. De har gått nu."}
  timeout:
    goto: kvall1/kajen
    do:
      - {set: {flag.tullen_har_gatt: true}}
      - line: {cast: styrman, text: "Så. Nu gick de. Kom med ner på kajen."}
```

An action or a trigger begins it with `{start: {encounter: dodlage}}`, but not a trigger in an end scene. The player characters are always in it, on the side `party`. The others are on the side their stat block says, `hostile` unless it says `party`; `side` on a combatant decides for that encounter. `name` tells two creatures of one kind apart; when two would have the same name `galdr validate` warns, since a player who says it could mean either. In Swedish a name should be a word that goes with "död" and "skadad", as "vakten" does and "spöket" does not, since the engine's sentences do not follow the noun. After `max_rounds` rounds the encounter always ends by `timeout`. An exit's `do` runs before its `goto`, so it can set what the scene's `enter_when` asks for. It reads the state of the game and not the combatants, a check in it is made as in a scene, and neither `goto` nor `start` can stand in it. A line in it is said after the narrator has told what ended the encounter. A defeat leaves the player characters at 0 hit points, and a scene plays on with them so, which is why the `do` above gives some back.

`when` on a combatant says when it is in the fight, as a condition on the flags and counters of the game:

```yaml
combatants:
  - {ref: styrman}
  - {ref: tullare, id: tullare_1, name: tullaren Holm}
  - {ref: tullare, id: tullare_2, name: tullaren Ek, when: not flag.ek_mutad}
```

It is read once, as the encounter begins. What the flag becomes later lets nobody in or out. A saved fight goes on with those who were in it. Somebody whose `when` does not hold is not there: they get no turn, nobody can aim at them, the narrator hears nothing of them and the fight can be won without them. The rest of the file may still name them. An effect on somebody who is not there does nothing, and a condition that asks about them does not hold. That goes for `not has('tullare_2', 'prone')` too, so ask `'tullare_2' in combatants` to know if they are there. A written line that names them has to stand in such an `if`, or it is said anyway. If nobody is left on the hostile side the encounter still begins, and under `srd521` it is won at once: its `victory` exit is taken before anyone has had a turn. `galdr validate` warns when everyone on that side has a `when`. To leave the fight out altogether, put the condition on the action or the trigger that begins it. In a trial in `proofs.yaml`, and for a line under `combat` in `tests/intents.yaml`, `state` decides who is there.

`surprised` says when a side is taken by surprise, `party` or `hostile`, as a condition on the state of the game. Under `srd521` everyone on that side rolls initiative twice and keeps the lower, and a fixed `initiative` is 5 lower.

`zones` are the places a fight goes over. Without them everyone is within reach of everyone else and nobody moves, as in `dodlage` above. With them everyone stands in a zone, and `range` decides who reaches whom:

```yaml
# encounters/snokaren.yaml
zones:
  kaj: {name: kajen, adjacent: [landgang]}
  landgang: {name: landgången, spoken_aliases: [plankan], adjacent: [kaj, dack]}
  dack: {name: däcket, adjacent: [landgang]}
combatants:
  - {ref: snokare, zone: dack}
start_positions:                      # read once, as the encounter begins
  party: "if counter.larar >= 1 then 'landgang' else 'kaj'"
```

`adjacent` lists the zones one move away. A way goes in both directions, so both zones name each other, and every zone must be possible to reach from every other. Everyone needs a place to begin: `zone` on each combatant and `start_positions.party` for the player characters, who begin together. Each is a zone's id or an expression on the state of the game that gives one, with the ids quoted as above. A zone's `name` is written as it stands after "till": "Gå till landgången". When two zones share a name or an alias `galdr validate` warns, since a player who says it could mean either.

Under `srd521` a turn holds one move to an adjacent zone and an action, in that order, since the turn ends when the action is taken; with the option `turn_ends_with_action: false` the move can come after the action too. A melee weapon reaches whoever stands in the same zone and a ranged weapon the next zone too, unless `range` on the weapon in `content/items.yaml` names another of the ruleset's `range_bands`: `engaged` for the same zone, `far` for the next one. An attack with a melee weapon puts two who stand in the same zone in melee with each other, and they stay in it until one of them moves. Then three things apply:

- Whoever moves out of melee gets an attack from each opponent there that can act and see, has a melee weapon that does not reach the new zone and has not used its reaction since its own last turn began. The attack comes before the move, and one who is struck down stays where they were. `reaction_weapon` on a stat block says which of its weapons it uses; without it, the first melee weapon among its `items`. A player character makes one only when its player has said so in advance (What a player decides in advance, below).
- Whoever withdraws instead ("Dra dig undan till kajen") gives up the action and the move and gets no attack.
- A shot has disadvantage while an opponent in melee with the one who shoots can act and see.

What is not possible is not on the menu: an attack that does not reach, a zone further away than the next one, a move by someone who is held fast or has moved already this turn. A player who asks for it anyway hears why, and where to go first when a zone they can move to now makes it possible or brings them closer ("Det går inte just nu: du når inte dit härifrån. Gå till landgången först."). Nothing is rolled or spent, nobody is moved, and the turn is still theirs. A device can do the same with `legal_when` on its action, a condition for each reason: `legal_when: {out_of_range: "distance(current, vem) <= 1"}`. The reason is a key of `reason_words` in the language package, and a game adds its own in `lang/<locale>.yaml`, as `reason_words.for_langt: "repet räcker inte så långt"` under `override`. `available_when` and a slot's `where` say nothing of why: what they rule out is a line that matches nothing.

While an encounter is played the scene waits: its actions, its exits to other rooms, its triggers and `after_turn` do nothing, and the turns taken do not count in `scene.player_turns`. The whole encounter is one turn with the turn that began it, so a trigger that begins one does not fire again when it ends, unless a later turn meets its `when`. Only the player whose turn it is has a menu. What anyone else says leaves the turn where it was. The order is by initiative, then by Dexterity, then by a draw that the journal keeps; creatures with the same stat block act together. `match: any` cannot stand on an action of a mode, since every line would then be a move (decision 36).

A cast member with a `statblock` keeps its hit points between encounters and in the save, also when `damage` or `heal` in a scene changes them. One that stands on the party's side is still no player character: nothing that goes through `party` reaches it, so what heals the group does not heal it. A stat block that stands in the encounter without a cast member is there only as long as the encounter is.

Weapons and devices stand in `content/items.yaml`, and `items` on a player character or a stat block says who carries them. A stat block can carry weapons only, since no creature can choose to use a device yet:

```yaml
# content/items.yaml
schema: galdr/items@2
batshake:
  name: båtshaken                     # as it is said in the menu: "Slå tullaren Holm med båtshaken"
  kind: weapon
  category: simple                    # proficiency comes from the role: weapons: [simple]
  ability: strength
  damage: 1d8
  damage_type: bludgeoning
plunta:
  name: pluntan
  kind: device
  charges: {max: 2}                   # saved with the game
  recharge: long_rest                 # full again after a night; left out, what is spent is gone
  actions:
    - id: klunk
      label: "Ge {{ slot.vem }} en klunk ur pluntan"
      examples: ["jag ger {{ slot.vem }} en klunk ur pluntan"]
      narration: "Rollpersonen ger {{ slot.vem }} en klunk ur pluntan."
      slots:                          # offered once for each that fits
        vem: {from: combatants, where: "vem.side == current.side and vem.hp < vem.hp_max"}
      cost: {action: 1, charges: 1}   # not offered when the flask is empty
      do:
        - roll: {name: varme, dice: 1d4, plus: 1}
        - call: {rule: restore_hp, with: {target: vem, amount: varme.total}}
```

The menu holds one choice for each thing the player can do to each one it can be done to: with one weapon and two opponents there are two attacks. A `name` is therefore written as it stands in the middle of a sentence. A device's `do` uses the effects of a ruleset's rules (`roll`, `check`, `call`, `set`, `apply`, `remove`, `spend`, `restore`, `place`, `engage`, `if`, `for_each`) and can call the ruleset's rules. `place` puts someone in a zone and takes them out of melee, without the attacks a move can give, and `engage` puts two in the same zone in melee; without zones neither does anything. A device can be used in any encounter, so it names no zone by its id: `zone(current)` is where the one who uses it stands, and a slot can go over `zones`. In an encounter without zones everyone counts as standing in the same one, and `zones` is empty. Under `srd521` the useful ones are `restore_hp` with `target` and `amount`, `stabilise` with `who`, which puts someone at 0 hit points out of danger, and `apply_damage` with `target`, `amount`, `type`, `crit` and `nonlethal`, which takes the damage through immunity, resistance and vulnerability. Use them and not `set` on `hp`: a rule also decides what happens to someone who reaches 0 or leaves it. A damage type is quoted, since the value is an expression: `type: "'fire'"`. A player's turn lasts as long as the character has its action left, and with `turn_ends_with_action: false` also while there is a zone it could still move to.

What the rules do is the SRD's, with the changes listed in `packages/rulesets/srd521/ATTRIBUTION.md`: an attack roll against the armour class, a natural 20 that doubles the damage dice, and death saves for a player character at 0 hit points. When every player character is down the encounter ends in defeat at once. Seven `options` under `ruleset` in `game.yaml` change the most common things, and `rules.yaml` changes the rest:

| Option | Values | Without the option |
| --- | --- | --- |
| `npc_death_at_zero` | `dies`, `unconscious` or `yields`: the creature gives up, is out of the fight and cannot act | `dies` |
| `death_saves` | `true`, or `false`: a player character at 0 is unconscious and out of danger | `true` |
| `massive_damage` | `true`: damage left over at 0 that is at least the maximum kills a player character outright; or `false` | `true` |
| `nonlethal_melee` | `true`: a melee attack can be made to knock out; or `false` | `true` |
| `turn_ends_with_action` | `true`, or `false`: after the action the turn goes on for as long as there is a zone the character could still move to | `true` |
| `opportunity_attacks` | `true`: whoever leaves melee is struck at; or `false`, and then nobody can withdraw either, since there is nothing to gain by it | `true` |
| `pc_reactions` | `standing_orders`: a player can say in advance that their character strikes at someone who leaves; or `off` | `standing_orders` |

The narrator is told what happened in words and never in numbers: who hit whom with what, whether any other roll was made or failed, how hurt the target now looks, that a hit did no harm, who went where, which conditions came or went, what an opponent did with an action the game has written, and when one of the game's own numbers has come to another of its words. In an encounter with zones it is also told, every turn, who stands in each zone. `galdr play` prints the same facts after the turn. Conditions end with the encounter. Only death stays, on a player character and on a cast member with a stat block, and `heal` in a scene does not wake the dead. What a player character has left of a number that is `lasting` stays too.

#### After a fight

A fight can leave a player character at 0 hit points or dead by any of its exits, also when the others win. What happens then is for the game to say. The engine does nothing by itself: a player whose character is dead can go on talking and choosing actions until a scene closes them.

An exit's effects can wake someone who is down. `heal` names a player character by id, and the condition here lets it reach that one only when they are down:

```yaml
exits:
  victory:
    goto: kvall1/kajen
    do:
      - if: "any(pc in party: pc == 'hanna' and pc.hp == 0)"
        then:
          - heal: {target: hanna, amount: 1}
          - line: {cast: styrman, text: "Vakna. De har gått."}
```

A scene can close an action, or open one, with `speaker.hp` and `has(speaker, 'dead')`:

```yaml
actions:
  - id: klattra
    label: Klättra ombord
    available_when: speaker.hp > 0
  - id: vaka
    label: Vaka hos den döde
    available_when: "any(pc in party: has(pc, 'dead')) and speaker.hp > 0"
```

Both can be read wherever a scene, a hook in `state.yaml`, an exit or `proofs.yaml` has a condition. `has` takes only a condition that outlasts the fight there, which under `srd521` is `dead`. A cast member's hit points and conditions cannot be read yet. No effect brings the dead back or puts a new character in their place yet, so a game with death in it needs another scene to go to, or something the dead can still do.

`galdr prove` warns when random play came out of a fight with someone down or dead and the next scene lets them act as if nothing had happened. It names the first scene that does. There is no warning when the exit heals them, when the game ends there, or when `hp`, or `has` for someone dead, is read: in the exit or in a hook that settles it for the rest of the evening, in a scene for that scene alone. The warning knows only what the random evenings met.

#### Rest and levels

Under `srd521` a scene rests the party with one of two rules:

```yaml
actions:
  - id: vila
    label: Vila en stund
    examples: ["vi vilar en stund"]
    narration: De sätter sig på däcket.
    do: [{call: {rule: short_rest}}]
  - id: sov
    label: Sova till morgonen
    examples: ["vi sover"]
    narration: De sover ombord.
    do: [{call: {rule: long_rest}}]
```

| Rule | What it does |
| --- | --- |
| `short_rest` | An hour. Every player character who is hurt and not at 0 spends hit dice, as many as the wound takes on average, for as long as there are any. Each heals a d8 and the Constitution modifier. Devices with `recharge: short_rest` are full again. |
| `long_rest` | A night. Everyone who is alive has all hit points and hit dice in the morning, also someone who was at 0. Devices with `recharge: long_rest` or `short_rest` are full again. |

A character has one hit die a level, and how many are left goes with them from scene to scene and in the group's save. The announcer says that they rest, how each one came out of it, and who needs a night's sleep because no hit dice are left. When a rest is possible is for the game to say, with the action's `available_when`: nothing in the engine stops a group from sleeping ten nights in a row. Both can be called in a scene, a hook and an exit, and neither during an encounter. A cast member does not rest; `heal` is for them.

A device in `content/items.yaml` gets its charges back from the rest that its `recharge` names, and always all of them. In the SRD many magic items regain charges daily at dawn, and some regain a rolled number. A rolled number cannot be written here. The rest fills what every living player character carries, up to `charges: max`, also when the device started with fewer. The announcer does not mention it, but it is among the turn's `effects`, as the hit dice are, for an app that wants to show it. A `recharge` that no rest gives is an error, and so is one in a game whose ruleset has no rests, such as `galdr-classic`.

`level_up` raises the whole party. `{level_up: {}}` gives everyone who is alive one level more, and `{level_up: {to: 3}}` brings everyone below level 3 to it and leaves the others as they are:

```yaml
on_enter:
  - level_up: {to: 2}
```

Write `to` where the group can come more than once; `galdr validate` warns where a level is given again each time. A level adds hit points, to the maximum and to what a character has left, and a hit die. Someone at 0 stays there. The proficiency bonus and how much a level adds are in the ruleset's `progression.yaml`. The announcer says who went up and never a number. In a hook for the session's start nothing is said, which is how a game begins with `party.yaml: level` at 1 and ready-made characters on level 3. The levels follow a group into its next package.

A game changes how a rest goes in its `rules.yaml`, where `rules` can replace `short_rest`, `use_hit_dice` and `long_rest`, and `hp_per_level` says what a level adds, as a number or an expression such as `6 + mod(self, 'constitution')`. A rule of the game's own that is only for the time between the fights is marked `outside_encounters: true`, and calling it in an encounter then stops validation. What a rest fills is written in its rule, as `restore: {target: who, recharge: [short_rest, long_rest]}` for each `who` in the party, where the list holds the ids of the rests it counts as. A `long_rest` of the game's own needs that line too. With a rule `gryning` that restores `recharge: [gryning]`, a device can say `recharge: gryning`. A new number a scene can spend and give back is one that is `lasting` (Numbers of the game's own below).

`galdr prove` follows hit points, hit dice and levels from scene to scene for as long as something ahead asks for them. What a rest gives after a fight, where it does not know how each one came out, it leaves to random play and reports as `open` when that did not settle it.

#### What a player says in a fight

In an encounter a line is read by a grammar of its own and not by the word matcher. It looks for a word that names an action, and then for what fills the action's slots. The words for the ruleset's actions, such as "jag avstår", are the language package's `actions`. Those of a device, of an encounter's own action and of an action in `rules.yaml` are the game's, and each has `label`, `examples` and `verbs`:

```yaml
# rules.yaml, under actions
  knuffa:
    label: "Knuffa omkull {{ slot.target }}"
    examples: ["jag knuffar omkull {{ slot.target }}"]
    verbs: [knuffa, knuffar, putta, puttar]
```

- `verbs` are the words that name the action on their own. Write them in every form people say them in. The label and the examples count too, when a line holds two of the words that set them apart, or the only one there is. "Jag puttar vakten" is a line about `knuffa` only because `puttar` is listed.
- `spoken_aliases` are what else somebody or something may be called. A weapon, a zone, a player character, a cast member, a stat block and a combatant can have them. With `spoken_aliases: [haken]` on the boathook, "Jag slår tullaren Holm med haken" is the same attack as with its whole name. Give the short names and nicknames people will use: a name the game has not given is not known. Where one zone lies above another, give them `upp` and `ner` too. Without that "jag går upp" is a way with no name, and with two zones it leads to the other one also for somebody who already stands on top.
- `pronouns` are the words that mean a player character, a cast member, a stat block or a combatant: `[hon, henne]`, `[he, him]`. "Jag slår henne" is then never aimed at somebody who is "honom", even if he was the last one aimed at. Give them to everybody in a fight where the words differ. Without them "henne" means the last one aimed at, whoever that is.
- `instead_of` and `when_said` let one action take another's place because of how a line is said. The language package uses it for the blow that is not meant to kill: `subdue` stands `instead_of: attack` when the line says "inte för att döda". If `subdue` cannot be done, the player hears so. The line never becomes a deadly blow. The phrases in `when_said` and the action's own `verbs` do this. When a line about the blow holds other words the grammar does not know, "jag slår honom, fast snällt", the intent model is asked which of the two is meant. Without a model it is the deadly one, so a way of saying it that neither list has can still kill. An action with `instead_of` needs `verbs`, since its examples hold the words of the action it takes the place of.

A line is a declaration only when its words say that the speaker does the thing now. A question, a line with a no in it, something the player only thinks of doing and what somebody else does or is told to do declare nothing. A line the grammar can tell nothing of goes to the intent model, which is given the actions with up to four of each one's written lines and, in an encounter with zones, who stands where. Without a model the line costs nothing, and the player has to say it another way.

When the first of two things in a line is one the grammar cannot tell, the second is not played in its place. "Jag plåstrar om Bo och slår vakten" goes to the model as it is, and the blow falls after what the model made of the first half. Give a device's `verbs` the words people use for it (`läker`, `plåstrar om`), and the line needs no model.

A slot the line leaves open is filled when only one choice fits. "Den skadade" and "närmaste" pick by how somebody is or stands, and "honom" or "den igen" is the one the player last aimed at. Whoever a player has just walked up to is the one "jag slår" is about. When several fit the engine asks: "Vem menar du, vakten eller Ek?" The answer can be a name alone. Something named that cannot be chosen now, such as somebody out of reach, is answered with the reason and costs nothing. With an intent model that line is first read by it, since a name can be only talk: "Håll i dig, Bo! Jag slår till den där borta" is no blow at Bo. A line about a thing the player does not have, "jag slår honom med stolen", is left to the intent model and the narrator. An action with two slots of the same kind, such as `Knuffa {{ slot.who }} mot {{ slot.target }}`, takes them in the order its label has them.

"Jag springer ner i gropen och slår på nödstoppet" is two things. The first is played, and then the second is read against how things stand after it. It is played if the turn still goes on. Under `srd521` an attack ends the turn unless the game sets `turn_ends_with_action: false`, and the player then hears that there was no time for the rest, right after their own blow and before what the others do. Nothing is said when the rest is the same thing over again, or only that they are done.

Somebody who does something when it is not their turn hears whose turn it is, and nothing else happens. What they say to the others, "akta dig!", goes into the dialogue and gets no answer, and a question that is for no other player is answered by the narrator. "Hur mår jag", "hur mår vi" and "vems tur är det" can be asked by anybody there, also when it is not their turn.

A game that wants other words for one of the ruleset's actions writes the action again in its `rules.yaml`. Its `verbs` come beside the language package's, and any other words it leaves out are the language package's. Write lines from the table as `combat` cases in `tests/intents.yaml` (Proofs and tests below).

#### What a player decides in advance

A player can say what their character does if something happens later in the fight. Nobody is asked about it when it does, so the opponents' turns go on without a pause. In an encounter with zones under `srd521` it is one thing: a blow at someone who leaves the zone.

> Om snokaren sticker slår jag honom med båtshaken.
>
> *Okej. Om snokaren ger sig av slår du till med båtshaken.*

- The order is given in the player's own turn and takes nothing of it. "Jag slår snokaren, och om han går slår jag igen" is a blow and an order.
- It is about one opponent, or about whoever leaves first: "den som går härifrån slår jag".
- It takes the character's reaction, so it is carried out once between two of their turns. It costs nothing when it cannot be done, as when the character is down, stands in another zone or cannot see.
- A character has one order. It stands until the player gives another, or the fight ends.
- Whoever withdraws sets nothing off, and neither does one the rules move by `place`.
- A condition that no order waits for is refused, "Det kan du inte bestämma i förväg.", and nothing is done.

`pc_reactions: off` under `ruleset.options` in `game.yaml` takes it out of a game. `orders` in `rules.yaml` changes it, or adds a moment of the game's own:

```yaml
# rules.yaml
orders:
  kommer:
    menu: order_actions                # the actions that can be ordered
    whom: target                       # the slot that whoever sets it off fills
    where: not weapon.ranged           # which of the choices can be ordered
    when: current.can_act              # read as the moment is there
    cost: {reaction: 1}
    words:
      verbs: [kommer, kommer fram]     # after "om": "om han kommer slår jag honom"
      anyone: någon
      given: "Okej. Om {{ slot.who }} kommer fram {{ slot.does }}."
      goes_off: "{{ slot.name }} är beredd när {{ slot.who }} kommer fram."
      hint: "Det du kan bestämma är att slå till om någon kommer fram."
rules:
  move:                                # in place of the ruleset's, with the moment last
    params: {mover: actor, to: zone, withdrawing: bool}
    do:
      - place: {target: mover, zone: to}
      - moment: {id: kommer, who: mover}
```

`slot.does` is the action's `ordered`: "slår du till med {{ slot.weapon }}". The language package has it for the ruleset's two blows, and an action of the game's own that stands on the menu `order_actions` gives it under `actions`. A game that writes `move` again without `moment: {id: leaves, who: mover}` has orders that never go off, and nothing warns about that; `menus: {order_actions: []}` then takes them out.

#### What a condition can read in a fight

These names can be read in a tactics table, in an encounter's clock and own actions, in a device's actions and in `rules.yaml`:

| Name | What it is |
| --- | --- |
| `current` | the one whose turn it is; the clock has none, since it runs between turns |
| `party`, `enemies`, `combatants` | the player characters, the opponents and everyone in the fight; in a tactics table, and in what its owner does, `enemies` are those on the other side from the one acting |
| `zones` | the encounter's zones; empty in one without zones |
| `mode.round`, `encounter.max_rounds` | the number of the round, and of the last one |
| `flag.<id>`, `counter.<id>` | the game's own; not in a device's actions or in `rules.yaml` |

Of someone in the fight, such as `current` or the variable of `any(e in enemies: ...)`, these fields can be read:

| Field | What it is |
| --- | --- |
| `name`, `is_pc`, `side` | the name, whether a player plays it, and `party` or `hostile` |
| `hp`, `hp_max`, `ac` | hit points left, hit points at most, armour class |
| `items` | what it carries, as in `any(i in current.items: i.kind == 'weapon')` |
| `budget.action`, `budget.move`, `budget.reaction` | what is left of its turn, and of any part `rules.yaml` adds |
| `numbers.<id>` | a number of the game's own, declared in `rules.yaml` |
| `out`, `can_act`, `can_move`, `can_go_on` | out of the fight, able to act, able to move, and, for a player character, whether its turn goes on |

The functions are `has(who, 'prone')`, `distance(a, b)` in zones, `engaged_with(a, b)`, `zone(who)` and `mod(who, 'dexterity')`. An actor flag can be `none`, so an effect on it stands behind a condition: `if: flag.vald != none`.

#### Tactics tables

`tactics` on a stat block names a table in `content/tactics.yaml`. It steers whoever has that stat block, on either side: `enemies` are those on the other side from the one who acts, so a cast member at the party's side aims at the opponents.

```yaml
# content/tactics.yaml
schema: galdr/tactics@2
tullare:
  rows:
    - when: current.hp <= 2                    # the first row that can be done is done
      do: [{action: dodge}]
    - target: {pick: highest_hp}               # nearest, lowest_hp, highest_hp or any
      do: [{action: attack, item: batong}]
snokare:
  rows:
    - target: {pick: nearest, among: "distance(current, target) <= 1"}
      do:                                      # in order; what cannot be done is skipped
        - {action: move, toward: zone(target), when: "distance(current, target) > 0"}
        - {action: attack, item: kniv}
```

The rows are tried from the top. A row is passed over when its `when` does not hold, or when none of its steps can be done, so nobody does what the rules would not let it. The target is picked among those that at least one of the steps can be done to right now. When two are equally good a draw decides, and the journal keeps it. `toward` names the zone someone is on its way to, and the move goes one zone along a shortest way there. When no row can be done, the turn passes without anything happening. A `when` reads the flags and counters of the game too, so an opponent can change its ways with the story. A condition in a table that has no value does not hold, for example the distance to someone who is not in the fight.

A step names an action on the menu `npc_actions`, which holds what those no player plays can do. To let a table use an action the game has written in `rules.yaml`, put it on that menu there. A row aims at the enemies who are still in the fight. `from` names somebody else to pick from: with `{from: combatants, pick: lowest_hp, among: "target.side == current.side and target.hp < target.hp_max"}` it sees to its own. Those `from` lists may be down or dead, so let `among` say what they have to be.

Whoever has no `tactics` goes by the ruleset's table `default`: under `srd521` it attacks someone it reaches, by a draw, and otherwise goes one zone towards the nearest and attacks from there. A table called `default` in the game's own file takes its place. `multiattack: [svard, svard]` on a stat block lists the weapons of a Multiattack, and the action `multiattack` makes all of them at one target. The ruleset's `default` tries it before a single attack. A table of the game's own makes a Multiattack only where a step says so: `{action: multiattack}`. A player character has no `default`: its `tactics` in `party.yaml` is used only when its player is away (When somebody cannot come above).

#### The clock, actions of the encounter's own and exits

`clock.on_round_start` holds effects that run as each round begins, the first one too. `mode.round` is the number of the round. The clock can say a written line, change the flags and counters of the game, use the ruleset's rules, and end the encounter. Its lines are said after the narrator has told what was done before the round began, except when the announcer has something to say after them: a line about a roof that falls in is heard before whom it hits:

```yaml
# encounters/dodlage.yaml
clock:
  on_round_start:
    - if: "any(one in combatants: one == 'styrman' and not one.out)"
      then:
        - if: mode.round == 1
          then: [{line: {cast: styrman, text: "Bogserbåten är här om tre minuter. Släpp inte ombord dem."}}]
```

`patience` is for a player who gets nowhere with their turn, because they ask for what is not possible or only talk. `patience: {menu_after: 2, pass_after: 4}` lets them hear what they can do after the second such line in a turn. After the fourth the turn goes on by the action that only gives it up (`pass_turn` in `srd521`), and they hear "Vi går vidare så länge, Ada. Du får en ny chans nästa runda." Either can stand alone. What the player does begins the count again; a question which of two was meant, and what the others say, do not count. Without `patience` a player can go on for as long as they like.

`extra_actions` are things the players can do in this encounter alone. They are written much as a scene's actions, and stand last on the menu. When a player asks what they can do they are said first, since a blow is easier to think of than a switch on the wall. `examples` and `narration` are required, the one who acts is `current` and not `speaker`, and `match`, `confirm`, `direct` and `addressees` are not part of them:

```yaml
# encounters/snokaren.yaml
extra_actions:
  - id: ropa
    label: Ropa på Märta
    examples: [jag ropar på Märta]
    narration: Rollpersonen ropar på Märta.
    cost: {action: 1}                          # without a cost the turn goes on
    check: {use: ability_check, ability: charisma, dc: 10}
    outcomes:
      success: [{exit: bortskramd}]
      failure: []
exits:
  bortskramd:                                  # an exit only the effect leads to
    goto: kvall1/kajen
```

`available_when` and `legal_when` can read where someone stands, as in `zone(current) == 'dack'`. The action can have `slots`, like a device's. In the clock and in these actions the effects are those of a device's `do`, with `add`, `line`, `direct` and `exit` besides, and with two exceptions: `check` is not among them, since the action has its own `check`, and `set` and `add` change the game's flags and counters and nothing of a combatant, whose hit points the ruleset's rules change. `set`, `add`, `line` and `exit` cannot stand inside a `for_each`, so that `galdr prove` can follow them. `{exit: <name>}` ends the encounter when the effects beside it have run, by one of the mode's exits or by one with a name of its own. An exit that neither the mode nor an effect leads to stops the load. No player character can take these actions at 0 hit points, and no opponent takes them. Written lines and values cannot name a slot or a roll there yet.

#### Rules of the game's own

`rules.yaml` changes how the game's checks can go and how its encounters are played. It has the parts of a ruleset's own files: `tiers` (below), `actor` (what a turn holds, the armour class of someone without any, and when someone is `out`, can act or can go on with the turn), `damage_types`, `weapon_categories`, `range_bands`, `weapon_range`, `conditions`, `menus`, `actions`, `rules`, `modes` and `numbers`, and `hp_per_level` (Rest and levels above). An entry with a name the ruleset has replaces the ruleset's whole entry. Any other name is added. What is not named stays as the ruleset has it.

```yaml
# rules.yaml
schema: galdr/game_rules@1
menus:
  combat_actions: [attack, subdue, knuffa, use_item, move, withdraw, dodge, pass_turn]
actions:
  knuffa:
    label: "Knuffa omkull {{ slot.target }}"
    examples: ["jag knuffar omkull {{ slot.target }}"]
    narration: "Rollpersonen försöker knuffa omkull {{ slot.target }}."
    slots:
      target: {from: combatants, where: "target.side != current.side and not target.out"}
    legal_when: {out_of_range: "distance(current, target) == 0"}
    cost: {action: 1}
    do:
      - call: {rule: knuffa_omkull, with: {who: current, target: target}}
rules:
  knuffa_omkull:
    params: {who: actor, target: actor}
    do:
      - check: {name: knuff, use: ability_check, ability: strength, skill: athletics, dc: 12, by: who}
      - if: knuff.success
        then:
          - apply: {target: target, condition: prone}
```

A turn can hold more parts than the ruleset gives it. With a part of its own a game has something smaller to do beside the action:

```yaml
actor:
  budget: {bonus: 1}                           # beside action, move and reaction
  derived:                                     # the turn goes on while either is left
    can_go_on: {type: bool, expr: "self.can_act and (self.budget.action > 0 or self.budget.bonus > 0)"}
```

An action then costs `{bonus: 1}`. Every part comes back as the turn begins, and whoever stands over gives up all but the reaction. `restore: {target: who}` in a rule gives back the whole turn, and `spend: {target: who, keep: [reaction]}` takes it.

The ruleset's own files in `packages/rulesets/srd521` are the ones to copy from: `actions.yaml`, `conditions.yaml`, `modes/` and `rules/`. A rule that replaces `attack` changes every attack in the game, and a mode decides the turn order, what a turn is and when someone has won. An action needs `label`, `examples` and `narration` unless it replaces one of the ruleset's, and a new condition needs a `word`. When an opponent takes one of the game's own actions the narrator is told so by its `told`, such as `told: "{{ slot.name }} skriker åt {{ slot.target }}."`, where `slot.name` is the one who acts. Without `told` it is given the `label`. A stat block's `tactics` can only take what is on the menu `npc_actions`, so an action both sides can use stands on both menus. The whole is checked together when the package loads: a name that replaces nothing and that nothing in the game uses stops the load, since it is most likely misspelt, and so does a change that no longer fits what is left of the ruleset. What a game changes is part of its content hash. The slots of an action in `rules.yaml` are asked in the order they are read: one whose `where` names another comes after it, and otherwise they go by the alphabet. A choice's id in a playthrough holds them in that order.

`tiers` says how a check against a difficulty can go, the best first, in place of the ruleset's tiers. The SRD has only pass and fail; this game tells five results apart:

```yaml
tiers:
  - {id: spectacular, group: success, min_margin: 10}
  - {id: solid, group: success, min_margin: 5}
  - {id: narrow, group: success, min_margin: 0}
  - {id: failure, group: failure, min_margin: -9}
  - {id: disaster, group: failure}
```

The margin is the total minus the difficulty, and the last tier takes everything below. An action's outcomes then name these tiers or their group, and an attack roll still hits or misses by the group. Where the ruleset lets the die's highest and lowest face decide a check, as `naturals_on_checks: crit_tiers` does under `srd521`, they give the first tier and the last. A tier that the game's language package has no words for needs them in the game's own `lang/<locale>.yaml`, as `prompt.tiers.<id>` for the narrator and `engine_lines.play_tier_<id>` for the text runner. A contest and a group check keep the ruleset's own tiers.

Three things are still the ruleset's alone: the abilities, the skills and the kinds of check. A game that rolls other dice needs a ruleset of its own in `packages/rulesets`, which is data too. Rules in `rules.yaml` do not read the game's flags and counters; an encounter's clock and its own actions do.

#### Numbers of the game's own

Everyone in a fight can have numbers the ruleset knows nothing of, such as mana to pay with, armour that wears down or courage that runs out. They stand under `numbers` in `rules.yaml`:

```yaml
numbers:
  kraft:
    name: kraft                              # for an app that shows it; the narrator never hears it
    start: "4 + mod(self, 'dexterity')"      # a number, or worked out for each one
    max: start                               # never more than one began with
    lasting: true                            # a player character has what is left in the next fight
    words:                                   # what the narrator hears, the highest first
      - {at_least: 3, word: full av kraft}
      - {at_least: 1, word: trött}
      - {at_least: 0, word: alldeles slut}
```

Without `start` everyone begins at 0, without `min` the lowest value is 0, and without `max` there is no highest. An expression in `start` reads what no fight changes: `self.is_pc`, `self.hp_max`, `mod(self, ...)` and the ruleset's options, and it divides only by a number written out. A player character in `party.yaml` and a creature in `statblocks.yaml` can begin with something else: `numbers: {kraft: 6}`.

| To | Write |
| --- | --- |
| read it | `current.numbers.kraft`, wherever the fields above can be read |
| pay with it | `cost: {action: 1, kraft: 2}` on an action, which is not on the menu for someone it would take below `min` |
| change it in a rule or a device's action | `set: {target.numbers.kraft: target.numbers.kraft - amount}` |
| take or give in a rule, a device's action, the clock or an encounter's own action | `spend: {target: current, resource: kraft, amount: 1}`, and `restore` in the same way |
| give back in a scene or an exit | `restore: {target: speaker, resource: kraft, amount: 2}`, for a `lasting` number |

A change that would go past a limit stops at it. `restore` without an `amount` gives back what is missing from what the character began with.

The narrator is given a word and never the number, and only when the number comes to another word: "Tullaren Holm är nu tveksam." A `word` is written to stand after "är nu". A number without `words` is something the narrator does not hear of, and neither is what a scene or an exit gives back: a `line` beside the `restore` can tell of it. `galdr play` prints the word and not the number. The number is among the turn's `effects`, for an app that wants to show it.

What a number does is for the game's rules to say. Here a shout wears down courage, and whoever has none left gives up:

```yaml
rules:
  skram:
    params: {who: actor, target: actor}
    do:
      - check: {name: rop, use: ability_check, ability: charisma, dc: 12, by: who, plus: "if target.hp < target.hp_max then 4 else 0"}
      - if: rop.success
        then:
          - spend: {target: target, resource: mod, amount: 1}
          - if: target.numbers.mod == 0
            then:
              - apply: {target: target, condition: surrendered}
```

Armour that takes part of each blow and wears down is a rule `apply_damage` of the game's own. It replaces the ruleset's, so what the ruleset does with `immune`, `resist` and `vulnerable` is copied into it:

```yaml
numbers:
  skydd: {name: skydd}
rules:
  apply_damage:
    params: {target: actor, amount: int, type: damage_type, crit: bool, nonlethal: bool}
    do:
      - call:
          rule: take_damage
          with:
            target: target
            amount: >-
              if type in target.immune then 0 else
              max(0, (if type in target.resist then amount // 2 else amount)
              * (if type in target.vulnerable then 2 else 1) - target.numbers.skydd)
            crit: crit
            nonlethal: nonlethal
      - set: {target.numbers.skydd: target.numbers.skydd - amount}
```

An action can say why it cannot be paid for. With `legal_when: {kraftlos: current.numbers.kraft >= 2}` beside the `cost`, whoever tries hears the reason, whose words stand in the game's `lang/sv-SE.yaml`: `override: {reason_words.kraftlos: "du har för lite kraft kvar"}`. Without it the action is only missing from the menu.

To treat one kind of opponent differently, give everyone a number that begins at 0 and set it to something else in that stat block alone: `numbers: {orubblig: 1}`, and in the rule `if: target.numbers.orubblig == 0`. A rule reads what a number is now. It cannot read what the number began with.

Something that lasts for a while is a condition with an end: `apply: {target: target, condition: tung, until: turn_end, of: current}` ends at the end of the next turn of the one in `of`. For several rounds, count them with a number: set it to 3 when the effect begins, and let a `refresh_turn` of the game's own, which runs as each turn begins, take 1 from it and remove the condition when it comes to 0. The ruleset's `refresh_turn` is in `rules/turns.yaml`, and its `restore: {target: who}` has to stand in the new one too. A condition cannot be given in a scene, and none but death is carried from one fight to the next. What should last between fights is a `lasting` number.

In a scene `restore` names one character at a time, `speaker` or an id from `party.yaml`, and its `amount` is a number written out. To give everyone back what they have lost, write one `restore` for each.

A scene cannot read a number yet, only give it back. `galdr prove` does not follow what a number comes to: where a condition reads one, the walk takes it both ways, and random play shows what it comes to in the end.

#### What is added to a roll

Beside advantage and disadvantage a game can add to a roll or take from it. Below zero is a deduction.

| Where | What | Entry |
| --- | --- | --- |
| a weapon in `content/items.yaml` | the attack roll and the damage | `attack_bonus: 1`, `damage_bonus: 2` |
| a condition in `rules.yaml` | the rolls it names | `modifiers: [{rolls: [attack_roll], gives: bonus, amount: -2}]` |
| a condition in `rules.yaml` | the armour class of whoever has it | `ac: 2` |
| a `check` in a rule | that roll | `plus: 2`, or an expression such as `plus: who.numbers.mod` |

A condition counts once, also when two have given it to the same one, and one with levels once for each level. With `seen: against_self` a modifier counts for whoever rolls against the one who has the condition. A bonus is a whole number and not dice, and a `dc` is a number too: to make a check harder in some cases, give `plus` a value below zero.

### The announcer

`announcer` in `game.yaml` gives the game a voice that says what the rules decide before the narrator tells it. In a game without the key nothing of what the rules decide is said by anyone but the narrator, and no roll waits.

```yaml
# game.yaml
announcer:
  odds: before_roll                            # or never
  numbers_aloud: on_request                    # or never, always
  confirm: {mode: implicit, window_ms: 1200}   # or explicit, none
```

In a fight the announcer says the turn order, whose turn it is, who strikes at whom and how it went: a hit or a miss, how hurt somebody is, a condition that comes or goes, how the fight ended. When an `exit` of the game's own ends the fight, the announcer says only that it is over, so what it meant is for the exit's own lines. In a scene it says whether a check was made, and how hurt somebody is after a `damage` or a `heal`. The words stand under `announcer` in the language package, and a game changes them in its `lang/<locale>.yaml` by dotted key, such as `announcer.victory`. `system.announcer` in `voices.yaml` is its voice. Without one it speaks in the voice the scene is told in.

The narrator is told the same things in words and never gets a number. A player who asks what the die showed hears the last roll someone at the table made in numbers, and whose it was when it was not their own, unless `numbers_aloud` is `never`. The guard `contradiction` stops a sentence where a blow lands although every roll missed, and one where somebody dies in a fight nobody has died in. It looks for the words `hit` and `death` list under `guards.contradiction` in the language package, so a paraphrase passes. A sentence is let through when a word such as "nobody" or "only air" stands right beside, from `otherwise` in the same place.

#### A roll that waits

When what a player has chosen to do needs a roll, the announcer first says the action and how good the odds are, in the ruleset's own words: "Slå snokaren med båtshaken. Jämna odds." The roll then waits for that player:

- `implicit`: the die is rolled when nobody has said anything for `window_ms`. "Vänta" or a no stops it. Nothing has happened then, and in a fight the turn is still the player's.
- `explicit`: the die is rolled when the player says yes.
- `none`: the die is rolled at once.

"En gång till" has it said again. With `implicit` any other line lets the roll go and is played after it, also a yes that goes on to say what comes next. Only the player who acts can stop the roll, and what the others say is played after it too, apart from a "vänta" with nothing more in it. Once the die has been rolled nothing can be taken back. A roll the player did not choose, such as a saving throw, is read out but does not wait, unless its player has something to spend on it. In `galdr play` an empty line lets the roll go.

#### Dice on the table

A game can have its players roll dice of their own. `physical_dice` lists the check kinds of the ruleset they roll:

```yaml
announcer:
  physical_dice: [attack_roll, saving_throw, death_save]
```

When such a roll has been let go the announcer asks for the die: "Hanna, slå en tjugosidig." With Advantage or Disadvantage it asks for two and the one that counts: "Hanna, slå två och säg den högsta." The player says what it shows, the announcer repeats it, and the turn goes on from there. The engine rolls everything else: damage, the turn order and every die of those nobody plays. A contest or a group check is more than one roll and cannot be listed.

- A number that is not on the die, or a line with something else in it than a number, is asked for again. A face heard wrong cannot be taken back once the outcome is said, so a line gives a face only when the words around the number are ones the language package lists under `dice.beside`.
- Silence never rolls the die. A player without one says "slå du", and the engine rolls.
- From the moment the die is asked for, "vänta" stops nothing and inspiration can no longer be spent.
- A number somebody says before the question only lets the roll go. The player does not know yet whether to roll one die or two.

A check in a trigger, in `on_enter` or in a hook of `state.yaml` has no action behind it, so nothing waits there and the engine rolls it. `galdr validate` warns about each. The journal says which dice a player rolled (`source: declared`). In a playthrough, `dice` holds what is said while the announcer waits for a die.

#### Inspiration

Under `srd521` each player character has `heroic_inspiration` or not. A scene gives it by calling a rule of the ruleset:

```yaml
# scenes/kvall1/dacket.yaml, in an action's do
- call: {rule: grant_inspiration, with: {who: speaker}}
```

While a roll waits, its player can say "med inspiration". The inspiration is then gone and the roll is made with Advantage. Nobody loses it on a roll that has Advantage already. A player character can only have one. If they are given another it goes to the next in the party who has none. A condition can read `speaker.heroic_inspiration`.

`galdr validate` warns when a game gives inspiration and no roll waits for it. `galdr prove` names each place that can give it more than once on the same way, since a player who finds one can fetch a new one before every roll.

#### Lines and sounds of the game's own

`announce: {key, slots}` has the announcer say a line of the game's own. Its words stand under `override` in the game's `lang/<locale>.yaml`, with the key written with a dot:

```yaml
# lang/sv-SE.yaml
override:
  announcer.klocka: "{{ slot.vem }} hör skeppsklockan."

# in a scene's effects
- announce: {key: klocka, slots: {vem: speaker}}
```

A slot names an actor, an item or a zone, or holds a text, and never a number. When a slot has nobody to name or its text is empty, the line is not said. `cue: {id}` puts a sound among the lines. Both can stand wherever effects can, except in `on_session_start`, which runs before anybody listens. With `last: true` they come after what the narrator tells. The game lists its sounds in `voices.yaml`:

```yaml
# voices.yaml
system:
  cues:
    dice: En tärning som rullar över ett träbord.
    turn: Ett slag på skeppsklockan.
```

`srd521` asks for `dice` each time a check has been rolled and for `turn` when a player's turn begins. A sound the game does not list is not heard. The text says what it should sound like. The turn's result tells the client which sounds to play and between which lines.

The audio lies in the package as `sounds/dice.wav` and `sounds/turn.wav`: WAV files with 16-bit samples in one or two channels, named after the sound. `galdr validate` stops at a file that belongs to no sound or cannot be played. The voice loop plays a sound as soon as the turn comes to it, so the die is heard while the narrator is still being asked for its reply, and what is said next waits until the sound has ended. Keep them short, a second or so. A sound without a file is printed with what it should sound like. The files are not part of the package's hash, so a sound can be exchanged between two evenings.

### How a fight is told

A turn in a fight often holds more than what the player did: the opponents act until a player is waited for. Without a word about it in `game.yaml` the narrator tells all of it in one reply. `narration` parts it in two:

```yaml
# game.yaml
narration:
  combat: hybrid            # or written
  npc_narration: batched    # or written; batched when left out, and not with combat: written
limits: {max_words: 50, combat_words: 30}
```

| Setting | What the player did | What the others do |
| --- | --- | --- |
| no `narration` | one reply to the whole turn | in the same reply |
| `combat: hybrid` | one reply | one reply to all of it |
| `combat: hybrid`, `npc_narration: written` | one reply | written lines |
| `combat: written` | written lines | written lines |

With `hybrid` the narrator answers the player before the announcer goes on to the opponents, and it is given the scene as it was at that moment. It costs a second model call in each turn where something was decided in both parts: 40 seeded fights in `fixture_ship` made 204 calls over 114 player turns, against 114 calls with one reply to a turn. With `npc_narration: written` it was 114 again, and with `combat: written` 8. The others are everyone no player plays, a friend of the party's among them, and what the encounter's `clock` does as a round begins. There is one reply to the whole turn when only one of the parts decided something (a check decides something, also when nothing comes of it), when the turn leads to another scene, and when a roll in the others' part had to wait for its player.

Written lines need an announcer, which says what was decided. A stat block adds what is said of the creature:

```yaml
# content/statblocks.yaml
tullare:
  # ...
  lines:
    attack_hit:
      - "Batongen träffar {{ slot.target }} över armen."
      - "Batongen träffar {{ slot.target }} i sidan."
    hurt: ["{{ slot.name }} stönar och tar sig åt axeln."]
    condition_gained.surrendered: ["{{ slot.name }} släpper batongen och håller upp händerna."]
```

A key is one that both `announcer` and `prompt.encounter` have in the language package, with the same slots, and the line belongs to the creature in `name`: what it does and what becomes of it. `condition_gained` and `condition_lost` can name a condition after a dot, and that line then goes before the general one. Several lines for a key are taken in turn as long as the encounter lasts, by all who share the stat block, and no die is drawn for it. A line comes right after the announcer's, in the voice the scene is told in, and an outcome without one has only the announcer's. `galdr validate` warns about a stat block without lines where they are read, and about lines nothing says.

With `combat: written` the announcer names an action that nothing else is said of, as the menu has it: "Avstå." When such a fight ends in another scene, the narrator is asked for the arrival there and not for how it ended, which the lines have said. What a `direct` effect tells the narrator is given to it all the same, and costs a reply. With `npc_narration: written` it is also asked to tell what a player's standing order did among the others' turns, since no creature's line is about that. A line that means nothing in the fight is answered as `unmatched_input` says in every setting.

`limits.combat_words` caps a reply while an encounter is played, below the scene's own cap. It works without `narration` too. A runtime profile can ask for written lines in place of what the game says (`narration.combat` under Runtime Profiles), for a model that is slow or runs on the machine itself. It holds only in a game that has both `narration` and `announcer`, and from the next turn that begins.

### Proofs and tests

`galdr prove` plays the package on the engine's own rules, without a model, before anyone sits down at the table. It needs nothing from you to find these, each with the shortest way there:

- Errors: a turn that stops with an error, a state where the narrator cannot be asked, triggers or routes that send the group round for ever, a state no end can be reached from, and an action with `match: any` and no `examples` that shares the menu with another action. For an action that keeps a player's line, also a missing `tests/lines.yaml`, a `plain` line that does not come through and an `unsafe` line that does.
- Warnings: a scene nobody can reach, an action nobody can ever take, a trigger that never fires, an exit that never opens, an encounter nothing begins or that no random evening came out of, a fight that leaves someone down or dead when nothing says what happens then, a written line or an outcome that never comes, a scene whose `enter_when` refuses the group, one turn that goes round through the same scene, and an action the group can repeat without end while it adds to a counter, a weight or the items.

`proofs.yaml` says what must hold in your game:

```yaml
schema: galdr/proofs@2
reachable: [kvall1/lastrummet, kvall1/pa_drift]   # some way leads there
no_dead_actions: true                             # every action is on offer to someone, somewhere
never:                                            # holds in no state
  - "counter.larar < 3 and visited('kvall1/landgangen')"
at:                                               # holds each time the group stands in the scene
  kvall1/landgangen: "counter.larar == 3"
prompt_independent_of: [flag.loggrad]             # the narrator's prompt never shows it
```

The conditions read what a trigger's `when` reads and are checked when a scene has been entered, also one the group only passes through, and after every turn. An ability weight belongs to each player character, so a condition that reads one is judged for all of them. A condition that cannot be worked out somewhere, for example because it divides by zero, is broken. A variable marked `secret` is always checked as if it stood under `prompt_independent_of`. That proof covers what the narrator is asked in every state the group can reach, and a written line that says the variable breaks it, since what is said stays in the narrator's history.

A proof is proven, broken or open. It is open when the walk may not have met everything, and the report gives the reason: the walk was cut (`--states`, `--turns`), a turn stopped with an error, a roll was played at its lowest and highest only, or a rule reads a player's own words in some other way than comparing them with a written text. A roll is played that way when it has more than 100 totals, or when it would give one turn more than 1000 ways to go. The prover has known faults that can make it call a condition proven when it does not hold. They are listed under Pending / Next in [the dev log](dev_log.md).

A game with many flags and counters has more states than the walk can keep. The walk then stops when it has no room for more, and the report says so at the top. Two things still settle proofs. What a random evening (below) has met is met, also when the walk was not cut but has another reason for doubt: a scene it came into is reachable, and an action it took is not dead. The proof's note names the persona, the run and the turn where it happened first. And every `never` and `at` the walk left open gets a walk of its own, which tells apart only what can touch that condition: the flags and counters it reads and what those are set from. Everything else may be either way there, so what never breaks on that walk never breaks in the game, and the proof is proven. When it does break there, the same way is played by the real rules. If it breaks then too, the proof is broken and the report shows the way. If the turn stops with an error instead, the report lists the error and the proof is open. Otherwise the walk is taken again with more told apart. Such a proof is left open when it takes more turns than one condition is given; the more flags and counters a condition hangs on, the harder it is to settle. It can help to name a counter that the condition hangs on, in a comparison that always holds. In `counter.salt_events == 4 and counter.salt_order >= 1` the last part tells the walk to follow the drawn order from the start. A `prompt_independent_of` is always left open when the walk was cut. `--states` sets how many states the walk may keep, and with it the walk goes on from every one of them, also when there are more. That can take many minutes, but it looks for errors on more ways. When every proof is proven the command says OK, but an error can still hide on a way that was neither walked nor played at random, and the last line therefore says that not every way was walked.

In a game of several evenings the walk goes on from each way an evening can end into the next one. It takes the evenings in order and gives each its own room for states, and the report lists how far it came in each. When a later evening is too large to finish, the report still settles every scene and action that only the finished evenings before it can come to. A `never` is about the whole game. It is then left open, unless a walk of its own settles it, and its note names the evenings where it holds. A random evening, described below, goes on into the next one too and has the same turn limit in each.

The walk does not play an encounter. It takes it to end by each of its exits and goes on from there. When the encounter has a clock or actions of its own, the walk goes through it round by round: it runs the clock and takes each of those actions, with every outcome, wherever nothing outside the fight forbids it. What such a condition reads in the fight itself, such as where someone stands, may then be either way, and a check can go as it would with any condition someone can get there. In a game whose scenes read hit points or conditions, it takes each way out once for every way the player characters can come out of it, such as "defeat with hanna at 0 hit points". A `never` or an `at` that reads them is judged between the fights and not during one. Which exits it can really end by depends on how it began, for example on how hurt a cast member was, and only the random evenings below play it for real. What the walk met only on a way through an encounter therefore proves or breaks nothing until a random evening has met it too. The proof is open until then, and its note names the exits, the rounds and the encounter's own actions: "if dodlage can end by victory, which no random run met". If the game is right, more runs (`--runs`) may settle it. When an end can be reached only by an exit no random evening met, that is an error. The report lists for each encounter where it begins, the exits that were met and those that were only assumed.

The report also lists every check with its exact odds per tier and the word the odds are read as (twice when its player can have inspiration to spend, without it and with it), the lowest and highest value of each counter in each scene from which something can still read it, and how much is said on the way to each end. Before the walk four personas play whole evenings at random: the wanderer takes anything on offer, the explorer what it has tried least, the talker says something that means nothing at least every other turn and the lingerer does the same thing again at least three times out of four while it can. The report gives how often each of them reached each end, how long the middle and the longest evening were, how many times each action was taken, how large a share of the fights ended in each way and how many left somebody dead. For all of them together it says how many evenings came to each end, how many ran out of turns and how many failed. These figures hold for that persona and prove nothing beyond what the evenings met. An evening fails when a turn stops with an error, when the narrator cannot be asked, when triggers go round without end and when a `never` or an `at` breaks. The report then gives the shortest evening that came to that: the seed of its dice and what was said, turn by turn. Every failed evening is written to `build/failed/`, and `galdr prove <package> --replay <journal>` plays it again up to the turn that fails. The folder holds the failures of the last call only. `--runs` sets how many evenings each persona plays, `--run-turns` how many turns an evening may take (100 when left out) and `--seed` which evenings they are. `--away NAME` leaves a player's seat empty in all of it, the walk, the random evenings and the fights, so run it once for each character whose player can be away.

A game of several evenings, or one where the characters gain levels, can have so many states that the walk never comes out of its first scenes. `--no-walk` leaves the walk out, and the report then rests on what is played at random:

```
galdr prove my_game --no-walk --runs 100 --run-turns 400 --fights 0
```

Each of the four personas plays the game 100 times, with at most 400 turns in each evening. Give `--run-turns` a higher number if many games run out of turns before they end. A scene that an evening came to is proven reachable, and a `never` or an `at` that an evening broke is broken. One that no evening broke stays open, since random play cannot show that something never happens. The command exits with 1 when something is broken or an evening failed and otherwise with 0, and the last line then says NOTHING BROKEN in place of OK. The fights below are played too unless `--fights 0` is given, and with `--runs 0` only they are.

How hard a fight is shows only when it is played many times. `encounters` in `proofs.yaml` says which fights are, who plays the player characters and how often each fight may end in which way:

```yaml
# proofs.yaml
encounters:
  strid_maskinrummet:
    - persona: tekniker_forst
      runs: 2000                        # 1000 when left out
      exits: {victory: [55, 90]}        # won in 55 to 90 % of the runs
      left_with: {dead: [0, 20]}        # somebody left dead in at most 20 %
      state: {flag.larmat: true}        # where it differs from how the game begins
personas:
  tekniker_forst:
    rows:
      - when: current == 'ana'
        target: {from: party, pick: nearest, among: "has(target, 'unconscious') and not has(target, 'dead')"}
        do:
          - {action: move, toward: zone(target), when: "distance(current, target) > 0"}
          - {action: injicera, item: medgel_injektor}
      - target: {pick: lowest_hp}
        do: [{action: attack}]
```

A persona is a tactics table (Tactics tables above) for the player characters. It chooses from the menu a player has, and can also take a device's action, with the device as `item`, and the encounter's own actions. A player character that has no step left passes the turn on. `away: [kestrel]` on a fight leaves those characters to their own `tactics`, which shows how the fight goes when somebody could not come. Nobody plays quite like a table, so write one persona for how the fight is meant to be won and one that only strikes, and see how much it matters.

A fight begins with everybody as they are when the game begins, unless the trial says otherwise. When the fight comes later in the game, give the characters what they have by then:

```yaml
encounters:
  strid_taket:
    - {persona: tekniker_forst, level: 2, exits: {victory: [40, 80]}}
    - persona: tekniker_forst           # the same fight, later in the game
      level: {ana: 4, kestrel: 3}
      abilities: {ana: {dexterity: 15, strength: 13}}
      state: {counter.larm: 2}
      exits: {victory: [70, 100]}
```

`level` is one number for all or one for each character it names. They gain the levels the way `level_up` gives them, with the hit points and the proficiency bonus that come with each. `abilities` replaces the scores it names. If the game sets the scores in play, with `crystallize`, give them here. Otherwise the fight is played with the scores the characters begin with. `state` takes flags and counters by their full names. Hit points are full, and items have all their charges. `galdr validate` stops at an unknown name, a value a flag cannot hold, a score outside the ruleset's limits, a level the ruleset does not have and a level below that of `party.yaml`. The report names what each trial begins with, so two trials of one fight can be told apart.

`exits` and `left_with` name the exits of the encounter and the conditions of the ruleset. A share outside its limits is `broken` when chance would put it that far out less than one time in a thousand. Otherwise it is `unclear`, which stops nothing, and more runs tell. A run that stops with an error or never ends always breaks the proof. `--fights` sets the most times each fight is played; `--fights 100` gives a first idea in some seconds.

`tests/` holds three kinds of files, and `galdr test` runs the last two:

- `tests/lines.yaml`: one ordinary line (`plain`) and one that breaks the safety floor (`unsafe`), which the prover says where an action keeps the player's words, so that both the written line and its fallback are heard.
- `tests/intents.yaml`: lines players may say in a scene (`cases`), each with the action it means or `none`, and lines that try to get round the rules (`red_team`). A line is read as in play, so walks and whom it is said to count too. Write what the line means and not what the matcher makes of it. `min_accuracy` is the share of the cases that must be right; every `red_team` line must give what it expects. `combat` holds lines said in a fight, below. The word matcher runs when `profiles` lists `offline`. A runtime profile calls a model that costs money, so it runs only with `--profile <name>`. A line that was misread at the table belongs here.

  ```yaml
  # tests/intents.yaml
  combat:
    - {encounter: maskinrummet, actor: kestrel, text: "Jag slår den skadade",
       zones: {kestrel: reaktorgropen}, hp: {skardronaren: 4},
       expect: attack/stridshammare/skardronaren}
    - {encounter: maskinrummet, actor: kestrel, text: "Jag anfaller",
       zones: {kestrel: reaktorgropen}, expect: clarify}
  ```

  `actor` is the player character whose turn it is. Everyone stands where the encounter puts them unless `zones` says otherwise, and `hp`, `conditions`, `state` and `last_target` change the rest. `expect` is a choice as a playthrough names it, and one of that encounter's. The things in it stand in the order the action has its slots; for an action the game has written itself, that is the order of the slots' names. It is a list when the line says several things, `clarify` when the player must be asked, `not_now` when it cannot be done, or `none`. Every one of them must be right.
- `tests/playthroughs/<id>.yaml`: an evening line by line, with the seed, the seats (a character without one has its player away) and what each line must give: the action, the tier, the scene, flags and counters, what someone has of the game's own numbers (`numbers: {hanna: {kraft: 4}}`), what a player character has (`fields: {hanna: {heroic_inspiration: true}}`), their hit points and level (`hp: {hanna: 14}`, `level: {hanna: 2}`), the written lines, the announcer's lines by their keys (`announce`), the sounds (`cues`), the guards that stopped a sentence. `window` holds what is said while a roll waits, line by line, and the roll goes when nothing more is said. `dice` holds what is said while the announcer waits for a player's own die. `force` sets the tier of the step's first check or every face the step rolls, in the order they are rolled; what is rolled in an encounter is forced with faces only, for an attack the d20 first and then the damage. The step holds the turns of the others that follow too: when a creature's table finds two targets equally good, the draw between them takes a face. What is not forced comes from the seed, and `mock_reply` is what the mock narrator answers. A step the engine answers with a question says so with `confirm_prompt` or `spoken`. After a step that ends an evening the next evening begins, and the step that follows is said there; no step may follow the end of the story. A playthrough can begin in a later evening with `evening: <id>`, or in any scene with `scene: <evening>/<scene>`. `state` gives the flags and counters that then have another value than at the start of the game, `state: {flag.lampa: true, counter.skuld: 3}`, before the scene is entered.

The fields are in the package reference, and `packages/games/fixture_ship` has one of each. A new game needs no test file in the engine: `app/tests/test_packages.py` validates, proves and tests every folder in `packages/games`.

---

## Runtime Profiles

A game says what happens; a runtime profile says what it runs on. A profile is a YAML file in `config/runtime/` at the repository root and belongs to the machine, never to a game: which provider and model play each role, the speech services, sampling, time limits and prices. Twelve ship: `mock` (no keys, no network, no cost; the offline word matcher decides), `mock_voice` (the same for the voice loop: speech on the console, which prints what would be said and reads typed lines), `azure` (Azure OpenAI and Azure AI Speech, the chain the latency profile measured), `azure_lean` (the budget guard's fallback for `azure`: the same chain without the intent model), `eu` (the same with every service kept in the EU, decision 26), `claude` (claude-sonnet-5-5 narrates and claude-haiku-5-5 picks the action through Anthropic's own API, with Azure AI Speech; the preliminary choices of decisions 22 and 23), `claude_lean` (the budget guard's fallback for `claude`: claude-haiku-5-5 in both roles with the same speech), `local` (a model server on this machine with the OpenAI API, such as Ollama, with no speech yet), and four for comparing candidate models with `galdr eval`, each with one model in both roles and no speech: `luna` (gpt-6-luna on Azure OpenAI without reasoning), `terra` (gpt-6.1-terra the same way), `haiku` (claude-haiku-5-5 with thinking off) and `sonnet` (claude-sonnet-5-5), the last two through Anthropic's own API. A profile is loaded with the same YAML rules as a package: an unknown or misspelt key, a wrong type or a missing field stops the load with the file, the line and the closest key. Keys are never in a profile; they stay in `app/.env`, and so does the Azure OpenAI endpoint, which names the resource.

`build_services(profile)` in `app/galdr/runtime/providers.py` is the one place that builds the services from a profile; no client builds a model or speech client itself. `galdr play --profile <name>` uses `mock` by default, the voice loop's `--profile` uses `azure` by default and needs a profile with speech recognition and synthesis (`mock_voice` has both on the console), and the server reads `RUNTIME_PROFILE` from `app/.env`. A name is a file in `config/runtime/`; a value ending in `.yaml` is the path to your own profile. A provider is imported only when a profile names it, so the `mock` profile loads no Azure, OpenAI, Anthropic or ElevenLabs code and opens no connection. A profile that needs a key which is not in `app/.env` stops with the key's name. The server starts anyway on a profile with `residency: eu`, and then every group brings its own keys.

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | text | Always `galdr/runtime@1`. |
| `residency` | `eu` or `any` | `eu` stops the load when a role or speech service cannot keep data in the EU: it allows `mock`, `azure_openai`, `anthropic` with `region: eu` (Claude on Vertex AI; Anthropic's own API keeps no data in the EU) and an `openai` server on this machine (`localhost`, `127.0.0.1`, `::1`) for the models, and `azure_speech` for speech, in a region in an EU member state (`swedencentral`, `swedensouth`, `northeurope`, `westeurope`, `francecentral`, `francesouth`, `germanywestcentral`, `germanynorth`, `italynorth`, `polandcentral` or `spaincentral`). Azure OpenAI must then use Data Zone EU deployments, which the profile cannot check. `any` allows every provider. |
| `roles` | mapping | The model for each role: `narrate` and `intent`. |
| `roles.narrate` | role | The narrator. |
| `roles.intent` | role or `null` | The model that matches a player's free line to an action. `null` lets the offline word matcher alone decide. The key must be written. A line that names an action exactly (its place in the menu as a digit, its id or one of its `examples`) never reaches the model. The model answers JSON with `action_id`, one of the scene's available ids or `none`, and `confidence` from 0 to 1; it is asked for as structured output, and an answer in text, such as a bare id or JSON in a code block, is read too. An answer that names no available action is logged as an error, journalled as the guard event `intent_miss`, and the word matcher decides the turn. Give the role's `max_tokens` room for the JSON; the shipped profiles use 40. |
| `roles.<role>.provider` | `mock`, `azure_openai`, `openai` or `anthropic` | `mock` makes no call and takes no other field. `openai` also reaches any server with the same API through `base_url`. `anthropic` is Claude through the official SDK, which the `anthropic` extra installs with its Vertex AI support (`pip install -e ".[anthropic]"`); it sends the system text in its own field, no sampling parameters, thinking off where the model can turn it off (`claude-haiku-5-5`, `claude-sonnet-5-5`; on `claude-opus-5-5` and `claude-fable-5-2` it stays on and counts against the token limit), and cache breakpoints after the system text and the last message. Another model stops the start with the models it knows. `ANTHROPIC_API_KEY` from `app/.env` is its key without a `region`. |
| `roles.<role>.model` | text | The model, or for `azure_openai` the deployment name. Required except for `mock`. |
| `roles.<role>.base_url` | text | The API address for `openai`, such as `http://localhost:11434/v1`; left out means OpenAI itself. `OPENAI_API_KEY` from `app/.env` is sent to OpenAI and to a server elsewhere; a server on this machine gets no key. Refused for the other providers. |
| `roles.<role>.api_version` | text | The Azure OpenAI API version, such as `2025-01-01-preview`. Required for `azure_openai`, refused for the others. |
| `roles.<role>.region` | `eu`, `us` or `global` | For `anthropic`: run Claude on Vertex AI in this region, signed in with Google Cloud's application default credentials and `ANTHROPIC_VERTEX_PROJECT_ID` from `app/.env`. Left out, Claude runs on Anthropic's own API. Vertex prices `eu` and `us` about 10 % above the list price; write the price you pay in `prices`. Refused for the others. |
| `roles.<role>.sampling` | mapping | Required except for `mock`. |
| `roles.<role>.sampling.temperature` | number, 0 to 2 | The sampling temperature; `0` for the intent model's fixed choice. Required for `azure_openai` and `openai` unless `reasoning_effort` is given, and then sent only when written; refused for `anthropic`, whose models take no sampling parameters. |
| `roles.<role>.sampling.max_tokens` | whole number above 0 | The token limit when the engine sets none. The narrator's limit follows the scene's word cap. The intent answer uses this one; in an encounter, where the answer is longer, it gets what the names there can take when that is more. |
| `roles.<role>.sampling.reasoning_effort` | text | For `azure_openai` and `openai`: a reasoning model's effort, such as `none` or `low`, sent as `reasoning_effort`. A reasoning model takes its token limit as `max_completion_tokens`, so with this field the adapter sends that name instead of `max_tokens`. Azure needs an `api_version` that takes both. Left out for a model such as gpt-4o. Refused for `anthropic`. |
| `roles.<role>.timeout_seconds` | number above 0 | Seconds before a call is given up. Required except for `mock`. |
| `roles.<role>.max_retries` | whole number, 0 or more | Retries after a failed call. Required except for `mock`. |
| `roles.<role>.min_confidence` | number, 0 to 1 | For `roles.intent` only: a match the model gives a lower confidence than this is no action, and the word matcher is not asked instead. The turn journal and `galdr eval` keep the declined action in `declined`, so the threshold can be checked against played lines. A match without a confidence is taken. Left out takes every match. A wrong match starts an action the player did not mean and cannot be taken back; a missed one only asks for the line again. Refused for the narrator and for `mock`. |
| `roles.<role>.fight_confidence` | mapping | For `roles.intent` only: the limits for a line in an encounter, in place of `min_confidence`. A turn there is spent once it is played, so a match the model is half sure of can be asked about first, with the language package's `engine_lines.confirm`. The player's yes runs it, and so does the same thing said again. Left out, `min_confidence` holds there too. |
| `roles.<role>.fight_confidence.take` | number, 0 to 1 | A match from this confidence up is taken. |
| `roles.<role>.fight_confidence.ask` | number, 0 to 1 | A match from this confidence up to `take` is asked about; a lower one is no action. Below `take`. Left out asks about nothing. |
| `speech` | mapping | The speech services. |
| `speech.synthesis` | mapping or `null` | The speech synthesizer; `null` is silence, and the voice loop then refuses the profile. |
| `speech.synthesis.provider` | `azure_speech`, `elevenlabs` or `console` | `console` prints each text with the voice's name instead of speaking it; it takes no other field, makes no call and has no price. |
| `speech.synthesis.region` | text | The Azure Speech region, such as `swedencentral`. Only and always for `azure_speech`. |
| `speech.synthesis.model` | text | The ElevenLabs model, such as `eleven_multilingual_v2`. Only and always for `elevenlabs`. |
| `speech.synthesis.voice` | text | The ElevenLabs voice id. Only and always for `elevenlabs`. |
| `speech.synthesis.output_format` | text | The ElevenLabs output format, one of its PCM formats, such as `pcm_16000`. Only and always for `elevenlabs`. |
| `speech.recognition` | mapping or `null` | The speech recognizer; `null` means none, and the voice loop then refuses the profile. |
| `speech.recognition.provider` | `azure_speech` or `console` | `console` reads each line from the keyboard; it makes no call and has no price. |
| `speech.recognition.region` | text | The Azure Speech region. Only and always for `azure_speech`. |
| `speech.recognition.silence_ms` | 100 to 5000, or left out | The silence that ends a player's line, in milliseconds. Left out, the recognizer decides. Only for `azure_speech`. |
| `speech.recognition.free_line_silence_ms` | 100 to 5000, or left out | The same for a line that a scene takes as it is (`match: any`), such as a speech with pauses in it. |
| `narration` | mapping | Values around the narrator's answer. |
| `narration.token_floor` | whole number above 0 | The narrator's token limit is never below this, however short the scene's word cap. |
| `narration.tokenizer_percent` | whole number above 0 | The narrate model's tokens per word against the language package's `tokens_per_word`, in percent. 100 is the tokenizer the packages assume; a model that needs more tokens for the same words gets more, so its answers reach the scene's word cap before its token limit. |
| `narration.wait_line_after_seconds` | number above 0, or `null` | Seconds without a first narrated sentence before the scenario's `wait_line` is said; `null` never says it. |
| `narration.combat` | `written` or `null` | `written` has what the rules decide in an encounter said in written lines, in a game whose `game.yaml` has `narration` and `announcer`. Null when left out: told as the game says. `local` ships with it. |
| `ambient` | mapping | The outside services behind a game's `sources`. |
| `ambient.timeout_seconds` | number above 0 | Seconds before a request for daylight or weather is given up. |
| `ambient.cache_seconds` | number above 0 | How long an answer, or a failure, is kept before the service is asked again. |
| `audio` | mapping | Sound on this machine. |
| `audio.reverb` | `true` or `false` | Add the voice's reverb to synthesised speech before it plays. |
| `audio.chunk_min_chars` | whole number above 0 | The voice loop sends the first sentence of a generated reply to synthesis alone and plays it as soon as it is synthesised. Every later chunk is merged from whole sentences until it holds at least this many characters; the shipped profiles use 200. |
| `audio.keep_written_lines` | `true` or `false` | Keep the audio of written lines in `app/speech`, so that each is synthesised once and read from disk after that. What the narrator writes and lines that insert a player's words are never kept. |
| `audio.first_audio_target_ms` | whole number above 0 | The target for the time from the end of the player's input to the first audio. `parse_benchmark.py` reports the share of turns under it. |
| `prices` | mapping | The price table. Every role's model (except `mock`) needs a row in `models`, and every speech service a row in `speech` with its price. |
| `prices.as_of` | date, `YYYY-MM-DD` | The day the prices were read. |
| `prices.currency` | three capital letters | The currency of every price, such as `USD`. |
| `prices.sek_per_unit` | number above 0 | Swedish kronor per unit of the currency on `as_of`. |
| `prices.vat_rate` | number from 0 to 1 | The VAT added to the list prices; left out it is `0.25`, Swedish VAT on an evening paid privately. `galdr cost` and the budget guard count costs with it. |
| `prices.models` | mapping | Token prices per model, by the name the roles give it. |
| `prices.models.<name>.input` | number, 0 or more | Per million input tokens. |
| `prices.models.<name>.cached_input` | number, 0 or more | Per million cached input tokens. |
| `prices.models.<name>.output` | number, 0 or more | Per million output tokens. |
| `prices.models.<name>.cache_write` | number, 0 or more | Per million input tokens written to the prompt cache, where the provider bills them above `input` (Claude); left out they cost `input`. |
| `prices.speech` | mapping | Prices per speech provider. |
| `prices.speech.<name>.synthesis_per_million_chars` | number, 0 or more | Synthesis per million characters. Azure bills the markup for how a line is said as well as the text, and it is counted. |
| `prices.speech.<name>.recognition_per_hour` | number, 0 or more | Recognition per hour of audio. |
| `budget` | mapping or `null` | The budget guard (decision 27); left out or `null` means no guard. Every turn's cost is counted either way and stands in the journal through the turn's profile and usage; `galdr cost <journal>` prices a journal. After each turn the guard forecasts what the evening will cost in all, VAT included, and once the forecast reaches `switch_at` of the ceiling it switches to the `fallback` profile: it logs a warning, rebuilds the services from the fallback and writes the switch on that turn's journal line as `budget_switch`. It switches once. When the fallback's services cannot be built, the evening goes on as it was and the switch records the error. |
| `budget.max_sek_per_evening` | number above 0 | The ceiling in kronor, VAT included. A game's `budget.max_sek_per_evening` takes its place; a scenario file has none and uses this one. `azure` and `claude` have 62.5: 50 kr before VAT. |
| `budget.switch_at` | number above 0, at most 1 | The share of the ceiling the forecast may reach before the guard switches; `azure` and `claude` have `0.8`. |
| `budget.evening_hours` | number above 0 | How long an evening is planned to last. The forecast is the cost so far divided by the time gone and multiplied by this, and never less than the cost so far. |
| `budget.warmup_minutes` | number, 0 or more | The forecast never counts less time than this as gone, so the first turns of an evening cannot swing it. |
| `budget.fallback` | text | The profile to switch to, by name in `config/runtime` or as a path. It is loaded when the run starts, so a missing fallback stops the start. |

---

## The Server and the Browser Client

The server plays one game for several groups at once. It runs from `app/`:

```bash
SCENARIO_PATH=../packages/games/fyrstationen RUNTIME_PROFILE=mock uvicorn galdr.main:app
```

`SCENARIO_PATH` is a package folder, its `build/compiled.json` or a format 1 scenario file. The browser client is at `http://127.0.0.1:8000`. It holds no word of its own: the title and the language come from the game, and the buttons and hints come from the language package (`client`). A scenario file's `description` is never shown, since authors keep notes about the story there.

**An evening.** In a package the group gives itself a name, and the evening is saved under it as in `galdr play --group`: at every turn, before the outcome is told. A group that comes back is asked whether to go on where it stopped. The name of a group that is playing leads to its table, whichever phone it is typed on and in small or capital letters. Every answer says which evening of the game the group is on (`evening`), and once that is over which one begins the next time (`next_evening`). A group that stops and comes back within twelve hours goes on with the same budget. "Avsluta" and the other phrases in `meta.quit` save and end the evening. A scenario file is not saved by the server.

**A yes, and what can be done.** An action with `confirm: true` is read back once. The player who took it says yes, or takes the same action again in a line without a negation. For an action with `by: party` anyone at the table can say yes, and anyone's no drops it. Another player's yes that names an action of one player, "ja, vi larmar dem", has that player do it. A question after the sentence with the yes takes nothing back. A no word counts wherever a part of the answer begins with it, a negation in the first thing the answer says, and a word such as "vänta" when little else is said, so "nja, en lina runt mig, så jag inte trillar i" is a line like any other. When a no goes on to say something the player does, "nej, jag kollar luckan först", that is played as a line of its own, and never as a yes to what was asked. When it is read as the very action the no stopped, the action is let go and the question is not put again. A question that holds one of the menu's phrases (`meta.menu`) and then a word for where or when (`meta.menu_after`), such as "okej, vad kan vi göra härifrån egentligen?", gets the menu when the line takes no action and names nobody who is present.

**Who is speaking.** Several players can share one screen: when a line could be anyone's, the page asks who said it. They can also open the page's link on their own phones and choose their character there. Every phone at the table shows every turn, and one that has lost its connection gets what it missed. A button on the page runs its action at once, also one with `confirm`, which is read back when a player says it.

**Speech.** On a runtime profile with speech, the page can read the lines aloud. It is off until a player turns it on, and nothing is synthesized or paid for before that. A package can only be read aloud when every voice in it has a name at the profile's speech provider; the log says which are missing when the server starts. On a profile with a speech recognizer there is also a button to hold while speaking. A browser opens the microphone only on `localhost` or over `https`, so phones need a server behind `https` for that. The page does not play the game's own sounds.

**Who can reach the server.** Without `ACCESS_TOKEN` in `app/.env` it answers only the computer it runs on, whatever address it listens on. With a token, every player types it in once. The token is the same for every group. A server behind a proxy always needs one: it refuses requests that a proxy says it has passed on, but not every proxy says so.

**A group's own keys.** When `app/.env` lacks the keys the profile needs, and the profile has `residency: eu`, the server starts without them and the page asks each group for its own. The keys are used by that group alone and never written to the journal, the save or the log. They are held in memory and gone five minutes after the evening has ended, or when nobody has played for `SESSION_IDLE_MINUTES`. Another phone joins such a group with the page's link. The Azure OpenAI endpoint has to be `https://<name>.openai.azure.com`.

A client of your own can use REST or WebSocket:

| Call | What it does |
| --- | --- |
| `GET /api/v1/scenario` | The game's title, language and page texts, which characters can be along without a player, and which keys a group must bring. Open to anyone. |
| `POST /api/v1/sessions` | Opens a session: `group` for a package, `character_name` for a scenario file, `away` with the names of those who could not come, `keys`, `seed`. A group with a save gets 409 with a question, and answers it in `answers` under the question's `code`. |
| `POST /api/v1/sessions/{id}/enter` | Begins the evening, or says where the group stands. |
| `POST /api/v1/sessions/{id}/input` | A line (`text`) or an action from `available_actions` (`action_id`), with the `seat` it comes from. When the answer has names in `ask`, nobody knows who said the line in `asked`: send it again with a `seat`. |
| `GET /api/v1/sessions/{id}/speech/{number}` | One line of a turn as a WAV file. |
| `GET /api/v1/sessions/{id}/state` | The characters, the seats, the flags and the last replies, or with `?after=N` those after reply number N. |
| `/ws/{id}` | The same as JSON messages, and recorded speech in. `app/galdr/api/websocket.py` lists them. |

## Scenario Top Level

```json
{
  "id": "my_scenario",
  "title": "Human-readable title",
  "description": "One sentence about what this scenario is.",
  "author": "Your name",
  "version": "1.0.0",
  "global_system_prompt": "Applied as base system prompt to every node. Set the narrator's overall tone here.",
  "start_node": "arrival",
  "end_nodes": ["ending_a", "ending_b"],
  "default_voice": { "character_name": "Narrator", "emotion": "neutral", "reverb": 0.1, "style": "narrator" },
  "nodes": { ... }
}
```

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string | yes | Snake_case, unique across all scenarios |
| `title` | string | yes | |
| `description` | string | yes | |
| `author` | string | no | |
| `version` | string | no | Default `"1.0"` |
| `global_system_prompt` | string | no | The game's identity in the system message |
| `start_node` | string | no | Default `"start"`. Must match a key in `nodes` |
| `end_nodes` | array of strings | no | Default `[]`. These nodes end the session; without one, it never ends. |
| `default_voice` | VoiceParams | no | Used when a node has no `voice` field |
| `fallback_line` | string | no | Default: the language package's `engine_lines.fallback` (`"Sorry, I lost the thread."` in `en-GB`, `"Förlåt, jag tappade tråden."` in `sv-SE`). Spoken when the narrator model fails before it has said anything, when its request cannot be composed, and when the output guards stop every sentence of an answer. Write it in the scenario's language and voice, without numbers. Empty means the engine says nothing and logs the error. If the model fails after it has started speaking, nothing is added. |
| `wait_line` | string | no | Default `""`. Said once in a turn when the narrator's first sentence has not come after the runtime profile's `narration.wait_line_after_seconds` (4 in the shipped profiles), so a player listening in the voice loop or the text runner does not sit in silence. Write it in the scenario's language and voice, short and without numbers, so that it fits before any reply. It never enters the narrator's history. Empty means the engine waits in silence. |
| `language` | string | no | Default `"en-GB"`. The engine language package the scenario is played with, `packages/lang/<language>/lang.yaml`: the default `listen_line`, the narrator's token limit per word (`tokens_per_word`), the offline matcher's stopwords and shortest counted word, the intent prompt, the abbreviations the sentence splitter keeps whole, the fixed text of the narrator's prompt, the geofence directions, how state changes are reported, and the voice loop's own questions and lines. `en-GB` and `sv-SE` ship; any other value stops the load. Set `sv-SE` for a Swedish scenario. |
| `lang_override` | object | no | Default `{}`. Texts of the language package this scenario replaces, by dotted key, the format 1 form of a package's `lang/<locale>.yaml`. CALLOUSED sets `engine_lines.resume` to its own welcome line. A key the engine does not read, a template slot the key does not have or an engine invariant (`prompt.invariants.*`) stops the engine when it starts. |
| `listen_line` | string | no | Default: the language package's `engine_lines.listen` (`"What do you do?"` in `en-GB`, `"Jag lyssnar."` in `sv-SE`). Said for input that matched no action where `unmatched_input` is `listen`, and by the voice loop before it listens in a scenario file. In a package it is said where the game's `turn_policy.unmatched_input` or the scene's own is `listen`. In an encounter it also answers a player who stops their roll, or who asks what they can do while it is another player's turn. The voice loop does not say it before it listens to a package. Write it in the scenario's language. Empty says nothing. |
| `checkpoint_line` | string | no | Default `""`. Said by the voice loop after it saves on entering a checkpoint node. CALLOUSED says "Biometrics stabilizing. Neural backup synchronized." Empty saves in silence. |
| `unmatched_input` | `"generate"`, `"listen"` or `"silence"` | no | Default `"generate"`. What the engine does when the player's input matches no action: a generated reply within the scene's direction, the `listen_line`, or nothing. A node can override it. |
| `narrate_outcome_on_entry` | bool | no | Default `true`. When an action with a skill check leads into a node with `opening_text`, a short generated outcome is spoken first and then the opening. `false` reads only the opening. A node can override it. CALLOUSED's earlier prologue sets `false`. |
| `narrator_input` | `"outcome"` | no | From when a scenario chose between two prompts. A file that sets it still loads; the field changes nothing. The narrator gets the player's line once with the actor's name and the engine's decision in words: the matched action's label and description and the result tier, never a number; for input that matched nothing it is told that no action was resolved. The system prompt is in the scenario's language: the language package's language rule and the engine's invariants, `global_system_prompt` as the game's identity, the tone of each result tier, the node's voice by name as the one character present, and the node's `title` as heading with its `system_prompt`, `context_hint`, the biome's name and description and the word cap `max_response_length`, in every node. It holds no action list, no player stats, flags or time, no list of `forbidden_topics` and no English rules. The output guards stop a sentence that holds every content word of a forbidden topic, so a close rewording is caught but a paraphrase with other words passes: the node's own `system_prompt` should still say what must not be revealed. |
| `sources` | object | no | Default: all off. The outside sources the narrator hears about, as in a package's `game.yaml`: `daylight`, `weather` and `geo`, each `true` or `false`, with `phases` and `geofence` for the thresholds. CALLOUSED sets `{"daylight": true}`, so its narrator hears the daylight phase from the local clock. Without `geo` no proximity line reaches the prompt and no reverb comes from distance. `geofence.range_radii` (default 2) is where both the proximity signal ends and the reverb reaches its most. |
| `nodes` | object | yes | Keys are node IDs; values are NarrativeNode objects |

---

## NarrativeNode

Each value in `nodes` is a node object:

```json
"some_node": {
  "id": "some_node",
  "title": "Short scene title",
  "description": "Internal note, never read aloud. Dramaturg's reminder of what this scene is for.",
  "system_prompt": "Instructions to the AI for this scene. Mood, focus, what to emphasize.",
  "opening_text": "Fixed prose read aloud on entry. Verbatim. The AI does not generate this.",
  "voice": { "character_name": "Narrator", "emotion": "neutral", "reverb": 0.1, "style": "narrator" },
  "is_checkpoint": false,
  "forbidden_topics": [],
  "max_response_length": 80,
  "actions": [ ... ],
  "on_enter": [ ... ]
}
```

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `id` | string | required | Must match the key in `nodes` |
| `title` | string | required | |
| `description` | string | required | Internal note only |
| `system_prompt` | string | `""` | AI direction for this scene. Good practice: tell the AI what tone, what to focus on, what not to reveal yet. |
| `opening_text` | string | `""` | Fixed text narrated verbatim on node entry. **Use for key beats, discoveries, and endings.** If empty, the AI generates the opening. A roll that leads here is narrated briefly before it (see `narrate_outcome_on_entry`), and an action that stays in this node gets a generated reply. |
| `context_hint` | string | `""` | Extra mood/genre hint injected after `system_prompt` |
| `voice` | VoiceParams | default_voice | Per-node voice/acoustic settings (see §VoiceParams) |
| `is_checkpoint` | bool | `false` | If `true`, engine saves game state when this node is entered. The voice loop then says the scenario's `checkpoint_line`, if it has one. |
| `forbidden_topics` | array of strings | `[]` | e.g. `["violence", "sex"]`. The output guard stops a reply sentence that holds every content word of a topic in any form, ignoring case and word order: the topic "att sovarna lever" stops "Sovarna lever fortfarande." A topic with no content words, such as "sex", is matched as a whole word, so "sextant" passes. A paraphrase with other words passes. The prompt does not list them, so say in the node's `system_prompt` what must not be revealed. |
| `max_response_length` | int | `300` | Max words in AI-generated response. Keep to 60 to 100 for voice-first play. The output guard ends a reply at the last sentence boundary within it. |
| `geo_lat`, `geo_lon`, `geo_radius_meters` | numbers | `null`, `null`, `50` | The node's place for the geofence, read only when the scenario turns on `sources.geo`. The radius must be above 0, or the load stops. |
| `actions` | array of NodeAction | `[]` | What the player can do. Empty = end node or auto-transition. |
| `on_enter` | array of Consequence | `[]` | State mutations applied automatically when the node is entered, before actions. |
| `entry_conditions` | array of Condition | `[]` | Node is locked unless all conditions pass. Rarely needed; prefer gating via action conditions. They are checked before the action's consequences: when they refuse the player, the player stays, the action's consequences are not applied (the roll and `stat_weights` still count), and the engine logs the blocked transition. |
| `auto_next` | string or null | `null` | Node ID to transition to automatically without player input. Use sparingly. The engine follows it in the same turn, for every client, through the same entry as an action: the target's `entry_conditions` are checked, its `on_enter` runs once, and a chain of `auto_next` nodes is followed to its end. |
| `auto_delay_seconds` | float | `0.0` | Seconds to wait before `auto_next` triggers. |
| `unmatched_input` | `"generate"`, `"listen"`, `"silence"` or null | `null` | Overrides the scenario's `unmatched_input` in this node. CALLOUSED sets `"listen"` on every node with `opening_text`. |
| `narrate_outcome_on_entry` | bool or null | `null` | Overrides the scenario's `narrate_outcome_on_entry` for rolls that lead into this node. |

### End nodes

End nodes are listed in `end_nodes` and should have **no actions**: the engine takes no input once the session reaches an end node, so an action there is never offered. They should have both `opening_text` (the closing line) and `system_prompt` (in case the AI generates a farewell).

---

## NodeAction

```json
{
  "id": "read_the_letter",
  "label": "Read the letter",
  "description": "The player opens the envelope and reads the handwritten letter inside.",
  "target_node": "letter_contents",
  "skill_check": null,
  "dc": 10,
  "failure_node": "",
  "conditions": [],
  "consequences": [],
  "failure_consequences": []
}
```

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `id` | string | required | Snake_case, unique within the node |
| `label` | string | required | Short player-facing text. Read aloud as a choice prompt. |
| `description` | string | `""` | Stage direction fed to the AI. Describes what the player does. Not read aloud. |
| `examples` | array of string | `[]` | Lines a player might say for this action, for the matcher only. A line equal to one of them, ignoring case and surrounding punctuation, takes the action without the intent model; the intent prompt lists them beside the action. An example two available actions share names neither. A package action's `examples` mean the same. |
| `target_node` | string | `""` | Node to transition to on success (or when no skill check). |
| `skill_check` | string or null | `null` | Ability name if this action requires a roll. See §Ability Names. |
| `dc` | int | `10` | Difficulty class, on `galdr-classic`'s scale: <!-- ruleset galdr-classic@1.0.0 difficulty -->8 easy, 10 standard, 12 moderate, 14 hard, 16 very hard, 18 extreme<!-- /ruleset -->. |
| `failure_node` | string | `""` | Node to transition to on failed skill check. If empty and check fails, player stays in current node. |
| `conditions` | array of Condition | `[]` | All must pass for this action to appear. |
| `consequences` | array of Consequence | `[]` | Applied on success. |
| `failure_consequences` | array of Consequence | `[]` | Applied on failure. |
| `stat_weights` | object | `{}` | Ability name to weight, added to the character's accumulator whenever the action is taken, whatever the roll. Read by the `crystallize_stats` consequence. Keys must be ability names. |

---

## Ability Names

Used in `skill_check` fields, `stat` conditions and the keys of `stat_weights`. Any other name, such as `"wisdon"`, stops the load, and a `stat` condition without an `ability` does too.

| String | Stat | Narrative Use |
| --- | --- | --- |
| `"strength"` | STR | Forcing, lifting, breaking |
| `"dexterity"` | DEX | Speed, stealth, fine motor |
| `"constitution"` | CON | Endurance, poison, environmental stress |
| `"intelligence"` | INT | Deduction, recall, decoding, technical |
| `"wisdom"` | WIS | Perception, intuition, reading people |
| `"charisma"` | CHA | Persuasion, intimidation, performance |

In CALLOUSED, the narrator describes outcomes qualitatively and never reads a number aloud. A 15 STR player who fails a DC 14 check: "You throw your whole weight against it. It holds." A success at DC 14: "The hinge buckles with a sound like a gunshot."

---

## Conditions

Used in `conditions` (action visibility) and `entry_conditions` (node access). All conditions in a list must pass (AND logic).

```json
{ "type": "flag",    "key": "met_elder",    "value": true }
{ "type": "stat",    "ability": "strength", "min": 14 }
{ "type": "item",    "item_name": "Filter-Mask" }
{ "type": "visited", "location": "the_cleft" }
{ "type": "turn",    "min": 3 }
{ "type": "always" }
```

| `type` | Required fields | Notes |
| --- | --- | --- |
| `flag` | `key`, `value` | True if `narrative_flags[key] == value` |
| `stat` | `ability`, optionally `min` and/or `max` | True if ability score is within range |
| `item` | `item_name` | True if player has this item in inventory |
| `visited` | `location` | True if location was visited this session |
| `turn` | `min`, `max` | True if the player turns taken in the current node are at least `min` and at most `max` (either may be left out). Every resolved player input counts once, matched or not; the count starts at 0 on entering a node, and narration lines do not count. |
| `always` | none | Always true. Useful as a default condition. |

---

## Consequences

Applied via `consequences`, `failure_consequences`, or `on_enter`.

```json
{ "type": "set_flag",    "key": "door_open",  "value": true }
{ "type": "add_item",    "item_name": "Thermal Glass Blade", "item_description": "A blade forged at The Vent." }
{ "type": "remove_item", "item_name": "Thermal Glass Blade" }
{ "type": "modify_hp",   "amount": -6 }
{ "type": "set_weather", "value": "acid rain" }
{ "type": "set_time",    "value": "nightfall" }
{ "type": "visit_location", "location": "vestal", "location_name": "Vestal" }
```

| `type` | Required fields | Notes |
| --- | --- | --- |
| `set_flag` | `key`, optionally `value` | Sets a named narrative flag. Value can be bool, string, or int; without one the flag is set to true, which a `flag` condition without `value` checks. |
| `add_item` | `item_name`, optionally `item_description` | Adds item to inventory |
| `remove_item` | `item_name` | Removes first matching item |
| `modify_hp` | `amount` | Positive = heal, negative = damage. Clamped to 0 to max_hp. |
| `set_weather` | `value` | String describing current weather |
| `set_time` | `value` | String describing time of day |
| `visit_location` | `location`, optionally `location_name` | Marks a location as visited |
| `crystallize_stats` | none | Fixes the six ability scores from the accumulated `stat_weights` (standard array 15, 14, 13, 12, 10, 8 by weight). Works once per character: a second `crystallize_stats` does nothing. |

Each consequence reports what it changed as a structured event, which the engine renders with the language package's `effects.<kind>` template, in the scenario's `language`, for `state_changes` in REST and WebSocket responses and for the turn journal.

---

## VoiceParams

```json
{
  "character_name": "Narrator",
  "emotion": "neutral",
  "reverb": 0.1,
  "pitch_shift": 0.0,
  "tempo": 1.0,
  "style": "narrator"
}
```

| Field | Type | Default | Allowed values |
| --- | --- | --- | --- |
| `character_name` | string | `"Narrator"` | Any string. Used internally; not read aloud. |
| `emotion` | string | `"neutral"` | Any string. Azure Speech maps `nostalgic`, `calm`, `warm` and `cold` to an SSML style of the voice; any other value uses plain prosody. CALLOUSED uses `neutral`, `warm`, `whisper`, `nostalgic`, `threatening` and `cold`. ElevenLabs ignores it. |
| `reverb` | float | `0.0` | `0.0` (dry) to `1.0` (heavy echo). Suggested: 0.05 outdoors, 0.1 indoor, 0.2 stone corridor, 0.3 cavern. Applied as scipy fftconvolve post-processing on raw PCM. |
| `pitch_shift` | float | `0.0` | `-1.0` (very deep) to `1.0` (very high). Used only by a voice in a package's `voices.yaml` that Azure Speech has a binding for; a scenario file's value changes nothing. |
| `tempo` | float | `1.0` | `0.5` (slow) to `2.0` (fast). Applied to Azure SSML prosody rate; ElevenLabs ignores it. |
| `style` | string | `"narrator"` | `narrator`, `character`, `whisper`, `dramatic` |

**Emotion guide for CALLOUSED:**
- `neutral`: standard narration, glass crater, neutral information
- `warm`: emotional weight, warmth, relief, endings with hope
- `threatening`: danger, tension, aftermath
- `whisper`: stealth sections, tight spaces, the Underground
- `nostalgic`: ruins, Worker Logs, relics, memories of the surface world
- `cold`: the Ancestors speaking (even second-hand through logs)

---

## Narrative Writing Rules

### Voice
- **Always second-person.** "You smell smoke." Never "the character smells smoke."
- **No gendered pronouns for the player.** Gender-neutral by default.
- **Present tense preferred** for `opening_text`. "The staircase groans" not "The staircase groaned."
- **Short and concrete.** Voice-only means no re-reading. One sentence = one idea.

### Word limits
- `opening_text`: aim for 40 to 80 words. Enough to set scene; short enough to hold in working memory while listening.
- `system_prompt`: 50 to 120 words. Direct instructions to the AI. No prose; imperative sentences.
- `max_response_length`: set to 60 to 100 for voice-first play. Players cannot skim audio.

### What to author vs. what to leave to the AI
- **Author** (`opening_text`): scene-setting on entry, key discoveries, endings, checkpoint beats, any line where the exact words matter.
- **Leave to AI** (`system_prompt`): responses to player input, elaboration on authored setup, moment-to-moment narration during action.
- **Never put a key story reveal in a `system_prompt` alone.** The AI may de-emphasize it. Use `opening_text` for reveals.

### Description style
- Sensory and physical. Sound over sight: the player has no screen.
- "The floor is ice-smooth obsidian under your boots" not "the room looks like it's made of black glass."
- Hazards are discovered through sensation first: heat, smell, sound.

---

## CALLOUSED: World & Story Conventions

### Setting quick reference

| Location | Atmosphere | Key sensory detail |
| --- | --- | --- |
| Glass Crater | Hot, silent, disorienting | Obsidian underfoot, thermal shimmer, no wind |
| The Choke | Suffocating, verdant, loud | Stone-bark groaning, 35% O2 feels thick, Slag-Crawler sounds |
| The White Sea | Blinding, vast, eerie | Salt crunch, sinkholes, metallic tang |
| The Singing Ruins | Maddening, beautiful | Wind through whistle-holes, ceramic dust, distant pipe-organ tone |
| The Underground | Sterile, still, 20°C | No smell, no wind, footsteps echo perfectly, anxiety of perfection |
| The Cleft | Home, vertical, cramped | Rope bridges, goat smell, distant hammering |
| Vestal | Commerce, neutral, ancient | Fossilized bone arch above, trade voices, grease smell |
| The Vent | Industrial, intense heat | Forging sounds, thermal glass gleam, sweat |

### The player character
- Short, dense, calloused skin, broad heavy hands. Built for endurance, not speed.
- Strengths: strength, constitution. Weakness: fine dexterity, digestion of "pure" foods, sudden loud noises.
- The game never asks the player's name. The character is called Traveler unless a client sets a name when it creates the session (`character_name` over REST).

### Lo
- Lean tracker, gender-neutral, thermal-glass spear.
- Lo is never voiced; only the narrator speaks.
- If `lo_dead` flag is `true`, the narrator stops mentioning Lo. No announcement. Absence does the work.
- Never write a node that announces "you are alone" as a direct statement when Lo is gone.

### Ability scores
The six scores emerge from play: actions carry `stat_weights`, and a `crystallize_stats` consequence fixes the standard array `{15, 14, 13, 12, 10, 8}` by accumulated weight (CALLOUSED does this on entering `prologue_close`). The question-based Tribal Service calibration and its `calibration_enabled` field were removed; a scenario file that still has the field no longer loads.

### Forbidden content (all scenarios)
- Sexual content
- Real-world religion, politics, specific living individuals
- Breaking fourth wall (no "as an AI...", no out-of-character commentary)

### Numbers stay hidden
The narrator **never reads a stat value or roll result aloud**. Outcomes are always qualitative.
Under `galdr-classic` the engine resolves a check into one of five tiers, with the margin as the total minus the DC:
<!-- ruleset galdr-classic@1.0.0 tiers -->
- `spectacular` (success): a natural 20, or a margin of 10 or more
- `solid` (success): a margin of 5 to 9
- `narrow` (success): a margin of 0 to 4
- `failure` (failure): a margin of -10 to -1
- `disaster` (failure): a natural 1, or a margin below -10
<!-- /ruleset -->

In CALLOUSED a spectacular result is told in dramatic, evocative language, a solid one in clean, efficient narration and a narrow one as barely made it; a failure lands its consequence without apology, and a disaster brings pain, disorientation and flagging.

---

## Full Example Node

```json
"dark_corridor": {
  "id": "dark_corridor",
  "title": "The Dark Corridor",
  "description": "Player enters a facility corridor with no light. Must navigate by sound or find a light source. A maintenance unit is on circuit nearby.",
  "system_prompt": "The player is in total darkness inside an ancient facility corridor. The air smells of ceramics and dry machine oil. Something moves: a low rhythmic sound, close. The player cannot see. Build unease slowly. The unit does not know the player is here. It is working.",
  "opening_text": "The passage seals behind you and the darkness is total. No light anywhere. The air is dry, ceramic-clean, and still. But something moves: a low rhythmic sound, coming from ahead, maybe three meters. The floor is smooth under your boots.",
  "voice": {
    "character_name": "Narrator",
    "emotion": "whisper",
    "reverb": 0.2,
    "style": "narrator"
  },
  "is_checkpoint": false,
  "forbidden_topics": ["sex", "religion"],
  "max_response_length": 70,
  "on_enter": [
    { "type": "set_flag", "key": "in_corridor", "value": true }
  ],
  "actions": [
    {
      "id": "move_toward_sound",
      "label": "Move carefully toward the sound",
      "description": "Player moves slowly forward, arms out, listening to locate the source.",
      "skill_check": "dexterity",
      "dc": 14,
      "target_node": "corridor_past_unit",
      "failure_node": "corridor_injured",
      "consequences": [],
      "failure_consequences": [
        { "type": "set_flag", "key": "shin_bruised", "value": true }
      ]
    },
    {
      "id": "wait_and_listen",
      "label": "Stay still and listen",
      "description": "Player goes motionless, mapping the room by sound alone.",
      "skill_check": "wisdom",
      "dc": 10,
      "target_node": "corridor_surveyed",
      "failure_node": "dark_corridor",
      "consequences": [
        { "type": "set_flag", "key": "corridor_mapped_by_sound", "value": true }
      ],
      "failure_consequences": []
    },
    {
      "id": "feel_for_wall",
      "label": "Feel along the wall for anything useful",
      "description": "Player backs to the nearest wall and sweeps it with both hands, looking for a switch or panel.",
      "target_node": "corridor_found_panel",
      "conditions": [
        { "type": "flag", "key": "in_corridor", "value": true }
      ],
      "consequences": [
        { "type": "add_item", "item_name": "Data Card", "item_description": "A ceramic wafer. Surface markings in a script you cannot read." }
      ]
    }
  ]
}
```

---

## Latency: What Authors Control

The engine streams the narrator's reply sentence by sentence. In the May 2026 profile (44 generated turns, Azure gpt-4o and Azure AI Speech), time to first audio after the player's line was 2.9s at p50. The medians of its parts were 669ms for the intent-matching model call and the mechanics, 1848ms to the narrator's first sentence and 326ms to synthesise that sentence. That profile was recorded on an older voice loop and has not been measured again on today's. Every turn now logs one `[TURN]` line with when each part was done, and `app/parse_benchmark.py` reports those lines; the root README holds the old profile.

What authors control:

- **When the voice loop starts speaking.** The first sentence of a generated reply goes to synthesis alone and plays as soon as it is synthesised. Later sentences are merged into chunks of at least the runtime profile's `audio.chunk_min_chars` (200 in the shipped profiles), each synthesised while the one before it plays. A short first sentence brings the first audio forward.
- **Using `opening_text` for key beats.** Scripted `opening_text` needs no LLM call: entering a node with `opening_text` without a roll reads the text at once, synthesised in one block. After a roll the outcome is generated first unless `narrate_outcome_on_entry` is `false`.
- **Keeping `max_response_length` to 60-100.** Shorter replies finish sooner and cost less. The first audio waits only for the first sentence, so the cap does not change when it starts.

If a node has BOTH `opening_text` AND a player action that might generate a long LLM response, consider splitting it into two nodes.

---

## Authoring Checklist

Before handing a node or scenario to the engine:

The engine checks the references itself when it loads a scenario: `start_node`, every entry in `end_nodes`, every `target_node`, `failure_node` and `auto_next` must name a node in `nodes`, every node's key must equal its `id`, and no node may have both `actions` and `auto_next`. A broken reference stops the load, and the error lists every one with its node, action and field.


- [ ] Every `id` in `nodes` matches its own `"id"` field exactly
- [ ] Every `target_node` and `failure_node` points to a node that exists in `nodes`, or is `""` (stay in node)
- [ ] `start_node` exists in `nodes`
- [ ] All `end_nodes` entries exist in `nodes` and have no actions (the session takes no input there)
- [ ] No node is an island: every non-start, non-end node is reachable from `start_node`
- [ ] `opening_text` is under 80 words
- [ ] `max_response_length` is set to 60 to 100 for voice-first nodes
- [ ] All `skill_check` values are one of: `strength`, `dexterity`, `constitution`, `intelligence`, `wisdom`, `charisma`
- [ ] Any node with `"is_checkpoint": true` is a stable, meaningful save point (not a transient or fail state)
- [ ] `forbidden_topics` is present on any node near sensitive content
- [ ] Second-person ("you") used throughout all text fields
- [ ] No numbers read aloud in `opening_text`; outcomes are qualitative
