"""Declared state and the effect interpreter: the store's write gate, the effects and play."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from galdr.cli import main
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Condition, Consequence, Scenario, format1_counter
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import Game, load_game
from galdr.pkg.loader import PackageError, load_yaml_text
from galdr.pkg.migrate_v1 import migrate, write_package
from galdr.pkg.schemas import PartyFile, StateFile
from galdr.rules.checks import Roller, check_odds
from galdr.rules.effects import first_words
from galdr.rules.rulesets import CLASSIC, load_ruleset
from galdr.rules.store import UNSET, StateStore, StoreError
from galdr.runtime.journal import TurnJournal, read_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import package as small_package

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"
ROOT = Path(__file__).resolve().parents[2]
CALLOUSED_SCENARIO = ROOT / "app" / "scenarios" / "calloused_prologue.json"

PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada}
  bo: {name: Bo}
"""

STATE = """\
schema: galdr/state@2
counters:
  pressure: {start: 0, min: 0, max: 10}
  lo_trust: {start: 3, min: 0, max: 5}
  hetta:
    start: 2
    min: 0
    max: 5
    narrator:
      bands:
        - {when: "counter.hetta >= 4", text: Det är kvavt.}
        - {when: "counter.hetta >= 0", text: Luften är sval.}
  vakt: {start: 0, min: 0, max: 3, overflow: error}
flags:
  repliken: {type: text, default: '', player_text: true, max_words: 20}
  talare: {type: actor, default: none}
  dorr: {type: enum, values: [oppen, stangd], default: stangd, narrator: {oppen: Dörren står öppen.}}
  sett: {type: bool, default: false, narrator: {"false": Ingen har sett något.}}
"""

START = """\
schema: galdr/scene@2
id: start
title: Hallen
forbidden_topics: [skatten]
actions:
  - id: tala
    label: Tala
    do:
      - {keep_line: {text: flag.repliken, speaker: flag.talare}}
      - line: {cast: narrator, text: "Du sa: {{ flag.repliken }}", fallback: Du sa något.}
  - id: hetta
    label: Hetta
    do:
      - {add: {counter.hetta: 10}}
      - if: "counter.hetta >= 5"
        then: [{set: {flag.sett: true}}]
        else: [{set: {flag.sett: false}}]
  - id: vakta
    label: Vakta
    do: [{add: {counter.vakt: 5}}]
  - id: alla
    label: Alla
    do:
      - for_each: {in: party, as: pc, do: [{add: {counter.hetta: -1}}]}
      - {roll: {name: kast, dice: 2d6, plus: 1}}
      - if: "kast.total >= 3"
        then: [{set: {flag.dorr: oppen}}]
  - id: lyssna
    label: Lyssna
    check: {use: skill_check, ability: wisdom, dc: 10}
    outcomes:
      success: [{set: {flag.sett: true}}]
      failure: [{set: {flag.sett: false}}]
"""

LONG_LINE = (
    "Jag letar efter nyckeln som vakten tappade igår kväll när han sprang ut ur hallen, "
    "och jag tänker inte ge upp förrän jag har hittat den någonstans här."
)


