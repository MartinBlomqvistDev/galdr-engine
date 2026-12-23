"""The map of a game: what it reads from the files, where the boxes stand and what it serves."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from galdr import cli
from galdr.edit import server
from galdr.edit.asking import Asker
from galdr.edit.layout import COLUMN, HEIGHT, WIDTH, Layout, arrange, beside
from galdr.edit.reading import Link, Reader, SceneCard, Way, draw, look, stamps

GAMES = Path(__file__).parents[2] / "packages" / "games"
HERE = "http://127.0.0.1:8790"
DARK = "prologue/the_dark"
PAST_IT = "prologue/out_of_the_dark"
CRYO = "prologue/cryo_room"

BETWEEN = """\
schema: galdr/scene@2
id: way_crushed
title: On the way
present: [narrator]
max_words: 40
direction: |-
  The player crushed the cleaning machine. One or two sentences.
route: {goto: out_of_the_dark}
"""
SPOKEN = """\
schema: galdr/scene@2
id: way_crushed
title: On the way
present: [narrator]
on_enter:
  - line: {cast: narrator, text: The machine is in pieces.}
  - set: {counter.pressure: 1}
triggers:
  - {id: onward, when: "true", do: [{line: {cast: narrator, text: You walk on.}}, {goto: cryo_room}]}
  - {id: silent, when: "true", do: [{goto: cryo_room}]}
"""
CHARGED = """\
Then it's dark again, and quiet."}
        - {goto: out_of_the_dark}"""


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """A copy of CALLOUSED to write in."""
    return Path(shutil.copytree(GAMES / "calloused", tmp_path / "calloused",
                                ignore=shutil.ignore_patterns("build", ".editor")))


@pytest.fixture(scope="module")
def asker() -> Asker:
    """CALLOUSED as it ships, on the prover's table; a turn leaves nothing behind on it."""
    return Asker(GAMES / "calloused")


def _written(game: Path) -> set[str]:
    """The scenes that have a file."""
    return {f"prologue/{path.stem}" for path in (game / "scenes" / "prologue").glob("*.yaml")}


def _scene(game: Path, name: str) -> Path:
    return game / "scenes" / "prologue" / f"{name}.yaml"


