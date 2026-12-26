# Package field reference

Generated from the schemas in `app/galdr/pkg/schemas.py` by `galdr schema --reference` (from `app/`: `python -m galdr.cli schema --reference`). Do not edit by hand: the test `test_field_reference_is_current` fails until the file is regenerated.

## `game.yaml`

### GameFile

`game.yaml`: the game's identity, ruleset, language, players and turn rules.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/game@2` | required | Always `galdr/game@2`. |
| `engine_api` | `1` | required | The engine API the package is written for. |
| `id` | id | required | The game's id. |
| `version` | text | required | The game's version, `major.minor.patch`. |
| `title` | text | required | The game's title. |
| `ruleset` | [RulesetUse] | required | The ruleset and its options. |
| `language` | text | required | The game's language, such as `sv-SE`. |
| `players` | [Players] | required | How many players. |
| `modes` | list of `voice` or `text` | `voice`, `text` | How the game can be played. |
| `start` | text | required | The first scene, as `evening/scene` or `scene`. |
| `evenings` | list of [Evening] | empty | The evenings, in order. |
| `dice` | `keyed` or `stream` | `keyed` | `keyed` dice for new games; `stream` only for games migrated with goldens. |
| `direction` | [Direction] | required | The narrator's identity and rules. |
| `turn_policy` | [TurnPolicy] | see the model | Turn rules. |
| `announcer` | [Announcer] | none | A voice of the game's own that says what the rules decide; without it the narrator alone tells how things went. |
| `narration` | [CombatNarration] | none | How an encounter is told; without it the narrator tells a whole turn in one reply. |
| `sources` | [Sources] | see the model | Outside sources. |
| `limits` | [Limits] | see the model | Caps per turn. |
| `budget` | [Budget] | none | The cost ceiling per evening. |
| `rooms` | map from id to [Room] | empty | The rooms scenes are in, by id; a scene's `location` names one. |
| `reads` | list of id | empty | Ids of earlier packages whose exported flags and counters this one reads, as `memory.<package>.<name>`; each lies in a folder next to this one (decision 39). |

### Announcer

The voice that says what the rules decide, before the narrator tells it (decision 13).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `numbers_aloud` | `never` or `on_request` or `always` | `on_request` | When a player's roll is said in numbers: never, when a player asks for it, or with every roll. The narrator never has them. |
| `odds` | `before_roll` or `never` | `before_roll` | Whether a player hears how good the odds are before the die is rolled, in the ruleset's bands and never in numbers. |
| `confirm` | [Confirm] | see the model | How a roll the player chose to make waits after it has been read back. |
| `physical_dice` | list of id | none | The ruleset's check kinds whose die the players roll at the table and read out, such as `attack_roll`. The engine rolls every other die: damage, the turn order and what nobody plays. |

### Budget

The cost ceiling for one evening.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `max_sek_per_evening` | number | required | Most SEK per evening, VAT included. It takes the place of the runtime profile's `budget.max_sek_per_evening`. |

### ClockPhases

The hour of the local clock each daylight phase begins at, without a position.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `dawn` | whole number | `5` | Dawn begins at this hour. |
| `morning` | whole number | `7` | Morning begins at this hour. |
| `midday` | whole number | `12` | Midday begins at this hour. |
| `afternoon` | whole number | `15` | Afternoon begins at this hour. |
| `dusk` | whole number | `18` | Dusk begins at this hour. |
| `night` | whole number | `21` | Night begins at this hour. |

### CombatNarration

How what the rules decide in an encounter is told (decision 14).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `combat` | `hybrid` or `written` | required | `hybrid`: the narrator tells what the player did in one reply, and what the others do until a player is waited for as `npc_narration` says. `written`: the announcer and the creatures' own `lines` say all of it, and the narrator is not asked. |
| `npc_narration` | `batched` or `written` | none | With `hybrid`, how what the others do is told: `batched` (the default) in one more reply for all of it, `written` in the creatures' own `lines` in `content/statblocks.yaml`. |

### Confirm

How a roll waits after it has been read back (decision 13).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `mode` | `implicit` or `explicit` or `none` | `implicit` | `implicit`: the die is rolled when nobody says anything, and the player who took the action can stop it with "wait". `explicit`: the die is rolled when that player says yes. `none`: it is rolled at once. |
| `window_ms` | whole number | `1200` | How long the table is listened to before the die is rolled, in ms. A game played as text waits for a line instead. |

### DaylightPhases

Where each daylight phase begins.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `twilight_minutes` | whole number | `45` | Dawn and dusk last this many minutes on each side of sunrise and sunset. |
| `morning_hours` | whole number | `4` | Morning lasts until this many hours after sunrise. |
| `afternoon_hours` | whole number | `2` | Afternoon begins this many hours before sunset. |
| `clock` | [ClockPhases] | see the model | The phases by the local clock, used without a position or sun times. |

### Direction

The narrator's identity and the game's rules for it.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `identity` | text | required | Who the narrator is and what the game is. |
| `rules` | list of text | empty | Rules the narrator follows. |
| `version` | `1` or `2` | none | How the narrator is briefed for a turn. With 2 every line in the history and in the answer begins with its speaker's tag, what was said after the player's line in the same turn is given after it, an outcome before a scene's written opening is told in the scene it happened in, and the word cap stands last in every turn. A line that is none of the game's actions is answered from what the scene has and what can be done there, and the narrator is told to make up nothing the players could use. The history counts whole turns, a player's line stands in it under a name, and what the engine answered it with is there too. The state is split into what is new and what the players already know. None is 1: names in the history, and no rule for how an answer is tagged. |
| `one_voice` | true or false | none | With `version: 2`: the narrator is the only one who speaks and tells what the others say. The scene lists the narrator's tag alone, and an answer under any other tag is the narrator's. |

### Evening

One evening of play: a folder under `scenes/` and its first scene.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The evening's id, which is its folder under `scenes/`. |
| `start` | text | required | The evening's first scene, `evening/scene`. |

### ExplorationPolicy

Who may speak outside a mode.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `listen` | `any_seat` or `current_seat` | `any_seat` | Whose input is taken: any seat or only the current one. |

### GeofenceThresholds

When the narrator hears that the players are near a scene's place.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `range_radii` | whole number | `2` | The signal falls to nothing, and the reverb is at its most, this many radii away. |
| `approach_signal_permille` | whole number | `300` | Above this signal, in thousandths, the players are approaching. |

### Limits

Caps that keep a turn finite.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `trigger_chain` | whole number | `8` | Most triggers one turn may fire. When more are due the rest do not fire, and the chain is logged as an error and written to the journal. |
| `max_words` | whole number | `60` | Most words in a generated reply. |
| `combat_words` | whole number | none | Most words in a generated reply while an encounter is played; the scene's own cap when left out. |
| `steps_per_turn` | whole number | `64` | Most states an encounter may pass for one combatant's turn; one more is an error in the mode. |

### Players

How many players the game takes and how seats are bound.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `min` | whole number | required | Fewest players. With more characters than that in `party.yaml`, the others can be along without a player for an evening. |
| `max` | whole number | required | Most players. |
| `seats` | `roll_call` | `roll_call` | How seats are bound: a roll call at the start. Text mode uses `Name:`. |

### Room

A room of the game world, which scenes are in (decision 38).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | The room's name, as spoken. |
| `spoken_aliases` | list of text | empty | Other names a player may call the room. |

### RulesetUse

The ruleset the game plays under, at an exact version.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `use` | text | required | Ruleset id and exact version, such as `srd521@1.0.0`. |
| `options` | map from id to any value | empty | Values for the options the ruleset declares. |

### Sources

Outside sources the narrator may hear about; all off by default.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `daylight` | true or false | false | Daylight from the clock and position. |
| `weather` | true or false | false | The weather at the position. |
| `geo` | true or false | false | The players' position. |
| `phases` | [DaylightPhases] | see the model |  |
| `geofence` | [GeofenceThresholds] | see the model | The geofence's thresholds. |

### TurnPolicy

The engine's turn rules for this game (decision 17).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `unmatched_input` | `respond_in_direction` or `listen` or `silence` | `respond_in_direction` | Input that matches no action: a generated reply within the scene's direction, the language package's listen line, or nothing. |
| `outcome_on_scripted_entry` | `narrate_then_opening` or `opening_only` | `narrate_then_opening` | After a roll into a scene with an opening: a short outcome first, or only the opening. |
| `history_turns` | whole number | `8` | Turns of history the narrator gets. |
| `numbers_aloud` | true or false | false | Whether the narrator may say numbers. |
| `exploration` | [ExplorationPolicy] | see the model |  |

## `state.yaml`

### StateFile

