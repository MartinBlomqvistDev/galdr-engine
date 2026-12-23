"""A button for each player: the roll call, a press that opens the microphone or cuts the speech."""

from __future__ import annotations

import asyncio
import io
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core import saves
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.runtime.buttons import Buttons
from galdr.runtime.journal import TurnRecord, read_journal
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService

from tests.test_voice_packages import SHIP, Speaker, _drawn, _evening, _ship

SWEDISH = load_lang("sv-SE")
CREW = {"1": "Hanna", "2": "Bo", "3": "Cia", "4": "Dan"}


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


class Table(Buttons):
    """Players who press and speak by a script, and hold their tongue while a roll waits.

    Each step is a key and what is said after it. ``None`` for the key is
    nobody pressing in time. When the script ends, the first player quits.
    """

    def __init__(self, steps: list[tuple[str | None, str]]) -> None:
        super().__init__()
        self.steps = list(steps)
        self.line = ""
        self.waited: list[int] = []

    async def next(self, within_ms: int = 0) -> str | None:
        self.waited.append(within_ms)
        key, self.line = self.steps.pop(0) if self.steps else ("1", "Avsluta.")
        if self.waiting:  # pressed while somebody else was speaking
            assert await super().next() == key
        return key

    async def listen_from_mic(self, within_ms: int = 0, phrases: Sequence[str] = (),
                              free_line: bool = False) -> str:
        assert within_ms == 0  # the press has already been waited for
        return self.line


def _play(path: Path, steps: list[tuple[str | None, str]], speaker: Speaker | None = None,
          journal: Path | None = None, ai: MockAIService | None = None,
          **options: Any) -> tuple[Speaker, Table]:
    table, speaker, ai = Table(steps), speaker or Speaker(), ai or MockAIService()
    speaker.table = table
    asyncio.run(voice_play.voice_loop(
        path, ai, table, speaker, journal_path=journal, rng_seed=7, buttons=table,
        **options))
    return speaker, table


def _records(path: Path) -> list[TurnRecord]:
    return [record for record in read_journal(path) if record.kind != "signal"]


@pytest.mark.parametrize("crew", [("Bo", "Cia"), ("Bo", "Cia", "Dan")])
def test_a_group_with_a_button_each_is_never_asked_who_spoke(tmp_path, crew):
    names = ["Hanna", *crew]
    roll = [(key, name) for key, name in CREW.items() if name in names[:-1]]
    roll.append((str(len(names)), ""))  # the last one only presses
    lines = [("2", "Vi går till däcket"), ("1", "Vi går till däcket"),
             ("3", "Jag skriver i skeppsloggen att vi ligger still"),
             ("2", "Vi kastar loss"), ("2", "Ja")]
    speaker, table = _play(_ship(tmp_path, *crew), roll + lines, journal=tmp_path / "j.jsonl")
    asked = SWEDISH.words.join(names, SWEDISH.words.or_)
    assert speaker.texts[0] == SWEDISH.text("engine_lines.roll_call_button", names=asked)
    assert speaker.texts[1] == SWEDISH.text("engine_lines.roll_call_bound", name="Hanna")
    assert SWEDISH.text("engine_lines.roll_call_last", name=names[-1]) in speaker.texts
    assert SWEDISH.text("engine_lines.which_speaker", names=asked) not in speaker.texts
    records = _records(tmp_path / "j.jsonl")
    assert [record.seat for record in records] == ["bo", "hanna", "cia", "bo", "bo"]
    assert records[-1].to_node == "pa_drift"
    assert not table.steps


def test_the_roll_call_goes_on_until_everybody_has_a_button_of_their_own(tmp_path):
    steps = [("1", "öh"), ("1", "Hanna"), ("1", "Bo"), ("2", "Hanna"), ("2", "Bo"), ("3", "")]
    speaker, table = _play(_ship(tmp_path, "Bo", "Cia"), steps)
    assert [table.seat(key) for key in "123"] == ["hanna", "bo", "cia"]
    everybody = SWEDISH.text("engine_lines.roll_call_button", names="Hanna, Bo eller Cia")
    assert speaker.texts[:2] == [everybody, everybody]
    table.press("9")
    assert not table.waiting  # nobody's


def test_the_group_can_quit_at_the_roll_call(tmp_path):
    speaker, _ = _play(_ship(tmp_path, "Bo"), [("1", "Avsluta")], journal=tmp_path / "j.jsonl")
    assert len(speaker.texts) == 1
    assert not (tmp_path / "j.jsonl").exists()


def test_with_one_player_every_key_opens_the_microphone(tmp_path):
    lines = ["Jag bänder upp luckan", "", "Vi går till däcket"]
    _evening(SHIP, lines, tmp_path / "open.jsonl")
    steps = [("x", lines[0]), (None, ""), ("y", lines[2])]
    speaker, table = _play(SHIP, steps, journal=tmp_path / "buttons.jsonl")
    assert speaker.texts[0] == SWEDISH.text("engine_lines.roll_call_wait")
    opened, pressed = (read_journal(tmp_path / f"{name}.jsonl") for name in ("open", "buttons"))
    assert _drawn(opened) == _drawn(pressed)
    window = load_game(SHIP).package.compiled.game.announcer.confirm.window_ms
    assert table.waited == [0, window, 0, 0]


class Pressed(Speaker):
    """Is still speaking when a button goes down in the middle of one of its lines."""

    def __init__(self, during: str, key: str = "1", goes_on: bool = False) -> None:
        super().__init__()
        self.during, self.key, self.goes_on = during, key, goes_on
        self.stopped: list[str] = []

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        await super().synthesize(text, params)
        if self.during in text and self.key:
            self.table.press(self.key)
            self.key = ""
            try:
                await asyncio.sleep(0.05 if self.goes_on else 30)
            except asyncio.CancelledError:
                self.stopped.append(text)
                raise
        return b""


