"""How the narrator is briefed for a turn: ``direction.version`` 1 and 2."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.pkg.compiler import compile_package
from galdr.pkg.loader import PackageError

from tests.small_game import Table, package

STUGAN = """\
title: Stugan
present: [narrator, torga]
direction: Torga sitter vid elden.
opening:
  - narrator: "Det brinner i spisen."
  - torga: "Ni kommer sent."
actions:
  - id: tigg
    label: Be Torga om bröd
    examples: [ge oss bröd]
    do:
      - line: {cast: torga, text: "Det finns inget bröd."}
  - id: smyg
    label: Smyg ut
    examples: [vi smyger ut]
    check: {use: skill_check, ability: dexterity, dc: 1}
    outcomes:
      success: [{goto: skogen}]
      failure: [{goto: skogen}]
  - id: lyssna
    label: Lyssna vid dörren
    examples: [jag lyssnar vid dörren]
    check: {use: skill_check, ability: wisdom, dc: 1}
    outcomes:
      success: [{line: {cast: narrator, text: "Någon går därute."}}]
      failure: [{line: {cast: narrator, text: "Du hör bara elden."}}]
"""
SKOGEN = """\
title: Skogen
present: [narrator, olle]
direction: Olle väntar under granen.
opening:
  - narrator: "Det snöar i skogen."
  - olle: "Där är ni ju."
actions:
  - {id: vanta, label: Vänta, examples: [vi väntar]}
"""


BRON = """\
title: Bron
present: [narrator, torga]
direction: Bron är gammal.
opening:
  - narrator: "Ni står vid en bro."
actions:
  - id: ga_over
    label: Gå över bron
    examples: [vi går över]
    confirm: true
    do: [{set: {flag.bron: over}}]
  - id: kasta
    label: Kasta en sten
    examples: [jag kastar en sten]
    do:
      - set: {flag.sten: kastad}
      - line: {cast: narrator, text: "Stenen försvinner i vattnet."}
triggers:
  - {id: natten, when: "scene.player_turns >= 6", do: [{goto: skogen}]}
"""
LAGET = """\
flags:
  bron: {type: enum, values: [hel, over], default: hel, narrator: {hel: Bron är hel., over: Gruppen är över bron.}}
  sten: {type: enum, values: [kvar, kastad], default: kvar, narrator: {kastad: Stenen ligger i vattnet.}}
