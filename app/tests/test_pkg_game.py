"""A compiled game package as the engine plays it: its scenes as nodes, its rules as data."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.state import Character, GameState
from galdr.core.turn import InputEvent
from galdr.pkg.compiler import compile_package, write_compiled
from galdr.pkg.game import Game, load_game
from galdr.pkg.lang import load_lang, ruleset_word_issues
from galdr.pkg.loader import PackageError
from galdr.rules import context, rulesets
from galdr.rules.play import PackageRules
from galdr.rules.rng import ForcedRng
from galdr.rules.rulesets import CLASSIC, RULESET_ROOT, load_ruleset
from galdr.runtime.journal import TurnJournal, read_journal
from galdr.services.mock_service import MockAIService

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_SHIP = ROOT / "packages" / "games" / "fixture_ship"
SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"
SECRET_LINE = "Hon sa att Märta sålde själv tre lårar av lasten."
CHECK = "actions: [{id: a, label: A, check: {use: skill_check, ability: strength, dc: 9},"

STATE = """\
schema: galdr/state@2
counters:
  pressure: {start: 0, min: 0, max: 10}
  lo_trust: {start: 3, min: 0, max: 5}
  vikt_wisdom: {start: 0, min: 0, max: 1000}
  vikt_strength: {start: 0, min: 0, max: 1000}
  besok_hallen: {start: 0, min: 0, max: 1000}
flags:
  sett: {type: bool, default: false}
  dorr: {type: enum, values: [unset, oppen, stangd], default: unset}
  time_of_day: {type: enum, values: [morning, dawn], default: morning}
flag_start: legacy_unset
"""

START = """\
schema: galdr/scene@2
id: start
title: Hallen
direction: Ett kallt rum.
legacy:
  tone: Kallt och tyst.
  biome: {name: Hallen, description: Stenväggar., ambient_tags: [damm], pressure_base: 2}
opening:
  - narrator: Det är mörkt.
on_enter:
  - {set: {flag.time_of_day: dawn}}
  - {add: {counter.besok_hallen: 1}}
  - {add: {counter.pressure: 1}}
actions:
  - id: titta
    label: Titta runt
    narration: Någon tittar runt.
    available_when: "not flag.sett and counter.lo_trust >= 1"
    do:
      - {set: {flag.sett: true}}
      - {grant: {name: Nyckel, description: En rostig nyckel.}}
      - {add: {counter.vikt_wisdom: 3}}
      - {add: {counter.vikt_strength: 15}}
  - id: bryt
    label: Bryt upp dörren
    narration: Någon bryter upp dörren.
    available_when: "flag.dorr == 'stangd'"
    check: {use: skill_check, ability: strength, dc: 12}
    outcomes:
      success:
        - {set: {flag.dorr: oppen}}
        - {add: {counter.lo_trust: -1}}
        - {add: {counter.vikt_strength: 20}}
        - {goto: gangen}
      failure:
        - {damage: {amount: 3}}
        - {add: {counter.vikt_strength: 20}}
"""

GANGEN = """\
schema: galdr/scene@2
id: gangen
title: Gången
present: [narrator]
voices: {narrator: viskning}
enter_when: "counter.pressure <= 9"
unmatched_input: listen
outcome_on_scripted_entry: opening_only
route: {goto: slutet, pause: 2.0}
on_enter:
  - {heal: {amount: 2}}
"""

SLUTET = """\
schema: galdr/scene@2
id: slutet
title: Slutet
end: true
on_enter:
  - {save: {slot: kvall1_slut, line: Sparat.}}
  - crystallize: {}
"""

VOICES = """\
schema: galdr/voices@2
voices:
  narrator: {tempo: 0.95, reverb: 0.2, bind: {mock: {voice: narrator}}}
  viskning: {tempo: 0.85, pitch: -0.05, reverb: 0.35, emotion: whisper}