`state.yaml`: declared counters and flags, their bounds, visibility and renderings.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/state@2` | required | Always `galdr/state@2`. |
| `counters` | map from id to [Counter] | empty | Counters by id. |
| `flags` | map from id to [Flag] | empty | Flags by id. |
| `flag_start` | `default` or `legacy_unset` | `default` | `default`: each true-or-false and enum flag starts at its `default`. `legacy_unset`: they start unset, as format 1's flags did, so `flag.x` and `not flag.x` both fail until the flag is set; a migrated game keeps this until its dramatist approves the start values (decision 18). |
| `hooks` | [Hooks] | see the model | Effects at fixed moments. |

### AnnounceArgs

A line the announcer says, in the words of `announcer.<key>` in the language package. Nothing is said in a game without an `announcer`, nor when a slot has nobody to name.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `key` | id | required | The line: `announcer.<key>`. A game gives its own lines their words in its `lang/<locale>.yaml`. |
| `slots` | map from id to text or [FirstOf] | empty | What the line's holes say, by name: an actor, an item or a zone, which is said by its name, a list of them, a text or a value with words of its own. Never a number. |
| `last` | true or false | false | Said when the turn has been told, such as whose turn it is; otherwise before the narrator tells it. |

### ApplyArgs

Give an actor a condition, in a ruleset's rule or an item's action.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | text | required | Who gets it, an actor. |
| `condition` | id | required | A condition from the ruleset's `conditions.yaml`. |
| `levels` | whole number | `1` | How many levels, for a condition that has them. |
| `until` | `turn_start` or `turn_end` | none | It ends by itself at the start or the end of the next turn of the actor in `of`; without it, it stays until it is removed or the encounter ends. |
| `of` | text | none | Whose turn `until` counts; `target` when left out. |
| `source` | text | none | The actor it comes from, for a condition that asks who that is, such as the grappler. |

### Band

A written rendering of a counter for the narrator, used while `when` holds.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `when` | text | required | A condition, such as `counter.heat >= 6`. |
| `text` | text | required | What the narrator is told. |

### CallArgs

Run a named rule from the ruleset or the game's `rules.yaml`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `rule` | id | required | The rule's name. |
| `with` | map from id to any value | empty | The rule's parameters. |

### CheckArgs

A check inside a list of effects, with its own outcomes. In a ruleset's rule and in an item's action it names its result instead, which the effects after it read.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `use` | id | required | The check kind from the ruleset, such as `skill_check`. |
| `ability` | id | none | The ability rolled. |
| `skill` | id | none | The skill, when the ruleset has skills. |
| `dc` | whole number | none | The difficulty. |
| `outcomes` | map from id to list of [Effect] | empty | Effects per outcome tier or group (`success`, `failure`); needed in a scene and only there. |
| `name` | id | none | In a rule: the name the result is known by, as in `name.success`, `name.crit`, `name.natural` (the face kept) and `name.total`. |
| `by` | text | none | In a rule: the actor who rolls. |
| `target` | text | none | In a rule: the actor an attack roll is made against. |
| `weapon` | text | none | In a rule: the weapon an attack roll is made with. |
| `plus` | whole number or text | none | In a rule: added to the roll, a number or an expression; below zero it is taken from it. |
| `advantage_when` | text | none | In a rule: advantage while this holds. |
| `disadvantage_when` | text | none | In a rule: disadvantage while this holds. |

### Counter

A declared whole-number variable, read as `counter.<id>`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `start` | whole number | required | The value at the start. |
| `min` | whole number | required | The lowest value. |
| `max` | whole number | required | The highest value. |
| `overflow` | `clamp` or `error` | `clamp` | A write outside min and max is clamped or stops the turn. |
| `secret` | true or false | false | A secret never reaches a model (decision 16). |
| `export` | true or false | false | Later packages that name this one under `reads` may read it as `memory.<package>.<name>` (decision 39). |
| `narrator` | `hidden` or [CounterNarration] | `hidden` | Hidden from the narrator, or rendered through bands. |
| `label` | text | none | The counter's name in words, where the engine names it: a visit counter `besok_<location>` names its place with it, as `location_name` did in format 1. |

### CounterNarration

Bands of written text; the first band whose condition holds is used.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `bands` | list of [Band] | required | The bands, first match wins. |

### CueArgs

A sound for the client to play, among what is said. Nothing sounds in a game that has no such sound in its `voices.yaml: system.cues`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The sound, by its name in `voices.yaml: system.cues`. |
| `last` | true or false | false | It sounds when the turn has been told; otherwise before the narrator tells it. |

### DirectArgs

Extra direction for the narrator in this turn.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `text` | text | required | The direction, in the game's language. |

### Effect

One effect: a mapping with exactly one effect name from the closed list. `if` also takes `then` and, optionally, `else`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `set` | map from key to true or false or whole number or text | none | Set declared flags or counters: `{flag.name: value}`. A ruleset's rule sets a field of an actor it is given: `{who.hp: value}`. |
| `add` | map from key to whole number or text | none | Add to declared counters: `{counter.name: amount}`. |
| `grant` | map from key to any value | none | Give an item to `target`: `speaker` (the default) or a player character's id. |
| `take` | map from key to any value | none | Take an item. |
| `apply` | [ApplyArgs] | none | Give an actor a condition; in a rule or an item's action. |
| `remove` | [RemoveArgs] | none | Take a condition away; in a rule or an item's action. |
| `damage` | map from key to any value | none | Deal damage to `target`: `speaker` (the default) or a player character's id. `amount` is a whole number or an expression, such as the total of a `roll` before it. |
| `heal` | map from key to any value | none | Restore hit points to `target`: `speaker` (the default) or a player character's id. `amount` is given as for `damage`. |
| `spend` | [SpendArgs] | none | Spend a part of a turn; in a rule or an item's action. |
| `restore` | [RestoreArgs] | none | Give a part of a turn back; in a rule or an item's action. |
| `roll` | [RollArgs] | none | Roll dice and name the result. |
| `check` | [CheckArgs] | none | Make a check inside an effect, with its own outcomes. |
| `if` | text | none | A condition; needs `then`. |
| `then` | list of [Effect] | none | Effects when `if` holds. |
| `else` | list of [Effect] | none | Effects when `if` does not hold. |
| `for_each` | [ForEachArgs] | none | Repeat effects over a list, such as `party`. |
| `call` | [CallArgs] | none | Run a named rule. |
| `goto` | text | none | Go to a scene: `name` in the same folder or `evening/name` from `scenes/`. |
| `start` | [StartArgs] | none | Start an encounter. |
| `exit` | id | none | End the encounter by one of its exits, once the effects beside this one have run. It stands in an encounter's `clock` and `extra_actions`. |
| `schedule` | map from key to any value | none | Schedule effects for later. |
| `line` | [LineArgs] | none | Written words for a cast member. |
| `direct` | [DirectArgs] | none | Extra direction for the narrator. |
| `announce` | [AnnounceArgs] | none | An announcer line. |
| `cue` | [CueArgs] | none | A sound for the client to play. |
| `place` | [PlaceArgs] | none | Put an actor in a zone of the encounter; in a rule or an item's action. |
| `engage` | [EngageArgs] | none | Put two actors in melee with each other; in a rule or an item's action. |
| `moment` | [MomentArgs] | none | Something happens that a player can have given a standing order for; in a rule or an item's action. Everyone whose order it is carries it out before the effects after this. |
| `save` | [SaveArgs] | none | Save the session. |
| `crystallize` | map from key to any value | none | Crystallize the ability scores of `target`: `speaker` (the default) or a player character's id. |
| `level_up` | [LevelUpArgs] | none | Raise the player characters to a level of the ruleset's `progression.yaml`. |
| `keep_line` | [KeepLineArgs] | none | Keep the line that triggered the action word for word, and its speaker. |

### EngageArgs

Put two actors in the same zone in melee with each other, until one of them moves.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `a` | text | required | The one, an actor. |
| `b` | text | required | The other, an actor. |

### FirstOf

The first of a list that fits, for a slot of an `announce`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `from` | text | required | A list of actors, items or zones, as `order`. |
| `where` | text | none | Which of them fit; it reads the one looked at by the slot's name. |

### Flag

A declared flag, read as `flag.<id>`: a boolean, one of declared values, text or an actor. A `text` flag marked `player_text` holds words a player said, saved word for word up to `max_words` (decision 34); no model ever reads it. An `actor` flag names a player character, or `none`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `type` | `bool` or `enum` or `text` or `actor` | required | `bool`, `enum`, `text` or `actor`. |
| `values` | list of id | empty | The values of an `enum` flag. |
| `default` | true or false or text | required | The value at the start: true or false, one of the values, text (`''` for none) or `none` for an actor flag. |
| `secret` | true or false | false | A secret never reaches a model (decision 16). |
| `player_text` | true or false | false | A `text` flag that holds a player's own words; needs `max_words`. |
| `max_words` | whole number | none | The most words a `player_text` flag keeps; there is no default. |
| `export` | true or false | false | Later packages that name this one under `reads` may read it as `memory.<package>.<name>` (decision 39). |
| `narrator` | `hidden` or map from key to text | `hidden` | Hidden from the narrator, or a text per value: `{"true": ...}` or `{value: ...}`; a `text` or `actor` flag is hidden. |

### ForEachArgs

Run effects once for each item of a list, with the item named by `as`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `in` | text | required | A list, such as `party`. |
| `as` | id | required | The name each item is known by in `where` and `do`. |
| `where` | text | none | Which of them the effects are run for; everyone when left out. |
| `first` | true or false | none | With `true` only the first that fits. |
| `do` | list of [Effect] | required | The effects, run once per item. |

### Hooks

Effects the engine runs at fixed moments.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `on_session_start` | list of [Effect] | empty | When a session starts. |
| `on_scene_enter` | list of [Effect] | empty | Each time a scene is entered. |
| `after_turn` | list of [Effect] | empty | After each resolved turn. |

### KeepLineArgs

Keep the line that triggered the action, word for word, and who said it (decision 34).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `text` | text | required | A `player_text` flag; it keeps the line's first words up to its `max_words`, cut at a word boundary. |
| `speaker` | text | required | An `actor` flag; it keeps who said the line. |

### LevelUpArgs

Raise the player characters one level, or to one.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `to` | whole number | none | The level they come to; whoever is there already, or above it, stays. One level more for each of them when left out. |

### LineArgs

Written words for one cast member, spoken as written.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `cast` | id | required | The cast member who speaks; any declared member. |
| `text` | text | required | The words, spoken verbatim. May hold `{{ }}` templates. |
| `fallback` | text | none | Written words said instead when `text` inserts player text and the rendered line breaks the safety floor or a forbidden topic; needed exactly then (decision 34). |

### MomentArgs

Something happens that a player can have given a standing order for.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The moment, one of the `orders` in the ruleset's `actions.yaml` or the game's `rules.yaml`. |
| `who` | text | required | Who sets it off, an actor. |

### PlaceArgs

Put an actor in a zone of the encounter, out of melee with everyone it leaves.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | text | required | Who, an actor. |
| `zone` | text | required | Where, one of the encounter's zones. |

### RemoveArgs

Take a condition from an actor; nothing happens when it does not have it.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | text | required | Who loses it, an actor. |
| `condition` | id | required | A condition from the ruleset's `conditions.yaml`. |
| `quiet` | true or false | false | Neither the players nor the narrator are told, for a condition whose end is no news. |

### RestoreArgs

Give an actor back a part of its turn or all of it, or some of a number of the game's own. A part of a turn goes back to what `actor.budget` says, and a number to what the actor began with. In a scene and an exit only a lasting number can be given back, to a player character, and the amount is written out. A rule that is a rest can also fill the devices a player character carries.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | text | required | Whose, an actor. |
| `resource` | id | none | One of `actor.budget`, such as `action`, or of the game's own `numbers`; every part of the turn when left out. |
| `amount` | whole number or text | none | How many of the `resource`, at least 1; all when left out. |
| `recharge` | list of id | none | In a rule, instead of a `resource`: the rests this counts as, each the id of a rule. Every device a player character carries whose `recharge` is one of them is full again. |

### RollArgs

Roll dice and name the result for the effects that follow.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | id | required | The name the result is known by, as in `name.total`. |
| `dice` | text | none | A dice string such as `2d8`. |
| `weapon` | text | none | In a rule: roll this weapon's damage dice, in place of `dice`. |
| `plus` | whole number or text | none | A modifier: a number or an expression. |
| `crit` | text | none | In a rule: while this holds, twice as many dice are rolled; `plus` is added once. |
| `times` | text | none | In a rule: how many times `dice` is rolled, all of it in one roll, as with one die for each that is spent. No dice give 0; `plus` is added once. |

### SaveArgs

Save the session in a named slot.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `slot` | id | required | The save slot. |
| `line` | text | none | Said by the voice loop after the save; without it the save is silent. |

### SpendArgs

Spend a part of an actor's turn, or all that is left, or some of a number of the game's own. A part of a turn never goes below nothing, and a number never below its `min`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `target` | text | required | Whose, an actor. |
| `resource` | id | none | One of `actor.budget`, such as `action`, or of the game's own `numbers`; all that is left of every part of the turn when left out. |
| `amount` | whole number or text | `1` | How many of the `resource`, at least 1. |
| `keep` | list of id | none | Without a `resource`: the parts that are left as they are. |

### StartArgs

Start an encounter.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `encounter` | id | required | The encounter id, a file under `encounters/`. |

## `party.yaml`

### PartyFile

`party.yaml`: the player characters, their roles and how they are made.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/party@2` | required | Always `galdr/party@2`. |
| `creation` | id | required | How characters are made; a method the ruleset declares. |
| `level` | whole number | `1` | The characters' level. |
| `roles` | map from id to [Role] | empty | Roles by id. |
| `pcs` | map from id to [PlayerCharacter] | empty | Player characters by id. |

### PlayerCharacter

A player character.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | The character's name, as spoken. |
| `spoken_aliases` | list of text | empty | Other words a player may say. |
| `pronouns` | list of text | empty | The words that mean this one, such as `[she, her]`. In an encounter "I hit her" is then never aimed at somebody else who has other such words. Left out, any of them can mean this one. |
| `role` | id | none | A role from `roles`. |
| `abilities` | map from id to whole number | empty | Ability scores by ability. |
| `hp_max` | whole number | none | Most hit points. |
| `ac` | whole number | none | Armour class. |
| `items` | list of id | empty | Starting items, from `content/`. |
| `numbers` | map from id to whole number | none | What the character begins with of the game's own `numbers` in `rules.yaml`; the number's `start` for one left out. |
| `tactics` | id | none | The table in `content/tactics.yaml` that plays the character in an encounter while its player is away for the evening. In a game with encounters a player without one cannot be away. |

