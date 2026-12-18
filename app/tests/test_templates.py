"""Templates and dice strings: plan step 5.2 (gap 3 and decision 34)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent, TurnResult
from galdr.expr import (
    Actor,
    Choice,
    Decl,
    Declarations,
    ExprError,
    MappingWorld,
    Scope,
    Sink,
    TemplateWords,
    Word,
    check_template,
    parse_dice,
    parse_template,
    render,
    render_line,
    render_slots,
)
from galdr.expr.typecheck import INT, TEXT, enum_of, id_of, list_of
from galdr.guardrails.filter import ContentFilter
from galdr.pkg.lang import REGISTRY, load_lang, template_slots
from galdr.runtime.journal import TurnJournal, read_journal, record_turn
from galdr.services.mock_service import MockAIService

CALLOUSED = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
HP_BAND = enum_of(("unhurt", "hurt", "down"), "actor.hp_band")
WORDS = TemplateWords(
    sep=", ", and_="och", or_="eller",
    enum_words={"hp_band": {"unhurt": "oskadd", "hurt": "skadad", "down": "nere"}},
)


def _scope() -> Scope:
    decls = Declarations(
        variables={
            "flag.guide": Decl(type=id_of("actor")),
            "flag.door": Decl(type=enum_of(("open", "shut"), "flag.door")),
            "flag.band": Decl(type=HP_BAND),
            "flag.oath": Decl(type=TEXT, player_text=True),
            "flag.done": Decl(type=enum_of(("yes",), "flag.done")),
            "counter.trust": Decl(type=INT),
            "scene.round": Decl(type=list_of(id_of("actor"))),
            "scene.ok": Decl(type=INT),
        },
        fields={"actor": {"name": Decl(type=TEXT)}},
    )
    return Scope(decls, frozenset({"flag", "counter", "scene"}))


WORLD = MappingWorld(
    values={
        "flag.guide": "ines", "flag.door": "open", "flag.band": "hurt", "flag.oath": "",
        "flag.done": "yes", "counter.trust": 2, "scene.round": ("ines", "pia", "bo"),
        "scene.ok": 1,
    },
    fields={
        ("actor", "ines"): {"name": "Ines"},
        ("actor", "pia"): {"name": "Pia"},
        ("actor", "bo"): {"name": "Bo"},
    },
)


def _render(text: str, world: MappingWorld = WORLD) -> str:
    return render(check_template(text, _scope(), Sink.SPOKEN, WORDS), world, WORDS)


# Dice strings


@pytest.mark.parametrize(
    ("text", "count", "sides", "keep", "kept"),
    [("2d20kh1", 2, 20, "high", 1), ("2d20kl1", 2, 20, "low", 1), ("1d4", 1, 4, "all", 1),
     ("2d8", 2, 8, "all", 2), ("4d6kh3", 4, 6, "high", 3)],
)
def test_dice_strings_parse(text, count, sides, keep, kept):
    dice = parse_dice(text)
    assert (dice.count, dice.sides, dice.keep, dice.kept) == (count, sides, keep, kept)
    assert str(dice) == text


@pytest.mark.parametrize(
    ("text", "column"),
    [("", 1), ("d20", 1), ("2D20", 2), ("2d", 3), ("2d20kh", 7), ("2d20kh2", 7),
     ("2d20 kh1", 5), ("2d20+3", 5), ("2d20kx1", 5), ("02d6", 1), ("2d1", 3), ("101d6", 1),
     ("2d20kh1x", 8)],
)
def test_a_broken_dice_string_is_refused_with_its_position(text, column):
    with pytest.raises(ExprError) as excinfo:
        parse_dice(text)
    assert excinfo.value.code == "expr.dice"
    assert excinfo.value.column == column


def test_a_dice_string_keeps_the_dice_it_names():
    assert parse_dice("2d20kh1").total([3, 17]) == 17
    assert parse_dice("2d20kl1").total([3, 17]) == 3
    assert parse_dice("4d6kh3").total([1, 6, 4, 5]) == 15
    assert parse_dice("2d8").total([2, 7]) == 9
    with pytest.raises(ExprError):
        parse_dice("2d6").total([7, 1])
    with pytest.raises(ExprError):
        parse_dice("2d6").total([1])


# Templates


def test_a_template_splits_into_text_and_holes():
    parts = parse_template("Hej {{ flag.guide }}, {{counter.trust}}.")
    assert [p if isinstance(p, str) else (p.start, p.end, p.source) for p in parts] == [
        "Hej ", (4, 20, " flag.guide "), ", ", (22, 39, "counter.trust"), ".",
    ]


def test_an_actor_is_said_as_its_name_a_list_with_list_join_an_enum_with_enum_words():
    assert _render("{{ flag.guide }} leder.") == "Ines leder."
    assert _render("Ordningen: {{ scene.round }}.") == "Ordningen: Ines, Pia och Bo."
    assert _render("Bo är {{ flag.band }}.") == "Bo är skadad."
    assert _render("Tillit {{ counter.trust }}.") == "Tillit 2."
    assert _render("{{ if flag.door == 'open' then 'Öppen' else 'Stängd' }}.") == "Öppen."


def test_a_list_of_two_one_or_none_is_said_as_such():
    for items, said in [(("ines", "pia"), "Ines och Pia"), (("ines",), "Ines"), ((), "")]:
        world = MappingWorld(values={**WORLD.values, "scene.round": items}, fields=WORLD.fields)
        assert _render("{{ scene.round }}", world) == said


def test_an_empty_template_line_gives_no_segment():
    scope = _scope()
    for text in ["", "   ", "{{ if counter.trust > 5 then 'Tack.' else '' }}"]:
        line = render_line(check_template(text, scope, Sink.SPOKEN, WORDS), WORLD, WORDS)
        assert line.text is None
    line = render_line(check_template("Hej.", scope, Sink.SPOKEN, WORDS), WORLD, WORDS)
    assert line.text == "Hej."


@pytest.mark.parametrize(
    ("text", "column", "message"),
    [("Klar: {{ counter.trust > 1 }}", 10, "true or false cannot be said"),
     ("Dörren {{ flag.door }}.", 11, "no word for open, shut"),
     ("{{ flag.nope }}", 9, "flag.nope"),
     ("Hej {{ flag.guide", 5, "'{{' without '}}'")],
)
def test_a_value_that_cannot_be_said_is_refused_where_it_stands(text, column, message):
    with pytest.raises(ExprError) as excinfo:
        check_template(text, _scope(), Sink.SPOKEN, WORDS)
    assert excinfo.value.column == column
    assert message in excinfo.value.message


def test_an_id_without_a_name_cannot_be_said():
    decls = Declarations(variables={"flag.room": Decl(type=id_of("zone"))})
    with pytest.raises(ExprError, match="has no name"):
        check_template("{{ flag.room }}", Scope(decls, frozenset({"flag"})))


def test_an_enum_word_is_found_by_the_enums_last_part():
    words = TemplateWords(enum_words={"door": {"open": "ajar", "shut": "closed"}})
    template = check_template("{{ flag.door }}", _scope(), Sink.SPOKEN, words)
    assert render(template, WORLD, words) == "ajar"


# Player text: the safety floor and the fallback


def _oath_world(oath: str) -> MappingWorld:
    return MappingWorld(values={**WORLD.values, "flag.oath": oath}, fields=WORLD.fields)


def _oath_line(oath: str, guard: ContentFilter):
    scope = _scope()
    template = check_template("Ni lovade: {{ flag.oath }}.", scope, Sink.SPOKEN, WORDS)
    fallback = check_template("Ni lovade något, {{ flag.guide }}.", scope, Sink.SPOKEN, WORDS)
    assert template.player_text and not fallback.player_text
    return render_line(template, _oath_world(oath), WORDS, guard=guard, fallback=fallback)


def test_player_text_that_passes_the_guards_is_said():
    line = _oath_line("att hålla vakt", ContentFilter(["rape"], []))
    assert (line.text, line.breach) == ("Ni lovade: att hålla vakt.", None)
    assert line.guard_event("vow") is None


def test_player_text_that_breaks_the_floor_gives_the_fallback_and_a_journal_line(tmp_path):
    line = _oath_line("rape the guard", ContentFilter(["rape"], []))
    assert line.text == "Ni lovade något, Ines."
    assert (line.breach, line.breached) == ("safety_floor", "Ni lovade: rape the guard.")
    event = line.guard_event("vow")
    assert event is not None

    ai = MockAIService()
    engine = GaldrEngine(Scenario.load_from_file(CALLOUSED), ai, ai)
    state = engine.create_session(rng_seed=3)
    result = TurnResult(session_id=state.session_id, event=InputEvent.say("rape the guard"),
                        node_id="vow", guard_events=[event])
    journal = TurnJournal(tmp_path / "journal.jsonl")
    asyncio.run(journal.append(record_turn(result, state, "vow")))
    [record] = read_journal(tmp_path / "journal.jsonl")
    assert [(e.kind, e.node_id, e.sentence) for e in record.guard_events] == [
        ("safety_floor", "vow", "Ni lovade: rape the guard."),
    ]


def test_player_text_on_a_forbidden_topic_gives_the_fallback():
    guard = ContentFilter([], ["the captain's past"], load_lang("en-GB").pack.matcher)
    line = _oath_line("to keep watch", guard)
    assert line.breach is None
    line = _oath_line("to tell of the captain's past", guard)
    assert (line.text, line.breach) == ("Ni lovade något, Ines.", "forbidden_topic")


def test_a_line_with_player_text_needs_a_guard_and_a_fallback():
    template = check_template("{{ flag.oath }}", _scope(), Sink.SPOKEN, WORDS)
    with pytest.raises(ValueError, match="guard and a fallback"):
        render_line(template, _oath_world("x"), WORDS)


def test_a_model_sink_refuses_player_text_in_a_template():
    with pytest.raises(ExprError) as excinfo:
        check_template("Säg {{ flag.oath }}.", _scope(), Sink.MODEL)
    assert excinfo.value.code == "expr.player_text"
    assert excinfo.value.column == 8


# Language package templates


def test_language_package_values_are_said_by_their_kind():
    words = TemplateWords(sep=", ", and_="och", or_="eller", enum_words=WORDS.enum_words)
    assert render_slots("{{ slot.who }}", {"who": Actor("ines", "Ines")}, words) == "Ines"
    assert render_slots("{{ slot.order }}", {"order": ["a", "b", "c"]}, words) == "a, b och c"
    assert render_slots("Menar du {{ slot.options }}?", {"options": Choice(("A", "B"))},
                        words) == "Menar du A eller B?"
    assert render_slots("{{ slot.band }}", {"band": Word("hp_band", "down")}, words) == "nere"
    assert render_slots("{{ slot.n }} st", {"n": 3}, words) == "3 st"
    with pytest.raises(KeyError):
        render_slots("{{ slot.n }}", {}, words)


def test_a_language_package_template_reads_only_slots():
    assert template_slots("{{ slot.a }} {{ if slot.b > 1 then slot.c else '' }}") == {"a", "b", "c"}
    with pytest.raises(ValueError, match="slot.<name>"):
        template_slots("{{ flag.x }}")
    with pytest.raises(ValueError, match="without"):
        template_slots("{{ slot.a")


@pytest.mark.parametrize("tag", ["en-GB", "sv-SE"])
def test_every_language_package_template_renders_through_the_template_engine(tag):
    lang = load_lang(tag)
    rendered = 0
    for key, slots in REGISTRY.items():
        try:
            text = lang.text(key, **{name: f"<{name}>" for name in slots})
        except KeyError:
            continue  # a list key, read through phrases
        for name in template_slots(lang._texts[key]):
            assert f"<{name}>" in text
        assert "{{" not in text
        rendered += 1
    assert rendered > 50


def test_a_language_package_joins_a_list_slot_with_its_own_words():
    sv = load_lang("sv-SE")
    en = load_lang("en-GB")
    assert sv.words.and_ == "och"
    assert en.words.and_ == "and"
    assert sv.text("engine_lines.resume", name=Actor("ines", "Ines")) == sv.text(
        "engine_lines.resume", name="Ines"
    )