"""


def _bridge(tmp_path: Path, extra: str = "") -> Table:
    path = package(tmp_path, {"start": BRON, "skogen": SKOGEN}, state=LAGET,
                   players=("Ada", "Bo"))
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "direction:\n", "direction:\n  version: 2\n") + extra, encoding="utf-8")
    return Table(path)


def _table(tmp_path: Path, version: int | None, one_voice: bool = False) -> Table:
    path = package(tmp_path, {"start": STUGAN, "skogen": SKOGEN})
    game = path / "game.yaml"
    text = game.read_text(encoding="utf-8")
    assert "direction:\n" in text
    if version is not None:
        fields = f"  version: {version}\n" + ("  one_voice: true\n" if one_voice else "")
        game.write_text(text.replace("direction:\n", f"direction:\n{fields}"), encoding="utf-8")
    return Table(path)


def _asked(table: Table) -> tuple[str, list[str], str]:
    system, *history, user = [m["content"] for m in table.ai.last_messages]
    return system, history, user


def test_version_2_tags_the_history_and_asks_for_tagged_passages(tmp_path):
    table = _table(tmp_path, 2)
    table.say("hur mår du")
    system, history, user = _asked(table)
    assert "## Format\nBörja varje stycke med taggen för den som talar" in system
    assert "Taggarna i scenen: [narrator], [torga]." in system
    assert history == ["[narrator] Det brinner i spisen.", "[torga] Ni kommer sent."]
    assert user.endswith("Högst 60 ord den här gången.")


def test_version_2_gives_what_the_turn_has_said_after_the_players_line(tmp_path):
    table = _table(tmp_path, 2)
    table.say("ge oss bröd")
    _, history, user = _asked(table)
    assert "[torga] Det finns inget bröd." not in history
    line, said = user.index("ge oss bröd"), user.index("[torga] Det finns inget bröd.")
    assert line < user.index("Det här har redan sagts högt") < said


def test_version_2_tells_an_outcome_in_the_scene_it_happened_in(tmp_path):
    table = _table(tmp_path, 2)
    table.ai.mock_reply("[torga] Hör ni dörren? [narrator] Ni kommer ut.")
    result = table.say("vi smyger ut")
    system, _, user = _asked(table)
    assert "## Scenen: Stugan" in system and "Olle väntar" not in system
    assert "De lämnar platsen nu" in user and "Scenens skrivna öppning" not in user
    assert [s.speaker for s in result.segments] == ["Torga", "Berättaren", "Berättaren", "Olle"]
    assert not result.guard_events


def test_version_2_answers_a_free_line_from_what_the_scene_has(tmp_path):
    table = _table(tmp_path, 2)
    table.say("finns det en röd knapp på spisen")
    system, _, user = _asked(table)
    assert "Hitta aldrig på saker" in system
    assert "Ingen handling har avgjorts" not in user
    offered = user.index("Det här går att göra här just nu.")
    assert user.index("Repliken är ingen av handlingarna") < offered
    assert user[offered:].splitlines()[1:3] == ["- Be Torga om bröd", "- Smyg ut"]
    table.say("ge oss bröd")
    assert "Det här går att göra här" not in _asked(table)[2]


@pytest.mark.parametrize("version", [1, 2])
def test_version_2_says_what_the_players_asked_as_they_come_to_a_room_again(tmp_path, version):
    path = package(tmp_path, {
        "start": "title: Hallen\nlocation: hall\nexits: {gard: gard}\nopening: [{narrator: En hall.}]\n",
        "gard": "title: Gården\nlocation: gard\nexits: {hall: start}\nopening: [{narrator: En gård.}]\n",
    }, game="rooms:\n  hall: {name: hallen}\n  gard: {name: gården}\n")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "direction:\n", f"direction:\n  version: {version}\n"), encoding="utf-8")
    table = Table(path)
    table.say("vi går ut på gården")
    table.say("gå till hallen")
    user = _asked(table)[2]
    assert "[Ankomst]" in user
    assert ("gå till hallen\n\n[Ankomst]" in user) is (version == 2)
    assert ("Säg i en eller två meningar vad som syns" in user) is (version == 2)


@pytest.mark.parametrize("version", [1, 2])
def test_version_2_leaves_the_result_out_when_a_written_line_has_told_it(tmp_path, version):
    table = _table(tmp_path, version)
    result = table.say("jag lyssnar vid dörren")
    assert result.resolution.dice is not None
    assert ("Resultat (" in _asked(table)[2]) is (version == 1)


@pytest.mark.parametrize("version", [1, 2])
def test_version_2_does_not_say_that_it_happens_when_a_written_line_has_told_it(tmp_path, version):
    table = _table(tmp_path, version)
    table.say("ge oss bröd")
    assert ("Resultat: det sker" in _asked(table)[2]) is (version == 1)


def test_version_2_tells_the_result_of_a_roll_nothing_written_has_told(tmp_path):
    table = _table(tmp_path, 2)
    table.say("vi smyger ut")
    assert "Resultat (" in _asked(table)[2]


def test_version_2_puts_the_players_names_and_the_engines_answers_in_the_history(tmp_path):
    table = _bridge(tmp_path)
    table.say("vi går över", seat="Ada")
    table.say("håller den", seat="Bo")
    _, history, user = _asked(table)
    assert history[1:] == ["Ada: vi går över", "[narrator] Gå över bron, stämmer det?"]
    assert "Bo: håller den" in user


def test_version_2_says_what_the_table_knows_already(tmp_path):
    table = _bridge(tmp_path)
    table.say("det är kallt", seat="Ada")
    assert "sten" not in _asked(table)[2].split("Rollpersonerna")[0]
    table.say("jag kastar en sten", seat="Ada")
    _, _, user = _asked(table)
    known = "Det här vet spelarna redan. Nämn det bara när repliken handlar om det:"
    assert f"## Läget\nStenen ligger i vattnet.\n{known}\nBron är hel." in user
    table.say("det är kallt", seat="Bo")
    assert f"## Läget\n{known}\nBron är hel.\nStenen ligger i vattnet." in _asked(table)[2]


def test_version_2_keeps_the_answer_short_when_a_written_line_has_told_it(tmp_path):
    table = _bridge(tmp_path)
    table.say("jag kastar en sten och ropar", seat="Ada")
    _, _, user = _asked(table)
    assert "Bara den här handlingen har skett." in user
    assert user.endswith("Högst 25 ord den här gången.")


def test_version_2_counts_the_history_in_turns(tmp_path):
    table = _bridge(tmp_path, "turn_policy: {history_turns: 1}\n")
    table.say("jag kastar en sten", seat="Ada")
    table.say("det plaskar", seat="Bo")
    _, history, _ = _asked(table)
    assert history[:2] == ["Ada: jag kastar en sten", "[narrator] Stenen försvinner i vattnet."]
    assert len(history) == 3


def test_version_2_answers_a_line_before_a_trigger_moves_the_group(tmp_path):
    table = _bridge(tmp_path)
    for line in ("ett", "två", "tre", "fyra", "fem"):
        table.say(line, seat="Ada")
    result = table.say("jag sjunger", seat="Ada")
    system, _, user = _asked(table)
    assert "## Scenen: Bron" in system and "Ada: jag sjunger" in user
    assert "De lämnar platsen nu" in user and "Det här går att göra här" not in user
    assert [s.source for s in result.segments] == ["generated", "authored", "authored"]


@pytest.mark.parametrize(("line", "to"), [
    ("Torga, är det långt?", "Torga"),
    ("är det långt?", "Torga"),
    ("Bo, ser du något?", None),
    ("kom nu, Bo!", None),
    ("är Bo skadad?", "Torga"),
    ("Bo, fråga Torga om bron", "Torga"),
    ("Olle, var är du?", None),
])
def test_version_2_hears_when_a_line_is_for_another_player(tmp_path, line, to):
    table = _bridge(tmp_path)
    table.say("Torga, hej", seat="Ada")
    table.say(line, seat="Ada")
    assert ("Repliken riktades till Torga." in _asked(table)[2]) == (to is not None)


def test_version_2_forgets_who_was_talked_to_in_a_new_scene(tmp_path):
    table = _table(tmp_path, 2)
    table.say("Torga, hej")
    table.say("vi smyger ut")
    seats = table.engine._seats[table.state.session_id]
    assert not seats.last_addressee and seats.table_speaker == "olle"


def test_one_voice_has_the_narrators_tag_alone(tmp_path):
    table = _table(tmp_path, 2, one_voice=True)
    table.ai.mock_reply('[narrator] Elden sprakar. [torga] "Nej", säger Torga.')
    result = table.say("hur mår du")
    system, _, _ = _asked(table)
    assert "Taggarna i scenen: [narrator]." in system
    assert {s.speaker for s in result.segments} == {"Berättaren"}
    assert not result.guard_events


def test_one_voice_needs_version_2(tmp_path):
    path = package(tmp_path, {"start": STUGAN, "skogen": SKOGEN})
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "direction:\n", "direction:\n  one_voice: true\n"), encoding="utf-8")
    with pytest.raises(PackageError, match="one_voice needs version: 2"):
        compile_package(path)


@pytest.mark.parametrize("version", [None, 1])
def test_version_1_is_as_before(tmp_path, version):
    table = _table(tmp_path, version)
    table.say("ge oss bröd")
    system, history, user = _asked(table)
    assert "## Format" not in system
    assert history[-1] == "Torga: Det finns inget bröd."
    assert "redan sagts" not in user and "ord den här gången" not in user
    table.say("vi smyger ut")
    system, _, user = _asked(table)
    assert "## Scenen: Skogen" in system and "Scenens skrivna öppning följer." in user
    table.say("finns det en röd knapp här")
    system, _, user = _asked(table)
    assert "Ingen handling har avgjorts" in user and "Hitta aldrig på saker" not in system


def test_a_package_without_the_field_keeps_its_hash(tmp_path):
    compiled = compile_package(package(tmp_path, {"start": STUGAN, "skogen": SKOGEN}))
    assert "version" not in compiled.model_dump(exclude_none=True)["game"]["direction"]
