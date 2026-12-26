"""Language packages: every word the engine itself says, prompts or matches.

An engine language package is ``packages/lang/<locale>/lang.yaml``. The
schema (``LangPackFile``) fixes its sections; the key registry here fixes
which texts the engine reads and which template slots each text may use.
Loading a package checks both:

- a registered key that is missing stops the load (``err.missing_lang_key``);
  nothing falls back to another language;
- a key in one of the free sections (``engine_lines``, ``effects``,
  ``prompt.outcome`` and the others in ``FREE_SECTIONS``) that the registry
  does not know stops the load as an unknown field, with the closest key;
- a template may only use the slots its key declares, read as
  ``slot.<name>`` inside a ``{{ }}`` hole; a hole that does not parse or
  reads any other name stops the load (``err.template``).

A game overrides texts in its ``lang/<locale>.yaml``. Only registered text
keys can be overridden, never ``prompt.invariants.*``, and the result is
validated again, so an override of ``stt.locale`` must still be a locale.

``Lang`` is what the engine holds at run time: ``text`` renders a key with
its slots through the template engine (``galdr.expr.templates``), which says
a list with the package's ``list_join`` and an enum value through its
``enum_words``; ``phrases`` returns a list of phrases, and ``is_yes`` and
``is_phrase`` compare a spoken or typed line with the package's words after
normalizing it (lower case, punctuation removed).

The words for a ruleset's names are not in the registry, since the engine
holds no ability, tier or band name of its own: ``prompt.abilities``,
``prompt.tiers``, ``engine_lines.play_tier_<tier>`` and ``odds_bands`` are
keyed by the ruleset's ids, and so are the words for what a player can do in
its modes, ``actions``. ``ruleset_word_issues`` lists the words a ruleset
needs that a package lacks, and loading a game stops on any.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from galdr.expr.lexer import ExprError
from galdr.expr.templates import TemplateWords, render_slots
from galdr.expr.templates import template_slots as _template_slots
from galdr.pkg.loader import (
    DataPath,
    PackageError,
    PackageIssue,
    SourceDoc,
    load_yaml_file,
    suggest,
    validate_doc,
)
from galdr.pkg.schemas import (
    ID_PATTERN,
    GameRulesFile,
    LangOverrideFile,
    LangPackFile,
    OrderWords,
    RuleActionWords,
)

if TYPE_CHECKING:
    from galdr.rules.rulesets import Ruleset

# packages/lang in the repository root: app/galdr/pkg/lang.py is three levels down.
LANG_ROOT = Path(__file__).resolve().parents[3] / "packages" / "lang"

# The language a format 1 scenario is played in when it declares none.
DEFAULT_LOCALE = "en-GB"

_NONE: frozenset[str] = frozenset()
# The keys whose slots the rules fill with names and, for these slots, whole numbers.
_PLAIN = ("prompt.encounter.", "effects.creature_", "effects.attack_", "effects.condition_",
          "effects.death_save_", "effects.charge_spent", "effects.charges_regained",
          "effects.unharmed", "effects.moved",
          "effects.number_", "effects.level_", "engine_lines.go_there_first",
          "engine_lines.illegal", "announcer.")
_NUMBERS = frozenset({"amount", "now", "face", "total"})


def _slots(*names: str) -> frozenset[str]:
    return frozenset(names)


# Every text a language package must hold, by dotted key, with the slots its
# template may use. Most are read today. Some are required now so that every
# package is complete before the code that reads them lands, and nothing reads
# them yet: stt.locale and tts.language (the voice loop, step 10), and the
# headings outcome and player. A key outside this registry is rejected because
# nothing will read it.
REGISTRY: dict[str, frozenset[str]] = {
    "stt.locale": _NONE,
    "tts.language": _NONE,
    # Lines the voice loop and the turn say.
    "engine_lines.listen": _NONE,
    "engine_lines.resume_question": _NONE,
    "engine_lines.broken_save_question": _NONE,
    "engine_lines.resume": _slots("name"),
    # Said when a group stops for the night and its save has been written.
    "engine_lines.quit": _NONE,
    "engine_lines.fallback": _NONE,
    # Lines the engine says to a meta command (decision 36).
    "engine_lines.repeat": _NONE,
    "engine_lines.menu": _slots("actions"),
    "engine_lines.menu_more": _NONE,
    # A room the group can walk to, among the choices, and what answers a walk to one that
    # cannot be reached from where they are.
    "engine_lines.go_to": _slots("room"),
    "engine_lines.ways_out": _slots("rooms"),
    "engine_lines.confirm": _slots("action"),
    "engine_lines.confirm_no": _NONE,
    # Said once as the evening begins, in a game whose rolls wait after their read-back.
    "engine_lines.roll_call_wait": _NONE,
    # Said in place of it in a game whose players roll dice of their own.
    "engine_lines.roll_call_dice": _NONE,
    # Said as an evening begins that somebody's player is away from.
    "engine_lines.away_tonight": _slots("names"),
    "engine_lines.which_addressee": _slots("names"),
    # The voice loop's question when it cannot tell which player spoke.
    "engine_lines.which_speaker": _slots("names"),
    # The roll call at a table with a button for each player: to those who have no
    # button yet, to the last of them, and to a player whose button is now theirs.
    "engine_lines.roll_call_button": _slots("names"),
    "engine_lines.roll_call_last": _slots("name"),
    "engine_lines.roll_call_bound": _slots("name"),
    # Said when what a player asks for in an encounter is not possible now; the
    # reason is the ``reason_words`` a ruleset's or a device's action names.
    "engine_lines.illegal": _slots("reason"),
    # Said after it when it is possible from a place the player can get to, or closer to, now.
    "engine_lines.go_there_first": _slots("zone"),
    # Said before the turn of a player who has got nowhere with it goes on (``Patience``).
    "engine_lines.turn_let_go": _slots("name"),
    # Said when a line in an encounter names what no choice fits, and when several fit it.
    "engine_lines.not_now": _NONE,
    # Said when a line declared two things and the turn ended with the first.
    "engine_lines.rest_undone": _slots("name"),
    # Said to a player who does something while the encounter waits for another.
    "engine_lines.not_your_turn": _slots("name"),
    "engine_lines.no_order": _NONE,
    # The answers to ``meta.whose_turn``, ``meta.status_self`` and ``meta.status_all``.
    "engine_lines.your_turn": _NONE,
    "engine_lines.whose_turn": _slots("name"),
    "engine_lines.status_self": _slots("shape"),
    "engine_lines.status": _slots("name", "shape"),
    "engine_lines.which_actor": _slots("names"),
    "engine_lines.which_item": _slots("names"),
    "engine_lines.which_zone": _slots("names"),
    "engine_lines.which_action": _slots("names"),
    # Lines the text runner (galdr play) writes around the game.
    "engine_lines.play_title": _slots("title", "seed"),
    "engine_lines.play_options": _slots("options"),
    "engine_lines.play_who": _slots("names"),
    "engine_lines.play_window": _NONE,
    "engine_lines.play_die": _NONE,
    "engine_lines.play_action": _slots("label"),
    "engine_lines.play_no_action": _NONE,
    "engine_lines.play_check": _slots("ability", "tier"),
    "engine_lines.play_path": _slots("path"),
    "engine_lines.play_blocked": _slots("scene"),
    "engine_lines.play_checkpoint": _NONE,
    "engine_lines.play_end": _NONE,
    "engine_lines.play_evening_end": _NONE,
    "engine_lines.play_error": _slots("code"),
    "engine_lines.play_budget_switch": _slots("profile"),
    # What the mock narrator says when no --mock-reply gives it words.
    "engine_lines.play_mock_reply": _NONE,
    # The intent model's prompt.
    "matcher.intent_prompt": _slots("speaker", "history", "text", "menu"),
    "matcher.fight_prompt": _slots("speaker", "history", "text", "menu", "slots"),
    "matcher.fight_places": _slots("places"),
    "matcher.intent_menu_line": _slots("id", "label", "description", "examples"),
    "matcher.intent_examples": _slots("examples"),
    "matcher.intent_no_history": _NONE,
    # The narrator prompt's fixed text.
    "prompt.language_rule": _NONE,
    "prompt.player_text": _NONE,
    "prompt.invariants.no_outcomes": _NONE,
    "prompt.invariants.no_numbers": _NONE,
    "prompt.invariants.no_events": _NONE,
    "prompt.invariants.present_only": _NONE,
    "prompt.headings.identity": _NONE,
    "prompt.headings.rules": _NONE,
    "prompt.headings.tiers": _NONE,
    "prompt.headings.cast": _NONE,
    "prompt.headings.format": _NONE,
    "prompt.headings.scene": _NONE,
    "prompt.headings.state": _NONE,
    "prompt.headings.party": _NONE,
    "prompt.headings.outcome": _NONE,
    "prompt.headings.player": _NONE,
    "prompt.output_format": _NONE,
    "prompt.word_cap": _slots("words"),
    "prompt.word_cap_encounter": _slots("words"),
    "prompt.history_line": _slots("name", "text"),
    "prompt.party_line": _slots("pc", "hp_band"),
    # The same for a player character whose player is away for the evening.
    "prompt.party_line_away": _slots("pc", "hp_band"),
    "prompt.outcome_actor": _slots("actor"),
    "prompt.no_action": _NONE,
    "prompt.made_up": _NONE,
    "prompt.free_line": _NONE,
    "prompt.free_line_leave": _NONE,
    "prompt.free_line_rooms": _slots("rooms"),
    "prompt.free_line_player": _NONE,
    "prompt.free_line_actions": _NONE,
    "prompt.state_known": _NONE,
    "prompt.outcome.heading": _NONE,
    "prompt.outcome.action": _slots("label"),
    "prompt.outcome.addressee": _slots("name"),
    "prompt.speaker_tags": _slots("tags"),
    "prompt.outcome.meaning": _slots("description"),
    "prompt.outcome.no_roll": _NONE,
    "prompt.outcome.rolled": _slots("ability", "tier"),
    "prompt.outcome.blocked": _NONE,
    "prompt.outcome.entry_note": _NONE,
    # For a game with direction.version 2: before the lines said in the turn, and in place of
    # entry_note for an outcome told in the scene the players leave.
    "prompt.outcome.said": _NONE,
    "prompt.outcome.only_this": _NONE,
    "prompt.outcome.leaving_note": _NONE,
    "prompt.outcome.arrival": _slots("actor"),
    "prompt.outcome.arrival_seen": _NONE,  # follows it, for direction.version 2
    # What the rules decided in an encounter, for the narrator.
    "prompt.encounter.heading": _NONE,
    "prompt.encounter.attack_hit": _slots("name", "target", "weapon"),
    "prompt.encounter.attack_missed": _slots("name", "target", "weapon"),
    "prompt.encounter.attack_crit": _slots("name", "target", "weapon"),
    "prompt.encounter.hurt": _slots("name", "hp_band"),
    "prompt.encounter.healed": _slots("name", "hp_band"),
    "prompt.encounter.unharmed": _slots("name"),
    "prompt.encounter.condition_gained": _slots("name", "condition"),
    "prompt.encounter.condition_lost": _slots("name", "condition"),
    # Any other roll in a rule: a check someone makes, and a save against something.
    "prompt.encounter.check_made": _slots("name"),
    "prompt.encounter.check_failed": _slots("name"),
    "prompt.encounter.save_made": _slots("name"),
    "prompt.encounter.save_failed": _slots("name"),
    # What someone no player plays does with an action that has a label of its own.
    "prompt.encounter.does": _slots("name", "action"),
    "prompt.encounter.death_save_made": _slots("name"),
    "prompt.encounter.death_save_failed": _slots("name"),
    "prompt.encounter.moved": _slots("name", "zone"),
    "prompt.encounter.number": _slots("name", "word"),
    # Who stands in a zone, among the lines on how things stand.
    "prompt.encounter.standing": _slots("names", "zone"),
    # One of them without a player, with what they are, such as dead.
    "prompt.encounter.with_conditions": _slots("name", "conditions"),
    "prompt.encounter.only": _NONE,
    "prompt.encounter.same_turn": _slots("name"),
    "prompt.encounter.free_line": _NONE,
    # What the announcer says, in a game with one. The first ones say what an
    # encounter gives the narrator under the same key.
    "announcer.attack_hit": _slots("name", "target", "weapon"),
    "announcer.attack_missed": _slots("name", "target", "weapon"),
    "announcer.attack_crit": _slots("name", "target", "weapon"),
    "announcer.hurt": _slots("name", "hp_band"),
    "announcer.healed": _slots("name", "hp_band"),
    "announcer.unharmed": _slots("name"),
    "announcer.condition_gained": _slots("name", "condition"),
    "announcer.condition_lost": _slots("name", "condition"),
    "announcer.check_made": _slots("name"),
    "announcer.check_failed": _slots("name"),
    "announcer.save_made": _slots("name"),
    "announcer.save_failed": _slots("name"),
    "announcer.does": _slots("name", "action"),
    "announcer.death_save_made": _slots("name"),
    "announcer.death_save_failed": _slots("name"),
    "announcer.moved": _slots("name", "zone"),
    "announcer.number": _slots("name", "word"),
    # Before a roll: the action a player chose, or an attack nobody read back, and the odds.
    "announcer.readback": _slots("action"),
    "announcer.attack": _slots("name", "target", "weapon"),
    "announcer.odds": _slots("odds"),
    # How a scene's check went.
    "announcer.made": _NONE,
    "announcer.failed": _NONE,
    # A roll in numbers, when a player asks or a game always says them.
    "announcer.numbers": _slots("face", "total"),
    "announcer.numbers_of": _slots("name", "face", "total"),
    "announcer.numbers_none": _NONE,
    "announcer.numbers_never": _NONE,
    # The name the announcer's lines go under in the text runner.
    # Said when a player spends what gives a roll of theirs advantage, or tries to, and
    # when a rule gives it to somebody.
    "announcer.inspiration_spent": _NONE,
    "announcer.inspiration_question": _NONE,
    "announcer.inspiration_none": _NONE,
    "announcer.inspiration_no_change": _NONE,
    "announcer.inspiration_wrong_seat": _NONE,
    "announcer.inspiration_too_late": _NONE,
    "announcer.inspiration_given": _slots("name"),
    "announcer.inspiration_passed_on": _slots("name", "next"),
    "announcer.inspiration_lost": _NONE,
    "announcer.level_gained": _slots("names"),
    # A die that a player rolls: asked for, repeated, and asked for again.
    "announcer.die_ask": _slots("name", "die"),
    "announcer.die_ask_high": _slots("name", "die"),
    "announcer.die_ask_low": _slots("name", "die"),
    "announcer.die_face": _slots("face_word"),
    "announcer.die_refused": _slots("die"),
    "announcer.die_unheard": _NONE,
    "announcer.name": _NONE,
    "prompt.geo.arrived": _slots("distance"),
    "prompt.geo.approaching": _slots("distance"),
    # The ambient line, when a game turns on daylight or weather.
    "prompt.ambient.line": _slots("parts"),
    "prompt.ambient.night": _NONE,
    "prompt.ambient.dawn": _NONE,
    "prompt.ambient.morning": _NONE,
    "prompt.ambient.midday": _NONE,
    "prompt.ambient.afternoon": _NONE,
    "prompt.ambient.dusk": _NONE,
    "prompt.ambient.weather": _slots("condition", "temperature", "wind"),
    "prompt.ambient.wind_light": _NONE,
    "prompt.ambient.wind_strong": _slots("speed"),
    "prompt.ambient.unknown_weather": _NONE,
    # State changes, as reported to clients and the journal.
    "effects.flag_set": _slots("text"),
    "effects.item_gained": _slots("item"),
    "effects.item_lost": _slots("item"),
    "effects.hp_gained": _slots("amount", "now"),
    "effects.hp_lost": _slots("amount", "now"),
    "effects.creature_hp_gained": _slots("name", "amount", "now"),
    "effects.creature_hp_lost": _slots("name", "amount", "now"),
    "effects.counter_raised": _slots("name", "now"),
    "effects.counter_lowered": _slots("name", "now"),
    "effects.weather_changed": _slots("value"),
    "effects.time_changed": _slots("value"),
    "effects.location_visited": _slots("location"),
    "effects.stats_crystallized": _NONE,
    "effects.stats_already_crystallized": _NONE,
    "effects.attack_hit": _slots("name", "target", "weapon"),
    "effects.attack_missed": _slots("name", "target", "weapon"),
    "effects.attack_crit": _slots("name", "target", "weapon"),
    "effects.condition_gained": _slots("name", "condition"),
    "effects.condition_lost": _slots("name", "condition"),
    "effects.death_save_made": _slots("name", "now"),
    "effects.death_save_failed": _slots("name", "now"),
    "effects.charge_spent": _slots("item", "now"),
    "effects.charges_regained": _slots("item", "now"),
    "effects.number_changed": _slots("name", "number", "now"),
    "effects.level_gained": _slots("name", "now"),
    "effects.inspiration_gained": _slots("name"),
    "effects.inspiration_spent": _slots("name"),
    "effects.unharmed": _slots("name"),
    "effects.moved": _slots("name", "zone"),
    "effects.line_kept": _slots("key", "speaker"),
    "effects.line_kept_no_speaker": _slots("key"),
    # Errors a client shows.
    "errors.transcription_failed": _NONE,
    "errors.audio_failed": _NONE,
    # What the browser client's page says.
    "client.token": _NONE,
    "client.token_wrong": _NONE,
    "client.enter": _NONE,
    "client.group": _NONE,
    "client.group_hint": _NONE,
    "client.group_letters": _NONE,
    "client.group_playing": _NONE,
    "client.away": _NONE,
    "client.away_hint": _NONE,
    "client.too_few": _NONE,
    "client.name": _NONE,
    "client.keys": _NONE,
    "client.keys_wrong": _NONE,
    "client.begin": _NONE,
    "client.yes": _NONE,
    "client.no": _NONE,
    "client.seat": _NONE,
    "client.shared_screen": _NONE,
    "client.say": _NONE,
    "client.send": _NONE,
    "client.choices": _NONE,
    "client.hold": _NONE,
    "client.hearing": _NONE,
    "client.no_microphone": _NONE,
    "client.wait": _NONE,
    "client.roll": _NONE,
    "client.die": _NONE,
    "client.read_aloud": _NONE,
    "client.more_screens": _NONE,
    "client.more_screens_hint": _NONE,
    "client.over": _NONE,
    "client.again": _NONE,
    "client.lost": _NONE,
    "client.full": _NONE,
    "client.gone": _NONE,
    "client.failed": _NONE,
}

# Phrase lists the engine reads from the free ``meta`` section, and what a line in an
# encounter says of the one it means (``galdr.story.combat_grammar``).
PHRASE_KEYS: frozenset[str] = frozenset({
    "meta.quit", "meta.repeat", "meta.retract", "meta.menu", "meta.menu_after", "meta.menu_more",
    "meta.again", "meta.back", "meta.go", "meta.numbers", "meta.spend_inspiration",
    "meta.inspiration_words", "meta.roll_for_me", "meta.status_self", "meta.status_all", "meta.whose_turn",
    "matcher.descriptors.hurt", "matcher.descriptors.unhurt", "matcher.descriptors.worst_hurt",
    "matcher.descriptors.nearest", "matcher.descriptors.other", "matcher.descriptors.ranged",
})

# Those of them that are whole lines, which decide how a turn runs and tell nothing of who
# said them (``galdr mask``).
SAID_ALONE = ("meta.quit", "meta.repeat", "meta.retract", "meta.menu", "meta.menu_more",
              "meta.again", "meta.back", "meta.numbers", "meta.spend_inspiration",
              "meta.roll_for_me", "meta.status_self", "meta.status_all", "meta.whose_turn")

# What the announcer says before a roll somebody has to make is ``announcer.roll_<check kind>``.
ROLL_LINE = "roll_"
_ANNOUNCER = "announcer."

# The text runner's word for a tier is ``engine_lines.play_tier_<tier>``.
PLAY_TIER = "play_tier_"

# Sections whose keys are free in the schema; the registry says which exist.
FREE_SECTIONS: tuple[DataPath, ...] = (
    ("engine_lines",),
    ("meta",),
    ("validator",),
    ("effects",),
    ("errors",),
    ("matcher", "descriptors"),
    ("prompt", "invariants"),
    ("prompt", "headings"),
    ("prompt", "outcome"),
    ("prompt", "encounter"),
    ("prompt", "geo"),
    ("prompt", "ambient"),
)

# Keys a game may override in its lang/<locale>.yaml.
OVERRIDABLE: frozenset[str] = frozenset(
    key for key in REGISTRY if not key.startswith("prompt.invariants.")
)

# The prefixes of a ruleset's words, keyed by its ids; a game may override
# or add them, for a ruleset the engine's package has no words for, or for the
# reasons its own devices give.
RULESET_WORD_PREFIXES = ("prompt.abilities.", "prompt.tiers.", f"engine_lines.{PLAY_TIER}",
                         "odds_bands.", "reason_words.", _ANNOUNCER)


def is_ruleset_word(key: str) -> bool:
    """Whether a dotted key is a ruleset's word: a known prefix and an id after it."""
    for prefix in RULESET_WORD_PREFIXES:
        if key.startswith(prefix):
            return re.fullmatch(ID_PATTERN, key.removeprefix(prefix)) is not None
    return False