"""


def _package(tmp_path: Path, files: dict[str, str]) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "scenes" / "kvall1" / "start.yaml").unlink()
    for rel, text in files.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return target


def _legacy_game(tmp_path: Path) -> Path:
    package = _package(tmp_path, {
        "state.yaml": STATE,
        "voices.yaml": VOICES,
        "scenes/kvall1/start.yaml": START,
        "scenes/kvall1/gangen.yaml": GANGEN,
        "scenes/kvall1/slutet.yaml": SLUTET,
    })
    game = package / "game.yaml"
    text = game.read_text(encoding="utf-8").replace("language: sv-SE", "language: en-GB")
    game.write_text(text + "narrator_input: legacy\n", encoding="utf-8")
    return package


def _engine(
    game: Game, replies: list[str] | None = None, **kwargs
) -> tuple[GaldrEngine, MockAIService]:
    ai = MockAIService(replies=replies)
    return GaldrEngine(game.scenario, ai, ai, package=game.package, **kwargs), ai


def test_every_scene_becomes_a_node_without_conditions_or_consequences(tmp_path):
    game = load_game(_legacy_game(tmp_path))
    scenario = game.scenario
    assert (scenario.start_node, scenario.end_nodes) == ("start", ["slutet"])
    assert scenario.narrator_input == "legacy" and scenario.checkpoint_line == "Sparat."
    start, gangen, slutet = (scenario.nodes[n] for n in ("start", "gangen", "slutet"))
    assert (start.system_prompt, start.context_hint, start.opening_text) == (
        "Ett kallt rum.", "Kallt och tyst.", "Det är mörkt.",
    )
    assert start.biome is not None
    assert (start.biome.name, start.biome.pressure_base) == ("Hallen", 2)
    titta, bryt = start.actions
    assert (titta.label, titta.description) == ("Titta runt", "Någon tittar runt.")
    assert bryt.label == "Bryt upp dörren"
    for node in (start, gangen, slutet):
        assert node.on_enter == [] and node.entry_conditions == [] and not node.is_checkpoint
        for action in node.actions:
            assert action.conditions == [] and action.consequences == []
            assert action.failure_consequences == [] and action.stat_weights == {}
            assert action.skill_check is None and action.target_node == ""
    assert (gangen.auto_next, gangen.auto_delay_seconds) == ("slutet", 2.0)
    assert (gangen.voice.emotion, gangen.voice.tempo, gangen.voice.character_name) == (
        "whisper", 0.85, "Berättaren",
    )
    assert (gangen.unmatched_input, gangen.narrate_outcome_on_entry) == ("listen", False)
    assert game.package is not None and game.package.scene_refs["gangen"] == "kvall1/gangen"


def test_the_packages_rules_decide_what_is_offered_and_what_happens(tmp_path):
    engine, _ = _engine(load_game(_legacy_game(tmp_path)))
    state = engine.create_session(rng_seed=1)
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    assert result.effects == [
        "The time is now dawn", "You visited hallen", "pressure rose to 1",
    ]
    # Flags start unset, as in format 1: neither `not flag.sett` nor
    # `flag.dorr == 'stangd'` holds yet.
    assert result.available_actions == []
    state.narrative_flags.set_flag("sett", False)
    offered = engine.read_turn(state.session_id).available_actions
    assert [a["id"] for a in offered] == ["titta"]
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("titta")))
    assert result.effects == ["Flag 'sett' set to True", "You got: Nyckel"]
    assert state.character.stat_accumulator == {"wisdom": 0.3, "strength": 1.5}
    assert [i.name for i in state.character.inventory] == ["Nyckel"]
    assert result.available_actions == []


def test_the_engine_plays_a_package_from_start_to_checkpoint(tmp_path):
    engine, _ = _engine(load_game(_legacy_game(tmp_path)))
    state = engine.create_session(rng_seed=1)
    state.narrative_flags.set_flag("dorr", "stangd")
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    assert state.world.time_of_day == "dawn" and state.variables["counter.pressure"] == 1
    assert state.world.locations["hallen"].visit_count == 1
    for seed in range(40):
        state.rng_seed, state._rng = seed, None
        result = asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("bryt")))
        if result.path:
            break
    assert result.path == ["gangen", "slutet"] and result.checkpoint and result.ended
    assert state.character.stats_crystallized


def test_a_secret_said_in_a_package_scene_is_replaced_and_journalled(tmp_path):
    """The never_reveal guard runs in the engine when it plays a package."""
    journal = tmp_path / "turns.jsonl"
    engine, _ = _engine(load_game(FIXTURE_SHIP), [SECRET_LINE], journal=TurnJournal(journal))
    state = engine.create_session(rng_seed=3)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = asyncio.run(
        engine.process_turn(state.session_id, InputEvent.say("vad har hänt med lasten?"))
    )
    assert [s.text for s in result.segments] == ["Förlåt, jag tappade tråden."]
    records = read_journal(journal)
    assert [(e.kind, e.sentence) for e in records[-1].guard_events] == [
        ("never_reveal", SECRET_LINE)
    ]


def test_each_opening_segment_is_said_by_its_own_speaker_in_its_voice():
    """kajen opens with the narrator and then Märta; each line keeps its speaker."""
    game = load_game(FIXTURE_SHIP)
    lines = game.package.openings["kajen"]
    assert [(line.voice.character_name, line.voice.tempo) for line in lines] == [
        ("Berättaren", 0.95), ("Märta Lind", 1.05),
    ]
    engine, _ = _engine(game)
    state = engine.create_session(rng_seed=1)
    heard: list[tuple[str, str]] = []

    async def sink(segment, stream):
        heard.append((segment.speaker, segment.text))

    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.start(), sink=sink))
    expected = [
        ("Berättaren", (
            "Dimman ligger så tät att lanternorna bara syns som gula fläckar. "
            "Märta räknar lårar vid relingen."
        )),
        ("Märta Lind", "Ni kommer sent. Hjälp mig med luckan innan tidvattnet vänder."),
    ]
    assert heard == expected
    assert [(s.speaker, s.text) for s in result.segments] == expected
    assert result.segments[1].node_id == "kajen" and result.segments[1].delay_seconds == 0.0
    assert [(d.speaker, d.text) for d in state.dialog_history] == expected


def test_an_outcome_package_is_composed_from_the_package_with_its_cast():
    game = load_game(FIXTURE_SHIP)
    engine, _ = _engine(game)
    state = engine.create_session(rng_seed=3)
    system = engine.system_prompt(game.scenario.nodes["kajen"], state)
    marta = game.package.compiled.cast.members["styrman"]
    assert marta.cover in system and marta.direction.strip().splitlines()[0] in system
    assert "Svara kort, högst två meningar åt gången." in system
    assert marta.never_reveal[0] not in system


def test_load_game_reads_a_folder_a_compiled_file_and_a_scenario_file(tmp_path):
    copy = tmp_path / "ship"
    shutil.copytree(FIXTURE_SHIP, copy, ignore=shutil.ignore_patterns("build"))
    path = write_compiled(compile_package(copy), copy)
    from_folder, from_file = load_game(copy), load_game(path)
    assert from_folder.scenario == from_file.scenario
    assert from_folder.package == from_file.package
    scenario = load_game(ROOT / "app" / "scenarios" / "calloused_prologue.json")
    assert scenario.package is None and scenario.scenario.id == "calloused_prologue"


@pytest.mark.parametrize(
    ("scene", "message"),
    [
        ("triggers: [{id: t, when: 'flag.sett', do: [{goto: start}]}]\n", "triggers are played"),
        ("actions: [{id: a, label: A, do: [{direct: {text: Hej.}}]}]\n", "the effect direct"),
        ("actions: [{id: a, label: A, confirm: true}]\n", "confirm cannot"),
        ("on_enter: [{goto: start}]\n", "on_enter cannot move the scene on; use route"),
        (
            "actions: [{id: a, label: A, do: [{grant: {name: Nyckel, count: 2}}]}]\n",
            "grant takes an item's name and description",
        ),
        ("actions: [{id: a, label: 'Tryck {{ counter.pressure }}'}]\n", "a label, narration"),
        ("direction: 'Trycket är {{ counter.pressure }}.'\n", "a direction with a template"),
    ],
)
def test_what_this_version_cannot_play_is_refused_with_its_file(tmp_path, scene, message):
    head = "schema: galdr/scene@2\nid: start\ntitle: Hallen\n"
    package = _package(tmp_path, {
        "state.yaml": STATE,
        "scenes/kvall1/start.yaml": head + scene,
    })
    with pytest.raises(PackageError) as excinfo:
        load_game(package)
    issues = excinfo.value.issues
    assert [i.code for i in issues] == ["err.not_playable"]
    assert issues[0].file == "scenes/kvall1/start.yaml" and message in issues[0].message


def test_every_counter_is_declared_state_with_its_own_bounds(tmp_path):
    declared = STATE.replace(
        "lo_trust: {start: 3, min: 0, max: 5}", "lo_trust: {start: 2, min: 1, max: 9}"
    )
    package = _package(tmp_path, {
        "state.yaml": declared,
        "scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitle: Hallen\n",
    })
    game = load_game(package)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=1)
    assert state.variables["counter.lo_trust"] == 2
    assert "lo_trust" not in Character.model_fields and "pressure" not in Character.model_fields


def test_the_time_of_day_starts_at_its_default_unless_the_flags_start_unset(tmp_path):
    dawn = STATE.replace("values: [morning, dawn], default: morning", "values: [morning, dawn], default: dawn")
    scene = {"scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitle: Hallen\n"}
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path / "unset", {"state.yaml": dawn, **scene}))
    message = (
        "flag.time_of_day is the world's time of day, which starts as 'morning' under "
        "flag_start: legacy_unset; give the flag that default"
    )
    assert [(i.file, i.message) for i in excinfo.value.issues] == [("state.yaml", message)]
    declared = dawn.replace("flag_start: legacy_unset\n", "")
    game = load_game(_package(tmp_path / "default", {"state.yaml": declared, **scene}))
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=1)
    assert state.world.time_of_day == "dawn" and state.narrative_flags.flags["sett"] is False


def test_text_flags_are_declared_state_and_reads_wait_for_save_files(tmp_path):
    (tmp_path / "andra").mkdir()
    (tmp_path / "andra" / "game.yaml").write_text(
        (SKELETON / "game.yaml").read_text(encoding="utf-8").replace("id: skeleton", "id: andra"),
        encoding="utf-8",
    )
    state = STATE.replace("flag_start:", "  namn: {type: text, default: ''}\nflag_start:")
    package = _package(tmp_path, {
        "state.yaml": state,
        "scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitle: Hallen\n",
    })
    game = package / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8") + "reads: [andra]\n", encoding="utf-8")
    with pytest.raises(PackageError) as excinfo:
        load_game(package)
    assert sorted((i.file, i.message) for i in excinfo.value.issues) == [
        ("game.yaml", "reads are played with the save files of step 7.2"),
    ]


def _with_ruleset(tmp_path: Path, ruleset: str, scene: str = "") -> Path:
    package = _package(tmp_path, {
        "state.yaml": STATE,
        "scenes/kvall1/start.yaml": "schema: galdr/scene@2\nid: start\ntitle: Hallen\n" + scene,
    })
    game = package / "game.yaml"
    text = game.read_text(encoding="utf-8")
    game.write_text(text.replace("  use: galdr-classic@1.0.0\n", ruleset), encoding="utf-8")
    return package


def _compile_issues(package: Path) -> list[tuple[str, str, str]]:
    with pytest.raises(PackageError) as excinfo:
        compile_package(package)
    return [(i.code, i.file, i.message) for i in excinfo.value.issues]


@pytest.mark.parametrize(
    ("ruleset", "issue"),
    [
        ("  use: nosuch@1.0.0\n",
         ("err.ruleset", "the ruleset nosuch@1.0.0: there is no ruleset nosuch.")),
        ("  use: srd521@2.0.0\n", (
            "err.ruleset",
            "the ruleset srd521@2.0.0: the ruleset is srd521@1.0.0, not srd521@2.0.0.",
        )),
        ("  use: galdr-classic@1.0.0\n  options: {naturals: none}\n",
         ("err.unknown_ref", "the option of galdr-classic@1.0.0 'naturals' does not exist.")),
        ("  use: srd521@1.0.0\n  options: {naturals_on_checks: sometimes}\n", (
            "err.invalid_ref",
            "the option naturals_on_checks is one of none, crit_tiers, not sometimes.",
        )),
    ],
)
def test_the_ruleset_and_its_options_are_the_packages(tmp_path, ruleset, issue):
    package = _with_ruleset(tmp_path, ruleset)
    assert _compile_issues(package) == [(issue[0], "game.yaml", issue[1])]


@pytest.mark.parametrize(
    ("check", "issue"),
    [
        ("{use: skill_check, ability: luck, dc: 9}",
         "the ability of galdr-classic@1.0.0 'luck' does not exist."),
        ("{use: saving_throw, ability: wisdom, dc: 9}",
         "the check kind of galdr-classic@1.0.0 'saving_throw' does not exist."),
        ("{use: skill_check, ability: wisdom}", "a skill_check needs a dc."),
        ("{use: skill_check, ability: wisdom, skill: perception, dc: 9}",
         "a skill_check names no skill."),
        ("{use: skill_check, ability: wisdom, dc: 9, advantage_when: 'flag.sett'}",
         "galdr-classic@1.0.0 has no advantage or disadvantage."),
    ],
)
def test_a_check_is_typed_against_the_ruleset(tmp_path, check, issue):
    scene = f"actions: [{{id: a, label: A, check: {check}, outcomes: {{success: []}}}}]\n"
    package = _with_ruleset(tmp_path, "  use: galdr-classic@1.0.0\n", scene)
    assert [m for _, _, m in _compile_issues(package)] == [issue]


def test_an_outcome_is_a_tier_of_the_kind_or_a_group(tmp_path):
    scene = CHECK + " outcomes: {great: [], failure: []}}]\n"
    package = _with_ruleset(tmp_path, "  use: galdr-classic@1.0.0\n", scene)
    assert _compile_issues(package) == [(
        "err.unknown_ref", "scenes/kvall1/start.yaml",
        "the outcome of a skill_check 'great' does not exist.",
    )]


FIVE = ["spectacular", "solid", "narrow", "failure", "disaster"]


def test_an_action_with_five_tiers_goes_to_five_targets(tmp_path, monkeypatch):
    outcomes = ", ".join(f"{tier}: [{{goto: {tier}}}]" for tier in FIVE)
    files = {
        "state.yaml": STATE,
        "scenes/kvall1/start.yaml": (
            "schema: galdr/scene@2\nid: start\ntitle: Hallen\n"
            f"actions: [{{id: a, label: A, check: {{use: skill_check, ability: wisdom, dc: 12}},"
            f" outcomes: {{{outcomes}}}}}]\n"
        ),
    }
    for tier in FIVE:
        files[f"scenes/kvall1/{tier}.yaml"] = f"schema: galdr/scene@2\nid: {tier}\ntitle: {tier}\n"
    game = load_game(_package(tmp_path, files))
    assert game.package is not None
    rules = PackageRules(game.package.compiled, load_lang("sv-SE"), game.package.scene_refs)
    reached = {}
    for face in (20, 18, 15, 5, 1):  # a score of 10 against dc 12: margins 6, 3 and -7, and the naturals
        monkeypatch.setattr(context, "session_rng", lambda state, mode, f=face: ForcedRng([f]))
        state = GameState(rng_seed=0)
        result = rules.resolve(state, "start", "a", line="", seat="")
        assert result.dice is not None
        reached[result.dice.tier] = result.node_id
    assert reached == {tier: tier for tier in FIVE}


def test_a_game_plays_under_srd521(tmp_path):
    scene = ("actions: [{id: a, label: A, check: {use: ability_check, ability: wisdom,"
             " skill: perception, dc: 12, advantage_when: 'flag.sett'}, outcomes: {pass: [],"
             " fail: []}}]\n")
    game = load_game(_with_ruleset(tmp_path, "  use: srd521@1.0.0\n", scene))
    assert game.package is not None
    assert game.package.compiled.game.ruleset.use == "srd521@1.0.0"


def test_a_contest_waits_for_actors(tmp_path):
    scene = ("actions: [{id: a, label: A, check: {use: contest, ability: strength},"
             " outcomes: {win: []}}]\n")
    with pytest.raises(PackageError) as excinfo:
        load_game(_with_ruleset(tmp_path, "  use: srd521@1.0.0\n", scene))
    assert [(i.code, i.message) for i in excinfo.value.issues] == [(
        "err.not_playable",
        "action 'a': a contest needs actors to roll with or against, which come in step 7",
    )]


def _house_ruleset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy of galdr-classic named house, with a band no language package has a word for."""
    root = tmp_path / "rulesets"
    shutil.copytree(RULESET_ROOT / "galdr-classic", root / "house")
    info = root / "house" / "ruleset.yaml"
    info.write_text(info.read_text(encoding="utf-8").replace("id: galdr-classic", "id: house"),
                    encoding="utf-8")
    checks = root / "house" / "checks.yaml"
    text = checks.read_text(encoding="utf-8")
    assert "  - {id: almost_certain, min_permille: 900}\n" in text
    checks.write_text(text.replace(
        "  - {id: almost_certain, min_permille: 900}\n",
        "  - {id: certain, min_permille: 950}\n  - {id: almost_certain, min_permille: 900}\n",
    ), encoding="utf-8")
    monkeypatch.setattr(rulesets, "RULESET_ROOT", root)
    load_ruleset.cache_clear()


