"""A party of several player characters: names in prompts, the speaker and the start."""

import pytest
from galdr.pkg.loader import PackageError
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package, spoken

STATE = """\
counters:
  klocka: {start: 0, min: 0, max: 9}
  vikt_wisdom: {start: 0, min: 0, max: 9}
"""

SCENE = """\
title: Kajen
direction: En kaj.
actions:
  - {id: vanta, label: Vänta på båten, do: [{add: {counter.klocka: 1}}]}
"""


def _play(tmp_path, scenes=None, players=("Ada", "Bo"), state=STATE, **options):
    return Table(package(tmp_path, scenes or {"start": SCENE}, players=players, state=state),
                 **options)


def test_the_intent_prompt_names_each_earlier_line_by_its_seat(tmp_path):
    intent = MockAIService(responses=["none", "none", "none"])
    table = _play(tmp_path, intent=intent)
    table.say("hej där", seat="Ada")
    table.say("vad är det här", seat="bo")
    table.say("hör ni något")
    prompt = intent.requests[-1][0]["content"]
    assert 'Ada: "hej där"' in prompt and 'Bo: "vad är det här"' in prompt
    assert "Talare: Spelaren\n" in prompt


def test_a_scene_without_an_opening_greets_the_whole_party(tmp_path):
    table = _play(tmp_path)
    assert len(table.opening.segments) == 1
    assert "Ada och Bo kommer hit." in table.prompt


def test_a_route_into_a_scene_without_an_opening_greets_the_whole_party(tmp_path):
    table = _play(tmp_path, {
        "start": "title: Kajen\nopening: [{narrator: Kajen är tyst.}]\nroute: {goto: hall}\n",
        "hall": "title: Hallen\n",
    })
    assert [who for who, _ in spoken(table.opening)] == ["Berättaren", "Berättaren"]
    assert "Ada och Bo kommer hit." in table.prompt


@pytest.mark.parametrize("scene, state", [
    (SCENE + "triggers: [{id: ras, when: 'true', once: true, do: [{damage: {amount: 3}}]}]\n",
     STATE),
    (SCENE, STATE + "hooks: {after_turn: [{damage: {amount: 3}}]}\n"),
], ids=["trigger", "after_turn"])
def test_a_trigger_and_a_hook_act_on_the_player_character_who_took_the_turn(
    tmp_path, scene, state,
):
    table = _play(tmp_path, {"start": scene}, state=state)
    table.choose("vanta", seat="Bo")
    assert {name: pc.hp for name, pc in table.state.party.items()} == {"ada": 10, "bo": 7}


def test_the_next_scenes_on_enter_acts_on_the_player_character_who_took_the_turn(tmp_path):
    table = _play(tmp_path, {
        "start": "title: Kajen\nactions: [{id: ga, label: Gå, do: [{goto: hall}]}]\n",
        "hall": "title: Hallen\non_enter: [{grant: {name: Lampa}}]\n",
    })
    table.choose("ga", seat="Bo")
    assert [item.name for item in table.state.party["bo"].inventory] == ["Lampa"]
    assert table.state.party["ada"].inventory == []


def test_a_condition_on_a_weight_reads_the_speakers_and_does_not_hold_without_one(tmp_path):
    scene = (
        "title: Kajen\nactions:\n"
        "  - {id: tank, label: Tänk, do: [{add: {counter.vikt_wisdom: 2}}]}\n"
        "  - {id: rad, label: Ge råd, available_when: 'counter.vikt_wisdom >= 2', do: []}\n"
        "triggers: [{id: t, when: 'counter.vikt_wisdom >= 2', once: true,"
        " do: [{add: {counter.klocka: 1}}]}]\n"
    )
    table = _play(tmp_path, {"start": scene})
    assert [a["id"] for a in table.opening.available_actions] == ["tank"]
    after = table.choose("tank", seat="Ada")
    assert [a["id"] for a in after.available_actions] == ["tank", "rad"]
    assert table.state.variables["counter.klocka"] == 1
    assert [a["id"] for a in table.say("jaha", seat="Bo").available_actions] == ["tank"]


def test_a_menu_condition_on_the_speakers_name_does_not_hold_until_somebody_speaks(tmp_path):
    table = _play(tmp_path, {"start": (
        "title: Kajen\nactions:\n"
        "  - {id: ro, label: Ro, available_when: \"speaker.name == 'Bo'\", do: []}\n"
        "  - {id: styr, label: Styr, available_when: \"not (speaker.name == 'Bo')\", do: []}\n"
        "  - {id: vanta, label: Vänta, do: []}\n")})
    assert [a["id"] for a in table.opening.available_actions] == ["vanta"]
    assert [a["id"] for a in table.say("jaha", seat="Bo").available_actions] == ["ro", "vanta"]
    assert [a["id"] for a in table.say("jaha", seat="Ada").available_actions] == ["styr", "vanta"]


@pytest.mark.parametrize("scenes, state, message", [
    ({"start": "title: K\non_enter: [{damage: {amount: 1}}]\n"}, STATE, "damage needs a target"),
    ({"start": "title: K\nroute: {goto: hall}\n",
      "hall": "title: H\non_enter: [{if: 'true', then: [{grant: {name: Lampa}}]}]\n"},
     STATE, "grant needs a target"),
    ({"start": SCENE}, STATE + "hooks: {on_session_start: [{add: {counter.vikt_wisdom: 1}}]}\n",
     "an ability weight belongs to"),
    ({"start": SCENE}, STATE + "hooks: {on_scene_enter: [{crystallize: {}}]}\n",
     "crystallize needs a target"),
], ids=["first scene", "route", "session start", "scene enter"])
def test_an_effect_on_the_speaker_stops_the_load_where_nobody_has_spoken(
    tmp_path, scenes, state, message,
):
    with pytest.raises(PackageError) as excinfo:
        _play(tmp_path, scenes, state=state)
    assert any(message in issue.message for issue in excinfo.value.issues)


def test_the_same_effects_with_a_target_or_one_player_character_play_from_the_start(tmp_path):
    named = {"start": "title: K\non_enter: [{damage: {amount: 1, target: bo}}]\n"}
    assert _play(tmp_path / "a", named).state.party["bo"].hp == 9
    alone = {"start": "title: K\non_enter: [{damage: {amount: 1}}]\n"}
    assert _play(tmp_path / "b", alone, players=("Ada",)).state.party["ada"].hp == 9