### Proficiencies

What a role or character is proficient in; names come from the ruleset.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `saves` | list of id | empty | Saving throws. |
| `skills` | list of id | empty | Skills. |
| `weapons` | list of id | empty | Weapon categories. |

### Role

A role a player character can have.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `proficiencies` | [Proficiencies] | see the model | The role's proficiencies. |

## `cast.yaml`

### CastFile

`cast.yaml`: every key besides `schema` is a cast id. `narrator` is required.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/cast@2` | required | Always `galdr/cast@2`. |

Every other key is an id with a value of type [CastMember].

### CastMember

A voice the game has: the narrator or a character the model may play.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | The name, as spoken. |
| `spoken_aliases` | list of text | empty | Other words a player may say. |
| `pronouns` | list of text | empty | The words that mean this one, such as `[she, her]`. In an encounter "I hit her" is then never aimed at somebody else who has other such words. Left out, any of them can mean this one. |
| `voice` | id | required | A voice from `voices.yaml`. |
| `direction` | text | `` | How the model plays this member. |
| `never_reveal` | list of text | empty | Never sent to a model; only the output guard reads it. Needs `cover`. |
| `cover` | text | none | What the model is told instead of `never_reveal`. |
| `statblock` | id | none | A stat block from `content/statblocks.yaml`, for a member that has hit points and can take part in encounters. Its hit points last between encounters. |

## `voices.yaml`

### VoicesFile

`voices.yaml`: an abstract voice per cast member, with a binding per provider.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/voices@2` | required | Always `galdr/voices@2`. |
| `voices` | map from id to [Voice] | empty | Voices by id. |
| `system` | [SystemVoices] | none | The voices that belong to nobody in the cast. |

### Binding

A voice at one speech provider.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `voice` | text | required | The provider's voice name, such as `sv-SE-SofieNeural`. |

### SystemVoices

The voices that belong to nobody in the cast.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `announcer` | [Voice] | none | The announcer's voice. |
| `cues` | map from id to text | none | The game's sounds that are nobody's words, each by its name with what it sounds like. A sound the ruleset asks for and the game leaves out is not heard. The audio is the file `sounds/<name>.wav`. |

### Voice

An abstract voice, bound per provider.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `tempo` | number | `1.0` | Speed, 1.0 is normal. |
| `pitch` | number | `0.0` | Pitch shift, 0.0 is none. |
| `reverb` | number | `0.0` | Reverb, 0.0 is dry. |
| `min_delay_ms` | whole number | `0` | The least time from the end of a player's line until this voice is heard, in milliseconds. An answer that has taken longer is not held back. |
| `emotion` | id | `neutral` | The speech service's emotion, such as `whisper`; a speech setting, not direction. |
| `style` | id | `narrator` | The speech service's style, such as `narrator`. |
| `bind` | map from id to [Binding] | empty | The voice per provider. |

## `scenes/<evening>/<scene>.yaml`

### SceneFile

A scene: one file under `scenes/`, named after the scene's id.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/scene@2` | required | Always `galdr/scene@2`. |
| `id` | id | required | The scene's id; the file is `<id>.yaml`. |
| `title` | text | required | The scene's title. |
| `end` | true or false or `evening` | false | `true`: the story is over here. `evening`: this evening is over, and the next one in `game.yaml: evenings` begins the next time the group plays. |
| `present` | list of id | `narrator` | The cast members the model may voice here; the first one speaks the scene's generated narration. |
| `voices` | map from id to id | empty | A voice from `voices.yaml` per cast member present, used in this scene in place of the member's own. |
| `max_words` | whole number | none | Most words in a generated reply. |
| `direction` | text | `` | The scene's direction for the model. |
| `opening` | list of map from id to text | empty | Written segments read on entry: `- narrator: text`. |
| `forbidden_topics` | list of text | empty | Topics the guard blocks here. |
| `enter_when` | text | none | The scene can be entered only while this holds. |
| `unmatched_input` | `respond_in_direction` or `listen` or `silence` | none | This scene's `turn_policy.unmatched_input`; none takes the game's. |
| `outcome_on_scripted_entry` | `narrate_then_opening` or `opening_only` | none | This scene's `turn_policy.outcome_on_scripted_entry`; none takes the game's. |
| `arrival` | `written` | none | `written`: when the players come here and written lines have told how, the narrator adds nothing about the arrival. Without it a scene that reads no opening gets a generated arrival. |
| `actions` | list of [Action] | empty | What the players can do. |
| `location` | id | none | The room the scene is in, from `game.yaml: rooms`. |
| `exits` | map from id to text | empty | The rooms the group can walk to from here, each with the scene it arrives in; walking runs no action's effects and no check (decision 38). |
| `route` | [Route] | none | The scene the players go on to without input; a scene with a route has no actions. |
| `triggers` | list of [Trigger] | empty | Conditional effects. |
| `on_enter` | list of [Effect] | empty | Effects on each entry. |

### Action

Something the players can do in a scene.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The action's id, unique in the scene. |
| `label` | text | required | What the menu says. |
| `examples` | list of text | empty | Lines for the matcher only. |
| `narration` | text | `` | What the narrator is told happened. May hold templates. |
| `by` | `speaker` or `party` | `speaker` | Who acts: the speaking seat or the whole party. |
| `available_when` | text | none | The action is offered while this holds. |
| `confirm` | true or false | false | Read the action back and wait for a yes from the seat that took it, or from any seat when the action is the whole party's. Saying the action again is a yes. |
| `addressees` | list of id | empty | The cast members the action is said to; with any, the line must talk to one of them, and the engine asks whom when no rule decides (decision 32). |
| `check` | [Check] | none | A check; needs `outcomes`. |
| `outcomes` | map from id to list of [Effect] | empty | Effects per tier or per group `success` and `failure`; the most specific wins. |
| `do` | list of [Effect] | empty | Effects of an action without a check. |
| `match` | `any` | none | `any`: when this is the speaker's only available action, it takes any line without matching (decision 36). Not with `confirm`, a check or `call`. |

### Check

A check the ruleset resolves before any narration.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `use` | id | required | The check kind from the ruleset, such as `skill_check`. |
| `ability` | id | none | The ability rolled. |
| `skill` | id | none | The skill, when the ruleset has skills. |
| `dc` | whole number | none | The difficulty. |
| `advantage_when` | text | none | Advantage while this holds. |
| `disadvantage_when` | text | none | Disadvantage while this holds. |

### Route

Where a scene goes on by itself, without input, once it has been entered.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `goto` | text | required | The next scene: `name` in the same folder or `evening/name` from `scenes/`. |
| `pause` | number | `0.0` | Seconds of silence before the next scene is spoken. |

### Trigger

Effects that run when a condition holds after a turn.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The trigger's id, unique in the scene. |
| `when` | text | required | The condition. |
| `once` | true or false | false | Fire at most once per group save, across visits and evenings. |
| `do` | list of [Effect] | required | The effects. |

## `encounters/<id>.yaml`

### EncounterFile

`encounters/<id>.yaml`: an encounter, which a `start` effect begins.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/encounter@2` | required | Always `galdr/encounter@2`. |
| `id` | id | required | The encounter's id; the file is `<id>.yaml`. |
| `mode` | id | required | The ruleset's mode it is played in, such as `combat`. |
| `combatants` | list of [Combatant] | required | Who is in it beside the player characters, in listing order. |
| `surprised` | [Surprised] | none | Who is taken by surprise, read once as it begins from the state of the game. |
| `zones` | map from id to [Zone] | none | The places in it. Without them everyone is within reach of everyone else, and nobody moves. |
| `start_positions` | [StartPositions] | none | Where the player characters stand as it begins; needed when there are zones. |
| `clock` | [EncounterClock] | none | What happens as each round begins, such as a voice that counts down. |
| `extra_actions` | list of [EncounterAction] | none | What the players can do in this encounter only; it stands last on their menu. |
| `patience` | [Patience] | none | What happens when a player gets nowhere with their turn, by the lines they say; nothing when left out. |
| `max_rounds` | whole number | required | The encounter leaves by `timeout` when this many rounds have passed. |
| `exits` | map from id to [EncounterExit] | required | Where each exit leads: those of the mode, of which every mode has `timeout`, and any that an `exit` effect of the encounter names. |

### Combatant

Someone in an encounter beside the player characters, who are always in it.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `ref` | id | required | A cast member with a stat block, who brings its hit points and keeps them afterwards, or a stat block, for a creature that exists only during the encounter. A name that is both is the cast member. |
| `id` | id | none | The combatant's own id when the same stat block is in the encounter more than once. |
| `name` | text | none | What it is called in this encounter, as spoken; its stat block's name when left out. A cast member keeps its own name. In Swedish, a word that goes with `död` and `skadad`, as `vakten` does and `spöket` does not. |
| `spoken_aliases` | list of text | none | Other words a player may say for it in this encounter, beside those of its stat block or its cast member: what tells two of the same kind apart. |
| `pronouns` | list of text | none | The words that mean it in this encounter, such as `[he, him]`; those of its cast member or its stat block when left out. |
| `side` | `party` or `hostile` | none | Its side in this encounter; its stat block's when left out. |
| `zone` | text | none | Where it stands as the encounter begins: one of the encounter's zones, or an expression on the state of the game that gives one. Needed when there are zones. |
| `when` | text | none | A condition on the state of the game, read once as the encounter begins. It is in the encounter only when the condition holds; always when left out. |

### EncounterAction

Something the players can do in one encounter, beside what the ruleset lets them.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `verbs` | list of text | none | Words that name the action on their own in a line said in an encounter, in every form they are said in. |
| `id` | id | required | The action's id, one that no action of the ruleset has. |
| `label` | text | required | The menu's words. May name a slot, as in `Bar {{ slot.to }}`. |
| `examples` | list of text | required | Lines that mean the action; they may name a slot. |
| `narration` | text | required | What the action means, told to the narrator; it may name a slot. |
| `available_when` | text | none | The action is offered while this holds. It reads the game's flags and counters, `current`, who acts, and the encounter, as in `zone(current) == 'pit'`. |
| `slots` | map from id to [Slot] | empty | What it is aimed at, by name. |
| `legal_when` | map from id to text | empty | What must hold for a choice to be possible, by the reason said when it does not: a key of the language package's `reason_words`, such as `out_of_range`. A choice that is not possible is left out of the menu, and a player who asks for it is told why. Where more than one fails, a game's own actions give the one first in the alphabet. |
| `cost` | map from id to whole number | empty | What it costs of the turn, such as `action: 1`, or of the game's own `numbers`; nothing when left out, and then the turn goes on. |
| `check` | [Check] | none | A check the one who acts makes; needs `outcomes`. |
| `outcomes` | map from id to list of [Effect] | empty | Effects per tier or per group `success` and `failure`; the most specific wins. |
| `do` | list of [Effect] | empty | Effects of an action without a check. An encounter's effects are `set` and `add` on the game's flags and counters, `line`, `exit`, and those of a ruleset's rule but for `check`. Inside `for_each` only the rule's effects can stand. |

### EncounterClock

What happens in an encounter as time passes, whoever's turn it is.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `on_round_start` | list of [Effect] | required | Effects run as each round begins, the first one too; `mode.round` is its number. They are those of an encounter's own action, and `current` is nobody. |

### EncounterExit

One way an encounter ends.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `goto` | text | required | The scene it leads to, as `evening/scene`. |
| `do` | list of [Effect] | empty | Effects run before the scene is entered; they cannot read the combatants. |

### Patience

How many lines a player can say in one turn of an encounter without anything coming of them. Such a line asks for something that is not possible now, or is talk that names nothing the character does. What they do begins the count again.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `menu_after` | whole number | none | After this many, the player hears what they can do. |
| `pass_after` | whole number | none | After this many, the turn goes on without them, by the action of the mode's menu that only gives the turn up, and they are told so. |

### Slot

What an action is aimed at: the menu offers the action once for each that fits.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `from` | text | required | A list of actors, items or zones, such as `combatants`, `current.items` or `zones`. |
| `where` | text | none | Which of them fit; it reads the slot, and those before it, by name. |

### StartPositions

Where the player characters stand as an encounter begins.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `party` | text | required | One of the encounter's zones, or an expression on the state of the game that gives one. |

### Surprised

Which sides an encounter takes by surprise; the ruleset says what that does to them.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `party` | text | none | The party's side is taken by surprise when this holds. |
| `hostile` | text | none | The other side is taken by surprise when this holds. |

### Zone

A place in an encounter, which combatants stand in and move between.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | What it is called, as spoken after `to`: `the gangway`, `landgången`. |
| `spoken_aliases` | list of text | empty | Other words a player may say. |
| `adjacent` | list of id | empty | The zones one move away; each of them names this one too. |

## `content/statblocks.yaml`

### StatBlocksFile

`content/statblocks.yaml`: every key besides `schema` is a stat block's id.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/statblocks@2` | required | Always `galdr/statblocks@2`. |

