"""An evening by voice when a service fails, and when several players press at once."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import types
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.runtime.buttons import Buttons, split_keys
from galdr.runtime.journal import TurnRecord, read_journal
from galdr.runtime.profiles import PROFILE_ROOT, Synthesis
from galdr.runtime.providers import Services
from galdr.runtime.sounds import Sounds
from galdr.runtime.speech_cache import KeptSpeech
from galdr.services import azure_service
from galdr.services.azure_service import AzureSpeechSTTService, AzureSpeechTTSService
from galdr.services.interfaces import RecognitionError, VoiceParams
from galdr.services.mock_service import MockAIService

from tests.test_kept_speech import Maker, silent  # noqa: F401
from tests.test_voice_packages import (
    ROOT,
    SHIP,
    SWEDISH,
    Microphone,
    Speaker,
    _evening,
    _ship,
)

PROLOGUE = ROOT / "app" / "scenarios" / "calloused_prologue.json"
PROMPT, LAST = "Tryck på din knapp", "tryck på din knapp"


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    monkeypatch.setattr(voice_play, "LISTEN_AGAIN_S", 0.0)
    return folder


class Failing(Speaker):
    """A speech service that is down for some of the lines."""

    def __init__(self, on: Callable[[str], bool]) -> None:
        super().__init__()
        self.on = on

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        await super().synthesize(text, params)
        if self.on(text):
            raise ConnectionError("the speech service does not answer")
        return b""


def _loop(path: Path, lines: list[Any], speaker: Any, **options: Any) -> Microphone:
    microphone = Microphone(lines)
    asyncio.run(voice_play.voice_loop(
        path, MockAIService(), microphone, speaker, rng_seed=7, **options))
    return microphone


class _Azure:
    """Azure's recognizer on a recording: it says what it hears between the pauses, and then why it stopped."""

    def __init__(self, sdk: Any, heard: list[str], ends: Any, detail: str = "") -> None:
        self.reasons = sdk.ResultReason
        self.heard, self.ends, self.detail = heard, ends, detail
        self.phrases: list[str] = []
        self.stopped = False
        self._told: dict[str, Any] = {}
        for signal in ("recognized", "canceled", "session_stopped"):
            setattr(self, signal, types.SimpleNamespace(
                connect=lambda do, name=signal: self._told.__setitem__(name, do)))

    def start_continuous_recognition_async(self) -> Any:
        def work() -> None:
            for text in self.heard:
                self._told["recognized"](types.SimpleNamespace(result=types.SimpleNamespace(
                    reason=self.reasons.RecognizedSpeech, text=text)))
            if self.ends is not None:
                self._told["canceled"](types.SimpleNamespace(cancellation_details=types.SimpleNamespace(
                    reason=self.ends, error_details=self.detail)))
                self._told["session_stopped"](None)

        threading.Thread(target=work).start()
        return types.SimpleNamespace(get=lambda: None)

    def stop_continuous_recognition_async(self) -> Any:
        self.stopped = True
        return types.SimpleNamespace(get=lambda: None)


@pytest.fixture
def recording(monkeypatch) -> Callable[..., Any]:
    """Transcribes a recording in which Azure hears what it is given."""
    sdk = pytest.importorskip("azure.cognitiveservices.speech")

    def transcribe(heard: list[str], ends: str | None, detail: str = "") -> tuple[_Azure, Callable[[], str]]:
        azure = _Azure(sdk, heard, ends and getattr(sdk.CancellationReason, ends), detail)
        monkeypatch.setattr(sdk, "SpeechRecognizer", lambda **_: azure)
        monkeypatch.setattr(sdk, "PhraseListGrammar", types.SimpleNamespace(
            from_recognizer=lambda one: types.SimpleNamespace(addPhrase=one.phrases.append)))
        service = AzureSpeechSTTService(key="k", region="r", language="sv-SE")
        return azure, lambda: asyncio.run(service.transcribe(bytes(3200), ["Kestrel"]))

    return transcribe


def test_a_recording_is_heard_past_its_pauses(recording):
    azure, transcribe = recording(["Jag går till luckan,", "och bänder upp den."], "EndOfStream")
    assert transcribe() == "Jag går till luckan, och bänder upp den."
    assert azure.phrases == ["Kestrel"] and azure.stopped


def test_silence_in_a_recording_is_no_words(recording):
    assert recording([], "EndOfStream")[1]() == ""