def normalize_phrase(text: str) -> str:
    """Reduce a spoken or typed line to lower-case words separated by single spaces.

    Args:
        text: The line, e.g. ``"Stop."`` or ``" Ja, tack!"``.

    Returns:
        The words without punctuation, e.g. ``"stop"`` or ``"ja tack"``.
    """
    cleaned = "".join(ch if ch.isalnum() else " " for ch in text.lower())
    return " ".join(cleaned.split())


def as_sentence(text: str) -> str:
    """A line whose slots have been filled, as one sentence.

    A name may be written as it stands inside a sentence, such as "the
    guard", so the first letter is made a capital. What fills the last slot may
    bring an end mark of its own, as in "Who is there?", and the line's own
    full stop is then left out.
    """
    text = text[:1].upper() + text[1:]
    ended = text.removesuffix(".")
    if ended != text and (ended.endswith(("!", "?", "…", "..."))
                          or ended.endswith(".") and not ended.endswith("..")):
        return ended
    return text


def template_slots(text: str) -> set[str]:
    """Return the slot names a template uses.

    Args:
        text: A template with ``{{ slot.<name> }}`` holes.

    Returns:
        The names used.

    Raises:
        ValueError: A hole does not parse or reads a name that is not a slot.
    """
    try:
        return _template_slots(text)
    except ExprError as exc:
        raise ValueError(exc.render().rstrip(".")) from None


