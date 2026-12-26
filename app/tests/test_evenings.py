"""Evenings that follow each other: where one ends, the next begins the next time the group plays."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, TurnResult
from galdr.pkg.compiler import PackageError, compile_package
from galdr.pkg.evenings import played_in
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.pkg.lint import lint
from galdr.prove.playtest import run_tests
from galdr.prove.table import open_table
from galdr.runtime.evening import GroupSave
from galdr.runtime.journal import read_journal, replay_journal
from galdr.runtime.text_runner import play
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken
from tests.test_tables import SESSIONS, said, served
from tests.test_voice_packages import Microphone, Speaker

SWEDISH = load_lang("sv-SE")
SHIP = Path(__file__).resolve().parents[2] / "packages" / "games" / "fixture_ship"
STATE = """\
flags:
  lampa: {type: bool, default: false}
  minne: {type: text, default: '', player_text: true, max_words: 6}
counters:
  skuld: {start: 0, min: 0, max: 9}
  slag: {start: 0, min: 0, max: 99}
hooks:
  on_session_start: [{add: {counter.skuld: 1}}]
"""
KAJEN = """\
title: Kajen
opening: [{narrator: Kajen ligger tyst.}]
actions:
  - {id: tand, label: Tänd lampan, examples: [jag tänder lampan], narration: Lampan brinner.,
     do: [{set: {flag.lampa: true}}, {add: {counter.skuld: 2}}]}
  - {id: sov, label: Sov, examples: [vi sover], do: [{goto: natten}]}
"""
NATTEN = "title: Natten\nopening: [{narrator: Ni somnar.}]\nend: evening\n"
MORGONEN = """\
title: Morgonen
opening: [{narrator: Det är morgon.}]
on_enter: [{add: {counter.skuld: 1}}]
actions:
  - {id: vanta, label: Vänta, examples: [vi väntar], narration: Ni väntar., do: []}
  - {id: ga, label: Gå, examples: [vi går], do: [{goto: vagen}]}
triggers:
  - {id: klocka, when: scene.player_turns >= 2, once: true,
     do: [{add: {counter.slag: 1}}, {line: {cast: narrator, text: Klockan slår.}}]}
