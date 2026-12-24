"""Game packages played by voice, with a scripted microphone and a synthesizer that keeps lines."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr import cli
from galdr.core import saves
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.runtime.journal import TurnRecord, read_journal
from galdr.runtime.text_runner import play
from galdr.runtime.voices import speech_languages
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService

ROOT = Path(__file__).resolve().parents[2]
SHIP = ROOT / "packages" / "games" / "fixture_ship"
SWEDISH = load_lang("sv-SE")

# From the quay to Visby, with one roll on the way.
TO_VISBY = ["Jag bänder upp luckan", "", "Vi går till däcket", "Vi går till däcket",
            "Vi kastar loss", "Ja"]


class Microphone:
    """Hears scripted lines, the empty one being silence, and then a quit word."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)
        self.waited: list[int] = []
        self.expected: list[tuple[Sequence[str], bool]] = []

    async def listen_from_mic(self, within_ms: int = 0, phrases: Sequence[str] = (),
                              free_line: bool = False) -> str:
        self.waited.append(within_ms)
        self.expected.append((phrases, free_line))
        return self.lines.pop(0) if self.lines else "Avsluta."


class Speaker:
    """Keeps each text with the voice it was spoken in."""

    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.said.append((params.bind.get("mock", params.character_name), text))
        return b""

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.said]


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _ship(tmp_path: Path, *crew: str) -> Path:
    """The ship with more player characters than Hanna."""
    target = tmp_path / "fixture_ship"
    shutil.copytree(SHIP, target)
    with (target / "party.yaml").open("a", encoding="utf-8") as party:
        for name in crew:
            party.write(f"  {name.lower()}: {{name: {name}, role: dackshand, hp_max: 12}}\n")
    return target


def _evening(path: Path, lines: list[str], journal: Path | None = None,
             **options: Any) -> tuple[Speaker, Microphone]:
    """Play the lines by voice, with a set seed."""
    speaker, microphone = Speaker(), Microphone(lines)
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        path, ai, microphone, speaker, journal_path=journal, rng_seed=7, **options))
    return speaker, microphone


def _drawn(records: list[TurnRecord]) -> list[Any]:
    """What a journal says happened, whoever told it."""
    return [(r.text, r.action_id, r.to_node, r.draws, r.tier) for r in records]


def test_a_package_is_played_by_voice_from_the_first_line_to_the_last(tmp_path, saves_dir):
    speaker, _ = _evening(SHIP, TO_VISBY, tmp_path / "evening.jsonl")
    assert speaker.said[0] == ("announcer", SWEDISH.text("engine_lines.roll_call_wait"))
    assert {voice for voice, _ in speaker.said} == {"announcer", "narrator", "marta"}
    assert read_journal(tmp_path / "evening.jsonl")[-1].to_node == "pa_drift"
    assert not saves_dir.exists()


def test_the_voice_loop_and_the_text_runner_play_the_same_evening(tmp_path):
    _evening(SHIP, TO_VISBY, tmp_path / "voice.jsonl")
    typed = iter(TO_VISBY)

    async def read_line() -> str | None:
        return next(typed, None)

    asyncio.run(play(SHIP, read_line, io.StringIO(), seed=7, journal_path=tmp_path / "text.jsonl"))
    by_voice, by_text = (read_journal(tmp_path / f"{name}.jsonl") for name in ("voice", "text"))
    assert _drawn(by_voice) == _drawn(by_text)
    assert any(record.draws for record in by_voice)


def test_silence_lets_the_roll_go_after_the_games_own_time(tmp_path):
    _, microphone = _evening(SHIP, ["Jag bänder upp luckan", ""], tmp_path / "evening.jsonl")
    assert microphone.waited == [0, 1200, 0]
    records = read_journal(tmp_path / "evening.jsonl")
    assert [r.signal for r in records if r.draws] == ["window_closed"]


def test_a_wait_in_the_window_stops_the_roll(tmp_path):
    _evening(SHIP, ["Jag bänder upp luckan", "Nej, vänta!"], tmp_path / "evening.jsonl")
    assert not any(r.draws for r in read_journal(tmp_path / "evening.jsonl"))