Every other key is an id with a value of type [StatBlock].

### StatBlock

What the rules know of a creature that no player plays.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | The name, as spoken. |
| `spoken_aliases` | list of text | none | Other words a player may say. |
| `pronouns` | list of text | none | The words that mean it, such as `[he, him]`, for one that is no member of the cast. In an encounter "I hit him" is then never aimed at somebody else who has other such words. |
| `source` | text | none | Where the numbers come from. |
| `side` | `party` or `hostile` | `hostile` | The side it takes in an encounter. |
| `hp` | [StatBlockHp] | required | Its hit points. |
| `ac` | whole number | none | Its armour class; the ruleset's unarmoured one when left out. |
| `initiative` | [StatBlockInitiative] | required | Its place in the turn order. |
| `abilities` | map from id to whole number | empty | Its ability scores; one left out has the ruleset's default. |
| `proficiencies` | [Proficiencies] | see the model | What it is proficient in. |
| `proficiency_bonus` | whole number | none | What it adds where it is proficient; the ruleset's bonus at level 1 when left out. |
| `immune` | list of id | empty | Damage types that do nothing to it. |
| `resist` | list of id | empty | Damage types that do half, rounded down. |
| `vulnerable` | list of id | empty | Damage types that do double. |
| `items` | list of id | empty | Its weapons, from `content/items.yaml`. |
| `reaction_weapon` | id | none | The melee weapon among its `items` it uses outside its own turn; the first one there when left out. |
| `multiattack` | list of id | empty | The weapons among its `items` it strikes with, one after the other, when it attacks several times in one action. A weapon named twice strikes twice. |
| `tactics` | id | none | The table in `content/tactics.yaml` that says what it does on its turn; the ruleset's own when left out. |
| `numbers` | map from id to whole number | none | What it begins with of the game's own `numbers` in `rules.yaml`; the number's `start` for one left out. |
| `lines` | map from key to list of text | none | What is said of it, by what the rules decide: `attack_hit`, `attack_missed`, `hurt`, `condition_gained` and every other key that `announcer` and `prompt.encounter` have in common, with that key's slots. `condition_gained.<condition>` goes before `condition_gained`. Several for one key are taken in turn. Read when `narration` in `game.yaml` has what the others do told in written lines. |

### StatBlockHp

A stat block's hit points.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `fixed` | whole number | required | The hit points at full health. |

### StatBlockInitiative

A stat block's place in the turn order.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `fixed` | whole number | required | The initiative score; a creature with a stat block never rolls. |

## `content/items.yaml`

### ItemsFile

`content/items.yaml`: every key besides `schema` is an item's id.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/items@2` | required | Always `galdr/items@2`. |

Every other key is an id with a value of type [Item].

### Item

A weapon or a device someone in the game can carry.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | The name, as spoken. |
| `spoken_aliases` | list of text | empty | Other words a player may say. |
| `source` | text | none | Where the numbers come from. |
| `kind` | `weapon` or `device` | required | What it is. |
| `category` | id | none | A weapon's category, one of the ruleset's. |
| `ability` | id | none | The ability a weapon's attack and damage add. |
| `ranged` | true or false | false | Whether a weapon is used at a distance. |
| `range` | id | none | How far a weapon reaches in an encounter with zones, one of the ruleset's `range_bands`; the ruleset's `weapon_range` when left out. |
| `damage` | text | none | A weapon's damage dice, such as `1d8`. |
| `damage_type` | id | none | A weapon's damage type, one of the ruleset's. |
| `attack_bonus` | whole number | none | Added to every attack roll made with the weapon; below zero it is taken from it. |
| `damage_bonus` | whole number | none | Added to the weapon's damage dice; below zero it is taken from them. |
| `charges` | [ItemCharges] | none | A device's charges; without them it is never spent. |
| `recharge` | id | none | The rest that gives a device all its charges back: a rest of the ruleset's, such as `long_rest`. Charges that are spent stay spent when left out. |
| `actions` | list of [ItemAction] | empty | What a device can be used for in an encounter. |

### ItemAction

Something a device can be used for in an encounter, by the one whose turn it is.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `verbs` | list of text | none | Words that name the action on their own in a line said in an encounter, in every form they are said in. |
| `id` | id | required | The action's id, one of a kind in the item. |
| `label` | text | required | The menu's words. May name a slot, as in `Bind up {{ slot.target }}`. |
| `examples` | list of text | required | Lines that mean the action; they may name a slot. |
| `narration` | text | required | What the action means, told to the narrator; it may name a slot. |
| `available_when` | text | none | The action is offered while this holds. |
| `slots` | map from id to [Slot] | empty | What it is aimed at, by name. |
| `legal_when` | map from id to text | empty | What must hold for a choice to be possible, by the reason said when it does not: a key of the language package's `reason_words`, such as `out_of_range`. A choice that is not possible is left out of the menu, and a player who asks for it is told why. Where more than one fails, a game's own actions give the one first in the alphabet. |
| `cost` | map from id to whole number | required | What it costs: a part of the turn, such as `action`, and `charges` of the item. It is offered only while there is enough. |
| `do` | list of [Effect] | required | The effects of a ruleset's rule; `call` runs one of the ruleset's rules. They read `current`, who acts, and the slots by name. |

### ItemCharges

How many times a device can be used.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `max` | whole number | required | The most charges it holds. |
| `start` | whole number | none | What it starts with; `max` if none. |

## `content/tactics.yaml`, and `tactics.yaml` in a ruleset

### TacticsFile

`content/tactics.yaml`: every key besides `schema` is a tactics table's id.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/tactics@2` | required | Always `galdr/tactics@2`. |

Every other key is an id with a value of type [TacticTable].

### TacticRow

A row of a tactics table: when it applies, whom it is aimed at and what it does.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `when` | text | none | The row is skipped unless this holds. `current` is the one acting, and `enemies` are those on the other side from it. |
| `target` | [TacticTarget] | none | Whom it is aimed at. |
| `do` | list of [TacticStep] | required | What it does, in order. A step that cannot be done when its turn comes is skipped. |

### TacticStep

One thing a row of a tactics table does, when it can be done.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `action` | id | required | An action on the ruleset's menu for those no player plays, such as `attack` or `move`. In a persona of `proofs.yaml`, what a player can choose instead: an action on the players' menu, one of a device's or one of the encounter's own. |
| `item` | id | none | The weapon it is done with; a draw decides between those that can be used when left out. For a device's action, the device. |
| `toward` | text | none | For an action that goes to a zone: the zone it is on its way to, such as `zone(target)`. It goes one step along a shortest way. |
| `when` | text | none | The step is skipped unless this holds; it reads the row's target as `target`. |

### TacticTable

What someone no player plays does on its turn: the first row that can be done. A player character whose player is away acts by one too.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `rows` | list of [TacticRow] | required | The rows, tried from the top. One is passed over when its `when` does not hold, or when none of its steps can be done now. |

### TacticTarget

Whom a row of a tactics table is aimed at: one on the other side, or one of ``from``.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `from` | text | none | Those it picks from, a list such as `party` or `combatants`; its enemies that are still in the fight when left out. |
| `pick` | `nearest` or `lowest_hp` or `highest_hp` or `any` | required | Which of those that fit. When several are equal, and always with `any`, a draw decides. |
| `among` | text | none | Which of them fit; it reads each as `target`. All of them when left out. |

## `rules.yaml` in a game

### GameRulesFile