def template_words(pack: LangPackFile) -> TemplateWords:
    """The words a language package gives the template engine."""
    join = pack.list_join
    return TemplateWords(
        sep=join.sep, and_=join.and_, or_=join.or_,
        enum_words={name: dict(words) for name, words in pack.enum_words.items()},
        announcer=dict(pack.announcer),
    )


def render(template: str, slots: Mapping[str, Any], words: TemplateWords | None = None) -> str:
    """Fill a template's slots through the template engine.

    Args:
        template: A text with ``{{ slot.<name> }}`` holes.
        slots: A value per slot name (``galdr.expr.templates.render_slots``).
        words: The language package's words; English joining words when
            None.

    Returns:
        The text with every hole said.

    Raises:
        KeyError: A slot the template reads has no value.
    """
    return render_slots(template, slots, words or TemplateWords())


def _get(data: Any, key: str) -> Any:
    for part in key.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def _template_issues(key: str, text: str, file: str, line: int | None) -> list[PackageIssue]:
    """Check that a text uses only the slots its registered key declares.

    Args:
        key: A key in ``REGISTRY``.
        text: The text written for it.
        file: The file to name in issues.
        line: The line of the text, if known.

    Returns:
        One issue per unknown slot, or one for a stray ``{{``.
    """
    allowed = REGISTRY.get(key, frozenset())
    try:
        used = template_slots(text)
    except ValueError as exc:
        return [PackageIssue(code="err.template", file=file, line=line, message=f"{key}: {exc}.")]
    if key.startswith(_ANNOUNCER) and key not in REGISTRY:
        allowed = frozenset(used)  # its slots are what the ``announce`` gives it
    known = ", ".join(sorted(allowed)) or "none"
    return [
        PackageIssue(
            code="err.template", file=file, line=line,
            message=f"{key} has no slot '{name}'; its slots are: {known}.",
            suggestion=suggest(name, allowed),
        )
        for name in sorted(used - allowed)
    ] or [
        PackageIssue(code="err.template", file=file, line=line, message=f"{key}: {fault}.")
        for fault in (_unsayable(text, allowed) if key.startswith(_PLAIN) else ())
    ]