@pytest.mark.parametrize("crew", [("Bo", "Cia"), ("Bo", "Cia", "Dan")])
def test_a_group_is_asked_who_spoke_and_the_line_is_that_players(tmp_path, crew):
    lines = ["Vi går till däcket", "Det var Bo", "Vi går till däcket", "Hanna",
             "Jag skriver i skeppsloggen att vi ligger still", "öh", "Cia.",
             "Vi kastar loss", "Bo", "Ja", "Bo"]
    speaker, _ = _evening(_ship(tmp_path, *crew), lines, tmp_path / "evening.jsonl")
    names = SWEDISH.words.join(["Hanna", *crew], SWEDISH.words.or_)
    asked = SWEDISH.text("engine_lines.which_speaker", names=names)
    assert speaker.texts.count(asked) == 6  # once more after "öh"
    records = [r for r in read_journal(tmp_path / "evening.jsonl") if r.kind != "signal"]
    assert [r.seat for r in records] == ["bo", "hanna", "cia", "bo", "bo"]
    assert records[-1].to_node == "pa_drift"


def test_a_line_nobody_owns_up_to_is_not_played(tmp_path):
    lines = ["Vi går till däcket", "jag vet inte", ""]
    _evening(_ship(tmp_path, "Bo"), lines, tmp_path / "evening.jsonl")
    assert [r.kind for r in read_journal(tmp_path / "evening.jsonl")] == ["signal"]


def test_a_package_is_asked_what_it_does_only_when_its_turn_policy_says_so(tmp_path):
    listen = SWEDISH.text("engine_lines.listen")
    speaker, _ = _evening(SHIP, ["Vad blåser det för vind i kväll?", "", ""])
    assert listen not in speaker.texts
    path = _ship(tmp_path)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8")
                    + "\nturn_policy: {unmatched_input: listen}\n", encoding="utf-8")
    speaker, _ = _evening(path, ["Vad blåser det för vind i kväll?", "", ""])
    assert speaker.texts.count(listen) == 1


def test_a_journal_of_several_players_is_refused(tmp_path):
    _evening(_ship(tmp_path, "Bo"), ["Vi går till däcket", "Bo"], tmp_path / "evening.jsonl")
    with pytest.raises(ValueError, match="lines of several players"):
        voice_play.journal_lines(tmp_path / "evening.jsonl")


@pytest.mark.parametrize(("game", "languages"), [
    ("app/scenarios/calloused_prologue.json", ("en-US", "en-GB")),
    ("packages/games/calloused", ("en-US", "en-GB")),
    ("packages/games/fixture_ship", ("sv-SE", "sv-SE")),
])
def test_a_game_is_heard_and_spoken_in_its_language_packages_languages(game, languages):
    assert speech_languages(load_game(ROOT / game)) == languages


def test_the_voice_loop_builds_the_speech_services_in_the_games_languages(monkeypatch):
    built: list[dict[str, str]] = []
    build = voice_play.build_services

    def recorded(profile: Any, **languages: str) -> Any:
        built.append(languages)
        return build(profile, **languages)

    async def fake_loop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(voice_play, "build_services", recorded)
    monkeypatch.setattr(voice_play, "voice_loop", fake_loop)
    voice_play.main(["--game", str(SHIP), "--profile", "mock_voice"])
    assert built == [{"stt_language": "sv-SE", "tts_language": "sv-SE"}]


def test_a_game_with_an_unbound_voice_is_stopped_before_anybody_hears_it(capsys):
    with pytest.raises(SystemExit) as stopped:
        voice_play.main(["--game", str(SHIP), "--profile", "eu"])
    assert stopped.value.code == 2
    assert "voices.marta has no voice at azure" in capsys.readouterr().err


def _group_file(saves_dir: Path, group: str = "table") -> dict[str, Any]:
    return json.loads((saves_dir / "groups" / f"{group}.json").read_text(encoding="utf-8"))