"""
VAGEN = "title: Vägen\nopening: [{narrator: Vägen tar slut.}]\nend: evening\n"
HAMNEN = """\
title: Hamnen
opening: [{narrator: Hamnen luktar tjära.}]
actions: [{id: segla, label: Segla, examples: [vi seglar], do: [{goto: havet}]}]
"""
HAVET = "title: Havet\nopening: [{narrator: Ni seglar.}]\nend: true\n"
THREE = {"kvall2": {"morgonen": MORGONEN, "vagen": VAGEN},
         "kvall3": {"hamnen": HAMNEN, "havet": HAVET}}
FIRST = {"start": KAJEN, "natten": NATTEN}
WAITING = f"[{SWEDISH.text('engine_lines.play_evening_end')}]"


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _three(tmp_path: Path, players: tuple[str, ...] = ("Ada",), **options: Any) -> Path:
    """A game of three evenings."""
    return package(tmp_path, options.pop("scenes", FIRST), state=STATE, players=players,
                   later=options.pop("later", THREE), **options)


def _typed(path: Path, lines: list[str], **options: Any) -> tuple[str, TurnResult | None]:
    """Play the lines by keyboard as the group ``table``."""
    left, out = iter(lines), io.StringIO()

    async def read() -> str | None:
        return next(left, None)

    result = asyncio.run(play(path, read, out, seed=5, group="table", **options))
    return out.getvalue(), result


def _spoken(path: Path, lines: list[str]) -> str:
    """Play the lines by voice as the group ``table``, and give all that was said."""
    speaker = Speaker()
    asyncio.run(voice_play.voice_loop(path, MockAIService(), Microphone(lines), speaker,
                                      rng_seed=5, group="table"))
    return "\n".join(speaker.texts)


def _part(folder: Path) -> dict[str, Any]:
    data = json.loads((folder / "groups" / "table.json").read_text(encoding="utf-8"))
    return data["packages"]["skeleton"]


def _issues(path: Path) -> list[tuple[str, str]]:
    with pytest.raises(PackageError) as stopped:
        compile_package(path)
    return [(issue.file, issue.message) for issue in stopped.value.issues]


# -- in play ----------------------------------------------------------------------


def test_the_next_evening_begins_in_its_own_scene_with_all_that_was_decided(tmp_path):
    table = Table(_three(tmp_path))
    state = table.state
    assert (state.evening, state.next_evening) == ("kvall1", "")
    table.say("jag tänder lampan")
    over = table.say("vi sover")
    assert over.ended and spoken(over) == [("Berättaren", "Ni somnar.")]
    assert (state.evening, state.next_evening) == ("kvall1", "kvall2")
    state.party["ada"].hp = 4

    assert table.engine.begin_next_evening(state)
    assert (state.evening, state.next_evening, state.started) == ("kvall2", "", False)
    opening = table.play(InputEvent.start())
    assert spoken(opening) == [("Berättaren", "Det är morgon.")]
    assert (state.current_node_id, state.previous_room, state.turns_in_node) == ("morgonen", None, 0)
    # Session start gave one, the lamp two and the new scene's on_enter one.
    assert state.narrative_flags.flags["lampa"] is True and state.variables["counter.skuld"] == 4
    assert state.party["ada"].hp == 4


def test_the_turns_in_the_scene_are_counted_anew_and_the_first_is_a_turn_of_its_own(tmp_path):
    table = Table(_three(tmp_path))
    table.say("vi sover")
    table.engine.begin_next_evening(table.state)
    table.play(InputEvent.start())
    assert "Klockan slår." not in str(spoken(table.say("vi väntar")))
    assert "Klockan slår." in str(spoken(table.say("vi väntar")))
    assert table.state.variables["counter.slag"] == 1


DAWN = """\
title: Gryningen
opening: [{narrator: Det är gryning.}]
triggers:
  - {id: ljus, when: flag.lampa, do: [{line: {cast: narrator, text: Lampan lyser.}}, {goto: ljust}]}
