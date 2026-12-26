"""Speaker tags in a generated answer and cast members outside `present` (gap 8, decision 35)."""

import asyncio
import io
import shutil
from pathlib import Path

import pytest
from galdr.core.turn import InputEvent, SegmentKind
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.pkg.loader import PackageError
from galdr.regi.guards import GuardKind, GuardSpec, ReplyGuard
from galdr.regi.tagstream import Piece, TagStream, from_first_tag
from galdr.runtime import text_runner

from tests.small_game import CAST as MEMBERS
from tests.small_game import Table, package, spoken

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
torga: {name: Torga, voice: torga}
ileja: {name: Ileja, voice: narrator}
"""

VOICES = """\
schema: galdr/voices@2
voices:
  narrator:
    bind:
      mock: {voice: narrator}
  torga:
    min_delay_ms: 300
    bind:
      mock: {voice: torga}
"""


def _scene(present: str, actions: str = "") -> str:
    return (f"schema: galdr/scene@2\nid: start\ntitle: Kajen\npresent: {present}\n"
            "direction: En kaj i dimma.\n" + actions)


def _package(tmp_path: Path, scene: str, cast: str = CAST) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "cast.yaml").write_text(cast, encoding="utf-8")
    (target / "voices.yaml").write_text(VOICES, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(scene, encoding="utf-8")
    return target


def _play(target: Path, lines: list[str], replies: list[str]):
    pending = list(lines)

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    out = io.StringIO()
    result = asyncio.run(text_runner.play(target, read, out, seed=1, mock_replies=replies))
    return out.getvalue(), result


def test_a_tag_split_between_pieces_is_read():
    tags = TagStream(present=["narrator", "torga"], cast=["narrator", "torga"])
    pieces = tags.feed("Dimman tätnar. [to") + tags.feed("rga] Ni kom sent.") + tags.flush()
    assert pieces == [Piece("narrator", "Dimman tätnar. "), Piece("torga", " Ni kom sent.")]


def test_untagged_text_and_an_unknown_tag_go_to_the_first_present_without_the_narrator():
    tags = TagStream(present=["torga", "ileja"], cast=["narrator", "torga", "ileja"])
    pieces = tags.feed("Hon ler. [ileja] Ja. [vakten] Nej.") + tags.flush()
    assert [(p.member, p.text.strip()) for p in pieces] == [
        ("torga", "Hon ler."), ("ileja", "Ja."), ("torga", "Nej."),
    ]


def test_a_tag_for_a_member_who_is_not_present_is_not_said():
    tags = TagStream(present=["torga"], cast=["narrator", "torga", "ileja"])
    pieces = tags.feed("[narrator] Mörkt. [ileja] Hemligt. [torga] Hej.") + tags.flush()
    assert [(p.member, p.tag) for p in pieces] == [(None, "narrator"), (None, "ileja"),
                                                   ("torga", "")]
    assert tags.breaches == ["narrator", "ileja"]


def test_an_answer_with_two_speakers_gives_two_segments_with_their_own_voices(tmp_path):
    target = _package(tmp_path, _scene("[narrator, torga]"))
    replies = ["Kajen ligger tyst.", "Dimman tätnar. [torga] Ni kom sent."]
    text, result = _play(target, ["hallå där"], replies)
    assert "Berättaren: Dimman tätnar." in text
    assert "Torga: Ni kom sent." in text
    speakers = [s.speaker for s in result.segments]
    assert speakers == ["Berättaren", "Torga"]


def test_a_tag_outside_present_is_journalled_as_a_direction_breach(tmp_path):
    target = _package(tmp_path, _scene("[torga]"))
    replies = ["Kajen ligger tyst.", "[narrator] Mörkt. [torga] Ni kom sent."]
    _, result = _play(target, ["hallå där"], replies)
    assert [s.speaker for s in result.segments] == ["Torga"]
    assert [e.kind for e in result.guard_events] == [GuardKind.OFF_STAGE]


def test_a_written_line_for_a_member_outside_present_has_that_members_voice(tmp_path):
    actions = ("actions:\n  - id: ropa\n    label: Ropa\n    examples: [ropa]\n"
               "    do: [{line: {cast: torga, text: Jag hör er.}}]\n")
    target = _package(tmp_path, _scene("[narrator]", actions))
    game = load_game(target)
    assert game.package is not None
    assert game.package.voice("start", "torga").character_name == "Torga"
    text, _ = _play(target, ["ropa"], ["Dimman tätnar."])
    assert "Torga: Jag hör er." in text


def test_two_present_members_whose_names_begin_with_the_same_word_stop_the_load(tmp_path):
    cast = CAST.replace("name: Ileja", "name: Torga Lind")
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path, _scene("[narrator, torga, ileja]"), cast))
    assert any("begins with 'torga'" in i.message for i in excinfo.value.issues)


def test_two_present_members_who_are_described_are_told_apart_by_the_whole_description(tmp_path):
    cast = CAST.replace("name: Ileja", "name: De som väntar").replace(
        "name: Torga", "name: De som fiskar")
    load_game(_package(tmp_path, _scene("[narrator, torga, ileja]"), cast))
    same = cast.replace("De som väntar", "De som fiskar")
    (tmp_path / "again").mkdir()
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path / "again", _scene("[narrator, torga, ileja]"), same))
    assert any("begins with 'de som fiskar'" in i.message for i in excinfo.value.issues)


KAJEN = "title: Kajen\npresent: [narrator, torga, ileja]\nopening: [{narrator: En kaj.}]\n"


def _told(tmp_path, reply: str) -> Table:
    table = Table(package(tmp_path, {"start": KAJEN}))
    table.ai.replies.append(reply)
    return table


def test_a_sink_that_fails_mid_segment_ends_the_answer(tmp_path):
    table = _told(tmp_path, "[torga] Ett två tre. Fyra fem sex. [narrator] Sju åtta nio.")
    heard: list[str] = []

    async def failing(segment, stream):
        assert stream is not None
        async for sentence in stream:
            heard.append(sentence)
            if len(heard) == 5:
                pytest.fail("the same sentence came again")
            raise RuntimeError("no sound")

    result = table.play(InputEvent.say("hej"), sink=failing)
    assert heard == ["Ett två tre."]
    assert spoken(result) == [("Torga", "Ett två tre.")]
    assert [e.text for e in table.state.dialog_history if e.speaker == "Torga"] == ["Ett två tre."]
    assert table.say("hej igen").segments  # the session goes on


@pytest.mark.parametrize("read", [0, 1])
def test_a_sink_that_stops_reading_ends_the_answer(tmp_path, read):
    table = _told(tmp_path, "[torga] Ett två tre. Fyra fem sex. [narrator] Sju åtta nio.")
    calls: list[str] = []

    async def short(segment, stream):
        calls.append(segment.speaker)
        if len(calls) == 5:
            pytest.fail("the same segment came again")
        for _ in range(read):
            await anext(stream)

    result = table.play(InputEvent.say("hej"), sink=short)
    assert calls == ["Torga"]
    assert spoken(result) == [("Torga", "Ett två tre.")] * read


@pytest.mark.parametrize(("chunks", "heard", "dropped"), [
    (["Jag kan inte ", "följa det här.\n\n[narr", "ator] Dimman tätnar.", " Allt är tyst."],
     "[narrator] Dimman tätnar. Allt är tyst.", ["Jag kan inte följa det här."]),
    (["[narrator] Dimman ", "tätnar. [torga] Hej."], "[narrator] Dimman tätnar. [torga] Hej.", []),
    (["Dimman tätnar. ", "[torga] Hej."], "Dimman tätnar. [torga] Hej.", []),
    (["Dimman ", "tätnar."], "Dimman tätnar.", []),
])
def test_words_about_the_task_before_the_narrators_tag_are_left_out(chunks, heard, dropped):
    async def answer():
        for chunk in chunks:
            yield chunk

    async def read() -> str:
        return "".join([text async for text in from_first_tag(answer(), "narrator", left.append)])

    left: list[str] = []
    assert asyncio.run(read()) == heard
    assert left == dropped


LOST = "Förlåt, jag tappade tråden."


def _answer(tmp_path, reply: str, **files):
    """What one answer said, and which guards spoke up."""
    table = Table(package(tmp_path, {"start": files.pop("scene", KAJEN)}, **files))
    table.ai.replies.append(reply)
    result = table.play(InputEvent.say("hej"))
    return spoken(result), [event.kind for event in result.guard_events]


def test_an_answer_said_only_by_someone_absent_gets_the_fallback_line(tmp_path):
    said, stops = _answer(tmp_path, "[olle] Jag är inte här.")
    assert said == [("Berättaren", LOST)]
    assert stops == [GuardKind.OFF_STAGE]


def test_an_answer_that_only_says_the_written_line_again_says_nothing(tmp_path):
    scene = KAJEN + ("actions: [{id: be, label: Be Torga om bröd, examples: [hej], do: "
                     "[{line: {cast: torga, text: Det finns inget bröd här.}}]}]\n")
    said, stops = _answer(tmp_path, "[torga] Det finns inget bröd här.", scene=scene)
    assert said == [("Torga", "Det finns inget bröd här.")]
    assert stops == [GuardKind.REPEATED]


def test_the_fallback_line_is_not_said_under_the_tag_in_force(tmp_path):
    said, stops = _answer(tmp_path, "[olle] Jag är inte här. Det är 417 steg dit.")
    assert said == [("Berättaren", LOST)]
    assert stops == [GuardKind.OFF_STAGE, GuardKind.NUMBERS]


def test_the_tag_of_a_stopped_sentence_holds_for_the_next(tmp_path):
    said, _ = _answer(tmp_path, "[torga] Det är 417 steg dit. Ni kom sent.")
    assert said == [("Torga", "Ni kom sent.")]


def test_a_tag_inside_a_secret_does_not_hide_it(tmp_path):
    secret = "Märta sålde själv tre lårar av lasten i Slite."
    cast = MEMBERS.replace("ileja: {name: Ileja,",
                           f'ileja: {{cover: Hon tiger., never_reveal: ["{secret}"], name: Ileja,')
    said, stops = _answer(
        tmp_path, "[torga] Märta sålde själv tre [narrator] lårar av lasten i Slite.", cast=cast)
    assert said == [("Berättaren", LOST)]
    assert stops == [GuardKind.NEVER_REVEAL]


def test_tags_do_not_count_towards_the_word_cap(tmp_path):
    said, stops = _answer(tmp_path, "Ett två [torga] tre fyra.", scene=KAJEN + "max_words: 4\n")
    assert said == [("Berättaren", "Ett två"), ("Torga", "tre fyra.")]
    assert stops == []


def test_the_marker_for_a_players_words_is_no_tag():
    guard = ReplyGuard(load_lang("sv-SE"),
                       GuardSpec(max_words=40, marker="[spelarens ord]", tags=True))
    assert guard.check("[torga] Du sa [spelarens ord].") == GuardKind.PLAYER_TEXT_MARKER


def test_the_wait_line_is_spoken_but_is_no_part_of_a_tagged_answer(tmp_path):
    table = _told(tmp_path, "[torga] Ni kom sent.")
    answer = table.ai.generate_text_stream

    async def late(*args, **kwargs):
        await asyncio.sleep(0.15)
        async for chunk in answer(*args, **kwargs):
            yield chunk

    table.ai.generate_text_stream = late
    table.engine.scenario.wait_line = "Ett ögonblick."
    table.engine.wait_after_seconds = 0.02
    heard: list[str] = []

    async def sink(segment, stream):
        assert stream is not None
        async for sentence in stream:
            heard.append(sentence)

    result = table.play(InputEvent.say("hej"), sink=sink)
    assert heard == ["Ett ögonblick.", "Ni kom sent."]
    assert [(s.kind, s.speaker, s.text) for s in result.segments] == [
        (SegmentKind.WAIT, "Berättaren", "Ett ögonblick."),
        (SegmentKind.NARRATION, "Torga", "Ni kom sent."),
    ]
    assert "Ett ögonblick." not in [entry.text for entry in table.state.dialog_history]
    repeat = table.say("repetera")
    assert [s.text for s in repeat.segments].count("Ett ögonblick.") == 1