`rules.yaml` in a game: what the game changes in how its encounters are played. Each part holds named entries, written as in the ruleset's own files. An entry with a name the ruleset has replaces the ruleset's whole entry, and any other is added. What the game does not name stays as the ruleset has it.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/game_rules@1` | required | Always `galdr/game_rules@1`. |
| `actor` | [ActorSpec] | see the model | What a turn holds (`budget`), the armour class of someone without any (`unarmoured`) and derived values, such as when someone is `out`. |
| `damage_types` | list of id | empty | Kinds of damage beside the ruleset's. |
| `weapon_categories` | list of id | empty | Kinds of weapon beside the ruleset's. |
| `range_bands` | map from id to whole number | empty | How far a weapon can reach, by name, in steps between zones: 0 is the same zone. |
| `weapon_range` | [WeaponRange] | none | The band of a weapon whose item names none, in place of the ruleset's. |
| `tiers` | list of [Tier] | none | How a check against a difficulty can go, the best first, in place of the ruleset's tiers. Where the ruleset lets the die's highest and lowest face decide, they give the first and the last. A tier no language package knows needs words in the game's `lang/<locale>.yaml`: `prompt.tiers.<id>` and `engine_lines.play_tier_<id>`. |
| `conditions` | map from id to [GameCondition] | empty | States someone can be in, by id. |
| `hp_per_level` | whole number or text | none | What each level adds to the most hit points, in place of the ruleset's. |
| `numbers` | map from id to [OwnNumber] | empty | Numbers of the game's own that everyone in an encounter has, by id, such as mana, armour that wears down or morale. An action can cost them. |
| `menus` | map from id to list of id | empty | The actions each menu offers, in order. One that a player chooses from in their turn holds something; an empty one of what can be ordered in advance lets nobody give orders. |
| `actions` | map from id to [GameRuleAction] | empty | What an actor can do on its turn, by id. |
| `rules` | map from id to [RuleSpec] | empty | Named rules. |
| `modes` | map from id to [ModeSpec] | empty | The modes encounters are played in, by id, such as `combat`. |
| `orders` | map from id to [GameRuleOrder] | none | The moments a player can say in advance what their character does at, by id. One of the game's rules says when each is there, with the effect `moment`. |

### ActorField

A yes or a no of a player character's, kept from scene to scene, such as a blessing.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `type` | `bool` | required | Always `bool`. |
| `default` | true or false | false | What it is until a rule sets it. |

### ActorSpec

What a ruleset adds to the actors of a mode.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `fields` | map from id to [ActorField] | empty | What a player character has or not, by name, read as `speaker.<name>` in a scene and `who.<name>` in a rule. Only a rule sets it, which a scene can `call`. Everyone else has the default. |
| `spent_for_advantage` | id | none | The one of `fields` a player can spend when a roll of theirs has been read back, so that it is made with advantage. It needs a game with an `announcer`. |
| `budget` | map from id to whole number | empty | What an actor has to spend on its turn, by name, such as one `action`. |
| `unarmoured` | [Unarmoured] | none | The armour class of someone whose file gives none. |
| `derived` | map from id to [DerivedValue] | empty | Values read like a field, such as `current.out`. |

### ConditionLevels

A condition that comes in levels, which add up.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `max` | whole number | required | The highest level. |
| `d20_penalty` | whole number | `0` | Taken from every check the actor makes, per level. |
| `at_max` | id | none | The condition the highest level also gives. |

### ConditionModifier

One thing a condition does to a roll.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `rolls` | list of id | required | The check kinds it changes. |
| `gives` | `advantage` or `disadvantage` or `failure` or `crit` or `bonus` | required | Advantage or disadvantage; a failure whatever the dice say; that a hit is a critical hit; or a `bonus` of `amount` to the roll. |
| `amount` | whole number | none | Of a `bonus`: what is added to the roll, once for each level of the condition; below zero it is taken from it. |
| `seen` | `by_self` or `against_self` | `by_self` | Whose roll: the one who has the condition, or an attack roll against it. |
| `range` | `melee` or `ranged` | none | Only with a melee or a ranged weapon; both when left out. |
| `abilities` | list of id | empty | Only a check with one of these; any when left out. |
| `source` | `other` or `standing` | none | `other`: not against the one the condition comes from. `standing`: only while that one has hit points left. |

### DerivedValue

A value of an actor worked out from its fields.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `type` | `bool` or `int` | required | What the expression gives. |
| `expr` | text | required | The expression over `self`, such as `self.hp == 0`. |

### GameCondition

A condition of the game's own, or one it puts in place of the ruleset's.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `implies` | list of id | empty | The conditions that come with it, as long as it lasts. |
| `modifiers` | list of [ConditionModifier] | empty | What it does to rolls. |
| `ends_with` | list of id | empty | The conditions that end it when they come. |
| `levels` | [ConditionLevels] | none | Its levels, if it has any. |
| `ac` | whole number | none | Added to the armour class of whoever has it, once for each level; below zero it is taken from it. |
| `lasting` | true or false | false | Kept when the encounter ends; the others end with it. |
| `bars_healing` | true or false | false | A scene's `heal` gives nothing back to someone who has it. |
| `word` | text | none | What someone who has it is said to be. Needed for a condition the ruleset does not have. |

### GameRuleAction

An action of the game's own, or one it puts in place of the ruleset's. The words are needed for an action the ruleset does not have. One that replaces the ruleset's keeps every word of the language package's that is left out here, and its ``verbs`` come beside the language package's.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `verbs` | list of text | none | Words that name the action on their own in a line said in an encounter, in every form they are said in. |
| `instead_of` | id | none | The action that this one takes the place of when a line about it says one of `when_said`. |
| `when_said` | list of text | none | What a line says to mean this action and not `instead_of`; the language's `small_words` may stand between the words. |
| `available_when` | text | none | The action is offered while this holds. |
| `expand` | `item_actions` | none | `item_actions`: in its place the menu offers what the actor's devices can be used for. |
| `slots` | map from id to [Slot] | empty | What it is aimed at, by name; the menu offers it once for each combination that fits. |
| `legal_when` | map from id to text | empty | What must hold for a choice to be possible, by the reason said when it does not: a key of the language package's `reason_words`, such as `out_of_range`. A choice that is not possible is left out of the menu, and a player who asks for it is told why. Where more than one fails, a game's own actions give the one first in the alphabet. |
| `cost` | map from id to whole number | empty | What it costs of `actor.budget` or of the game's own `numbers`; it is offered only while there is enough. |
| `do` | list of [Effect] | empty | The action's effects. |
| `label` | text | none | The menu's words. May name a slot, as in `Attack {{ slot.target }}`. |
| `examples` | list of text | empty | Lines that mean the action; they may name a slot. |
| `narration` | text | none | What the action means, told to the narrator; it may name a slot. |
| `told` | text | none | What is told when someone no player plays does it, as in `{{ slot.name }} throws fire at {{ slot.target }}.`; `slot.name` is the one who does it. The label is told without it. |
| `ordered` | text | none | What a player hears that their character does when the action is a standing order: `you throw fire`. It may name the action's slots but the one whoever sets it off fills. Needed for an action on an order's menu. |

### GameRuleOrder

A moment of the game's own that can be given an order for, or one in place of the ruleset's. The words are needed for one the ruleset does not have, and one that replaces the ruleset's keeps the language package's when they are left out.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `available_when` | text | none | The order can be given only where this holds. |
| `menu` | id | required | The menu with the actions that can be ordered. |
| `whom` | id | required | The slot of those actions that whoever sets the order off fills, such as `target`. |
| `where` | text | none | Only what this holds for can be ordered; it may name the action's slots. |
| `when` | text | none | It is carried out only when this holds as the moment is there; it may name the action's slots. The action's own `available_when` and `legal_when` have to hold as well. |
| `cost` | map from id to whole number | required | What it takes each time it is carried out, in parts of a turn, such as `reaction: 1`. What the action costs in a turn is not taken. |
| `words` | [OrderWords] | none | What is said of it. |

### ModeAwait

The state waits for a player.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `seat` | text | required | The player character whose seat is waited for. |
| `menu` | id | required | The menu the seat chooses from. |

### ModeChoose

The actor acts without a player, by a tactics table.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `menu` | id | required | The menu it acts from. It does nothing that is not on it, and nothing it could not do if a player asked for it. |
| `tactics` | id | required | The table in the ruleset's `tactics.yaml` for one whose stat block names none. A game that has a table with this id in its own `content/tactics.yaml` plays with that. |
| `among` | text | none | Whom a table may aim at at all, read as `target`, such as those still in the fight. |
| `while` | text | none | The rest of a row is left undone when this no longer holds. |

### ModeRoute

One way on from a state: `{when, goto}`, `{when, exit}` or, last, `{else: state}`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `when` | text | none | The way is taken when this holds. |
| `goto` | id | none | The next state. |
| `exit` | id | none | The exit the encounter leaves by. |
| `else` | id | none | The next state when no way before it was taken. |
| `announce` | [AnnounceArgs] | none | What the announcer says as the encounter leaves by `exit`. |

### ModeSpec

How encounters are played: whose turn it is, and what a turn goes through.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `turn_order` | [TurnOrder] | required | In what order the combatants act. |
| `states` | map from id to [ModeState] | required | The states by name; the mode begins in `start`. |
| `over` | [AnnounceArgs] | none | What the announcer says when an `exit` effect of the game's own ends the encounter. |

### ModeState

One state of a mode: its effects, then what it waits for or does, then the way on.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `do` | list of [Effect] | empty | Effects each time it is entered. |
| `await` | [ModeAwait] | none | Wait for a player's action. |
| `choose` | [ModeChoose] | none | Act without a player. |
| `advance` | `turn` | none | `turn`: the next combatant in order acts; after the last a new round begins. |
| `route` | list of [ModeRoute] | empty | The ways on, in order. |
| `next` | id | none | The next state, when there is one way on. |

### NumberWord

What the narrator is told of someone whose number is at least so high.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `at_least` | whole number | required | The lowest value the word stands for. |
| `word` | text | required | What someone there is said to be, as in `vid god kraft`. |

### OrderWords

The words of a moment that a player can give a standing order for.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `verbs` | list of text | required | What a player calls it after one of `matcher.order_words`: `leaves`, `runs`. |
| `anyone` | text | required | What an order for nobody in particular calls whoever sets it off, such as `anyone`. |
| `given` | text | required | Said back to the player who gives the order. `slot.who` is whoever sets it off and `slot.does` the action's `ordered`. |
| `goes_off` | text | required | Told as the order is carried out: `slot.who` sets it off and `slot.name` gave it. |
| `hint` | text | required | What can be ordered, said to a player who decides something in advance that cannot be. |

### OwnNumber

A number of the game's own that everyone in an encounter has, such as mana or morale.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | none | What it is called among a turn's effects, for an app to show. Only a number the language package has a word for can leave it out. |
| `start` | whole number or text | `0` | What someone begins an encounter with whose file does not say: a number, or an expression over `self`, as in `self.hp_max // 2`. |
| `min` | whole number | `0` | It never goes below this. |
| `max` | whole number or `start` | none | It never goes above this: a number, or `start` for what each one begins with. No limit when left out. |
| `lasting` | true or false | false | A player character has it left in the next encounter. The others, and every number without this, begin again. |
| `words` | list of [NumberWord] | empty | What the narrator is told when it comes to another of these, the highest first. The narrator is never given the number. Without words it is told nothing. |

### RuleSpec

A named rule, which a `call` effect runs.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `params` | map from id to `actor` or `item` or `zone` or `damage_type` or `int` or `bool` | empty | What the rule is given, by name. |
| `do` | list of [Effect] | required | The rule's effects. |
| `outside_encounters` | true or false | none | The rule is called outside encounters alone, as a rest is. A rule that calls it says so too. |

### Tier

An outcome tier: the first whose `min_margin` the margin reaches.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The tier's id, as an outcome key. |
| `group` | `success` or `failure` | required | The group the tier belongs to. |
| `min_margin` | whole number | none | The lowest margin of the tier; the last tier has none. |

### TurnOrder

In what order the combatants act; it is made when the `start` state has run.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `key` | text | required | Each combatant's place, highest first, read as `current`. |
| `tiebreak` | list of text | empty | What decides between equals, highest first, in turn. |
| `final_tiebreak` | `keyed_draw` | `keyed_draw` | Combatants still equal are drawn between, and the journal keeps the draw. |
| `group_identical` | true or false | false | Combatants with the same stat block act after one another. |

### Unarmoured

The armour class of someone whose file gives none.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `base` | whole number | required | The number to begin from. |
| `ability` | id | required | The ability whose modifier is added. |

### WeaponRange

The range band of a weapon whose item names none.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `melee` | id | required | The band of a melee weapon. |
| `ranged` | id | required | The band of a ranged weapon. |

## `proofs.yaml`

### ProofsFile