def test_half_a_recording_is_never_taken_for_the_whole(recording, monkeypatch):
    azure, transcribe = recording(["Jag går"], "Error", "the connection was lost")
    with pytest.raises(RecognitionError, match="the connection was lost"):
        transcribe()
    assert azure.stopped
    monkeypatch.setattr(azure_service, "TRANSCRIBE_WAIT_S", 0.05)
    azure, transcribe = recording(["Jag går"], None)
    with pytest.raises(RecognitionError, match="no answer"):
        transcribe()
    assert azure.stopped


@pytest.mark.parametrize(("path", "lines"), [
    (SHIP, ["Vi går till däcket", "Avsluta"]), (PROLOGUE, ["look around", "quit"])])
def test_an_evening_goes_on_when_nothing_can_be_said(tmp_path, path, lines):
    down = Failing(lambda text: True)
    _loop(path, lines, down, journal_path=tmp_path / "j.jsonl", group="table")
    assert [r.text for r in read_journal(tmp_path / "j.jsonl") if r.kind == "say"] == lines[:1]


def test_the_question_about_the_save_is_answered_though_nobody_heard_it(tmp_path):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    down = Failing(lambda text: True)
    assert not _loop(SHIP, ["Ja", "Avsluta"], down, group="table").lines
    assert down.texts[-1] == SWEDISH.text("engine_lines.quit")


def test_an_evening_goes_on_without_a_speaker(tmp_path, monkeypatch):
    def gone(tts: Any, voice: VoiceParams) -> Callable[[Any], None]:
        def play(pieces: Any) -> None:
            raise OSError("no such device")
        return play

    monkeypatch.setattr(voice_play, "_player", gone)
    _loop(SHIP, ["Vi går till däcket"], Maker(), journal_path=tmp_path / "j.jsonl", group="table")
    assert read_journal(tmp_path / "j.jsonl")[-1].to_node == "dacket"


def test_one_piece_that_fails_does_not_cost_the_rest_of_the_reply():
    speaker = Failing(lambda text: text.startswith("Först"))

    async def reply() -> AsyncIterator[str]:
        for sentence in ("Först.", "Sedan " + "x" * 200, "Sist."):
            yield sentence

    asyncio.run(voice_play.narrate_stream(speaker, reply(), VoiceParams(), min_chars=50))
    assert [text[:5] for text in speaker.texts] == ["Först", "Sedan", "Sist."]


class Deaf(Microphone):
    """A recognizer that fails before some of the lines; an exception among them is raised."""

    async def listen_from_mic(self, *args: Any, **kwargs: Any) -> str:
        line = await super().listen_from_mic(*args, **kwargs)
        if isinstance(line, Exception):
            raise line
        return line


def test_a_recognizer_that_fails_is_not_silence(tmp_path):
    lost = RecognitionError("the connection was lost")
    microphone = Deaf([lost, "Jag bänder upp luckan", lost, lost, "Nej, vänta!"])
    asyncio.run(voice_play.voice_loop(SHIP, MockAIService(), microphone, Speaker(), rng_seed=7,
                                      journal_path=tmp_path / "j.jsonl"))
    records = read_journal(tmp_path / "j.jsonl")
    assert not any(record.draws for record in records)
    assert microphone.waited == [0, 0, 1200, 1200, 1200, 0]


def test_azure_tells_a_failure_from_silence(monkeypatch):
    speechsdk = pytest.importorskip("azure.cognitiveservices.speech")
    reasons = speechsdk.ResultReason

    def listened(reason: Any) -> str:
        details = types.SimpleNamespace(error_details="wrong key")
        result = types.SimpleNamespace(reason=reason, text="Ja.", cancellation_details=details)
        return AzureSpeechSTTService._get_result(
            types.SimpleNamespace(recognize_once=lambda: result))

    assert (listened(reasons.RecognizedSpeech), listened(reasons.NoMatch)) == ("Ja.", "")
    with pytest.raises(RecognitionError, match="wrong key"):
        listened(reasons.Canceled)


def test_nothing_that_is_said_is_logged(tmp_path, caplog):
    class Echo(MockAIService):
        async def generate_text_stream(self, messages: Any, **kwargs: Any) -> AsyncIterator[str]:
            yield "Någon viskar att lasten är stulen. Ingen svarar."

    caplog.set_level(logging.DEBUG)
    lines = ["Vi går till däcket", "Jag skriver i skeppsloggen att lasten är stulen",
             "Jag tror att lasten är stulen", "Upprepa"]
    speaker = Speaker()
    asyncio.run(voice_play.voice_loop(SHIP, Echo(), Microphone(lines), speaker, rng_seed=7))
    assert sum("lasten är stulen" in text for text in speaker.texts) >= 3
    assert "stulen" not in caplog.text