def _registry_issues(data: dict[str, Any], doc: SourceDoc | None, file: str) -> list[PackageIssue]:
    """Check loaded package data against the registry.

    Args:
        data: The package as plain data, with the YAML key names.
        doc: The loaded file, for lines; None when there is none.
        file: The file to name in issues.

    Returns:
        Every missing key, unknown key and broken template.
    """

    def line(path: DataPath) -> int | None:
        return doc.line_of(path) if doc is not None else None

    issues: list[PackageIssue] = []
    for key in REGISTRY:
        path = tuple(key.split("."))
        value = _get(data, key)
        if not isinstance(value, str):
            issues.append(PackageIssue(
                code="err.missing_lang_key", file=file, line=line(path[:-1]),
                message=f"the language key {key} is missing.",
            ))
            continue
        issues.extend(_template_issues(key, value, file, line(path)))
    for key in PHRASE_KEYS:
        if not _get(data, key):
            path = tuple(key.split("."))
            issues.append(PackageIssue(
                code="err.missing_lang_key", file=file, line=line(path[:-1]),
                message=f"the language key {key} is missing.",
            ))
    known_keys = set(REGISTRY) | PHRASE_KEYS
    for section in FREE_SECTIONS:
        prefix = ".".join(section)
        values = _get(data, prefix)
        if not isinstance(values, dict):
            continue
        registered = {
            key.removeprefix(prefix + ".") for key in known_keys if key.startswith(prefix + ".")
        }
        for name in values:
            if prefix == "engine_lines" and str(name).startswith(PLAY_TIER):
                continue  # a ruleset's word, checked by ruleset_word_issues
            if f"{prefix}.{name}" not in known_keys:
                issues.append(PackageIssue(
                    code="err.unknown_field", file=file, line=line((*section, name)),
                    message=f"unknown language key '{prefix}.{name}'; the engine does not read it.",
                    suggestion=suggest(str(name), registered),
                ))
    return issues