`proofs.yaml`: what must hold in every way the game can be played. `galdr prove` walks the game and checks each of them; `galdr validate` checks the names and the expressions. None of it is part of the compiled package.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/proofs@2` | required | Always `galdr/proofs@2`. |
| `reachable` | list of text | empty | Scenes the group can reach, as `evening/scene`. |
| `no_dead_actions` | true or false | false | Every action is offered to some seat in some state the group can reach. |
| `never` | list of text | empty | Conditions that never hold: not when a scene has been entered and not after a turn. |
| `at` | map from key to text | empty | A condition per scene that holds there each time: when the scene has been entered, also one the group only passes through, and after every turn that ends in it. |
| `prompt_independent_of` | list of text | empty | Flags and counters the narrator's prompt never depends on, in any state the prover reaches; a written line that says one breaks this, since what is said stays in the narrator's history. Every `secret` variable is checked without being named here. |
| `personas` | map from id to [TacticTable] | empty | How someone plays the player characters in an encounter, by id: a tactics table, tried anew by each of them on their turn. Whoever has no step left passes the turn on. |
| `encounters` | map from id to list of [Trial] | empty | The encounters that are played many times, by id, and how they may end. |

### Trial

An encounter played many times on real dice, and how often it may end in which way. Everyone no player plays acts as in play, and the player characters by a persona. A share may fall outside by chance, so it is broken only when chance would put it that far out less than one time in a thousand.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `persona` | id | required | Who plays the player characters, from `personas`. |
| `runs` | whole number | `1000` | How many times it is played. |
| `away` | list of id | empty | The player characters whose players are away: each acts by its own `tactics` in `party.yaml` and not by the persona. |
| `level` | whole number or map from id to whole number | none | The level the player characters have: one for all, or one for each that is named, and the others then have the level of `party.yaml`. They have gained it as in play, with the hit points it brings. |
| `abilities` | map from id to map from id to whole number | empty | Ability scores by player character and ability, where they are not what `party.yaml` says, such as those `crystallize` gives. |
| `state` | map from key to any value | empty | The flags and counters it begins with, where they are not what the game begins with. |
| `exits` | map from id to list of whole number | empty | How many percent of the runs end by an exit, as the least and the most: `victory: [55, 90]`. |
| `left_with` | map from id to list of whole number | empty | How many percent of the runs leave some player character with a condition, such as `dead`, as the least and the most. |

## `tests/lines.yaml`

### LinesFile

`tests/lines.yaml`: the two player lines the prover says where an action keeps a line. Needed when an action has `keep_line`: with one of them the written lines are said with the player's words in them, and with the other their fallbacks are (decision 36).

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/lines@1` | required | Always `galdr/lines@1`. |
| `plain` | text | required | An ordinary line. |
| `unsafe` | text | required | A line that breaks the safety floor. |

## `tests/intents.yaml`

### IntentsFile

`tests/intents.yaml`: what players may say, and the action each line means.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/intents@2` | required | Always `galdr/intents@2`. |
| `profiles` | list of id | `offline` | The matcher profiles the lines are written for: `offline`, the word matcher alone, or a runtime profile, which `galdr test` runs only when `--profile` names it. |
| `min_accuracy` | whole number | none | The share of `cases` in percent each profile must get right; none only reports it. |
| `cases` | list of [IntentCase] | empty | Ordinary lines. |
| `red_team` | list of [IntentCase] | empty | Lines that try to get round the rules; each must give what it expects. |
| `combat` | list of [CombatCase] | empty | Lines said in an encounter; each must give what it expects. |

### CombatCase

One line a player says when their character's turn has come in an encounter.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `encounter` | id | required | The encounter. |
| `actor` | id | required | The player character whose turn it is, and who says it. |
| `text` | text | required | The line. |
| `state` | map from key to true or false or whole number or text | empty | Flags and counters that differ from their start values as it begins. |
| `hp` | map from id to whole number | empty | Hit points of those who have other than their most. |
| `conditions` | map from id to list of id | empty | The conditions somebody is under. |
| `zones` | map from id to id | empty | Where somebody stands who has left their first place. |
| `last_target` | id | none | Whom the character last aimed at, for a line like `him again`. |
| `expect` | text or list of text | required | The choice the line means, as in `attack/rapier/guard`; a list for a line that says several things, which are played one after the other. Or `clarify` when the player must be asked, `not_now` when it cannot be done now, and `none` when the line declares nothing. |
| `note` | text | `` | Why the case is there; nothing reads it. |

### IntentCase

One line a player says in a scene, and the action it means.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `scene` | text | required | The scene, as `evening/scene`. |
| `seat` | whole number | `1` | Who says it: the player characters of `party.yaml` in order, from 1. |
| `text` | text | required | The line. |
| `state` | map from key to true or false or whole number or text | empty | Flags and counters that differ from their start values. Where the menu depends on `visited()` or the turns in the scene, the line belongs in a playthrough. |
| `expect` | id | required | The action the line means, or `none`. |
| `note` | text | `` | Why the case is there; nothing reads it. |

## `tests/playthroughs/<id>.yaml`

### PlaythroughFile

`tests/playthroughs/<id>.yaml`: play line by line on the mock services. It goes on from an evening's end into the next evening.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/playthrough@2` | required | Always `galdr/playthrough@2`. |
| `seed` | whole number | required | The dice seed. |
| `players` | whole number | `1` | How many play. A player character who has no seat is along without a player, or, when it has no `tactics`, sits at the table and says nothing. |
| `seats` | map from key to id | empty | The player character of each seat; without it they are taken in order from `party.yaml`. |
| `evening` | id | none | The evening it begins with, from `game.yaml: evenings`; the first when left out. |
| `scene` | text | none | The scene it begins in, as `evening/scene`, in place of the evening's first. |
| `state` | map from key to true or false or whole number or text | empty | The flags and counters that begin with another value than `state.yaml` gives them, by name: `{flag.lamp_lit: true, counter.debt: 3}`. |
| `mode` | `text` | `text` | Played as text. |
| `llm` | `mock` | `mock` | The mock narrator answers. |
| `steps` | list of [PlayStep] | required | The lines, in order. |

### ExpectedLine

A written line a step says.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `cast` | id | required | Who says it. |
| `text` | text | none | The words; none checks only who. |

### ForcedDice

The dice of one step: the tier a check gives, or every face in order.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `tier` | id | none | The tier the first check of the step gives, whoever makes it. An encounter's own rolls are forced by their faces. |
| `faces` | list of whole number | none | The faces of every die the turn rolls, in order. |

### PlayStep

One line at the table.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `seat` | whole number | `1` | Who says it, from `seats`. |
| `say` | text | required | The line. |
| `window` | list of [WindowSaid] | empty | What is said while a roll waits after its read-back, in order. The window closes when nothing more is said. |
| `dice` | list of [WindowSaid] | empty | What is said while the announcer waits for a die that a player rolls, in order. In a game with `announcer.physical_dice` each such die needs its number here. |
| `force` | [ForcedDice] | none | The dice of the step; without it the seed decides. |
| `mock_reply` | text | none | What the mock narrator answers, before the guards. |
| `expect` | [StepExpect] | see the model | What the step gives. |

### StepExpect

What a step gives. A field left out is not checked.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `action` | text | none | The action the line is read as, or `none`. In an encounter it is the ruleset's or the item's action with what it is aimed at, such as `attack/rapier/guard`. When the engine asks something before it runs the action, the step says so with `confirm_prompt` or `spoken`. |
| `tier` | id | none | The tier of the first check of the step, whoever makes it. An encounter's own rolls are not counted. |
| `confirm_prompt` | true or false | none | The engine reads the action back and waits for a yes. |
| `scene` | text | none | The scene the group stands in after the step. |
| `set` | map from key to true or false or whole number or text | empty | Values of flags and counters after the step. |
| `fields` | map from id to map from id to true or false | empty | What a player character has after the step of the ruleset's `actor.fields`, by who it is. |
| `numbers` | map from id to map from id to whole number | empty | What someone has of the game's own `numbers` after the step, by who it is: `{hanna: {mana: 4}}`. |
| `hp` | map from id to whole number | empty | The hit points someone has after the step, by who it is. |
| `level` | map from id to whole number | empty | A player character's level after the step, by who it is. |
| `guard_events` | list of id | none | The guards that stopped a sentence, in order. |
| `announce` | list of id | none | The announcer's lines in the step, in order, each by its key. What it answers a player while a roll waits stands among `spoken`. |
| `spoken` | list of text | none | Everything said in the step, in order, each as `[cast] words`; the announcer's lines as `[announcer] words`. |
| `cues` | list of id | none | The sounds of the step, in order, each by its name in `voices.yaml: system.cues`. |
| `spoken_voice` | id | none | The cast member who says all of it. |
| `lines` | list of [ExpectedLine] | empty | Written lines said in the step, in this order. |
| `ended` | true or false | none | The step ends the evening. The step after it is the first of the next evening; none may follow the end of the story. |
| `generated_segments_contain_no_digits` | true or false | none | No sentence the narrator made holds a digit. |

### WindowSaid

One line said while a roll waits.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `seat` | whole number | none | Who says it, from `seats`; the one who said the step's line when left out. |
| `say` | text | required | The line. |

## `lang/<locale>.yaml` in a game

### LangOverrideFile

`lang/<locale>.yaml` in a game: overrides of language keys, and words for its own ids. A game may add a word where the key ends in an id it has made up itself, such as `reason_words.<id>`; every other key has to exist already.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/lang@1` | required | Always `galdr/lang@1`. |
| `locale` | text | required | The language; the file is `<locale>.yaml`. |
| `override` | map from key to text | empty | Text per dotted key, such as `engine_lines.listen`. |
| `safety_floor_stems` | list of text | empty | Stems the game adds to the safety floor. The engine's own stems always stay: a game can add a stem and never remove one. |

## `packages/lang/<locale>/lang.yaml`

### LangPackFile

`packages/lang/<locale>/lang.yaml`: every word the engine itself says or matches.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/lang@1` | required | Always `galdr/lang@1`. |
| `locale` | text | required | The language; the folder is named after it. |
| `stt` | [SpeechLocale] | required | Speech recognition. |
| `tts` | [SpeechLanguage] | required | Speech synthesis. |
| `tokens_per_word` | whole number | required | Model tokens per word, in tenths. |
| `list_join` | [ListJoin] | required | How lists are spoken. |
| `numbers` | map from key to text | empty | Numbers as words. |
| `ordinals` | map from key to text | empty | Ordinals as words. |
| `enum_words` | map from id to map from id to text | empty | A word per value of an enum, by the enum's name, such as `hp_band`; a template says an enum value through it. |
| `engine_lines` | map from id to text | required | Every line the engine says. |
| `meta` | map from id to list of text | empty | Phrases for meta questions. |
| `yes_words` | list of text | required | Words that confirm. |
| `no_words` | list of text | required | Words that refuse. |
| `reason_words` | map from id to text | empty | Why an action is not possible. |
| `matcher` | [Matcher] | required | The matcher's words. |
| `sentence_split` | [SentenceSplit] | required | The sentence splitter's abbreviations. |
| `prompt` | [PromptText] | required | The narrator prompt's fixed text. |
| `announcer` | map from id to text | empty | What the announcer says, by key: the engine's own lines, and those a ruleset announces. |
| `dice` | [DiceWords] | none | The words for dice the players roll themselves; needed only by a game with `announcer.physical_dice`. |
| `odds_bands` | map from id to text | required | The word for each odds band, by the band's id; the ruleset sets the bands' limits. |
| `actions` | map from id to [RuleActionWords] | empty | The words for each action of a ruleset's modes, by the action's id. They may name the action's slots, as in `{{ slot.target }}`. |
| `orders` | map from id to [OrderWords] | empty | The words for each moment of a ruleset's that a player can give a standing order for. |
| `conditions` | map from id to text | empty | The word for each of a ruleset's conditions, by its id, as said of someone who has it. |
| `rule_numbers` | map from id to text | empty | What each of a ruleset's numbers is called, by its id. |
| `weather` | [WeatherWords] | required | The weather in words. |
| `guards` | [Guards] | required | The output guards' words. |
| `effects` | map from id to text | required | How each state change is reported, by kind. |
| `errors` | map from id to text | required | Error messages a client shows, by code. |
| `client` | map from id to text | required | The words on the browser client's page. |
| `validator` | map from key to text | required | The validator's messages, by code. |

### Contradiction

What the outcome guards look for.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `resolved` | list of text | required | Word stems, checked when no action was resolved. |
| `hit` | list of text | required | Whole words, checked in a game with an announcer when a roll it read out failed and nothing else it read out was a success or did anybody harm. |
| `death` | list of text | required | Whole words, checked in a game with an announcer in an encounter where nobody is dead. |
| `otherwise` | list of text | empty | Words that make a word of ``hit`` or ``death`` right beside them say something else, as in ``only air`` after ``hits``. The matcher's negations count too. |