def _swap(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")


def _lead_to_between(game: Path) -> None:
    _swap(_scene(game, "the_dark"), CHARGED, CHARGED.replace("out_of_the_dark", "way_crushed"))


def _client(game: Path) -> TestClient:
    return TestClient(server.create_app(game), base_url=HERE, headers={"Origin": HERE})


def _drawn(client: TestClient) -> dict:
    """The map as the page has it once the check is done too."""
    while (drawn := client.get("/api/map").json())["checking"]:
        pass
    return drawn


def _ways(links: list[Link], source: str, target: str) -> list[Way]:
    return next((link.ways for link in links if (link.source, link.target) == (source, target)), [])


# ---- reading ----


def test_the_map_has_every_scene_and_every_way_of_calloused():
    package = GAMES / "calloused"
    scenes, links = draw(Reader(package).read(stamps(package)))
    assert {scene.ref for scene in scenes} == _written(package)
    assert sum(len(link.ways) for link in links) == sum(
        path.read_text(encoding="utf-8").count("goto: ")
        for path in (package / "scenes" / "prologue").iterdir())
    assert [(way.id, way.outcome) for way in _ways(links, DARK, PAST_IT)][-4:] == [
        ("charge_at_it", "success"), ("charge_at_it", "failure"),
        ("find_the_panel", "success"), ("find_the_panel", "failure")]


def test_a_scene_that_only_speaks_when_somebody_comes_in_is_not_empty(game):
    def read(text: str) -> tuple[SceneCard, set[tuple[str, str]]]:
        _scene(game, "way_crushed").write_text(text, encoding="utf-8")
        sources = Reader(game).read(stamps(game))
        scenes, links = draw(sources)
        card = next(scene for scene in scenes if scene.id == "way_crushed")
        return card, {(one.code, one.scene) for one in look(sources, scenes, links)}

    empty = ("empty", "prologue/way_crushed")
    card, found = read(SPOKEN)
    assert card.arrival == ["The machine is in pieces."] and empty not in found
    assert [(event.id, event.lines) for event in card.events] == [("onward", ["You walk on."])]
    _, found = read(SPOKEN.partition("on_enter:")[0] + "triggers:" + SPOKEN.partition("triggers:")[2])
    assert empty not in found
    card, found = read(BETWEEN.partition("direction:")[0] + "route: {goto: cryo_room}\n")
    assert not card.arrival and not card.events and empty in found


def test_a_fight_and_a_walk_are_ways_too():
    package = GAMES / "fixture_ship"
    _, links = draw(Reader(package).read(stamps(package)))
    home = _ways(links, "kvall1/dacket", "kvall1/kajen")
    assert {(way.kind, way.encounter, way.exit) for way in home} == {
        ("action", "dodlage", "defeat"), ("action", "dodlage", "timeout"), ("walk", "", "")}
    assert _ways(links, "kvall1/dacket", "kvall1/landgangen")[0].when == ["counter.larar >= 3"]


def test_a_scene_of_direction_alone_is_drawn_on_the_way(game):
    _lead_to_between(game)
    _scene(game, "way_crushed").write_text(BETWEEN, encoding="utf-8")
    scenes, links = draw(Reader(game).read(stamps(game)))
    assert [scene.ref for scene in scenes if scene.folded] == ["prologue/way_crushed"]
    assert [way.id for way in _ways(links, DARK, PAST_IT) if way.via == "prologue/way_crushed"] == [
        "charge_at_it"]


def test_a_detour_back_to_where_it_came_from_stays_a_scene(game):
    _lead_to_between(game)
    _scene(game, "way_crushed").write_text(BETWEEN.replace("out_of_the_dark", "the_dark"),
                                           encoding="utf-8")
    scenes, _ = draw(Reader(game).read(stamps(game)))
    assert not any(scene.folded for scene in scenes)


def test_a_half_written_file_keeps_what_it_last_held(game):
    reader = Reader(game)
    reader.read(stamps(game))
    room = _scene(game, "cryo_room")
    text = room.read_text(encoding="utf-8")
    room.write_text(text[:text.index("actions:") + 20], encoding="utf-8")
    sources = reader.read(stamps(game))
    assert sources.stale == {"scenes/prologue/cryo_room.yaml"}
    card = next(scene for scene in draw(sources)[0] if scene.ref == CRYO)
    assert card.stale and card.actions


def test_a_removed_scene_leaves_the_map(game):
    reader = Reader(game)
    reader.read(stamps(game))
    _scene(game, "cryo_room").unlink()
    assert CRYO not in reader.read(stamps(game)).scenes


def test_scenes_nothing_leads_to_or_from_are_found(game):
    _swap(_scene(game, "out_of_the_dark"), "goto: cryo_room", "goto: console_chamber")
    _swap(_scene(game, "the_fall"), "goto: the_dark", "goto: the_fall")
    sources = Reader(game).read(stamps(game))
    found = {(finding.code, finding.scene) for finding in look(sources, *draw(sources))}
    assert {("no_way_in", DARK), ("no_way_in", CRYO), ("no_way_on", "prologue/the_fall")} <= found


# ---- what the narrator reads ----


def test_a_turn_is_shown_with_what_is_written_and_what_the_narrator_is_asked(asker):
    turn = asker.turn(DARK, "make_a_sound")
    assert [(heard.source, heard.scene) for heard in turn.heard] == [
        ("written", DARK), ("narrator", DARK)]
    direction = asker.package.scenes[DARK].direction
    assert direction.splitlines()[0] in turn.heard[-1].messages[0]["content"]


def test_a_charge_that_succeeds_is_written_all_the_way_into_the_next_room(asker):
    turn = asker.turn(DARK, "charge_at_it", "success")
    assert turn.ends_in == CRYO and turn.reads() == set()
    assert [heard.scene for heard in turn.heard][:3] == [DARK, PAST_IT, CRYO]


def test_direction_on_the_way_reaches_the_narrator(game):
    _lead_to_between(game)
    _scene(game, "way_crushed").write_text(BETWEEN, encoding="utf-8")
    turn = Asker(game).turn(DARK, "charge_at_it", "success")
    asked = next(heard for heard in turn.heard if heard.source == "narrator")
    assert asked.scene == "prologue/way_crushed"
    assert "crushed the cleaning machine" in json.dumps(asked.messages)


def test_a_line_the_scene_has_no_action_for_is_answered_from_its_direction(asker):
    assert asker.turn(DARK).reads() == {DARK}


def test_an_action_that_needs_something_first_is_not_offered(asker):
    assert not asker.turn(DARK, "walk_past_it").offered


def test_direction_that_misses_its_turn_is_found(game):
    _swap(_scene(game, "the_dark"), "direction: |-\n",
          "direction: |-\n  Attack it: say how it breaks.\n")
    found = {(f.code, f.scene) for f in Asker(game).look()}
    assert ("wrong_turn", DARK) in found and ("never_read", "prologue/the_light") in found


def test_a_turn_that_fails_is_named_and_the_map_is_still_drawn(game):
    _swap(_scene(game, "the_dark"), "  - id: charge_at_it\n",
          "  - id: charge_at_it\n    available_when: 1 // counter.vikt_strength == 1\n")
    client = _client(game)
    drawn = _drawn(client)
    assert drawn["plays"] and {scene["ref"] for scene in drawn["scenes"]} == _written(game)
    failed = [finding for finding in drawn["findings"] if finding["code"] == "turn_fails"]
    assert DARK in {finding["scene"] for finding in failed}
    assert all("by zero" in finding["detail"] for finding in failed)
    turn = client.get("/api/turn", params={"scene": DARK, "action": "charge_at_it",
                                           "outcome": "success"}).json()
    assert "by zero" in turn["problem"] and not turn["heard"]


@pytest.mark.parametrize("name", sorted(path.parent.name for path in GAMES.glob("*/game.yaml")))
def test_every_game_in_the_repository_can_be_drawn_and_asked(name):
    drawn = server.Desk(GAMES / name).checked()
    assert drawn.plays and drawn.scenes
    assert "turn_fails" not in {finding.code for finding in drawn.findings}
    assert {scene.ref for scene in drawn.scenes if not scene.folded} == set(drawn.places)


# ---- where the boxes stand ----


def _apart(places: dict[str, tuple[int, int]]) -> bool:
    spots = list(places.values())
    return all(abs(x - ox) >= WIDTH or abs(y - oy) >= HEIGHT
               for i, (x, y) in enumerate(spots) for ox, oy in spots[i + 1:])


def test_no_two_boxes_overlap():
    for name in ("calloused", "fixture_ship"):
        package = GAMES / name
        sources = Reader(package).read(stamps(package))
        scenes, links = draw(sources)
        places = arrange([scene.ref for scene in scenes], links, sources.game.start)
        assert len(places) == len(scenes)
        assert _apart(places)


def test_a_loop_and_a_scene_on_its_own_get_places():
    links = [Link(source=a, target=b, ways=[]) for a, b in ("ab", "bc", "ca", "cc")]
    places = arrange(["a", "b", "c", "d"], links, "a")
    assert set(places) == set("abcd") and _apart(places)


def test_a_new_scene_stands_beside_its_source_and_nothing_else_moves(tmp_path):
    layout = Layout(tmp_path)
    old = layout.places("e", ["e/a", "e/b"], [Link(source="e/a", target="e/b", ways=[])], "e/a")
    links = [Link(source="e/a", target="e/b", ways=[]), Link(source="e/b", target="e/c", ways=[])]
    new = layout.places("e", ["e/a", "e/b", "e/c"], links, "e/a")
    assert {scene: new[scene] for scene in old} == old
    assert new["e/c"] == (old["e/b"][0] + COLUMN, old["e/b"][1])


def test_a_scene_saved_before_its_way_moves_beside_it_once_the_way_is_there(tmp_path):
    layout = Layout(tmp_path)
    alone = layout.places("e", ["e/a"], [], "e/a")
    layout.places("e", ["e/a", "e/c"], [], "e/a")
    link = Link(source="e/a", target="e/c", ways=[])
    assert layout.places("e", ["e/a", "e/c"], [link], "e/a")["e/c"] == beside(
        alone["e/a"], [alone["e/a"]])


def test_a_scene_somebody_moved_stays_there_when_its_way_is_written(tmp_path):
    layout = Layout(tmp_path)
    layout.places("e", ["e/a"], [], "e/a")
    layout.places("e", ["e/a", "e/c"], [], "e/a")
    layout.move("e", {"e/c": (5000, 40)})
    link = Link(source="e/a", target="e/c", ways=[])
    assert layout.places("e", ["e/a", "e/c"], [link], "e/a")["e/c"] == (5000, 40)
    assert Layout(tmp_path).places("e", ["e/c"], [], "")["e/c"] == (5000, 40)


# ---- the server ----


def test_the_map_is_sent_once_until_a_file_changes(game):
    client = _client(game)
    first = _drawn(client)
    assert first["plays"] and {scene["ref"] for scene in first["scenes"]} == _written(game)
    seen = first["revision"]
    assert client.get("/api/map", params={"seen": seen}).json() == {"revision": seen}
    _swap(_scene(game, "the_fall"), "title: ", "title: New ")
    assert client.get("/api/map", params={"seen": seen}).json()["revision"] > seen


def test_a_change_is_drawn_before_it_is_checked(game):
    client = _client(game)
    _drawn(client)
    _lead_to_between(game)
    first = client.get("/api/map").json()
    assert first["checking"] and "prologue/way_crushed" in first["places"]
    assert first["plays"] and not first["issues"]  # what the last check said
    then = client.get("/api/map", params={"seen": first["revision"]}).json()
    assert not then["checking"] and not then["plays"] and then["issues"]


def test_a_new_scene_shows_up_where_its_way_already_pointed(game):
    client = _client(game)
    before = _drawn(client)["places"]
    _swap(_scene(game, "the_dark"), CHARGED, CHARGED.replace("out_of_the_dark", "new_room"))
    waiting = _drawn(client)
    assert not waiting["plays"]
    assert waiting["issues"][0]["scene"] == DARK and waiting["issues"][0]["line"]
    _scene(game, "new_room").write_text(
        BETWEEN.replace("way_crushed", "new_room") + 'opening:\n- narrator: "A room."\n',
        encoding="utf-8")
    after = _drawn(client)
    assert after["plays"]
    assert after["places"]["prologue/new_room"] == waiting["places"]["prologue/new_room"]
    assert {ref: after["places"][ref] for ref in before} == before


def test_a_broken_file_is_named_and_the_map_stays(game):
    client = _client(game)
    client.get("/api/map")
    _scene(game, "cryo_room").write_text("schema: galdr/scene@2\nid: [", encoding="utf-8")
    drawn = _drawn(client)
    assert not drawn["plays"] and {scene["ref"] for scene in drawn["scenes"]} == _written(game)
    assert {issue["file"] for issue in drawn["issues"]} == {"scenes/prologue/cryo_room.yaml"}
    assert client.get("/api/turn", params={"scene": DARK}).status_code == 409


def test_a_package_that_never_could_be_read_still_gives_a_map(game):
    (game / "game.yaml").write_text("schema: [", encoding="utf-8")
    drawn = _drawn(_client(game))
    assert drawn["title"] == "calloused"
    assert {scene["ref"] for scene in drawn["scenes"]} == _written(game)
    assert drawn["issues"][0]["file"] == "game.yaml"


def test_a_moved_box_is_kept_and_no_package_file_is_touched(game):
    files = stamps(game)
    client = _client(game)
    client.get("/api/map")
    assert not (game / ".editor").exists()
    moved = {"part": "prologue", "places": {DARK: [12, 34], "prologue/no_such": [1, 1]}}
    assert client.post("/api/places", json=moved).status_code == 204
    kept = json.loads((game / ".editor" / "prologue.layout.json").read_text(encoding="utf-8"))
    assert kept["scenes"]["the_dark"] == [12, 34] and "no_such" not in kept["scenes"]
    assert _drawn(_client(game))["places"][DARK] == [12, 34]
    assert client.post("/api/arrange", json={"part": "prologue"}).json()[DARK] != [12, 34]
    assert stamps(game) == files
    assert cli.main(["validate", str(game)]) == 0


def test_only_the_maps_own_page_can_change_it(game):
    client = _client(game)
    body = {"part": "prologue"}
    other = client.post("/api/arrange", json=body, headers={"Origin": "http://evil.example"})
    assert other.status_code == 403
    assert client.get("/api/map", headers={"Host": "evil.example"}).status_code == 400
    assert client.post("/api/arrange", json={"part": "../../out"}).status_code == 404
    assert not (game / ".editor").exists()


def test_a_turn_is_served_and_an_unknown_one_is_not(game):
    client = _client(game)
    asked = {"scene": DARK, "action": "charge_at_it", "outcome": "success"}
    assert client.get("/api/turn", params=asked).json()["ends_in"] == CRYO
    for wrong in ({"scene": "prologue/none"}, {**asked, "action": "fly"}, {**asked, "outcome": ""},
                  {"scene": DARK, "to": "prologue/none"}):
        assert client.get("/api/turn", params=wrong).status_code == 404


def test_the_page_loads_nothing_from_elsewhere(game):
    client = _client(game)
    for path in ("/", "/map.css", "/map.js", "/words.js"):
        page = client.get(path)
        assert page.status_code == 200
        assert "https://" not in page.text
        assert page.headers["Content-Security-Policy"].startswith("default-src 'self'")


def test_edit_wants_a_package_folder(tmp_path, capsys):
    assert cli.main(["edit", str(tmp_path)]) == 2
    assert "no game.yaml here" in capsys.readouterr().err