def test_an_evening_goes_on_where_the_group_stopped(tmp_path, saves_dir):
    speaker, _ = _evening(_ship(tmp_path, "Bo"), ["Vi går till däcket", "Bo"],
                          tmp_path / "first.jsonl", group="table")
    assert speaker.texts[-1] == SWEDISH.text("engine_lines.quit")
    speaker, _ = _evening(tmp_path / "fixture_ship", ["Ja", "Vi går till däcket", "Bo"],
                          tmp_path / "second.jsonl", group="table")
    opening = load_game(SHIP).package.openings["dacket"]
    assert speaker.texts[:2 + len(opening)] == [
        SWEDISH.text("engine_lines.resume_question"),
        SWEDISH.text("engine_lines.resume", name="Hanna och Bo"),
        *(line.text for line in opening)]
    first, second = (read_journal(tmp_path / f"{name}.jsonl") for name in ("first", "second"))
    assert second[0].text == "Vi går till däcket"
    assert (second[0].session_id, second[0].player_turns) == (
        first[0].session_id, first[-1].player_turns + 1)


def test_an_evening_in_two_parts_draws_what_an_unbroken_one_does(tmp_path, saves_dir):
    lines = ["Jag bänder upp luckan", "", "Vi går till däcket", "Vi går till däcket",
             "Vi ställer oss vid relingen mot tullarna", "Jag ryter åt tullaren Holm", "",
             "Jag ryter åt tullaren Holm", "", "Jag ryter åt tullaren Ek", ""]
    _evening(SHIP, lines, tmp_path / "whole.jsonl", group="whole")
    for stop in (2, 5, 7):  # on the quay, as the fight has begun, and in the middle of it
        _evening(SHIP, lines[:stop], tmp_path / f"{stop}.jsonl", group=f"at-{stop}")
        _evening(SHIP, ["Ja", *lines[stop:]], tmp_path / f"{stop}.jsonl", group=f"at-{stop}")
        assert _drawn(read_journal(tmp_path / f"{stop}.jsonl")) == _drawn(
            read_journal(tmp_path / "whole.jsonl"))
        parts, whole = _group_file(saves_dir, f"at-{stop}"), _group_file(saves_dir, "whole")
        for data in (parts, whole):
            data["party"]["hanna"].pop("id")
            for mine in ("session_id", "created_at", "updated_at"):
                data["packages"]["fixture_ship"].pop(mine)
        assert parts == whole


def test_a_group_that_stopped_in_a_fight_hears_how_it_stands(tmp_path, saves_dir):
    lines = ["Vi går till däcket", "Vi ställer oss vid relingen mot tullarna"]
    _evening(SHIP, lines, group="table")
    speaker, _ = _evening(SHIP, ["Ja"], group="table")
    assert speaker.texts[-3].startswith("Du är ")
    assert speaker.texts[-2:] == [
        SWEDISH.text("engine_lines.your_turn"), SWEDISH.text("engine_lines.quit")]


def test_a_no_begins_the_game_again_with_the_characters_as_they_came(tmp_path, saves_dir):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    path = saves_dir / "groups" / "table.json"
    data = _group_file(saves_dir)
    assert data["packages"]["fixture_ship"]["came"] == {}
    came = {**data["party"]["hanna"], "hp": 9}
    data["packages"]["fixture_ship"]["came"] = {"hanna": came}
    data["party"]["hanna"]["hp"] = 3
    path.write_text(json.dumps(data), encoding="utf-8")
    speaker, _ = _evening(SHIP, ["Nej"], group="table")
    assert SWEDISH.text("engine_lines.roll_call_wait") in speaker.texts
    assert _group_file(saves_dir)["party"]["hanna"]["hp"] == 9
    assert _group_file(saves_dir)["packages"]["fixture_ship"]["came"] == {"hanna": came}
    [before] = saves_dir.glob("groups/table.before-*.json")
    assert json.loads(before.read_text(encoding="utf-8")) == data


def test_an_evening_that_breaks_off_goes_on_from_its_last_turn(tmp_path, saves_dir):
    class Unplugged(Microphone):
        async def listen_from_mic(self, *args: Any, **kwargs: Any) -> str:
            if not self.lines:
                raise EOFError("the evening is broken off here")
            return await super().listen_from_mic(*args, **kwargs)

    ai = MockAIService()
    with pytest.raises(EOFError, match="broken off"):
        asyncio.run(voice_play.voice_loop(
            SHIP, ai, Unplugged(["Vi går till däcket"]), Speaker(), group="table"))
    assert _group_file(saves_dir)["packages"]["fixture_ship"]["current_node_id"] == "dacket"