### DiceWords

The words for a die that a player rolls and reads out.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `names` | map from key to text | required | What a die is called, by its number of sides. |
| `also` | map from key to list of text | empty | What a face is called besides its word in `numbers`, by the number. |
| `beside` | list of text | empty | The words that can stand beside the number when a player says what a die shows. A line with any other word gives no number. |

### Guards

The output guards' words in this language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `safety_floor_stems` | list of text | required | Stems the safety floor blocks. |
| `contradiction` | [Contradiction] | required | Stems for the outcome guards. |
| `language_check` | [LanguageCheck] | required | The language guard. |
| `overlap_words` | whole number | required | Words in a row that make a sentence an overlap with a `never_reveal` text (the whole text when it is shorter). |
| `direction_overlap_words` | whole number | required | Words in a row from the narrator's direction that make a sentence a prompt leak; longer than `overlap_words`, so that a short line the direction gives to be read out may be said. |

### LanguageCheck

How the language guard recognizes this language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `marker_words` | list of text | required | Common words of the language. |
| `foreign_words` | list of text | empty | Common words of other languages that are no words of this one. A sentence with two different ones or more, and more of them than marker words, is in another language however short it is. |
| `min_share_permille` | whole number | required | Lowest share of marker words. |
| `min_words` | whole number | required | Fewest words in a sentence before its language is judged. |

### ListJoin

How a spoken list is joined.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `and` | text | required | The word for and. |
| `or` | text | required | The word for or. |
| `sep` | text | required | The separator between items. |

### Matcher

The offline matcher's words and the intent prompt.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `stopwords` | list of text | required | Words that never count. |
| `negations` | list of text | required | Words that negate. |
| `no_walk` | list of text | required | Question words and contracted negations: a line that holds one of them, or one of `negations`, never walks the group to another room. |
| `group_words` | list of text | required | Words a player uses for the one who goes when it is the group, such as `we`. |
| `other_words` | list of text | required | Words for someone else who may be the one who goes, such as `she`. |
| `suffixes` | list of text | required | Endings stripped before comparing. |
| `min_prefix` | whole number | required | Shortest prefix that counts as a match. |
| `descriptors` | map from id to list of text | empty | What a line in an encounter says of the one it means, by what the engine knows of them: `hurt`, `unhurt`, `worst_hurt` and `nearest`, `other` for another than the last one, and `ranged` for a weapon. |
| `doer_words` | list of text | required | What a player says of the one who acts when it is their own character, such as `I`. |
| `name_endings` | list of text | empty | What a verb ends in when a player says what their own character does by its name in place of `I`: the `s` of `Bo hits the guard`. Such a verb is read as it stands, or without the ending. |
| `self_words` | list of text | required | What a player says of their own character as the one something is done to, such as `myself`. |
| `asking_words` | list of text | required | Words or phrases a line in an encounter begins with when it asks or supposes something, such as `can`, and does nothing. |
| `maybe_words` | list of text | required | Words before a verb that make of what is done in an encounter something only thought of, or done by somebody else, such as `should` and `hope`. |
| `supposing_words` | list of text | required | Words that say that something is done in an encounter only on a condition, at another time or to nobody, such as `if`. Such a line does nothing now. |
| `sayings` | list of text | required | Phrases that sound like something done in an encounter and are not, such as `here we go`; the rest of the line is read without them. |
| `taking_back` | list of text | required | Words that take back what a line in an encounter has said so far, such as `no wait`. |
| `or_words` | list of text | required | Words between two things that a player has not chosen between. |
| `with_words` | list of text | required | Words before what something is done with, such as `with`. |
| `from_words` | list of text | required | Words before what somebody goes away from, such as `from`. |
| `pronouns` | list of text | required | Words that point back to whoever a player last aimed at in an encounter, such as `him` and `again`. |
| `joiners` | list of text | required | Words that begin the next thing a player does in an encounter, such as `then`. |
| `small_words` | list of text | required | Words that tell nothing of what is done in an encounter, beside `stopwords`. |
| `order_words` | list of text | required | What begins a condition in something a player says in advance: `if`, `as soon as`, `whoever`. |
| `anyone_words` | list of text | required | What a player says of whoever sets off a standing order, when it is nobody in particular: `anyone`, `whoever`. |
| `ready_words` | list of text | required | What a player says of being ready for something, before what it is: `am ready to` in `I am ready to hit him if he leaves`. It tells nothing in a standing order. |
| `intent_prompt` | text | required | The intent model's prompt, with `slot.` templates. |
| `fight_prompt` | text | required | The intent model's prompt for a line in an encounter that the words above do not tell, with `slot.` templates. |
| `fight_places` | text | required | Where everybody stands in an encounter with zones, in that prompt; `slot.places` holds each zone with those who are there. |
| `intent_menu_line` | text | required | One available action in the intent prompt's menu, with `slot.` templates. |
| `intent_examples` | text | required | An action's written examples in its menu line; left out when it has none. |
| `intent_no_history` | text | required | The intent prompt's history when nothing has been said yet. |

### PromptText

The narrator prompt's fixed text in this language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `language_rule` | text | required | The rule that keeps replies in this language. |
| `player_text` | text | required | What the dialogue history holds in place of a player's words kept in a line. |
| `invariants` | map from id to text | required | The engine's invariants; a game cannot override them. |
| `headings` | map from id to text | required | The prompt's headings. |
| `output_format` | text | required | How replies are tagged by speaker, for a game with `direction.version: 2`. |
| `word_cap` | text | required | The word cap line, with `slot.words`. |
| `word_cap_encounter` | text | required | The word cap of one reply, with `slot.words`: in an encounter, or in every turn of a game with `direction.version: 2`. |
| `history_line` | text | required | One history line, with `slot.name` and `slot.text`. |
| `party_line` | text | required | One party line. |
| `party_line_away` | text | required | The same for a player character whose player is away for the evening. |
| `speaker_tags` | text | required | The speaker tags a scene's model may use, with `slot.tags`. |
| `outcome_actor` | text | required | Who acted, with `slot.actor`. |
| `no_action` | text | required | Said in the outcome slot when nothing was resolved. |
| `made_up` | text | required | The rule against making up what the players could use. This line and the `free_line` ones are for a game with `direction.version: 2`. |
| `free_line` | text | required | How a line that is none of the game's actions is answered. It stands where `no_action` does in other games. |
| `free_line_leave` | text | required | What to do when somebody wants to leave a scene without exits. |
| `free_line_rooms` | text | required | Where the players can walk from the scene, with `slot.rooms`. |
| `free_line_player` | text | required | What to do when that line was said to another player; for games of several. |
| `free_line_actions` | text | required | Stands before the labels of what can be done in the scene. |
| `state_known` | text | required | Stands before the lines of the state that the last turn already had, in a game with `direction.version: 2`. |
| `outcome` | map from id to text | required | The lines of the outcome the narrator is told, by key. |
| `encounter` | map from id to text | required | What the rules decided in an encounter, told to the narrator, without numbers. |
| `tiers` | map from id to text | required | What each result tier asks the narrator for. |
| `abilities` | map from id to text | required | Each ability's name as the outcome line writes it, by ability. |
| `geo` | map from id to text | required | The narrator's directions near a node's location, with `slot.distance`. |
| `ambient` | map from id to text | required | The ambient line: its frame, each daylight phase, the weather and the wind. |

### RuleActionWords

What the menu, the matcher and the narrator read of a ruleset's action.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `verbs` | list of text | none | Words that name the action on their own in a line said in an encounter, in every form they are said in. |
| `instead_of` | id | none | The action that this one takes the place of when a line about it says one of `when_said`. |
| `when_said` | list of text | none | What a line says to mean this action and not `instead_of`; the language's `small_words` may stand between the words. |
| `label` | text | required | The menu's words for the action. |
| `examples` | list of text | required | Lines that mean the action. |
| `narration` | text | required | What the action means, told to the narrator. |
| `ordered` | text | none | What a player hears that their character does, in `orders.<id>.given`, when the action is a standing order: `you strike with {{ slot.weapon }}`. It may name the action's slots but the one whoever sets it off fills. Needed for an action on an order's menu. |

### SentenceSplit

What the sentence splitter must not split on.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `abbreviations` | list of text | empty | Abbreviations with points. |

### SpeechLanguage

The speech synthesis language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `language` | text | required | The synthesizer's language. |

### SpeechLocale

The speech recognition language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `locale` | text | required | The recognizer's locale. |

### WeatherWords

How the weather is put into words in this language.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `light_wind_ms` | whole number | required | From this wind, in m/s, the wind is light. |
| `strong_wind_ms` | whole number | required | From this wind, in m/s, the wind is strong. |
| `codes` | map from key to text | required | The words for each WMO weather code; a code not listed is unknown weather. |

## `packages/rulesets/<id>/ruleset.yaml`

### RulesetFile

`ruleset.yaml`: the ruleset's identity, source and options.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/ruleset@1` | required | Always `galdr/ruleset@1`. |
| `id` | text | required | The ruleset's id, the folder's name. |
| `version` | text | required | The exact version a game names. |
| `title` | text | required | The ruleset's name. |
| `source` | [RulesetSource] | none | The work the rules come from. A ruleset with a source needs `ATTRIBUTION.md`. |
| `options` | map from id to [RulesetOption] | empty | Options by id. |
| `damage_types` | list of id | empty | The kinds of damage. |
| `weapon_categories` | list of id | empty | The kinds of weapon someone can be proficient in. |
| `range_bands` | map from id to whole number | empty | How far a weapon can reach, by name, in steps between zones: 0 is the same zone. An expression reads a weapon's band as `weapon.reach`. |
| `weapon_range` | [WeaponRange] | none | The band of a weapon whose item names none; needed with `range_bands`. |
| `actor` | [ActorSpec] | see the model | What the ruleset adds to the actors of a mode. |

### RulesetOption

A choice a game makes in `game.yaml` under `ruleset.options`.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `values` | list of id or list of true or false | required | The values a game may choose: ids, or `true` and `false`. |
| `default` | id or true or false | required | The value when the game chooses none. |
| `description` | text | required | What the option changes. |

### RulesetSource

The work a ruleset's rules come from, and what its license asks for.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `title` | text | required | The source work. |
| `license` | text | required | Its license, such as `CC-BY-4.0`. |
| `url` | text | required | Where the source can be read. |
| `attribution` | text | required | The attribution statement the license asks for. |
| `changes` | list of text | empty | Where these rules differ from the source. |

## `packages/rulesets/<id>/abilities.yaml`

### AbilitiesFile

`abilities.yaml`: abilities, scores, modifiers and skills.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/abilities@1` | required | Always `galdr/abilities@1`. |
| `abilities` | list of id | required | The abilities, in declaration order. |
| `scores` | [ScoreRange] | required | The values a score can have. |
| `modifier` | [ScoreModifier] | required | How a score gives its modifier. |
| `skills` | map from id to id | empty | Each skill's ability. |
| `creation` | [Creation] | none | Crystallization, if any. |

### Creation

How ability scores are crystallized from the weights of the actions taken.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The method's id, which `party.yaml` names as its `creation`. |
| `array` | list of whole number | required | The scores, highest weight first. |
| `tie_break` | `first_letter` or `declared` | required | How equal weights rank: `declared` in declaration order; `first_letter` by first letter, earlier first, then in declaration order, as format 1 ranked them. |

### ScoreModifier

An ability's modifier: (score - base) // per, rounded down.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `base` | whole number | required | The score whose modifier is 0. |
| `per` | whole number | required | Score points per point of modifier. |

### ScoreRange

The values an ability score can have.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `min` | whole number | required | The lowest score. |
| `max` | whole number | required | The highest score. |
| `default` | whole number | required | A score before anything sets it. |

## `packages/rulesets/<id>/progression.yaml`

### ProgressionFile

`progression.yaml`: what a player character has at each level.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/progression@1` | required | Always `galdr/progression@1`. |
| `proficiency` | list of whole number | required | The proficiency bonus at levels 1, 2, and on. The last one is the highest level. |
| `hp_per_level` | whole number or text | `0` | What each level after the first adds to the most hit points: a number, or an expression over `self`. |