"""
LIGHT = """\
title: Ljust
opening: [{narrator: Rummet är ljust.}]
actions: [{id: ga, label: Gå, examples: [vi går], do: [{goto: kvall2/vagen}]}]
"""


def _dawn(tmp_path: Path, dawn: str = DAWN, light: str = LIGHT, players: tuple[str, ...] = ("Ada",),
          first: str = "jag tänder lampan") -> tuple[Table, TurnResult]:
    """The second evening begun in a scene that goes on at once when the lamp was lit."""
    table = Table(_three(tmp_path, players=players, later={
        **THREE, "kvall2": {"gryning": dawn, "ljust": light, "vagen": VAGEN}}))
    table.say(first, seat=players[0])
    table.say("vi sover", seat=players[0])
    assert table.engine.begin_next_evening(table.state)
    return table, table.play(InputEvent.start())


def test_the_triggers_of_the_first_scene_are_read_as_a_later_evening_begins(tmp_path):
    table, opening = _dawn(tmp_path)
    assert table.state.current_node_id == "ljust"
    assert spoken(opening) == [("Berättaren", "Lampan lyser."), ("Berättaren", "Rummet är ljust.")]
    assert table.state.world.locations["gryning"].entries == 0  # not told, so still to be read


def test_a_trigger_that_is_not_due_leaves_the_group_where_the_evening_begins(tmp_path):
    table, opening = _dawn(tmp_path, first="vi väntar")
    assert table.state.current_node_id == "gryning"
    assert spoken(opening) == [("Berättaren", "Det är gryning.")]


def test_a_trigger_that_acts_on_whoever_spoke_waits_until_somebody_has(tmp_path):
    """With one player character it is known who; with two it takes a line."""
    asks = DAWN.replace("{goto: ljust}", "{damage: {amount: 1}}")
    for players, waits in ((("Ada",), False), (("Ada", "Bo"), True)):
        folder = tmp_path / str(len(players))
        folder.mkdir()
        table, opening = _dawn(folder, dawn=asks, players=players)
        assert ("Lampan lyser." in str(spoken(opening))) is not waits
        assert "Lampan lyser." in str(spoken(table.say("vi väntar", seat=players[-1])))


def test_a_trigger_that_leads_to_a_scene_that_acts_on_whoever_spoke_waits_too(tmp_path):
    light = LIGHT + "on_enter: [{damage: {amount: 1}}]\n"
    table, _ = _dawn(tmp_path, light=light, players=("Ada", "Bo"))
    assert table.state.current_node_id == "gryning"
    table.say("vi väntar", seat="Bo")
    assert table.state.current_node_id == "ljust"
    assert table.state.party["bo"].hp < table.state.party["ada"].hp


def test_a_trigger_that_begins_an_encounter_waits_for_the_first_turn(tmp_path):
    """The ship's customs men come aboard the evening after, when somebody has done something."""
    path = shutil.copytree(SHIP, tmp_path / "ship")
    for name, before, after in (
        ("game.yaml", "  - {id: kvall1, start: kvall1/kajen}\n",
         "  - {id: kvall1, start: kvall1/kajen}\n  - {id: kvall2, start: kvall2/dimman}\n"),
        ("scenes/kvall1/pa_drift.yaml", "end: true", "end: evening"),
    ):
        text = (path / name).read_text(encoding="utf-8")
        assert before in text
        (path / name).write_text(text.replace(before, after), encoding="utf-8")
    (path / "scenes" / "kvall2").mkdir()
    (path / "scenes" / "kvall2" / "dimman.yaml").write_text("""\
schema: galdr/scene@2
id: dimman
title: Dimman
opening: [{narrator: Dimman ligger tät.}]
actions: [{id: vanta, label: Vänta, examples: [vi väntar], narration: Ni väntar., do: []}]
triggers: [{id: ombord, when: 'true', once: true, do: [{start: {encounter: dodlage}}]}]
""", encoding="utf-8")
    table = Table(path)
    table.state.current_node_id, table.state.next_evening = "pa_drift", "kvall2"
    assert table.engine.begin_next_evening(table.state)
    table.play(InputEvent.start())
    assert table.state.mode is None and not table.state.fired_triggers
    table.say("vi väntar", seat=next(iter(table.state.party)))
    assert table.state.fired_triggers and table.state.mode is not None


def test_the_triggers_of_the_games_first_scene_wait_for_the_first_turn(tmp_path):
    first = {**FIRST, "start": KAJEN + "triggers:\n  - {id: mas, when: 'true', once: true, "
                               "do: [{line: {cast: narrator, text: En mås skriker.}}]}\n"}
    table = Table(_three(tmp_path, scenes=first))
    assert not table.state.fired_triggers
    assert "En mås skriker." in str(spoken(table.say("jag tänder lampan")))


def test_no_evening_waits_in_the_middle_of_one_or_after_the_story(tmp_path):
    table = Table(_three(tmp_path))
    assert not table.engine.begin_next_evening(table.state)
    for line in ("vi sover", "vi går", "vi seglar"):
        assert table.state.next_evening == ""
        assert table.say(line).ended == (line != "") and table.state.evening
        if table.engine.begin_next_evening(table.state):
            table.play(InputEvent.start())
    assert (table.state.evening, table.state.current_node_id) == ("kvall3", "havet")
    assert not table.state.next_evening and not table.engine.begin_next_evening(table.state)


def test_the_same_end_ends_the_story_in_the_last_evening(tmp_path):
    """One scene both evenings come to: only the session knows which of them it ends."""
    first = {"start": KAJEN, "natten": NATTEN}
    path = _three(tmp_path, scenes=first, later={"kvall2": {
        "morgonen": MORGONEN.replace("goto: vagen", "goto: kvall1/natten")}})
    table = Table(path)
    table.say("vi sover")
    assert table.state.next_evening == "kvall2" and table.engine.begin_next_evening(table.state)
    table.play(InputEvent.start())
    assert table.say("vi går").ended
    assert (table.state.evening, table.state.next_evening) == ("kvall2", "")
    assert not table.engine.begin_next_evening(table.state)