def test_a_save_that_cannot_be_written_does_not_end_the_evening(tmp_path, saves_dir, monkeypatch):
    def locked(*args: Any, **kwargs: Any) -> None:
        raise PermissionError("another program has the file open")

    monkeypatch.setattr(saves, "save_group", locked)
    speaker, _ = _evening(SHIP, ["Vi går till däcket", "Avsluta"], group="table")
    assert load_game(SHIP).package.openings["dacket"][0].text in speaker.texts
    assert SWEDISH.text("engine_lines.quit") not in speaker.texts


def test_silence_never_costs_a_group_its_evening(tmp_path, saves_dir):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    speaker, _ = _evening(SHIP, ["", "vad sa du"], group="table")
    question = SWEDISH.text("engine_lines.resume_question")
    assert speaker.texts[:3] == [
        question, question, SWEDISH.text("engine_lines.resume", name="Hanna")]
    assert _group_file(saves_dir)["packages"]["fixture_ship"]["current_node_id"] == "dacket"
    narrator = load_game(SHIP).package.openings["kajen"][0].voice.bind["mock"]
    assert {voice for voice, _ in speaker.said[:3]} == {narrator}


def test_a_group_that_quits_at_the_question_changes_nothing(tmp_path, saves_dir):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    before = (saves_dir / "groups" / "table.json").read_bytes()
    speaker, _ = _evening(SHIP, ["Avsluta"], group="table")
    assert speaker.texts == [SWEDISH.text("engine_lines.resume_question")]
    assert [path.read_bytes() for path in saves_dir.glob("groups/*")] == [before]


def test_the_group_can_quit_when_it_is_asked_who_spoke(tmp_path, saves_dir):
    speaker, _ = _evening(_ship(tmp_path, "Bo"), ["Vi går till däcket", "Avsluta"], group="table")
    assert speaker.texts[-2:] == [
        SWEDISH.text("engine_lines.which_speaker", names="Hanna eller Bo"),
        SWEDISH.text("engine_lines.quit")]


def test_a_game_that_has_ended_is_saved_and_not_gone_on_with(tmp_path, saves_dir):
    _evening(SHIP, TO_VISBY, group="table")
    assert _group_file(saves_dir)["packages"]["fixture_ship"]["current_node_id"] == "pa_drift"
    speaker, _ = _evening(SHIP, [], group="table")
    assert speaker.texts[0] == SWEDISH.text("engine_lines.roll_call_wait")


def test_a_group_save_that_cannot_be_read_is_never_replaced_without_asking(tmp_path, saves_dir):
    broken = saves_dir / "groups" / "table.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{ not json", encoding="utf-8")
    speaker, _ = _evening(SHIP, ["Nej"], group="table")
    assert speaker.texts == [SWEDISH.text("engine_lines.broken_save_question")]
    assert broken.read_text(encoding="utf-8") == "{ not json"
    _evening(SHIP, ["Ja"], group="table")
    assert _group_file(saves_dir)["packages"]["fixture_ship"]["current_node_id"] == "kajen"
    [aside] = saves_dir.glob("groups/table.unread-*.json")
    assert aside.read_text(encoding="utf-8") == "{ not json"


def test_the_text_runner_goes_on_with_an_evening_begun_by_voice(tmp_path, saves_dir, capsys):
    _evening(SHIP, ["Vi går till däcket"], group="table")
    typed, out = iter(["ja", "avsluta"]), io.StringIO()

    async def read_line() -> str | None:
        return next(typed, None)

    asyncio.run(play(SHIP, read_line, out, group="table"))
    assert load_game(SHIP).package.openings["dacket"][0].text in out.getvalue()
    assert f"[{SWEDISH.text('engine_lines.quit')}]" in out.getvalue()
    assert "Läser jag upp" not in out.getvalue()


def test_a_groups_name_cannot_lead_out_of_the_folder(capsys):
    with pytest.raises(SystemExit):
        voice_play.main(["--game", str(SHIP), "--profile", "mock_voice", "--group", "../me"])
    assert "--group takes letters" in capsys.readouterr().err
    assert cli.main(["play", str(SHIP), "--group", "../me"]) == 2
    assert "--group takes letters" in capsys.readouterr().err
    with pytest.raises(ValueError, match="a group's name"):
        saves.load_group("../me", "fixture_ship")