def check_pack(doc: SourceDoc, pack: LangPackFile) -> None:
    """Check a validated language package against the key registry.

    Args:
        doc: The loaded file, for the line of each issue.
        pack: The package as validated by its schema.

    Raises:
        PackageError: With every missing key, unknown key and broken template.
    """
    issues = _registry_issues(pack.model_dump(mode="json", by_alias=True), doc, doc.file)
    issues += _number_issues(pack, doc)
    if issues:
        raise PackageError(issues)


def _number_issues(pack: LangPackFile, doc: SourceDoc) -> Iterator[PackageIssue]:
    """The words that would have a die show two things, or something and nothing."""
    dice = pack.dice
    if dice is None:
        return
    said = number_words(pack)
    for value, words in dice.also.items():
        for word in words:
            if said[normalize_phrase(word)] != value:
                yield PackageIssue(
                    code="err.invalid", file=doc.file, line=doc.line_of(("dice", "also", value)),
                    message=f"'{word}' stands for both {value} and {said[normalize_phrase(word)]}.")
    for index, word in enumerate(dice.beside):
        if (value := said.get(normalize_phrase(word))) is not None:
            yield PackageIssue(
                code="err.invalid", file=doc.file, line=doc.line_of(("dice", "beside", index)),
                message=f"'{word}' stands for {value}, so it cannot stand beside a number.")


def validate_lang_pack(pack_dir: Path) -> LangPackFile:
    """Validate an engine language package, ``<locale>/lang.yaml``.

    Args:
        pack_dir: The language package folder, named after its locale.

    Returns:
        The validated language package.

    Raises:
        PackageError: The file is missing or invalid, the folder is not named
            after the locale, or the package does not match the key registry.
    """
    path = pack_dir / "lang.yaml"
    if not path.is_file():
        raise PackageError([PackageIssue(
            code="err.missing_file", file="lang.yaml", message="the package needs this file.",
        )])
    doc = load_yaml_file(path, "lang.yaml")
    pack = validate_doc(doc, LangPackFile)
    if pack.locale != pack_dir.name:
        raise PackageError([PackageIssue(
            code="err.invalid_ref", file=doc.file, line=doc.line_of(("locale",)),
            message=(
                f"the package for locale '{pack.locale}' must be in a folder named {pack.locale}."
            ),
        )])
    check_pack(doc, pack)
    return pack


def override_issues(
    pack: LangPackFile, overrides: Mapping[str, str], doc: SourceDoc | None, file: str
) -> tuple[LangPackFile | None, list[PackageIssue]]:
    """Apply a game's overrides to a language package.

    Args:
        pack: The engine's language package.
        overrides: Text per dotted key.
        doc: The game's ``lang/<locale>.yaml`` as loaded, for lines; None
            when the overrides do not come from a file.
        file: The file to name in issues.

    Returns:
        The package with the overrides applied, or None when any override
        is wrong, and the issues found.
    """

    def line(key: str) -> int | None:
        return doc.line_of(("override", key)) if doc is not None else None

    issues: list[PackageIssue] = []
    data = pack.model_dump(by_alias=True)  # Python types, so integer keys stay integers
    for key, text in overrides.items():
        if key.startswith("prompt.invariants."):
            issues.append(PackageIssue(
                code="err.invalid", file=file, line=line(key),
                message=f"'{key}' is an engine invariant and cannot be overridden.",
            ))
            continue
        if key not in OVERRIDABLE and not is_ruleset_word(key):
            issues.append(PackageIssue(
                code="err.unknown_field", file=file, line=line(key),
                message=f"unknown language key '{key}'.",
                suggestion=suggest(key, OVERRIDABLE),
            ))
            continue
        issues.extend(_template_issues(key, text, file, line(key)))
        *parents, last = key.split(".")
        target = data
        for part in parents:
            target = target[part]
        target[last] = text
    if issues:
        return None, issues
    try:
        merged = LangPackFile.model_validate(data)
    except ValidationError as exc:
        for error in exc.errors():
            where = ".".join(str(part) for part in error["loc"])
            message = str(error["msg"]).removeprefix("Value error, ")
            issues.append(PackageIssue(
                code="err.invalid", file=file, line=line(where), message=f"{where}: {message}.",
            ))
        return None, issues
    return merged, issues