def test_a_repeated_reply_is_not_kept(tmp_path, silent):  # noqa: F811
    maker = Maker()
    lines = ["Vad blåser det för vind i kväll?", "Upprepa"]
    asyncio.run(voice_play.voice_loop(
        SHIP, MockAIService(), Microphone(lines), maker, rng_seed=7,
        journal_path=tmp_path / "j.jsonl", written=KeptSpeech(maker, tmp_path / "speech")))
    [reply] = {segment.text for record in read_journal(tmp_path / "j.jsonl")
               for segment in record.segments if segment.source == "generated"}
    assert maker.made.count(reply) == 2
    kept = len(list((tmp_path / "speech").iterdir()))
    assert kept == len({text for text in maker.made if text != reply})


def test_a_journals_lines_are_heard_to_their_end_after_the_budget_has_switched(
        tmp_path, monkeypatch):
    lines = ["look around", "listen", "look around"]
    _loop(PROLOGUE, [*lines, "quit"], Speaker(), saves=False, journal_path=tmp_path / "evening.jsonl")
    opened: list[int] = []

    class Room(Microphone):
        async def listen_from_mic(self, *args: Any, **kwargs: Any) -> str:
            opened.append(1)
            return "quit"

    monkeypatch.setattr(voice_play, "build_services", lambda profile, **_: Services(
        profile=profile, narrate=MockAIService(), intent=None, tts=Speaker(), stt=Room([])))
    text = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8")
    assert text.count("max_sek_per_evening: 62.5") == 1
    tight = tmp_path / "tight.yaml"
    tight.write_text(text.replace("max_sek_per_evening: 62.5", "max_sek_per_evening: 0.001"),
                     encoding="utf-8")
    voice_play.main(["--game", str(PROLOGUE), "--profile", str(tight), "--lines-from",
                     str(tmp_path / "evening.jsonl"), "--journal", str(tmp_path / "j.jsonl")])
    records = read_journal(tmp_path / "j.jsonl")
    assert any(record.budget_switch and not record.budget_switch.error for record in records)
    assert [record.text for record in records if record.kind == "say"] == lines
    assert not opened


@pytest.mark.parametrize("named", ["mp3_44100_128", "ulaw_8000", "banan"])
def test_only_a_pcm_format_can_be_played(named):
    fields = {"provider": "elevenlabs", "model": "m", "voice": "v"}
    assert Synthesis(**fields, output_format="pcm_24000").output_format == "pcm_24000"
    with pytest.raises(ValueError, match="output_format"):
        Synthesis(**fields, output_format=named)


class _Events:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def connect(self, handler: Any) -> None:
        self.handlers.append(handler)

    def disconnect_all(self) -> None:
        self.handlers.clear()


class _Synthesizer:
    """Works as the Speech SDK does: a stop ends what has been asked for, and only that."""

    def __init__(self, reasons: Any) -> None:
        self.synthesizing, self.reasons = _Events(), reasons
        self.one_at_a_time = threading.Lock()
        self.asked: list[threading.Event] = []

    def speak_ssml_async(self, ssml: str) -> Any:
        stop, ready, results = threading.Event(), threading.Event(), []
        self.asked.append(stop)
        piece = (b"O" if "gammal" in ssml else b"N") * 200

        def work() -> None:
            with self.one_at_a_time:
                audio = b""
                while len(audio) < 2000 and not stop.is_set():
                    audio += piece
                    for handler in list(self.synthesizing.handlers):
                        handler(types.SimpleNamespace(
                            result=types.SimpleNamespace(audio_data=piece)))
                    time.sleep(0.005)
                reason = self.reasons.Canceled if stop.is_set() \
                    else self.reasons.SynthesizingAudioCompleted
                results.append(types.SimpleNamespace(reason=reason, audio_data=audio))
                ready.set()

        threading.Thread(target=work, daemon=True).start()
        return types.SimpleNamespace(get=lambda: ready.wait() and results[0])

    def stop_speaking_async(self) -> None:
        for stop in self.asked:
            stop.set()