def test_a_band_without_a_word_stops_the_load(tmp_path, monkeypatch):
    _house_ruleset(tmp_path, monkeypatch)
    try:
        package = _with_ruleset(tmp_path, "  use: house@1.0.0\n")
        assert _compile_issues(package) == [(
            "err.missing_lang_key", "game.yaml",
            ("the language package sv-SE has no word for odds_bands.certain, which the ruleset "
             "house@1.0.0 needs."),
        )]
        (package / "lang").mkdir(exist_ok=True)
        (package / "lang" / "sv-SE.yaml").write_text(
            'schema: galdr/lang@1\nlocale: sv-SE\noverride:\n  odds_bands.certain: "Säkra"\n',
            encoding="utf-8",
        )
        assert load_game(package).package is not None
    finally:
        load_ruleset.cache_clear()


def test_the_same_odds_give_the_same_band_in_both_languages():
    classic = load_ruleset(CLASSIC)
    swedish, english = load_lang("sv-SE"), load_lang("en-GB")
    for odds in range(1001):
        band = classic.band(odds)
        assert swedish.ruleset_word(f"odds_bands.{band}") != \
            english.ruleset_word(f"odds_bands.{band}")
    for lang in (swedish, english):
        assert ruleset_word_issues(lang, classic) == []
        assert ruleset_word_issues(lang, load_ruleset("srd521@1.0.0")) == []


def test_a_package_compiled_twice_is_played_the_same(tmp_path):
    first = load_game(_legacy_game(tmp_path))
    second = load_game(tmp_path / "pkg")
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_an_actions_examples_reach_the_engine():
    game = load_game(FIXTURE_SHIP)
    examples = {
        action.id: action.examples
        for node in game.scenario.nodes.values() for action in node.actions
    }
    assert examples["oppna_luckan"] == ["jag bänder upp luckan", "vi öppnar lastluckan"]