# -- saved and taken up again -----------------------------------------------------


@pytest.mark.parametrize("client", ["text", "voice"])
def test_a_saved_evening_that_is_over_goes_on_with_the_next(tmp_path, saves_dir, client):
    path = _three(tmp_path)
    if client == "text":
        def evening(*lines: str) -> str:
            return _typed(path, list(lines))[0]
    else:
        def evening(*lines: str) -> str:
            return _spoken(path, list(lines))

    evening("jag tänder lampan", "vi sover")
    kept = _part(saves_dir)
    assert (kept["current_node_id"], kept["evening"], kept["next_evening"]) == (
        "natten", "kvall1", "kvall2")
    second = evening("ja", "vi går")
    assert SWEDISH.text("engine_lines.resume_question") in second
    assert second.count("Det är morgon.") == 1 and "Kajen ligger tyst." not in second
    assert "Ni somnar." not in second and "Vägen tar slut." in second
    kept = _part(saves_dir)
    assert (kept["evening"], kept["next_evening"]) == ("kvall2", "kvall3")
    assert (kept["narrative_flags"]["flags"]["lampa"], kept["variables"]["counter.skuld"]) == (True, 4)
    third = evening("ja", "vi seglar")
    assert "Hamnen luktar tjära." in third and "Ni seglar." in third
    # The story is over, so there is nothing to go on with.
    again = evening("avsluta")
    assert SWEDISH.text("engine_lines.resume_question") not in again
    assert "Kajen ligger tyst." in again


def test_the_text_runner_says_that_the_evening_is_over_and_not_the_story(tmp_path):
    path = _three(tmp_path)
    assert WAITING in _typed(path, ["vi sover"])[0]
    assert WAITING in _typed(path, ["ja", "vi går"])[0]
    last = _typed(path, ["ja", "vi seglar"])[0]
    assert WAITING not in last and f"[{SWEDISH.text('engine_lines.play_end')}]" in last


def test_a_group_that_quits_before_the_next_evening_has_begun_finds_it_waiting(tmp_path, saves_dir):
    path = _three(tmp_path, players=("Ada", "Bo"))
    _typed(path, ["Ada: vi sover"])
    kept = _part(saves_dir)
    game = load_game(path)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = GroupSave(engine, "table").load()
    assert (state.current_node_id, state.started) == ("morgonen", False)
    assert _part(saves_dir) == kept
    assert "Det är morgon." in _typed(path, ["ja"])[0]


def _older(part: dict[str, Any]) -> None:
    """A save from before the evening was kept."""
    del part["evening"], part["next_evening"]


def _renamed(part: dict[str, Any]) -> None:
    """A save from when the evening had another id."""
    part["evening"] = part["next_evening"] = "forsta"


@pytest.mark.parametrize("change", [_older, _renamed])
def test_a_save_that_does_not_know_its_evening_is_on_the_one_its_scene_lies_in(
        tmp_path, saves_dir, change: Callable[[dict[str, Any]], None]):
    path = _three(tmp_path)
    _typed(path, ["vi sover"])
    _typed(path, ["ja", "vi går"])
    file = saves_dir / "groups" / "table.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    change(data["packages"]["skeleton"])
    file.write_text(json.dumps(data), encoding="utf-8")
    assert "Hamnen luktar tjära." in _typed(path, ["ja"])[0]
    assert _part(saves_dir)["evening"] == "kvall3"


def test_a_save_from_a_game_that_had_ended_goes_on_when_another_evening_is_added(tmp_path):
    one = {"start": KAJEN, "natten": NATTEN.replace("end: evening", "end: true")}
    path = _three(tmp_path, scenes=one, later={})
    assert f"[{SWEDISH.text('engine_lines.play_end')}]" in _typed(path, ["vi sover"])[0]
    (tmp_path / "ny").mkdir()
    path = _three(tmp_path / "ny")
    assert "Det är morgon." in _typed(path, ["ja"])[0]