def test_a_line_that_is_cut_at_once_is_not_heard_in_the_next(tmp_path):
    speechsdk = pytest.importorskip("azure.cognitiveservices.speech")
    voice = VoiceParams(character_name="Narrator")

    async def run(folder: Path) -> bytes:
        tts = AzureSpeechTTSService("key", "swedencentral", reverb=False)
        tts._bytes_synth = _Synthesizer(speechsdk.ResultReason)

        async def old() -> None:
            async for _ in tts.synthesize_stream("En gammal rad.", voice):
                pass

        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        loop.run_in_executor(None, time.sleep, 0.05)  # the thread is busy as the line begins
        cut = asyncio.create_task(old())
        await asyncio.sleep(0)
        cut.cancel()
        await asyncio.wait({cut})
        return await KeptSpeech(tts, folder).synthesize("Träff.", voice)

    assert asyncio.run(run(tmp_path)) == b"N" * 2000


def test_azure_is_paid_for_the_markup_too(tmp_path):
    azure = AzureSpeechTTSService("key", "swedencentral", reverb=False)
    plain, warm = VoiceParams(), VoiceParams(emotion="warm")
    assert azure.billed_characters("Ja.", plain) == len('<prosody rate="1.00">Ja.</prosody>')
    assert azure.billed_characters("Ja.", warm) > azure.billed_characters("Ja.", plain)


def test_a_reply_that_is_cut_short_is_paid_for_as_far_as_it_was_sent(tmp_path):
    class Long(MockAIService):
        async def generate_text_stream(self, messages: Any, **kwargs: Any) -> AsyncIterator[str]:
            yield "Först hörs en smäll. "
            for name in "abcdefghij":
                yield f"Sedan händer sak {name} långsamt och tydligt över hela däcket. "

    class Cut(Speaker):
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            await super().synthesize(text, params)
            if "smäll" in text:
                buttons.press("1")
                await asyncio.sleep(30)
            return b""

    speaker, lines = Cut(), ["Vad blåser det för vind i kväll?"]

    async def run() -> None:
        global buttons
        buttons = Buttons()
        microphone = Microphone(lines)
        evening = asyncio.ensure_future(voice_play.voice_loop(
            SHIP, Long(), microphone, speaker, rng_seed=7, buttons=buttons,
            journal_path=tmp_path / "j.jsonl"))
        await _pressing(evening, buttons, lambda: None)

    asyncio.run(run())
    [record] = [r for r in read_journal(tmp_path / "j.jsonl") if r.kind == "say"]
    said = [text for text in speaker.texts if "smäll" in text]
    assert record.usage.tts_characters == sum(map(len, said))


async def _pressing(evening: asyncio.Future[None], buttons: Buttons,
                    heard: Callable[[], object], key: str = "1") -> None:
    """Press a button whenever the evening has come to a standstill."""
    last: object = object()
    while not evening.done():
        await asyncio.sleep(0.05)
        now = heard()
        if now == last and not buttons.waiting:
            buttons.press(key)
        last = now
    await evening


class Room:
    """Two players with a button each, who press when certain words are said."""

    def __init__(self, tmp_path: Path, lines: list[Any], on: dict[str, str],
                 long: str = "", group: str | None = None) -> None:
        """What happens, by the first line in which certain words are said.

        Args:
            tmp_path: Where the game and the journal are.
            lines: What the microphone hears; a pair is a key pressed meanwhile and the line.
            on: The keys that are pressed when words are said, by the words.
            long: Words in a line that takes a while to say.
            group: Whose evening it is.
        """
        self.texts: list[str] = []
        self.journal = tmp_path / "j.jsonl"
        self.path = tmp_path / "fixture_ship"
        if not self.path.exists():
            _ship(tmp_path, "Bo")
        self.on, self.long, self.lines, self.group = dict(on), long, list(lines), group
        self.buttons: Buttons

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.texts.append(text)
        for words in [words for words in self.on if words in text]:
            for key in self.on.pop(words):
                self.buttons.press(key)
        if self.long and self.long in text:
            self.long = ""
            await asyncio.sleep(30)
        return b""

    async def listen_from_mic(self, *args: Any, **kwargs: Any) -> str:
        self.texts.append("(mikrofonen)")
        line = self.lines.pop(0) if self.lines else "Avsluta."
        if isinstance(line, tuple):
            self.buttons.press(line[0])
            line = line[1]
        return line

    def play(self, early: str = "", **options: Any) -> list[TurnRecord]:
        async def run() -> None:
            self.buttons = Buttons()
            for key in early:
                self.buttons.press(key)
            evening = asyncio.ensure_future(voice_play.voice_loop(
                self.path, MockAIService(), self, self, rng_seed=7, buttons=self.buttons,
                journal_path=self.journal, group=self.group, **options))
            await asyncio.wait_for(
                _pressing(evening, self.buttons, lambda: len(self.texts)), 20)

        asyncio.run(run())
        return read_journal(self.journal) if self.journal.exists() else []

    def after(self, words: str) -> list[str]:
        """What was heard after the first line that holds the words."""
        first = next(i for i, text in enumerate(self.texts) if words in text)
        return self.texts[first + 1:]


