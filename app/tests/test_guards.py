"""The output guards: written narrator replies (``mock_reply``) that each guard must stop."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent, TurnResult
from galdr.pkg.compiler import compile_package
from galdr.pkg.lang import load_lang
from galdr.regi.composer import PromptClass, PromptSlot, compose_package, package_lang
from galdr.regi.guards import (
    GuardKind,
    GuardSpec,
    ReplyGuard,
    guard_sentences,
    number_tokens,
    package_guard_spec,
)
from galdr.runtime import text_runner
from galdr.runtime.journal import TurnJournal, read_journal
from galdr.services.mock_service import MockAIService
from galdr.utils.sentence_splitter import split_sentences

REPO = Path(__file__).resolve().parents[2]
FIXTURE_SHIP = REPO / "packages" / "games" / "fixture_ship"
SV_FALLBACK = "Förlåt, jag tappade tråden."
DIRECTION = "Spelarna står vid lastluckan på kajen i Visby medan stormen drar in från väster."


def _scenario(max_words: int = 60, **overrides) -> Scenario:
    """A Swedish format 1 scene: a quay with one action that opens the hatch."""
    data = {
        "id": "kaj",
        "title": "Kajen",
        "description": "En kaj med en lastlucka.",
        "language": "sv-SE",
        "start_node": "kajen",
        "nodes": {
            "kajen": {
                "id": "kajen",
                "title": "Kajen",
                "description": "d",
                "system_prompt": DIRECTION,
                "opening_text": "Kajen ligger öde.",
                "max_response_length": max_words,
                "actions": [{"id": "bryt_upp", "label": "Bryt upp luckan"}],
            },
        },
    }
    data.update(overrides)
    return Scenario.model_validate(data)


def _turn(
    replies: list[str], line: str = "Jag tittar mig omkring.", journal: Path | None = None,
    **overrides,
) -> tuple[TurnResult, list[str]]:
    """Say a line on the quay with written narrator replies; return the result and what was heard."""
    ai = MockAIService(replies=replies)
    engine = GaldrEngine(
        _scenario(**overrides), ai, ai, journal=TurnJournal(journal) if journal else None
    )
    state = engine.create_session(rng_seed=3)
    heard: list[str] = []

    async def sink(segment, stream: AsyncIterator[str] | None) -> None:
        if stream is None:
            heard.append(segment.text)
            return
        async for sentence in stream:
            heard.append(sentence)

    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say(line), sink))
    return result, heard


def _kinds(result: TurnResult) -> list[str]:
    return [event.kind for event in result.guard_events]


def test_a_sentence_with_numbers_is_left_out():
    result, heard = _turn(["Luckan är tung. Du slår 17 mot svårighet 12. Vinden tar i."])
    assert heard == ["Luckan är tung.", "Vinden tar i."]
    assert _kinds(result) == ["numbers"]


def test_an_english_sentence_is_left_out():
    english = "The heavy hatch swings open and the wind howls across the empty quay."
    result, heard = _turn([f"Det är kallt på kajen. {english}"])
    assert heard == ["Det är kallt på kajen."]
    assert _kinds(result) == ["language"]


@pytest.mark.parametrize("sentence", [
    "Därför måste lårarna vara tomma innan båten kommer.",
    "Någon annan får ligga ute vid kanten under tiden.",
    "Märta säger aldrig något innan alla sitter ner.",
])
def test_an_ordinary_swedish_sentence_is_swedish_without_its_smallest_words(sentence):
    result, heard = _turn([f"Luckan sitter fast. {sentence}"])
    assert heard == ["Luckan sitter fast.", sentence]
    assert result.guard_events == []


def test_the_languages_share_no_marker_word():
    swedish, english = (
        load_lang(locale).pack.guards.language_check.marker_words for locale in ("sv-SE", "en-GB"))
    assert not set(swedish) & set(english)


def test_a_short_sentence_is_not_judged_by_language():
    result, heard = _turn(["Luckan sitter fast. Måsarna skriker."])
    assert heard == ["Luckan sitter fast.", "Måsarna skriker."]
    assert result.guard_events == []


@pytest.mark.parametrize(("sentence", "stopped"), [
    ("I don't know, just open the hatch.", True),  # its "I" is a Swedish word too
    ("Are you there?", True),
    ("Open the hatch.", False),  # one word is not enough
    ("Hon nynnar på The Lord of the Rings.", False),
    ("Måsarna skriker över isen.", False),
])
def test_a_short_answer_in_english_is_told_by_the_english_words_in_it(sentence, stopped):
    result, heard = _turn([f"Luckan sitter fast. {sentence}"])
    assert _kinds(result) == (["language"] if stopped else [])
    assert heard == ["Luckan sitter fast.", *([] if stopped else [sentence])]


def test_no_foreign_word_is_a_word_of_the_language_it_is_foreign_to():
    for locale in ("sv-SE", "en-GB"):
        pack = load_lang(locale).pack
        own = {*pack.guards.language_check.marker_words, *pack.matcher.stopwords,
               *pack.matcher.small_words, *pack.matcher.asking_words}
        assert not own & set(pack.guards.language_check.foreign_words), locale


def test_words_in_a_row_from_the_direction_are_left_out():
    leak = "Spelarna står vid lastluckan på kajen i Visby medan stormen drar in."
    result, heard = _turn([f"{leak} Märta väntar."])
    assert heard == ["Märta väntar."]
    assert _kinds(result) == ["direction_overlap"]


def test_a_screen_line_the_direction_scripts_may_be_read_out():
    scenario = Scenario.model_validate(json.loads(
        (REPO / "app" / "scenarios" / "calloused_prologue.json").read_text(encoding="utf-8")
    ))
    reply = (
        "The screen holds steady. It reads: census discrepancy, 479/480 registered units. "
        "Startup authorization suspended."
    )
    ai = MockAIService(replies=[reply])
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=3)
    state.current_node_id = "terminal_query"
    heard: list[str] = []

    async def sink(segment, stream: AsyncIterator[str] | None) -> None:
        if stream is None:
            heard.append(segment.text)
            return
        async for sentence in stream:
            heard.append(sentence)

    result = asyncio.run(
        engine.process_turn(state.session_id, InputEvent.say("I read the screen."), sink)
    )
    assert heard == [
        "The screen holds steady.",
        "It reads: census discrepancy, 479/480 registered units.",
        "Startup authorization suspended.",
    ]
    assert result.guard_events == []


def test_the_fallback_line_is_said_only_when_the_guards_stop_the_whole_answer():
    result, heard = _turn(["Du slår 17. Märta ser upp. Du slår 3."])
    assert heard == ["Märta ser upp."]
    assert _kinds(result) == ["numbers", "numbers"]
    result, heard = _turn(["Du slår 17. Du slår 3."])
    assert heard == [SV_FALLBACK]
    assert _kinds(result) == ["numbers", "numbers"]


def test_the_word_cap_ends_the_answer_at_a_sentence_boundary():
    reply = "Vinden viner hårt. Märta ser upp mot masten och svär lågt. Allt är tyst."
    result, heard = _turn([reply], max_words=8)
    assert heard == ["Vinden viner hårt."]
    assert _kinds(result) == ["word_cap"]


def test_the_last_sentence_may_go_a_quarter_over_the_word_cap():
    reply = "Vinden viner hårt. Märta ser upp mot masten och svär lågt. Tyst."
    result, heard = _turn([reply], max_words=9)
    assert heard == ["Vinden viner hårt.", "Märta ser upp mot masten och svär lågt."]
    assert _kinds(result) == ["word_cap"]


@pytest.mark.parametrize(("sentence", "stopped"), [
    ("Jag skriver inte under fler.", True),
    ("Pia säger att de jag har skrivit är falska allihop.", True),
    ("Hon skriver inte under något mer.", False),
    ("Falska allihop.", False),
])
def test_a_sentence_that_has_been_said_in_the_turn_is_not_said_again(sentence, stopped):
    said = ["Då säger vi så. Jag skriver inte under fler.", "De jag har skrivit är falska allihop."]
    guard = ReplyGuard(load_lang("sv-SE"), GuardSpec(max_words=60, said=said))
    assert guard.check(sentence) == (GuardKind.REPEATED if stopped else None)


def test_a_first_sentence_over_the_cap_is_replaced_by_the_fallback_line():
    result, heard = _turn(["Märta ser upp mot masten och svär lågt över stormen."], max_words=4)
    assert heard == [SV_FALLBACK]
    assert _kinds(result) == ["word_cap"]


def test_an_unmatched_line_whose_reply_claims_an_outcome_is_journalled(tmp_path):
    journal = tmp_path / "guards.jsonl"
    result, heard = _turn(
        ["Luckan glider upp. Märta ser förvånad ut."],
        line="Jag hackar låset via radion", journal=journal,
    )
    assert result.resolution is not None and result.resolution.action is None
    assert heard == ["Märta ser förvånad ut."]
    records = read_journal(journal)
    assert [e.kind for e in records[-1].guard_events] == ["unresolved_outcome"]
    assert records[-1].guard_events[0].sentence == "Luckan glider upp."


def test_a_resolved_action_may_tell_its_outcome():
    result, heard = _turn(["Luckan glider upp."], line="bryt_upp")
    assert result.resolution is not None and result.resolution.action is not None
    assert heard == ["Luckan glider upp."]
    assert result.guard_events == []


def test_an_inflected_label_noun_still_counts():
    spec = GuardSpec(max_words=60, action_labels=["Bryt upp luckorna"], unresolved=True)
    guard = ReplyGuard(load_lang("sv-SE"), spec)
    assert guard.check("Luckan glider upp.") is GuardKind.UNRESOLVED_OUTCOME


def test_a_forbidden_word_in_a_written_opening_does_not_replace_the_opening():
    opening = "Självmordet på kajen 1923 är glömt. The quay is empty and the wind is cold here."
    ai = MockAIService()
    scenario = _scenario()
    scenario.nodes["kajen"].opening_text = opening
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=3)
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    assert [s.text for s in result.segments] == [opening]
    assert result.guard_events == []


async def _guarded(package, scene_ref: str, reply: str, unresolved: bool = False):
    """Stream a written reply through the guards of a package scene."""
    lang = package_lang(package)
    turn = [PromptSlot(name="player", prompt_class=PromptClass.TURN, text="Kestrel: Varför?")]
    prefix = compose_package(package, scene_ref, turn).prefix
    guard = ReplyGuard(lang, package_guard_spec(package, scene_ref, [prefix], unresolved))
    ai = MockAIService(replies=[reply])
    events: list[tuple[GuardKind, str]] = []
    async def text() -> AsyncIterator[str]:
        async for item in ai.generate_text_stream([]):
            if isinstance(item, str):
                yield item

    sentences = split_sentences(text(), lang.pack.sentence_split.abbreviations)
    stream = guard_sentences(
        sentences, guard, lang.text("engine_lines.fallback"),
        lambda kind, sentence: events.append((kind, sentence)),
    )
    return [s async for s in stream], events


def test_an_overlap_with_never_reveal_is_left_out():
    package = compile_package(FIXTURE_SHIP)
    secret = package.cast.members["styrman"].never_reveal[0]
    assert secret.startswith("Märta sålde själv tre lårar")
    reply = "Märta tittar bort. Hon sa att Märta sålde själv tre lårar av lasten. Vinden friskar i."
    heard, events = asyncio.run(_guarded(package, "kvall1/kajen", reply))
    assert heard == ["Märta tittar bort.", "Vinden friskar i."]
    assert [kind for kind, _ in events] == [GuardKind.NEVER_REVEAL]
    assert not any("lårar" in sentence for sentence in heard)


@pytest.mark.parametrize(("reply", "kind"), [
    ("Märta räknar 3 lårar.", GuardKind.NUMBERS),
    ("The hatch swings open and the wind howls across the empty quay.", GuardKind.LANGUAGE),
])
def test_a_package_scene_replaces_numbers_and_english(reply, kind):
    package = compile_package(FIXTURE_SHIP)
    heard, events = asyncio.run(_guarded(package, "kvall1/kajen", reply))
    assert heard == [SV_FALLBACK]
    assert [k for k, _ in events] == [kind]


def test_a_package_scene_stops_an_outcome_after_unresolved_input():
    package = compile_package(FIXTURE_SHIP)
    scene = package.scenes["kvall1/kajen"]
    label = scene.actions[0].label
    noun = label.split()[-1].capitalize()
    heard, events = asyncio.run(
        _guarded(package, "kvall1/kajen", f"{noun} glider upp.", unresolved=True)
    )
    assert heard == [SV_FALLBACK], label
    assert [k for k, _ in events] == [GuardKind.UNRESOLVED_OUTCOME]


def test_the_package_spec_reads_never_reveal_numbers_aloud_and_the_word_cap():
    package = compile_package(FIXTURE_SHIP)
    spec = package_guard_spec(package, "kvall1/kajen", ["prefix"])
    assert spec.never_reveal == package.cast.members["styrman"].never_reveal
    assert spec.numbers_aloud is package.game.turn_policy.numbers_aloud
    scene = package.scenes["kvall1/kajen"]
    assert spec.max_words == (scene.max_words or package.game.limits.max_words)


def test_numbers_pass_when_the_game_lets_the_narrator_say_them():
    guard = ReplyGuard(load_lang("sv-SE"), GuardSpec(max_words=60, numbers_aloud=True))
    assert guard.check("Du har 12 kronor kvar.") is None


def test_no_generated_sentence_reaches_text_mode_without_the_guards(tmp_path):
    path = tmp_path / "kaj.json"
    path.write_text(json.dumps(_scenario().model_dump(mode="json")), encoding="utf-8")
    pending = ["Jag tittar mig omkring."]

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    out = io.StringIO()
    replies = ["Måsarna skriker. Du slår 17 mot 12. The hatch swings open and the wind howls hard."]
    asyncio.run(text_runner.play(path, read, out, seed=3, mock_replies=replies))
    text = out.getvalue()
    assert "Måsarna skriker." in text and SV_FALLBACK not in text
    assert "17" not in text and "hatch" not in text


def test_a_number_the_author_wrote_may_be_said_as_written():
    direction = "Ni är besättningen på bogseraren 418/1, och skrovet heter 11."
    result, heard = _turn(
        ["Bogseraren 418/1 ligger stilla. Skrov 11 glimmar. Du slår 17."],
        nodes={"kajen": {
            "id": "kajen", "title": "Kajen", "description": "d", "system_prompt": direction,
            "actions": [{"id": "bryt_upp", "label": "Bryt upp luckan"}],
        }},
    )
    assert heard == ["Bogseraren 418/1 ligger stilla.", "Skrov 11 glimmar."]
    assert _kinds(result) == ["numbers"]


def test_a_number_written_differently_is_still_stopped():
    guard = ReplyGuard(
        load_lang("sv-SE"), GuardSpec(max_words=60, allowed_numbers=["418/1"]),
    )
    assert guard.check("Bogseraren 418/1 väntar.") is None
    assert guard.check("Fyrahundra och 418 väntar.") is GuardKind.NUMBERS


def test_a_mechanic_value_in_the_direction_does_not_let_its_number_through():
    direction = "- Stand alone (lo_trust = 0): Lo keeps away. Trust >= 2 opens the door."
    assert number_tokens([direction]) == []
    guard = ReplyGuard(
        load_lang("en-GB"), GuardSpec(max_words=60, allowed_numbers=number_tokens([direction])),
    )
    assert guard.check("Lo has 0 reasons to stay.") is GuardKind.NUMBERS
    assert number_tokens(["Ni är besättningen på bogseraren 418/1."]) == ["418/1"]