def test_the_server_says_which_evening_it_is_and_begins_the_next(tmp_path):
    client, _ = served(_three(tmp_path))
    first = client.post(SESSIONS, json={"group": "table"}).json()["session_id"]
    begun = client.post(f"{SESSIONS}/{first}/enter").json()
    assert (begun["evening"], begun["next_evening"], begun["ended"]) == ("kvall1", "", False)
    over = said(client, first, "vi sover")
    assert (over["evening"], over["next_evening"], over["ended"]) == ("kvall1", "kvall2", True)
    assert client.post(SESSIONS, json={"group": "table"}).status_code == 409
    session = client.post(SESSIONS, json={
        "group": "table", "answers": {"resume_question": "ja"}}).json()["session_id"]
    entered = client.post(f"{SESSIONS}/{session}/enter").json()
    assert "Det är morgon." in [one["text"] for one in entered["segments"]]
    assert client.get(f"{SESSIONS}/{session}/state").json()["evening"] == "kvall2"


def test_a_journal_that_holds_two_evenings_is_replayed_into_the_second(tmp_path):
    path, journal = _three(tmp_path), tmp_path / "evening.jsonl"
    _typed(path, ["vi sover"], journal_path=journal)
    _typed(path, ["ja", "vi väntar", "vi går"], journal_path=journal)
    records, game, ai = read_journal(journal), load_game(path), MockAIService()
    assert [one.to_node for one in records] == ["start", "natten", "morgonen", "morgonen", "vagen"]
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = asyncio.run(replay_journal(engine, records))
    assert (state.current_node_id, state.evening) == ("vagen", "kvall2")


# -- what the author gets wrong ---------------------------------------------------


def test_an_evening_with_none_after_it_cannot_end_in_the_next(tmp_path):
    later = {**THREE, "kvall3": {**THREE["kvall3"], "havet": NATTEN}}
    assert _issues(_three(tmp_path, later=later)) == [("scenes/kvall3/havet.yaml", (
        "the scene ends the evening 'kvall3', and no evening comes after it in game.yaml: "
        "evenings; write 'end: true' where the story is over."))]


def test_a_game_of_one_evening_has_no_next(tmp_path):
    [(file, message)] = _issues(_three(tmp_path, later={}))
    assert file == "scenes/kvall1/natten.yaml" and "the scene ends the evening 'kvall1'" in message


def test_a_scene_belongs_to_the_evening_that_comes_to_it_and_not_to_its_folder(tmp_path):
    """The first evening goes on into another folder and ends there."""
    first = {"start": KAJEN.replace("goto: natten", "goto: ombord/hytten")}
    path = _three(tmp_path, scenes=first)
    (path / "scenes" / "ombord").mkdir()
    (path / "scenes" / "ombord" / "hytten.yaml").write_text(
        "schema: galdr/scene@2\nid: hytten\n" + NATTEN, encoding="utf-8")
    package_ = compile_package(path)
    assert played_in(package_)["ombord/hytten"] == ["kvall1"]
    assert not [one for one in lint(package_) if "evening" in one]
    table = Table(path)
    table.say("vi sover")
    assert table.state.next_evening == "kvall2"


def test_lint_names_an_evening_that_nothing_leads_to(tmp_path):
    first = {"start": KAJEN, "natten": NATTEN.replace("end: evening", "end: true")}
    found = [one for one in lint(compile_package(_three(tmp_path, scenes=first))) if "evening" in one]
    assert found == [("game.yaml: the evening kvall2 is never played, since no scene that the "
                      "evening kvall1 comes to has end: evening")]