ROLL_CALL = {PROMPT: "1", LAST: "2"}


def test_a_second_press_is_heard_before_the_roll_goes(tmp_path):
    room = Room(tmp_path, ["Hanna", "Jag bänder upp luckan", ("1", ""), "Vänta!"],
                {**ROLL_CALL, "odds": "2"})
    records = room.play()
    assert not any(record.draws for record in records)
    assert "Vänta!" in [record.text for record in records]


def test_a_press_from_the_question_about_the_save_silences_nothing_after_it(tmp_path):
    crew = ["Hanna"]
    Room(tmp_path, [*crew, "Vi går till däcket"], ROLL_CALL, group="table").play()
    question = SWEDISH.text("engine_lines.resume_question")
    room = Room(tmp_path, ["Ja", *crew], {question: "12", **ROLL_CALL}, group="table")
    room.play()
    after = room.after("Välkommen" if any("Välkommen" in t for t in room.texts) else question)
    assert any("Däcket gungar" in text for text in after)
    assert any(PROMPT in text for text in after)


def test_who_quits_is_not_silenced_by_somebody_elses_press(tmp_path):
    room = Room(tmp_path, ["Hanna", ("2", "Avsluta")], ROLL_CALL, group="table")
    room.play()
    assert room.texts[-1] == SWEDISH.text("engine_lines.quit")


def test_a_key_pressed_while_the_game_loads_does_not_skip_the_opening(tmp_path):
    speaker = Speaker()

    async def run() -> None:
        buttons = Buttons()
        buttons.press("x")
        evening = asyncio.ensure_future(voice_play.voice_loop(
            SHIP, MockAIService(), Microphone([]), speaker, rng_seed=7, buttons=buttons))
        await _pressing(evening, buttons, lambda: len(speaker.texts))

    asyncio.run(run())
    whole, _ = _evening(SHIP, [])
    assert speaker.texts == whole.texts


def test_a_press_in_one_turn_does_not_silence_the_line_that_waited_for_it(tmp_path):
    room = Room(tmp_path, ["Hanna", "Jag bänder upp luckan", "Vi går till däcket", ""],
                {**ROLL_CALL, "odds": "2", "Mock AI": "1"}, long="Mock AI")
    records = room.play()
    assert "dacket" in [record.to_node for record in records]
    assert any("Däcket gungar" in text for text in room.after("Mock AI"))


def test_a_press_stops_a_sound_that_ends_a_turn(tmp_path, monkeypatch):
    stopped: list[float] = []

    def play(path: Path, stop: threading.Event) -> None:
        begun = time.perf_counter()
        stop.wait(5)
        stopped.append(time.perf_counter() - begun)

    entered = GaldrEngine.process_turn

    async def rings(self: GaldrEngine, session_id: str, event: Any, **kwargs: Any) -> Any:
        result = await entered(self, session_id, event, **kwargs)
        if event.text == "Vi går till däcket":
            kwargs["sink"].sound("klocka")
        return result

    monkeypatch.setattr(GaldrEngine, "process_turn", rings)
    room = Room(tmp_path, ["Hanna", "Vi går till däcket"], ROLL_CALL)
    room.play(sounds=Sounds({}, {"klocka": tmp_path / "klocka.wav"}, play))
    assert len(stopped) == 1 and stopped[0] < 2


@pytest.mark.parametrize(("typed", "keys"), [
    ("12", ["1", "2"]),
    ("\x1bOP", ["\x1bOP"]),                      # F1
    ("\x1b[15~a\x1b[A", ["\x1b[15~", "a", "\x1b[A"]),  # F5, a letter, the up arrow
    ("\x1b[[A1", ["\x1b[[A", "1"]),              # F1 on a console
    ("\x1b", ["\x1b"]),
    ("å", ["å"]),
])
def test_what_a_terminal_sends_is_split_into_keys(typed, keys):
    assert split_keys(typed) == keys