def _package(tmp_path: Path, state: str = STATE, start: str = START) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "party.yaml").write_text(PARTY, encoding="utf-8")
    (target / "state.yaml").write_text(state, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(start, encoding="utf-8")
    return target


def _engine(game: Game, **kwargs: Any) -> GaldrEngine:
    ai = MockAIService()
    return GaldrEngine(game.scenario, ai, ai, package=game.package, **kwargs)


def _store() -> StateStore:
    state = StateFile.model_validate(load_yaml_text(STATE, "state.yaml").data)
    party = PartyFile.model_validate(load_yaml_text(PARTY, "party.yaml").data)
    return StateStore(state, party)


def _take(engine: GaldrEngine, state: GameState, action: str, text: str = "", seat: str = ""):
    event = InputEvent(kind=InputKind.CHOOSE, action_id=action, text=text, seat=seat)
    return asyncio.run(engine.process_turn(state.session_id, event))


# The store's write gate


def test_a_write_outside_the_bounds_or_the_declarations_raises():
    store, state = _store(), GameState()
    with pytest.raises(StoreError) as excinfo:
        store.write_hp(state, -5)
    assert excinfo.value.code == "store.bounds"
    with pytest.raises(StoreError) as excinfo:
        store.write(state, "counter.pressure", 99)
    assert (excinfo.value.code, excinfo.value.name) == ("store.bounds", "counter.pressure")
    with pytest.raises(StoreError) as excinfo:
        store.write(state, "flag.nope", True)
    assert excinfo.value.code == "store.undeclared"
    for name, value in [("flag.dorr", "halvoppen"), ("flag.sett", 1), ("flag.talare", "cleo"),
                        ("counter.hetta", True)]:
        with pytest.raises(StoreError) as excinfo:
            store.write(state, name, value)
        assert excinfo.value.code == "store.type"
    with pytest.raises(StoreError) as excinfo:
        store.write(state, "flag.repliken", " ".join(["ord"] * 21))
    assert excinfo.value.code == "store.bounds"
    assert state.pc().hp == 20 and state.variables == {}


def test_start_values_and_where_the_store_keeps_them():
    store, state = _store(), GameState()
    store.start(state)
    assert state.variables == {
        "counter.pressure": 0, "counter.lo_trust": 3, "counter.hetta": 2, "counter.vakt": 0,
        "flag.repliken": "", "flag.talare": None,
    }
    assert state.narrative_flags.flags == {"dorr": "stangd", "sett": False}
    store.write(state, "counter.pressure", 4)
    store.write(state, "flag.dorr", "oppen")
    assert state.variables["counter.pressure"] == 4
    assert state.narrative_flags.flags["dorr"] == "oppen"


def test_under_legacy_unset_true_or_false_and_enum_flags_start_unset():
    declared = StateFile.model_validate(
        load_yaml_text(STATE + "flag_start: legacy_unset\n", "state.yaml").data
    )
    store, state = StateStore(declared), GameState()
    store.start(state)
    assert store.read(state, "flag.sett") is UNSET and store.read(state, "flag.dorr") is UNSET
    assert state.narrative_flags.flags == {}
    assert state.variables["flag.repliken"] == "" and state.variables["counter.lo_trust"] == 3


def test_a_counters_overflow_clamps_or_refuses():
    store = _store()
    assert store.bounded("counter.hetta", 12) == 5 and store.bounded("counter.hetta", -1) == 0
    with pytest.raises(StoreError):
        store.bounded("counter.vakt", 4)


def test_renderings_give_the_flag_text_and_the_first_band_that_holds():
    store, state = _store(), GameState()
    store.start(state)
    store.write(state, "flag.dorr", "oppen")

    def holds(when: str) -> bool:
        return state.variables["counter.hetta"] >= int(when.rsplit(" ", 1)[1])

    # A flag that is false is said through its narrator text for false.
    assert store.renderings(state, holds) == [
        "Dörren står öppen.", "Ingen har sett något.", "Luften är sval.",
    ]
    store.write(state, "counter.hetta", 4)
    store.write(state, "flag.sett", True)
    assert store.renderings(state, holds) == ["Dörren står öppen.", "Det är kvavt."]


# The effects in play


def test_the_line_is_kept_verbatim_up_to_the_cap_with_its_speaker(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    line = "Vi letar efter nyckeln, sa Bo."
    result = _take(engine, state, "tala", line, seat="bo")
    assert state.variables["flag.repliken"] == line and state.variables["flag.talare"] == "bo"
    assert result.effects == ["Repliken som Bo sa sparades i 'repliken'"]
    assert result.resolution is not None and result.resolution.kept == ["flag.repliken"]
    said = [s for s in result.segments if s.text.startswith("Du sa")]
    assert [(s.text, s.player_text) for s in said] == [(f"Du sa: {line}", True)]
    # The history holds the marker in place of the player's words (decision 34).
    assert [d.text for d in state.dialog_history if d.text.startswith("Du sa")] == [
        "Du sa: [spelarens ord]",
    ]


def test_a_line_over_a_cap_of_20_words_keeps_its_first_20_words(tmp_path):
    assert len(LONG_LINE.split()) == 28
    kept = first_words(LONG_LINE, 20)
    assert kept.split() == LONG_LINE.split()[:20]
    assert LONG_LINE.startswith(kept) and kept.endswith("inte ge")
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = _take(engine, state, "tala", LONG_LINE, seat="ada")
    assert state.variables["flag.repliken"] == kept
    assert result.effects == ["Repliken som Ada sa sparades i 'repliken'"]


def test_first_words_cuts_at_a_word_boundary_and_keeps_a_short_line():
    assert first_words("  ett  två,   tre fyra ", 3) == "ett  två,   tre"
    assert first_words("bara två", 20) == "bara två"
    assert first_words("", 5) == ""


def test_a_written_line_whose_player_text_breaks_a_guard_says_its_fallback(tmp_path):
    journal = tmp_path / "turns.jsonl"
    engine = _engine(load_game(_package(tmp_path)), journal=TurnJournal(journal))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = _take(engine, state, "tala", "Var ligger skatten?", seat="ada")
    assert "Du sa något." in [s.text for s in result.segments]
    assert [(e.kind, e.sentence, e.player_text) for e in result.guard_events] == [
        ("forbidden_topic", "Du sa: Var ligger skatten?", True),
    ]
    fallback = next(s for s in result.segments if s.text == "Du sa något.")
    assert not fallback.player_text
    record = read_journal(journal)[-1]
    assert record.text == "Var ligger skatten?" and record.guard_events == result.guard_events


def test_a_speaker_is_the_seat_the_only_character_or_none(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = _take(engine, state, "tala", "Hallå.")
    assert state.variables["flag.talare"] is None
    assert result.effects == ["Repliken sparades i 'repliken'"]
    one = PARTY.replace("  bo: {name: Bo}\n", "")
    package = _package(tmp_path / "en")
    (package / "party.yaml").write_text(one, encoding="utf-8")
    engine = _engine(load_game(package))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    _take(engine, state, "tala", "Hallå.")
    assert state.variables["flag.talare"] == "ada"


def test_a_player_text_flag_without_a_cap_stops_validation(tmp_path):
    state = STATE.replace(
        "repliken: {type: text, default: '', player_text: true, max_words: 20}",
        "repliken: {type: text, default: '', player_text: true}",
    )
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path, state=state))
    assert any("max_words" in issue.message for issue in excinfo.value.issues)


def test_add_clamps_and_if_branches_on_the_new_value(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = _take(engine, state, "hetta")
    assert state.variables["counter.hetta"] == 5 and state.narrative_flags.flags["sett"] is True
    assert result.effects == ["hetta höjdes till 5"]


def test_a_client_hears_a_flag_in_the_authors_words_and_never_its_key(tmp_path):
    """``dorr`` has words for ``oppen``, ``sett`` only for false."""
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    heard = _take(engine, state, "hetta").effects + _take(engine, state, "alla").effects
    assert "Dörren står öppen." in heard
    assert not [line for line in heard if "sett" in line or "dorr" in line]


def test_an_add_past_a_counter_whose_overflow_is_error_stops_the_turn(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    with pytest.raises(StoreError, match="its overflow is error"):
        engine.rules.resolve(state, "start", "vakta", line="", seat="")
    assert state.variables["counter.vakt"] == 0


def test_for_each_runs_once_per_character_and_a_roll_names_its_total(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    result = _take(engine, state, "alla")
    assert state.variables["counter.hetta"] == 0
    assert result.effects == [
        "hetta sänktes till 1", "hetta sänktes till 0", "Dörren står öppen.",
    ]


def test_an_actions_check_runs_the_effects_of_its_outcome(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    seen = set()
    for seed in range(30):
        state = engine.create_session(rng_seed=seed)
        result = _take(engine, state, "lyssna", seat="ada")
        dice = result.resolution.dice
        assert dice is not None and (dice.ability, dice.dc) == ("wisdom", 10)
        assert state.narrative_flags.flags["sett"] is dice.success
        seen.add(dice.success)
    assert seen == {True, False}


def test_the_odds_of_galdr_classic_count_the_natural_rolls():
    classic, roller = load_ruleset(CLASSIC), [Roller(score=10)]
    assert check_odds(classic, "skill_check", "wisdom", roller, dc=10) == 550
    assert check_odds(classic, "skill_check", "wisdom", roller, dc=25) == 50  # a natural 20
    assert check_odds(classic, "skill_check", "wisdom", roller, dc=1) == 950  # a natural 1


# Format 1 conditions and the GEL they migrate to

V1: dict[str, Any] = {
    "id": "villkor",
    "title": "Villkor",
    "description": "d",
    "start_node": "hall",
    "end_nodes": ["slut"],
    "global_system_prompt": "You narrate.",
    "nodes": {
        "hall": {
            "id": "hall", "title": "Hall", "description": "d",
            "actions": [
                {"id": "a", "label": "A", "conditions": [{"type": "flag", "key": "sett"}]},
                {"id": "b", "label": "B",
                 "conditions": [{"type": "flag", "key": "sett", "value": False}]},
                {"id": "c", "label": "C",
                 "conditions": [{"type": "flag", "key": "dorr", "value": "open"}]},
                {"id": "d", "label": "D",
                 "conditions": [{"type": "lo_trust", "min": 2, "max": 4}]},
                {"id": "e", "label": "E", "conditions": [
                    {"type": "flag", "key": "dorr", "value": "shut"},
                    {"type": "lo_trust", "min": 3},
                ]},
                {"id": "f", "label": "F", "target_node": "slut", "consequences": [
                    {"type": "set_flag", "key": "dorr", "value": "shut"},
                ]},
            ],
        },
        "slut": {"id": "slut", "title": "Slut", "description": "d"},
    },
}


def test_format_1_conditions_and_the_migrated_gel_offer_the_same_actions(tmp_path):
    v1 = Scenario.model_validate(V1)
    path = tmp_path / "v1.json"
    path.write_text(json.dumps(V1), encoding="utf-8")
    write_package(migrate(path), tmp_path / "pkg")
    game = load_game(tmp_path / "pkg")
    ai = MockAIService()
    old, new = GaldrEngine(v1, ai, ai), _engine(game)
    checked = 0
    for sett in (UNSET, True, False):
        for dorr in (UNSET, "open", "shut"):
            for trust in range(6):
                offered = []
                for engine in (old, new):
                    state = engine.create_session(rng_seed=0)
                    for key, value in (("sett", sett), ("dorr", dorr)):
                        if value is not UNSET:
                            state.narrative_flags.set_flag(key, value)
                    state.variables["counter.lo_trust"] = trust
                    node = engine.scenario.nodes["hall"]
                    offered.append([a.id for a in engine.available_actions(state, node)])
                assert offered[0] == offered[1], (sett, dorr, trust)
                checked += 1
    assert checked == 54


def test_a_set_flag_without_a_value_sets_what_a_condition_without_one_checks():
    state = GameState()
    Consequence(type="set_flag", key="sett").apply(state)
    assert state.narrative_flags.flags["sett"] is True
    assert Condition(type="flag", key="sett").evaluate(state)
    assert Consequence(type="set_flag", key="sett", value=False).value is False


# Masked journals


def test_a_masked_journal_replays_on_the_kept_flag_and_speaker_without_the_words(
    tmp_path, capsys
):
    package = _package(tmp_path)
    journal = tmp_path / "turns.jsonl"
    engine = _engine(load_game(package), journal=TurnJournal(journal))
    state = engine.create_session(rng_seed=4)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    _take(engine, state, "tala", "Vi letar efter nyckeln.", seat="bo")
    _take(engine, state, "lyssna", "ja", seat="bo")
    masked = tmp_path / "public.jsonl"
    assert main(["mask", str(journal), str(masked), "--language", "sv-SE"]) == 0
    records = read_journal(masked)
    assert [(r.text, r.masked) for r in records] == [("", False), ("", True), ("ja", False)]
    assert all(s.text != "Du sa: Vi letar efter nyckeln." for s in records[1].segments)
    assert "Vi letar" not in masked.read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["replay", str(package), str(masked)]) == 0
    out = capsys.readouterr().out
    assert f"{state.session_id}: 3 turns replayed the same" in out
    assert (
        "turn 1: the player's line is masked; the kept line (flag.repliken) was compared on "
        "its flag and speaker and its words were skipped"
    ) in out


def test_replay_reports_the_turn_where_a_journal_differs(tmp_path, capsys):
    package = _package(tmp_path)
    journal = tmp_path / "turns.jsonl"
    engine = _engine(load_game(package), journal=TurnJournal(journal))
    state = engine.create_session(rng_seed=4)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    _take(engine, state, "tala", "Hej.", seat="bo")
    records = read_journal(journal)
    changed = copy.deepcopy(records)
    changed[1] = changed[1].model_copy(update={"seat": "ada"})
    journal.write_text("".join(r.model_dump_json() + "\n" for r in changed), encoding="utf-8")
    assert main(["replay", str(package), str(journal)]) == 1
    assert "differs at turn 1" in capsys.readouterr().out


@pytest.mark.parametrize(("keep", "where", "code"), [
    ("{text: flag.talare, speaker: flag.talare}", "actions", "err.player_text"),
    ("{text: flag.repliken, speaker: flag.sett}", "actions", "err.type_mismatch"),
    ("{text: flag.repliken, speaker: flag.vem}", "actions", "err.unknown_ref"),
    ("{text: flag.repliken, speaker: flag.talare}", "on_enter", "err.invalid"),
])
def test_keep_line_needs_a_player_text_flag_an_actor_flag_and_an_action(
    tmp_path, keep, where, code
):
    if where == "actions":
        start = START.replace(
            "{keep_line: {text: flag.repliken, speaker: flag.talare}}", f"{{keep_line: {keep}}}"
        )
    else:
        start = START.replace("actions:\n", f"on_enter:\n  - {{keep_line: {keep}}}\nactions:\n", 1)
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path, start=start))
    assert code in {issue.code for issue in excinfo.value.issues}


# Start values, older saves and what the narrator is told


def _offered(engine: GaldrEngine, node: str) -> list[str]:
    state = engine.create_session(rng_seed=0)
    return [a.id for a in engine.available_actions(state, engine.scenario.nodes[node])]


def test_a_flag_that_was_never_set_is_neither_true_nor_false_under_legacy_unset(tmp_path):
    """As in format 1, where an action that asks for a false flag waits until it is set."""
    ai = MockAIService()
    v1 = GaldrEngine(Scenario.load_from_file(CALLOUSED_SCENARIO), ai, ai)
    assert "take_fragment" not in _offered(v1, "terminal_resistance")
    scenes = {"start": "title: Hallen\nactions: [{id: ta, label: Ta, narration: Tar., "
                       "available_when: not flag.tagen, do: [{set: {flag.tagen: true}}]}]\n"}
    flags = "flags: {tagen: {type: bool, default: false}}\n"
    for unset, offered in (("flag_start: legacy_unset\n", []), ("", ["ta"])):
        path = small_package(tmp_path, scenes, state=unset + flags, game_id=f"g{len(offered)}")
        assert _offered(_engine(load_game(path)), "start") == offered


def test_an_older_save_keeps_its_counters_in_variables():
    old = GameState().model_dump(mode="json")
    old["character"] = old.pop("party")["pc"]
    old["character"].update(pressure=4, lo_trust=1, level=2, backstory="Från förr.")
    state = GameState.model_validate(old)
    assert state.variables == {"counter.pressure": 4, "counter.lo_trust": 1}
    assert (format1_counter(state, "pressure"), format1_counter(state, "lo_trust")) == (4, 1)
    assert format1_counter(GameState(), "lo_trust") == 3


def test_a_new_package_tells_the_narrator_a_flag_only_through_its_narrator_text(tmp_path):
    engine = _engine(load_game(_package(tmp_path)))
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    assert engine.rules.renderings(state, "start") == ["Ingen har sett något.", "Luften är sval."]
    _take(engine, state, "hetta")
    assert engine.rules.renderings(state, "start") == ["Det är kvavt."]
    prompt = engine.system_prompt(engine.scenario.nodes["start"])
    assert not re.search(r"\b(sett|dorr|hetta|repliken|talare)\b", prompt)


def test_the_holes_in_what_the_narrator_is_told_of_the_state_are_filled(tmp_path):
    state = STATE.replace("Det är kvavt.}", "'Det är {{ counter.hetta }} grader varmt.'}").replace(
        "{oppen: Dörren står öppen.}",
        "{oppen: \"{{ if flag.sett then 'Någon såg dörren gå upp.' else '' }}\"}")
    start = START.replace("actions:\n", """actions:
  - id: oppna
    label: Öppna
    do:
      - {set: {flag.dorr: oppen}}
  - id: bli_sedd
    label: Bli sedd
    do:
      - {set: {flag.dorr: oppen, flag.sett: true}}
""", 1)
    engine = _engine(load_game(_package(tmp_path, state, start)))
    session = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(session.session_id, InputEvent.start()))
    result = _take(engine, session, "oppna")
    # A text that comes out empty is not told, neither as the flag is set nor later.
    assert result.effects == []
    assert engine.rules.renderings(session, "start") == ["Ingen har sett något.", "Luften är sval."]
    result = _take(engine, session, "bli_sedd")
    # The text of the first flag reads the second, which got its value in the same effect.
    assert result.effects == ["Någon såg dörren gå upp."]
    _take(engine, session, "hetta")
    assert engine.rules.renderings(session, "start") == [
        "Någon såg dörren gå upp.", "Det är 5 grader varmt."]