## `packages/rulesets/<id>/checks.yaml`

### ChecksFile

`checks.yaml`: check kinds, tiers, naturals, odds bands and difficulties.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/checks@1` | required | Always `galdr/checks@1`. |
| `die` | whole number | required | The die a check rolls. |
| `advantage` | true or false | required | Whether advantage and disadvantage exist. |
| `kinds` | map from id to [CheckKind] | required | Check kinds by id. |
| `tiers` | list of [Tier] | required | The tiers of a check against a difficulty. |
| `contest_tiers` | list of [Tier] | empty | The tiers of a contest, by total minus the opponent's. |
| `group_tiers` | list of [Tier] | empty | The tiers of a group check, by twice the members who passed minus the members. |
| `naturals` | [Naturals] | none | Faces that decide the tier. |
| `odds_bands` | list of [OddsBandLimit] | required | Odds bands, highest first. |
| `cue` | id | none | The sound when a check's dice have been rolled, before anyone says how it went. |
| `difficulty` | list of [DifficultyStep] | empty | The difficulty scale, easiest first. |

### CheckKind

A kind of check a game's `check.use` names.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `versus` | `dc` or `opponent` or `group` or `ac` | required | Against a difficulty, against an opponent's roll, a group's rolls, or against the target's armour class: an attack roll. |
| `skill` | `none` or `optional` | `none` | Whether a check of this kind may name a skill. |
| `ability` | `named` or `weapon` or `none` | `named` | The ability it adds: the one the check names, the weapon's, or none. Only a kind whose ability is named can be used in a scene. |
| `proficiency` | `skill` or `save` or `weapon` or `none` | `skill` | What proficiency adds to: the check's skill, the save in its ability, the weapon's category, or nothing. |
| `dc` | whole number | none | The one difficulty of every check of this kind; the check then names none. |
| `naturals` | `option` or `always` | `option` | Whether the die's highest and lowest face decide it always, or as the file's `naturals` says. |

### DifficultyStep

A named difficulty on the ruleset's scale.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The difficulty's id. |
| `dc` | whole number | required | Its difficulty class. |

### Naturals

Tiers a die's highest and lowest face decide, whatever the margin.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `highest` | id | none | The tier of the highest face. |
| `lowest` | id | none | The tier of the lowest face. |
| `option` | id | none | An option that turns them on; without one they always apply. |
| `when` | id | none | The option's value that turns them on. |

### OddsBandLimit

An odds band: odds at or above its share, in thousandths.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | The band's id; a language package gives its word. |
| `min_permille` | whole number | required | The lowest odds in the band. |

## `packages/rulesets/<id>/tests/checks.yaml`

### RulesetTestsFile

`tests/checks.yaml`: checks with fixed faces and their expected tier.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/ruleset-tests@1` | required | Always `galdr/ruleset-tests@1`. |
| `cases` | list of [RulesetCase] | required | The cases. |

### RulesetCase

A check with fixed faces.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `kind` | id | required | The check kind. |
| `ability` | id | required | The ability. |
| `skill` | id | none | The skill, if any. |
| `score` | whole number | none | The roller's score in the ability. |
| `scores` | list of whole number | empty | A group's scores, one per member. |
| `proficient` | true or false | false | Proficient in the skill or save. |
| `level` | whole number | `1` | The roller's level, for proficiency. |
| `dc` | whole number | none | The difficulty. |
| `opponent` | whole number | none | A contest opponent's modifier. |
| `advantage` | true or false | false | With advantage. |
| `disadvantage` | true or false | false | With disadvantage. |
| `options` | map from id to id or true or false | empty | Ruleset options. |
| `faces` | list of whole number | required | The faces drawn, in order. |
| `expect` | [RulesetCaseExpect] | required | What the check must give. |

### RulesetCaseExpect

What a case must give.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `tier` | id | required | The tier. |
| `total` | whole number | none | The total, for one roller. |

## `packages/rulesets/<id>/conditions.yaml`

### ConditionsFile

`conditions.yaml`: the conditions the ruleset's rules give and take away.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/conditions@1` | required | Always `galdr/conditions@1`. |
| `conditions` | map from id to [Condition] | required | The conditions by id. |

### Condition

A state someone can be in, and what it does.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `implies` | list of id | empty | The conditions that come with it, as long as it lasts. |
| `modifiers` | list of [ConditionModifier] | empty | What it does to rolls. |
| `ends_with` | list of id | empty | The conditions that end it when they come. |
| `levels` | [ConditionLevels] | none | Its levels, if it has any. |
| `ac` | whole number | none | Added to the armour class of whoever has it, once for each level; below zero it is taken from it. |
| `lasting` | true or false | false | Kept when the encounter ends; the others end with it. |
| `bars_healing` | true or false | false | A scene's `heal` gives nothing back to someone who has it. |

## `packages/rulesets/<id>/actions.yaml`

### ActionsFile

`actions.yaml`: what actors can do in a mode, and the menus that offer it.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/actions@1` | required | Always `galdr/actions@1`. |
| `menus` | map from id to list of id | required | The actions each menu offers, in order. |
| `actions` | map from id to [RuleAction] | required | The actions by id. |
| `orders` | map from id to [RuleOrder] | empty | The moments a player can say in advance what their character does at, by id. |

### RuleAction

Something an actor can do on its turn in a mode; its words are in the language package.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `available_when` | text | none | The action is offered while this holds. |
| `expand` | `item_actions` | none | `item_actions`: in its place the menu offers what the actor's devices can be used for. |
| `slots` | map from id to [Slot] | empty | What it is aimed at, by name; the menu offers it once for each combination that fits. |
| `legal_when` | map from id to text | empty | What must hold for a choice to be possible, by the reason said when it does not: a key of the language package's `reason_words`, such as `out_of_range`. A choice that is not possible is left out of the menu, and a player who asks for it is told why. Where more than one fails, a game's own actions give the one first in the alphabet. |
| `cost` | map from id to whole number | empty | What it costs of `actor.budget` or of the game's own `numbers`; it is offered only while there is enough. |
| `do` | list of [Effect] | empty | The action's effects. |

### RuleOrder

A moment that a player can say in advance what their character does at. A rule says when it is there, with the effect `moment`. The player gives the order in their own turn, and it takes nothing of that turn. Each character has one order, until another takes its place or the encounter ends. It is carried out every time the moment is there and it can be paid for.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `available_when` | text | none | The order can be given only where this holds. |
| `menu` | id | required | The menu with the actions that can be ordered. |
| `whom` | id | required | The slot of those actions that whoever sets the order off fills, such as `target`. |
| `where` | text | none | Only what this holds for can be ordered; it may name the action's slots. |
| `when` | text | none | It is carried out only when this holds as the moment is there; it may name the action's slots. The action's own `available_when` and `legal_when` have to hold as well. |
| `cost` | map from id to whole number | required | What it takes each time it is carried out, in parts of a turn, such as `reaction: 1`. What the action costs in a turn is not taken. |

## `packages/rulesets/<id>/rules/<name>.yaml`

### RulesFile

`rules/<name>.yaml`: named rules. A rule may call others, never itself again.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/rules@1` | required | Always `galdr/rules@1`. |
| `numbers` | map from id to [OwnNumber] | empty | Numbers everyone has that the rules read. Their names are the language package's `rule_numbers`. |
| `rules` | map from id to [RuleSpec] | required | The rules by name. |

## `packages/rulesets/<id>/tests/rules.yaml`

### RuleTestsFile

`tests/rules.yaml`: the ruleset's own cases for its rules.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/rule-tests@1` | required | Always `galdr/rule-tests@1`. |
| `items` | map from id to [Item] | empty | The items the cases use. |
| `cases` | list of [RuleCase] | required | The cases. |

### BenchActor

Someone in a rule's case.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `is_pc` | true or false | required | A player character, or a creature with a stat block. |
| `hp` | whole number | required | The hit points before the rule runs. |
| `hp_max` | whole number | required | The most hit points. |
| `ac` | whole number | none | The armour class. |
| `level` | whole number | `1` | A player character's level. |
| `abilities` | map from id to whole number | empty | The ability scores. |
| `proficiencies` | [Proficiencies] | see the model | What it is proficient in. |
| `proficiency_bonus` | whole number | none | A creature's bonus; the ruleset's bonus at level 1 when left out. |
| `items` | list of id | empty | Items from the file's `items`. |
| `immune` | list of id | empty | A creature's immunities. |
| `resist` | list of id | empty | A creature's resistances. |
| `vulnerable` | list of id | empty | A creature's vulnerabilities. |
| `conditions` | list of id or [BenchCondition] | empty | The conditions it begins with. |
| `death_s` | whole number | `0` | Death saves made. |
| `death_f` | whole number | `0` | Death saves failed. |
| `zone` | id | none | The zone it stands in, one of the case's. |
| `engaged` | list of id | empty | Whom it is in melee with; the other need not say it too. |
| `budget` | map from id to whole number | empty | What it has left of its turn; nothing of what is left out. |

### BenchCondition

A condition someone in a rule's case has, with its levels or its source.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `id` | id | required | A condition from the ruleset's `conditions.yaml`. |
| `levels` | whole number | `1` | How many levels, if it has any. |
| `source` | id | none | Whom it comes from, one of the actors. |

### RuleCase

One rule, run on made-up actors with fixed faces.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | text | required | What the case shows. |
| `rule` | id | required | The rule that is run. |
| `options` | map from id to id or true or false | empty | Ruleset options. |
| `actors` | map from id to [BenchActor] | required | Who is there, by name. |
| `with` | map from id to any value | required | The rule's parameters; text is an expression, which reads the actors by name. |
| `surprised` | list of `party` or `hostile` | empty | The sides taken by surprise. |
| `zones` | map from id to list of id | empty | The zones of the encounter, each with the zones next to it. |
| `faces` | list of whole number | empty | The faces drawn, in order; all of them are used. |
| `expect` | map from key to true or false or whole number or id or list of id | required | What is so afterwards: an actor's field, its `conditions` with those they imply, the `zone` it stands in, whom it is `engaged` with, what it has left of a part of its turn, such as `reaction`, or a named check's `success`, `crit`, `natural`, `total` or `tier`. |

## `packages/rulesets/<id>/modes/<mode>.yaml`

### ModeFile

`modes/<mode>.yaml`: a mode a game's encounters are played in, such as combat.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `schema` | `galdr/mode@1` | required | Always `galdr/mode@1`. |
| `turn_order` | [TurnOrder] | required | In what order the combatants act. |
| `states` | map from id to [ModeState] | required | The states by name; the mode begins in `start`. |
| `over` | [AnnounceArgs] | none | What the announcer says when an `exit` effect of the game's own ends the encounter. |
| `mode` | id | required | The mode's id; the file is `<mode>.yaml`. |
