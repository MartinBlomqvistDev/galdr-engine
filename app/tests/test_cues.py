"""The sounds a turn asks its client to play, among what is said."""

from pathlib import Path

import pytest
from galdr.core.turn import InputEvent, SegmentKind
from galdr.pkg.compiler import compile_package
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError

from tests.small_game import Table, package
from tests.test_announcer import _aloud, _fight
from tests.test_tactics import SWORD, _tabled
from tests.test_window import WAITS

HAS = "schema: galdr/voices@2\nvoices:\n  narrator: {bind: {mock: {voice: narrator}}}\n"
CUES = "system:\n  cues: {dice: En tärning på ett träbord., turn: En låg klocka.}\n"
LYFT = """\
  - id: lyft
    label: Lyft
    narration: Någon lyfter.
    check: {use: ability_check, ability: strength, dc: 12}
    outcomes: {success: [], failure: []}
"""


def _hall(tmp_path: Path, *actions: str, cues: str = CUES, line: str = WAITS,
          more: str = "") -> Path:
    path = package(tmp_path, {"start": f"title: Hallen\n{more}actions:\n{''.join(actions)}"},
                   players=("Ada", "Bo"), game=f"\n{line}")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    (path / "voices.yaml").write_text(HAS + cues, encoding="utf-8")
    return path


def _heard(result) -> list[str]:
    """The kinds of what is said and the sounds, in the order the table hears them."""
    heard = [str(getattr(one.kind, "value", one.kind)) for one in result.segments]
    for cue in reversed(result.cues):
        heard.insert(cue.before, cue.id)
    return heard


def test_the_dice_sound_between_the_read_back_and_the_verdict(tmp_path):
    table = Table(_hall(tmp_path, LYFT))
    asked = table.choose("lyft", seat="Ada")
    assert asked.window is not None and not asked.cues  # nothing is rolled yet
    rolled = table.play(InputEvent.let_go())
    kinds = _heard(rolled)
    assert kinds[:2] == ["dice", SegmentKind.ANNOUNCER.value]
    assert [cue.model_dump() for cue in rolled.cues] == [{"id": "dice", "before": 0}]


def test_a_game_without_the_sound_hears_nothing(tmp_path):
    table = Table(_hall(tmp_path, LYFT, cues=""))
    table.choose("lyft", seat="Ada")
    assert not table.play(InputEvent.let_go()).cues


def test_the_dice_sound_without_an_announcer(tmp_path):
    rolled = Table(_hall(tmp_path, LYFT, line="")).choose("lyft", seat="Ada")
    assert _heard(rolled)[0] == "dice"


def test_a_scene_plays_a_sound_where_it_stands_among_the_lines(tmp_path):
    ring = ("  - {id: ring, label: Ring, narration: Någon ringer., do: [{line: {cast: narrator, "
            "text: Ett.}}, {cue: {id: turn}}, {line: {cast: narrator, text: Två.}}, "
            "{cue: {id: dice, last: true}}]}\n")
    table = Table(_hall(tmp_path, ring))
    rung = table.choose("ring", seat="Ada")
    said = [one.text for one in rung.segments]
    first = said.index("Ett.")
    assert said[first + 1] == "Två."
    assert [(cue.id, cue.before) for cue in rung.cues] == [
        ("turn", first + 1), ("dice", len(said))]


@pytest.mark.parametrize("more", [
    "on_enter: [{cue: {id: klocka}}]\n",
    "triggers: [{id: ring, when: 'true', do: [{cue: {id: klocka}}]}]\n",
])
def test_a_sound_the_game_does_not_have_stops_the_package(tmp_path, more):
    with pytest.raises(PackageError, match="the sound 'klocka' does not exist"):
        compile_package(_hall(tmp_path, LYFT, more=more))


def test_a_sound_nothing_plays_is_warned_of(tmp_path):
    path = _hall(tmp_path, LYFT, cues=CUES.replace("turn:", "tur:"))
    assert [line for line in lint(compile_package(path)) if "sound" in line] == [
        "voices.yaml has the sound tur, and nothing plays it"]


def test_a_fight_sounds_for_each_roll_and_for_whose_turn_it_is(tmp_path):
    path = _aloud(_tabled(tmp_path, SWORD), WAITS)
    voices = path / "voices.yaml"
    voices.write_text(voices.read_text(encoding="utf-8") + CUES, encoding="utf-8")
    table, _ = _fight(path, [3, 4], ada=9, bo=4)
    said, told = SegmentKind.ANNOUNCER.value, SegmentKind.NARRATION.value
    assert not table.choose("attack/varja/vakt", seat="Ada").cues  # the roll waits
    missed = table.play(InputEvent.let_go())
    assert missed.announced == ["attack_missed", "turn"]
    assert _heard(missed) == ["dice", said, told, "turn", said]
    # The guard strikes after Bo, and its die sounds between whom it strikes at and how it went.
    guard = table.choose("pass_turn", seat="Bo")
    assert guard.announced == ["attack", "attack_missed", "turn"]
    assert _heard(guard) == [said, "dice", said, told, "turn", said]
