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