def test_lint_names_an_end_that_the_last_evening_shares(tmp_path):
    path = _three(tmp_path, later={"kvall2": {
        "morgonen": MORGONEN.replace("goto: vagen", "goto: kvall1/natten")}})
    assert [one for one in lint(compile_package(path)) if "evening" in one] == [
        ("scene kvall1/natten: it ends the evening, and the last evening, kvall2, can come to it "
         "too; the story is then over there")]


def test_several_evenings_begin_where_the_game_does(tmp_path):
    path = _three(tmp_path)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "\nstart: kvall1/start", "\nstart: kvall2/morgonen"), encoding="utf-8")
    [(file, message)] = _issues(path)
    assert file == "game.yaml" and "its first evening, 'kvall1', in kvall1/start" in message


def test_nobody_has_spoken_when_a_later_evening_begins_either(tmp_path):
    morning = MORGONEN.replace("{add: {counter.skuld: 1}}", "{damage: {amount: 1, target: speaker}}")
    later = {**THREE, "kvall2": {**THREE["kvall2"], "morgonen": morning}}
    path = _three(tmp_path, players=("Ada", "Bo"), later=later)
    with pytest.raises(PackageError, match="kvall2/morgonen"):
        load_game(path)


# -- in a playthrough -------------------------------------------------------------


def _problems(path: Path, text: str) -> list[str]:
    folder = path / "tests" / "playthroughs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "prov.yaml").write_text(f"schema: galdr/playthrough@2\nseed: 3\n{text}",
                                      encoding="utf-8")
    checked, game = open_table(path)
    return run_tests(checked, game).plays[0].problems


def test_a_playthrough_goes_on_into_the_next_evening(tmp_path):
    assert _problems(_three(tmp_path), """\
steps:
  - {say: jag tänder lampan, expect: {set: {counter.skuld: 3}}}
  - {say: vi sover, expect: {scene: kvall1/natten, ended: true, spoken: ["[narrator] Ni somnar."]}}
  - {say: vi väntar, expect: {scene: kvall2/morgonen, ended: false, set: {counter.skuld: 4}}}
  - {say: vi går, expect: {ended: true}}
  - {say: vi seglar, expect: {scene: kvall3/havet, ended: true}}
""") == []


def test_nothing_is_said_after_the_story(tmp_path):
    assert _problems(_three(tmp_path), """\
evening: kvall3
steps:
  - {say: vi seglar, expect: {ended: true}}
  - {say: vi seglar}
""") == ["step 2 (vi seglar): the evening is already over"]


def test_a_playthrough_begins_in_a_later_evening_with_the_values_it_gives(tmp_path):
    assert _problems(_three(tmp_path), """\
evening: kvall2
state: {flag.lampa: true, counter.skuld: 6}
steps:
  - {say: vi väntar, expect: {scene: kvall2/morgonen, set: {flag.lampa: true, counter.skuld: 7}}}
  - {say: vi går, expect: {ended: true}}
  - {say: vi seglar, expect: {ended: true}}
""") == []


def test_a_playthrough_begins_in_a_scene(tmp_path):
    assert _problems(_three(tmp_path), """\
scene: kvall2/vagen
steps: [{say: vi seglar, expect: {scene: kvall3/havet, ended: true}}]
""") == []


@pytest.mark.parametrize("line, said", [
    ("evening: kvall4", "'kvall4'"),
    ("scene: kvall2/skogen", "kvall2/skogen"),
    ("state: {flag.lykta: true}", "flag.lykta"),
    ("state: {counter.skuld: 10}", "counter.skuld"),
    ("state: {flag.lampa: 3}", "flag.lampa"),
])
def test_a_playthrough_is_checked_before_it_is_played(tmp_path, line, said):
    path = _three(tmp_path)
    folder = path / "tests" / "playthroughs"
    folder.mkdir(parents=True)
    (folder / "prov.yaml").write_text(
        f"schema: galdr/playthrough@2\nseed: 3\n{line}\nsteps: [{{say: hej}}]\n", encoding="utf-8")
    [(file, message)] = _issues(path)
    assert file == "tests/playthroughs/prov.yaml" and said in message