class Lang:
    """A language package as the engine uses it at run time.

    Attributes:
        pack: The validated package, with any overrides applied.
    """

    def __init__(self, pack: LangPackFile) -> None:
        self.pack = pack
        self.words = template_words(pack)
        data = pack.model_dump(mode="json", by_alias=True)
        self._data = data
        self._texts: dict[str, str] = {key: _get(data, key) for key in REGISTRY}
        self._phrases: dict[str, list[str]] = {key: _get(data, key) for key in PHRASE_KEYS}

    @property
    def locale(self) -> str:
        """The package's locale, such as ``sv-SE``."""
        return self.pack.locale

    def text(self, key: str, /, **slots: Any) -> str:
        """Render a registered text.

        Args:
            key: A key in ``REGISTRY``, such as ``engine_lines.listen``.
            **slots: A value for every slot the text uses.

        Returns:
            The rendered text.

        Raises:
            KeyError: The key is not registered, or a slot has no value.
        """
        return render(self._texts[key], slots, self.words)

    def under(self, section: str) -> dict[str, str]:
        """Every registered text of a section whose texts have no slots, by its key there."""
        return {key.removeprefix(f"{section}."): self.text(key)
                for key in REGISTRY if key.startswith(f"{section}.")}

    def ruleset_word(self, key: str) -> str:
        """A ruleset name's word, such as ``prompt.abilities.<ability>``.

        Args:
            key: One of the keys ``ruleset_word_keys`` gives.

        Returns:
            The rendered text.

        Raises:
            KeyError: The package has no such word.
        """
        text = _get(self._data, key)
        if not isinstance(text, str):
            raise KeyError(key)
        return render(text, {}, self.words)

    def announcer(self, key: str, slots: Mapping[str, Any]) -> str:
        """A line of the announcer's, by its key under ``announcer``.

        Raises:
            KeyError: The package has no such line, or a slot has no value.
        """
        return render(self.pack.announcer[key], slots, self.words)

    def fill(self, text: str, slots: Mapping[str, Any]) -> str:
        """A text from a package or a ruleset's words, with its slots said."""
        return render(text, slots, self.words)

    def action(self, action_id: str) -> RuleActionWords:
        """The words for an action of a ruleset's modes, with holes for its slots.

        Raises:
            KeyError: The package has none for it.
        """
        return self.pack.actions[action_id]

    def order(self, moment: str) -> OrderWords:
        """The words for a moment that a standing order waits for.

        Raises:
            KeyError: The package has none for it.
        """
        return self.pack.orders[moment]

    def reason(self, reason_id: str) -> str:
        """Why something is not possible now, as ``engine_lines.illegal`` says it.

        Raises:
            KeyError: The package has no word for the reason.
        """
        return self.pack.reason_words[reason_id]

    def phrases(self, key: str) -> list[str]:
        """Return a registered phrase list, such as ``meta.quit``."""
        return list(self._phrases[key])

    def is_phrase(self, line: str, key: str) -> bool:
        """True when a whole line is one of a phrase list's phrases, punctuation aside.

        Args:
            line: The spoken or typed line.
            key: A key in ``PHRASE_KEYS``.

        Returns:
            Whether the normalized line equals a normalized phrase.
        """
        said = normalize_phrase(line)
        return any(said == normalize_phrase(phrase) for phrase in self._phrases[key])

    def asks_menu(self, line: str) -> bool:
        """Whether a question holds the question for the menu among other words.

        One part of the line, from one punctuation mark to the next, must be a
        phrase for the menu (``meta.menu``), alone or followed by a word for
        where or when (``meta.menu_after``) and whatever comes after it.
        """
        if "?" not in line:
            return False
        asked = [normalize_phrase(phrase) for phrase in self._phrases["meta.menu"]]
        after = [normalize_phrase(phrase) for phrase in self._phrases["meta.menu_after"]]
        for part in map(normalize_phrase, re.split(r"[.,;:!?\u2026]", line)):
            if part in asked or any(f"{part} ".startswith(f"{phrase} {word} ")
                                    for phrase in asked for word in after):
                return True
        return False

    def number(self, value: int) -> str:
        """A number as a word."""
        return self.pack.numbers[value]

    def face(self, line: str) -> int | None:
        """The number a player says that a die shows, or None.

        A face cannot be taken back once the outcome has been heard, so a line
        gives one only when it says one number and every other word in it is
        known to stand beside a number (``dice.beside``) or is a yes word.
        """
        dice = self.pack.dice
        if dice is None:
            return None
        words = normalize_phrase(line).split()
        said = number_words(self.pack)
        beside = {normalize_phrase(word) for word in (*dice.beside, *self.pack.yes_words)}
        found: set[int] = set()
        for word in words:
            if word.isdecimal():
                found.add(int(word) if len(word) < 4 else 0)  # no die has that many sides
            elif word in said:
                found.add(said[word])
            elif word not in beside:
                return None
        if len(found) != 1 or (line.rstrip().endswith("?") and len(words) > 1):
            return None
        return found.pop()

    def is_no(self, answer: str) -> bool:
        """True when an answer holds a no word, a no phrase or a negation anywhere.

        Args:
            answer: The spoken or typed answer, e.g. ``"Absolut inte."``.

        Returns:
            Whether any of the package's ``no_words`` or ``matcher.negations``
            occurs in the normalized answer as whole words.
        """
        padded = f" {normalize_phrase(answer)} "
        for word in [*self.pack.no_words, *self.pack.matcher.negations]:
            word = normalize_phrase(word)
            if word and f" {word} " in padded:
                return True
        return False

    def is_yes(self, answer: str) -> bool:
        """True when an answer starts with one of the package's yes words and refuses nothing.

        A yes word followed by a no word or a negation, as in ``"absolut
        inte"`` or ``"ok, no"``, is not a yes.

        Args:
            answer: The spoken or typed answer, e.g. ``"Yes, please."``.

        Returns:
            Whether the normalized answer is a yes word or begins with one
            followed by more words, none of which refuse.
        """
        if self.is_no(answer):
            return False
        said = normalize_phrase(answer)
        for word in self.pack.yes_words:
            word = normalize_phrase(word)
            if word and (said == word or said.startswith(word + " ")):
                return True
        return False