def test_a_press_cuts_the_narrator_short_and_opens_the_microphone(tmp_path):
    opening = [line.text for line in load_game(SHIP).package.openings["kajen"]]
    assert len(opening) > 1
    speaker = Pressed(during=opening[0])
    _play(SHIP, [("1", "Vi går till däcket")], speaker, tmp_path / "j.jsonl")
    assert speaker.stopped == [opening[0]]
    assert opening[1] not in speaker.texts
    assert [record.to_node for record in _records(tmp_path / "j.jsonl")] == ["dacket"]


def test_an_opening_that_was_cut_short_is_repeated_whole(tmp_path):
    opening = [line.text for line in load_game(SHIP).package.openings["kajen"]]
    speaker = Pressed(during=opening[0])
    _play(SHIP, [("1", "Repetera")], speaker)
    assert speaker.texts[-len(opening):] == opening


def test_the_narrator_is_not_asked_for_words_nobody_will_hear(tmp_path):
    class Asked(MockAIService):
        streams = 0

        async def generate_text_stream(self, *args: Any, **kwargs: Any) -> Any:
            Asked.streams += 1
            async for piece in super().generate_text_stream(*args, **kwargs):
                yield piece

    steps = [("1", "Jag bänder upp luckan"), (None, "")]
    whole, _ = _play(SHIP, steps, ai=Asked())
    assert Asked.streams == 1
    outcome = [text for voice, text in whole.said if voice == "announcer"][-1]
    _play(SHIP, [*steps, ("1", "Avsluta")], Pressed(during=outcome, goes_on=True), ai=Asked())
    assert Asked.streams == 1  # only the first evening's


def test_what_the_rules_decided_is_said_in_full_whoever_presses(tmp_path):
    steps = [("1", "Jag bänder upp luckan"), (None, "")]
    whole, _ = _play(SHIP, steps)
    told = [text for voice, text in whole.said if voice == "announcer"]
    outcome = told[-1]
    speaker = Pressed(during=outcome, goes_on=True)
    _play(SHIP, [*steps, ("1", "Avsluta")], speaker)
    assert speaker.stopped == []
    assert [text for voice, text in speaker.said if voice == "announcer"] == told
    after = whole.texts[whole.texts.index(outcome) + 1]
    assert after not in speaker.texts


def test_a_press_holds_the_roll_until_its_line_is_read(tmp_path):
    readback = _play(SHIP, [("1", "Jag bänder upp luckan")])[0].texts[-3:]
    speaker = Pressed(during=next(text for text in readback if "luckan" in text), goes_on=True)
    _play(SHIP, [("1", "Jag bänder upp luckan"), ("1", "Vänta")], speaker, tmp_path / "j.jsonl")
    assert not any(record.draws for record in read_journal(tmp_path / "j.jsonl"))


def test_a_press_without_a_word_lets_the_roll_go(tmp_path):
    _play(SHIP, [("1", "Jag bänder upp luckan"), ("1", "")], journal=tmp_path / "j.jsonl")
    assert any(record.draws for record in read_journal(tmp_path / "j.jsonl"))


def test_the_speaker_is_quiet_before_the_microphone_opens():
    written: list[int] = []
    playing: list[bool] = []

    class Long(Speaker):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            return b"\x01\x02" * 16000 * 10  # ten seconds, whole

    def play(blocks: Iterable[bytes]) -> None:
        playing.append(True)
        for block in blocks:
            written.append(len(block))
            time.sleep(0.005)
        playing.append(False)

    async def run() -> None:
        speech = asyncio.ensure_future(voice_play.narrate_sentences(
            Long(), "En lång rad.", VoiceParams(), play=play))
        while not written:
            await asyncio.sleep(0.005)
        speech.cancel()
        await asyncio.wait({speech})
        assert playing == [True, False]

    asyncio.run(run())
    assert 0 < len(written) < 100  # of 200 blocks
    assert set(written) == {1600}  # 50 ms at 16 kHz


def test_keys_become_presses_and_a_held_key_counts_once():
    keys = iter(["1", "1", None, "2", "1"])

    async def run() -> list[str | None]:
        buttons = Buttons()

        def read() -> str | None:
            key = next(keys, None)
            if key is None:
                time.sleep(0.002)
            return key

        buttons.watch(read)
        try:
            await asyncio.sleep(0.1)
            heard = [await buttons.next(20) for _ in range(3)]
            buttons.press("1")
            buttons.press("2")
            buttons.forget("1")
            return [*heard, await buttons.next(20), await buttons.next(20)]
        finally:
            buttons.close()

    assert asyncio.run(run()) == ["1", "2", None, "2", None]


def test_the_keyboard_is_left_to_somebody_who_types():
    async def run() -> int:
        looks = 0

        def read() -> str | None:
            nonlocal looks
            looks += 1
            time.sleep(0.001)
            return None

        buttons = Buttons()
        with buttons.looking_away():
            buttons.watch(read)
            await asyncio.sleep(0.05)
            seen = looks
        await asyncio.sleep(0.1)
        buttons.close()
        assert looks > seen
        return seen

    assert asyncio.run(run()) == 0


def test_buttons_need_a_keyboard_and_a_live_microphone(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO())
    with pytest.raises(SystemExit):
        voice_play.main(["--game", str(SHIP), "--profile", "mock_voice", "--buttons"])
    assert "--buttons needs a terminal" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        voice_play.main(["--game", str(SHIP), "--profile", "mock_voice", "--buttons",
                         "--lines-from", "x.jsonl"])
    assert "do not go together" in capsys.readouterr().err