def load_override_file(path: Path, file: str) -> tuple[SourceDoc, LangOverrideFile]:
    """Load and validate a game's ``lang/<locale>.yaml``.

    Args:
        path: The file on disk.
        file: The name to report in issues.

    Returns:
        The loaded document and the validated overrides.

    Raises:
        PackageError: The file is not valid.
    """
    doc = load_yaml_file(path, file)
    return doc, validate_doc(doc, LangOverrideFile)


@cache
def _load_pack(locale: str, root: Path) -> LangPackFile:
    pack_dir = root / locale
    if not (pack_dir / "lang.yaml").is_file():
        raise PackageError([PackageIssue(
            code="err.missing_lang_pack", file=f"{locale}/lang.yaml",
            message=f"there is no engine language package for {locale}.",
        )])
    return validate_lang_pack(pack_dir)


def with_floor_stems(pack: LangPackFile, stems: Sequence[str]) -> LangPackFile:
    """Add a game's stems to a language package's safety floor.

    The package's own stems stay, in their order, and the game's follow; a
    stem already on the floor is not added twice. Nothing is ever removed.

    Args:
        pack: The language package; it is not changed.
        stems: The stems the game adds.

    Returns:
        A copy of the package with the longer floor.
    """
    floor = list(pack.guards.safety_floor_stems)
    floor += [stem for stem in dict.fromkeys(stems) if stem not in floor]
    guards = pack.guards.model_copy(update={"safety_floor_stems": floor})
    return pack.model_copy(update={"guards": guards}, deep=True)


def load_lang(
    locale: str = DEFAULT_LOCALE,
    overrides: Mapping[str, str] | None = None,
    root: Path | None = None,
    override_doc: SourceDoc | None = None,
    floor_stems: Sequence[str] = (),
) -> Lang:
    """Load the engine's language package for a locale, with a game's overrides.

    Args:
        locale: The language, such as ``sv-SE``.
        overrides: Text per dotted key, from a game's ``lang/<locale>.yaml``
            or a scenario's ``lang_override``.
        root: The folder of language packages; ``LANG_ROOT`` by default.
        override_doc: The file the overrides were loaded from, for lines.
        floor_stems: Stems a game adds to the safety floor, from its
            ``lang/<locale>.yaml``; the package's own stems always stay.

    Returns:
        The language as the engine uses it. Its package is its own copy:
        the file is read and checked once per locale, and a change made
        through one engine never reaches another.

    Raises:
        PackageError: The package is missing or invalid, or an override is.
    """
    pack = _load_pack(locale, root or LANG_ROOT)
    if overrides:
        file = override_doc.file if override_doc is not None else "lang_override"
        merged, issues = override_issues(pack, overrides, override_doc, file)
        if merged is None:
            raise PackageError(issues)
        pack = merged
    return Lang(with_floor_stems(pack, floor_stems))


def with_rule_words(lang: Lang, rules: GameRulesFile | None) -> Lang:
    """A language with the words a game gives its own actions, conditions and orders.

    Args:
        lang: The game's language.
        rules: The game's ``rules.yaml``, if it has one.

    Returns:
        The language. What the game does not say of an action, a condition or
        an order is as the language has it, and the verbs it gives an action
        come beside the language's.
    """
    if rules is None:
        return lang
    actions = {}
    for name, action in rules.actions.items():
        there = lang.pack.actions.get(name)
        if there is None and action.label is None:
            continue  # reported where the file is checked
        words = there.model_dump() if there is not None else {}
        words |= {key: said for key in (
            "label", "examples", "narration", "instead_of", "when_said", "ordered")
            if (said := getattr(action, key))}
        words["verbs"] = list(dict.fromkeys(
            [*(words.get("verbs") or ()), *(action.verbs or ())])) or None
        actions[name] = RuleActionWords.model_validate(words)
    conditions = {name: one.word for name, one in rules.conditions.items() if one.word is not None}
    orders = {name: one.words for name, one in (rules.orders or {}).items()
              if one.words is not None}
    return Lang(lang.pack.model_copy(update={
        "actions": {**lang.pack.actions, **actions},
        "conditions": {**lang.pack.conditions, **conditions},
        "orders": {**lang.pack.orders, **orders}}))


def fact_slots() -> dict[str, frozenset[str]]:
    """What the rules can decide of someone in an encounter, by key, with the slots it is said with."""
    return {key.removeprefix("prompt.encounter."): slots for key, slots in REGISTRY.items()
            if key.startswith("prompt.encounter.") and "name" in slots
            and key.replace("prompt.encounter.", "announcer.") in REGISTRY}


def slot_issues(text: str, slots: Collection[str]) -> list[str]:
    """What is wrong with the holes in an action's words.

    Args:
        text: The label, an example or the narration.
        slots: The names of the action's slots, the only ones it may say.

    Returns:
        One message per hole that is no slot, or one for a stray ``{{`` or
        a hole that asks more of a slot than its words.
    """
    try:
        used = template_slots(text)
    except ValueError as exc:
        return [f"'{text}': {exc}"]
    known = ", ".join(sorted(slots)) or "none"
    wrong = [f"'{text}' has no slot '{name}'; its slots are: {known}"
             for name in sorted(used - set(slots))]
    return wrong or [f"'{text}': {fault}" for fault in _unsayable(text, slots)]


def _unsayable(text: str, slots: Collection[str]) -> list[str]:
    """Why a text cannot be said when its slots are names and, in ``_NUMBERS``, whole numbers."""
    try:
        render(text, {slot: 1 if slot in _NUMBERS else "x" for slot in slots})
    except ExprError as exc:
        return [exc.render().rstrip(".")]
    return []


def announcer_issues(lines: Mapping[str, str], key: str, slots: Collection[str]) -> list[str]:
    """What is wrong with a line somebody has the announcer say.

    Args:
        lines: The announcer's lines in the language package, by key.
        key: The line.
        slots: The names of the slots it is given.

    Returns:
        One message when there is no such line, or one per hole that asks for
        a slot it is not given.
    """
    if key not in lines:
        return [f"there is no line announcer.{key} in the language package"]
    return [f"announcer.{key}: {message}" for message in slot_issues(lines[key], slots)]


def number_words(pack: LangPackFile) -> dict[str, int]:
    """The number each word stands for: those in ``numbers`` and those in ``dice.also``."""
    also = pack.dice.also if pack.dice is not None else {}
    return {normalize_phrase(word): value
            for value in {*pack.numbers, *also}
            for word in (*([pack.numbers[value]] if value in pack.numbers else ()),
                         *also.get(value, ()))}


def dice_issues(lang: Lang, ruleset: Ruleset) -> list[str]:
    """The words a language package lacks for a game whose players roll the ruleset's die."""
    die, dice = ruleset.checks.die, lang.pack.dice
    needs = "which announcer.physical_dice needs"
    if dice is None or die not in dice.names:
        return [f"the language package {lang.locale} has no word for dice.names.{die}, {needs}"]
    lacks = next((face for face in range(1, die + 1) if face not in lang.pack.numbers), None)
    return [] if lacks is None else [(
        f"the language package {lang.locale} has no word for numbers.{lacks}, {needs}: "
        f"every face from 1 to {die}")]


def ruleset_word_keys(ruleset: Ruleset) -> list[str]:
    """The keys of the words a language package needs for a ruleset.

    Args:
        ruleset: The ruleset.

    Returns:
        One key per ability, per tier (for the prompt and the text runner)
        and per odds band.
    """
    keys = [f"prompt.abilities.{ability}" for ability in ruleset.abilities]
    for tier in ruleset.tier_ids:
        keys += [f"prompt.tiers.{tier}", f"engine_lines.{PLAY_TIER}{tier}"]
    keys += [f"odds_bands.{band}" for band in ruleset.band_ids]
    return keys


def ruleset_word_issues(lang: Lang, ruleset: Ruleset) -> list[str]:
    """The words a ruleset needs that a language package lacks or cannot render.

    Args:
        lang: The language package.
        ruleset: The ruleset, by itself or as a game changes it.

    Returns:
        One message per missing or broken word.
    """
    needs = f"the ruleset {ruleset.ref} needs" if ruleset.files.own is None \
        else "the game's own rules need"
    issues = []
    for key in ruleset_word_keys(ruleset):
        try:
            lang.ruleset_word(key)
        except KeyError:
            issues.append(f"the language package {lang.locale} has no word for {key}, which "
                          f"{needs}")
        except ExprError as exc:
            issues.append(f"{lang.locale}: {key}: {exc}")
    issues += [
        f"the language package {lang.locale} has no words for actions.{action}, which {needs}"
        for action in ruleset.actions if action not in lang.pack.actions
    ]
    issues += [
        f"{lang.locale}: actions.{action}: {message}"
        for action, spec in ruleset.actions.items()
        if (words := lang.pack.actions.get(action)) is not None
        for text in (words.label, words.narration, *words.examples)
        for message in slot_issues(text, spec.slots)
    ]
    issues += [
        f"{lang.locale}: actions.{action}: instead_of names {words.instead_of}, which is no "
        "action of the rules"
        for action in ruleset.actions
        if (words := lang.pack.actions.get(action)) is not None
        and words.instead_of is not None and words.instead_of not in ruleset.actions
    ]
    issues += [
        f"the language package {lang.locale} has no word for conditions.{condition}, which {needs}"
        for condition in ruleset.conditions if condition not in lang.pack.conditions
    ]
    issues += [
        f"the language package {lang.locale} has no word for rule_numbers.{name}, which {needs}"
        for name, number in ruleset.numbers.items()
        if number.name is None and name not in lang.pack.rule_numbers
    ]
    issues += _order_issues(lang, ruleset, needs)
    # The rules say these words of someone, so they stand as they are.
    issues += [
        f"{lang.locale}: conditions.{condition} cannot hold {{{{ }}}}: '{word}'"
        for condition in ruleset.conditions
        if "{{" in (word := lang.pack.conditions.get(condition, ""))
    ]
    lines = [*ruleset.announced(), *(
        (f"{ROLL_LINE}{kind}", ["name"])
        for kind, spec in ruleset.checks.kinds.items() if spec.versus == "dc")]
    issues += dict.fromkeys(
        f"{lang.locale}: {message}, which {needs}"
        for key, slots in lines for message in announcer_issues(lang.pack.announcer, key, slots))
    issues += [
        f"{message}, which {needs}"
        for message in reason_issues(lang, (
            reason for spec in ruleset.actions.values() for reason in spec.legal_when))
    ]
    return issues


def _order_issues(lang: Lang, ruleset: Ruleset, needs: str) -> list[str]:
    """The words that a ruleset's standing orders lack, or that have a hole of their own."""
    issues = []
    for moment, spec in ruleset.orders.items():
        words = lang.pack.orders.get(moment)
        if words is None:
            issues.append(f"the language package {lang.locale} has no words for orders.{moment}, "
                          f"which {needs}")
        else:
            issues += [f"{lang.locale}: orders.{moment}.{key}: {message}"
                       for key, text, slots in words.texts() for message in slot_issues(text, slots)]
            issues += [f"{lang.locale}: orders.{moment}.{key} cannot hold {{{{ }}}}: '{text}'"
                       for key, text in (("anyone", words.anyone), ("hint", words.hint))
                       if "{{" in text]
        for name in ruleset.menus.get(spec.menu, ()):
            said = lang.pack.actions.get(name)
            if said is None or name not in ruleset.actions:
                continue  # reported as a missing action
            if said.ordered is None:
                issues.append(f"the language package {lang.locale} has no word for "
                              f"actions.{name}.ordered, which {needs}")
            else:
                issues += [
                    f"{lang.locale}: actions.{name}.ordered: {message}" for message in slot_issues(
                        said.ordered, set(ruleset.actions[name].slots) - {spec.whom})]
    return list(dict.fromkeys(issues))


def reason_issues(lang: Lang, reasons: Iterable[str]) -> list[str]:
    """The reasons of some ``legal_when`` that a language package has no plain words for."""
    words = lang.pack.reason_words
    return [
        f"the language package {lang.locale} has no word for reason_words.{reason}"
        if reason not in words else f"{lang.locale}: reason_words.{reason} cannot hold {{{{ }}}}"
        for reason in dict.fromkeys(reasons) if "{{" in words.get(reason, "{{")
    ]
