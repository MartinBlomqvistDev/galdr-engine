"""Standing orders: what a player says in advance that their character does when someone leaves.

How a line is read as an order is tested in ``test_combat_grammar``, and what
does not compile in ``test_modes``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.state import CombatantState, GameState, HeldCondition
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.rules import standing_orders
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService
from galdr.story import runner

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, FACES, ITEMS, PARTY, STRID, _path, _told
from tests.test_encounters import _force
from tests.test_fight_lines import WAITS
from tests.test_inspiration import KEY
from tests.test_intent_routing import ScriptedLLM
from tests.test_zones import TWO, ZONED, _asked, _mode

ORDER = "order/leaves/attack/varja/vakt"
ANYONE = "order/leaves/attack/varja"
LEAVES = "Ada är beredd när vakten ger sig av."
# A guard who stands with Ada and Bo on the quay and goes for the gangway.
CLOSE = ZONED.replace("zone: bro}", "zone: kaj}")
BOTH = TWO.replace("id: ek, name: Ek, zone: bro", "id: ek, name: Ek, zone: kaj")
RUNNER = BLOCKS.replace("initiative: {fixed: 5}", "initiative: {fixed: 5}, tactics: springer")
RUNS = """\
schema: galdr/tactics@2
springer:
  rows:
    - do: [{action: move, toward: dack}, {action: dodge}]
"""
SLIPS_AWAY = RUNS.replace("action: move,", "action: withdraw,")


# A boathook that sends someone off to the gangway.
SHOVE = ITEMS + """\
stake:
  name: staken
  kind: device
  actions:
    - id: knuffa
      label: "Knuffa {{ slot.vem }} till {{ slot.dit }}"
      examples: ["jag knuffar {{ slot.vem }} till {{ slot.dit }}"]
      narration: "Rollpersonen knuffar bort {{ slot.vem }} med staken."
      slots:
        vem: {from: combatants, where: vem != current}
        dit: {from: zones, where: "distance(vem, dit) == 1"}
      cost: {action: 1}
      do: [{call: {rule: move, with: {mover: vem, to: dit, withdrawing: false}}}]
"""


def _package(tmp_path: Path, encounter: str = CLOSE, table: str = RUNS, waits: bool = False,
             options: str = "", **files: str) -> Path:
    path = _path(tmp_path, encounter=encounter, options=options, **{"blocks": RUNNER, **files})
    (path / "content" / "tactics.yaml").write_text(table, encoding="utf-8")
    if waits:
        game = path / "game.yaml"
        game.write_text(game.read_text(encoding="utf-8") + WAITS, encoding="utf-8")
    return path


def _fight(tmp_path: Path, faces: list[int], encounter: str = CLOSE, **more) -> Table:
    """The encounter on Ada's turn; Bo's comes next, and then the guard's."""
    table = Table(_package(tmp_path, encounter, **more))
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _one(table: Table, ident: str) -> CombatantState:
    return _mode(table).combatants[ident]


def _given(result: TurnResult) -> str:
    assert result.resolution is not None
    return result.resolution.ordered


def _all_pass(table: Table) -> TurnResult:
    """Ada and Bo let their turns go by, and the guards take theirs."""
    table.choose("pass_turn", seat="Ada")
    return table.choose("pass_turn", seat="Bo")


# -- when it is carried out ------------------------------------------------------


def test_an_order_is_carried_out_on_its_condition_and_spends_the_reaction(tmp_path):
    table = _fight(tmp_path, [15, 3])
    assert _given(table.say("Om vakten sticker slår jag honom", seat="Ada")) \
        == "Okej. Om vakten ger sig av slår du till med värjan."
    _all_pass(table)
    # The blow is struck before he is gone: 3 + 2 of his 7.
    assert _one(table, "vakt").hp == 2 and _one(table, "vakt").zone == "bro"
    told = _told(table)
    assert told.index(LEAVES) < told.index("Ada träffar vakten") < told.index("tar sig till landgången")
    # The next time he goes it has her reaction again, which came back with her turn.
    assert _one(table, "ada").budget["reaction"] == 1 and _one(table, "ada").order is not None


def test_the_reaction_is_gone_until_the_turn_of_the_one_who_struck(tmp_path):
    table = _fight(tmp_path, [15, 3, 15, 3], BOTH)
    table.choose(ANYONE, seat="Ada")
    state, struck = table.state, []
    real = standing_orders.occurs

    def watched(ctx, moment, who):
        real(ctx, moment, who)
        struck.append((who, state.mode.combatants["ada"].budget["reaction"]))

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("galdr.rules.effects.occurs", watched)
        _all_pass(table)
    # Two leave on their turns, and she has one reaction: only the first is struck.
    assert struck == [("vakt", 0), ("ek", 0)]
    assert (_one(table, "vakt").hp, _one(table, "ek").hp) == (2, 7)


def test_giving_an_order_takes_nothing_of_the_turn(tmp_path):
    table = _fight(tmp_path, [])
    told, turns = len(table.ai.requests), table.state.player_turns
    before = _one(table, "ada").model_dump(exclude={"order"})
    result = table.choose(ORDER, seat="Ada")
    assert spoken(result) == [("Berättaren", "Okej. Om vakten ger sig av slår du till med värjan.")]
    assert _asked(result) == "" and result.resolution.action.id == ORDER
    assert _one(table, "ada").model_dump(exclude={"order"}) == before
    assert len(table.ai.requests) == told and table.state.player_turns == turns
    assert _mode(table).seat == "ada" and "attack/varja/vakt" in {
        action["id"] for action in result.available_actions}
    assert ORDER not in {action["id"] for action in result.available_actions}  # said, never listed
    # What Ada chose stands in the dialogue as she hears it.
    assert table.state.dialog_history[-1].text == result.resolution.action.label


def test_an_order_for_one_lets_the_others_go(tmp_path):
    table = _fight(tmp_path, [15, 3], BOTH)
    table.choose("order/leaves/attack/varja/ek", seat="Ada")
    _all_pass(table)
    assert (_one(table, "vakt").hp, _one(table, "ek").hp) == (7, 2)


def test_a_new_order_takes_the_place_of_the_old(tmp_path):
    table = _fight(tmp_path, [15, 3], BOTH)
    table.choose(ORDER, seat="Ada")
    table.say("Om Ek går hugger jag till, men inte för att döda", seat="Ada")
    order = _one(table, "ada").order
    assert (order.action, order.who, order.slots) == ("subdue", "ek", {"weapon": "varja"})
    _all_pass(table)
    assert (_one(table, "vakt").hp, _one(table, "ek").hp) == (7, 2)


def test_everyone_with_an_order_strikes_in_the_order_of_turns(tmp_path):
    party = PARTY.replace("bo: {name: Bo, hp_max: 10}", "bo: {name: Bo, hp_max: 10, items: [varja]}")
    table = _fight(tmp_path, [15, 1, 18, 1], party=party)
    table.choose(ORDER, seat="Ada")
    table.choose("pass_turn", seat="Ada")
    table.choose(ANYONE, seat="Bo")
    table.choose("pass_turn", seat="Bo")
    told = _told(table)
    assert told.index("Ada är beredd") < told.index("Bo är beredd")
    assert _one(table, "vakt").hp == 7 - (1 + 2) - 1


def test_one_struck_down_by_an_order_stays_where_it_was(tmp_path):
    table = _fight(tmp_path, [15, 8], BOTH)
    table.choose(ORDER, seat="Ada")
    _all_pass(table)
    fallen = _one(table, "vakt")
    assert fallen.hp == 0 and fallen.zone == "kaj"


def test_an_order_can_end_the_encounter(tmp_path):
    table = _fight(tmp_path, [15, 8])
    table.choose(ORDER, seat="Ada")
    result = _all_pass(table)
    assert table.state.mode is None and result.node_id.endswith("efter")


@pytest.mark.parametrize("why", ["another zone", "blind", "no reaction", "downed"])
def test_an_order_that_cannot_be_carried_out_costs_nothing_and_says_nothing(tmp_path, why):
    table = _fight(tmp_path, [])
    table.choose(ORDER, seat="Ada")
    table.choose("pass_turn", seat="Ada")
    ada = _one(table, "ada")
    if why == "another zone":
        ada.zone = "bro"
    elif why == "blind":
        ada.conditions.append(HeldCondition(id="blinded"))
    elif why == "no reaction":
        ada.budget["reaction"] = 0
    else:
        ada.conditions.append(HeldCondition(id="unconscious"))
    left = ada.budget["reaction"]
    seen = []
    with pytest.MonkeyPatch.context() as patched:
        real = standing_orders.occurs
        patched.setattr("galdr.rules.effects.occurs", lambda *args: (
            real(*args), seen.append(ada.budget["reaction"])))
        table.choose("pass_turn", seat="Bo")
    assert seen == [left] and _one(table, "vakt").hp == 7
    assert "beredd" not in _told(table)


def test_whoever_withdraws_sets_nothing_off(tmp_path):
    table = _fight(tmp_path, [15, 3], table=SLIPS_AWAY)
    # He is in melee with her, so he can withdraw.
    _mode(table).engaged.append(("ada", "vakt"))
    table.choose(ORDER, seat="Ada")
    _all_pass(table)
    assert _one(table, "vakt").hp == 7 and _one(table, "vakt").zone == "bro"


# -- what the players say --------------------------------------------------------


@pytest.mark.parametrize(("line", "played"), [
    ("Jag slår vakten, och om han sticker slår jag igen", "attack/varja/vakt"),
    ("Jag duckar. Om vakten går hugger jag honom med värjan", "dodge"),
    ("Om vakten går hugger jag honom. Jag duckar", "dodge"),
])
def test_an_order_and_something_done_in_one_line_are_both_played(tmp_path, line, played):
    table = _fight(tmp_path, [15, 1, 15, 1])
    result = table.say(line, seat="Ada")
    # The order is taken first, since what is done now can end the turn.
    assert _given(result) and _one(table, "ada").order is not None
    [rest] = result.next
    assert table.play(rest).resolution.action.id == played


def test_the_engine_asks_which_an_order_means(tmp_path):
    items = ITEMS + "kniv: {name: kniven, kind: weapon, category: simple, " \
        "ability: dexterity, damage: 1d4, damage_type: piercing}\n"
    table = _fight(tmp_path, [], BOTH, items=items, party=PARTY.replace(
        "[varja, bage, flaska]", "[varja, kniv]"))
    result = table.say("Om han går slår jag honom", seat="Ada")
    assert _asked(result) == "Vem menar du, vakten eller Ek?" and _one(table, "ada").order is None
    result = table.say("Ek", seat="Ada")
    assert _asked(result) == "Vad tar du, värjan eller kniven?"
    assert _given(table.say("Kniven", seat="Ada")) == "Okej. Om Ek ger sig av slår du till med kniven."


def test_a_condition_no_order_waits_for_is_refused_and_no_model_is_asked(tmp_path):
    table = _fight(tmp_path, [])
    table.engine.intent_llm = model = ScriptedLLM([json.dumps(
        {"action": "attack", "slots": {}, "confidence": 0.9})])
    result = table.say("Om vakten hostar slår jag honom med värjan", seat="Ada")
    assert _asked(result) == ("Det kan du inte bestämma i förväg. Det du kan bestämma är att slå till "
                              "om någon ger sig av.")
    assert model.requests == [] and _one(table, "vakt").hp == 7 and _mode(table).seat == "ada"


def test_the_model_says_whether_an_ordered_blow_is_the_gentle_one(tmp_path):
    table = _fight(tmp_path, [])
    table.engine.intent_llm = ScriptedLLM([json.dumps({
        "action": "subdue", "slots": {"weapon": "varja", "target": "vakt"}, "confidence": 0.9})])
    table.say("Om vakten går slår jag honom, men bara lite löst", seat="Ada")
    assert _one(table, "ada").order.action == "subdue"


def test_a_number_never_picks_an_order(tmp_path):
    table = _fight(tmp_path, [])
    many = len(table.engine.available_actions(
        table.state, table.engine.scenario.get_node(table.state.current_node_id), "ada"))
    assert _given(table.say(str(many + 1), seat="Ada")) == "" and _one(table, "ada").order is None


def test_a_game_that_lets_nothing_be_ordered_reads_a_condition_as_before(tmp_path):
    path = _package(tmp_path)
    (path / "rules.yaml").write_text(
        "schema: galdr/game_rules@1\nmenus: {order_actions: []}\n", encoding="utf-8")
    table = Table(path)
    _force(table.engine, [*FACES, 15, 1])
    table.choose("anfall", seat="Ada")
    result = table.say("Jag slår vakten med värjan om han springer", seat="Ada")
    assert result.resolution.action.id == "attack/varja/vakt" and not _given(result)


@pytest.mark.parametrize(("option", "offered"), [
    ("off", []),
    ("standing_orders", [ORDER, ANYONE, "order/leaves/subdue/varja/vakt",
                         "order/leaves/subdue/varja"]),
])
def test_what_can_be_ordered_follows_the_option(tmp_path, option, offered):
    # A bow is no weapon for it, and a game that says nothing lets its players give orders.
    table = _fight(tmp_path, [], options=f"pc_reactions: {option}")
    ctx = table.engine.rules.context(table.state, table.state.current_node_id, speaker="ada")
    assert [one.id for one in standing_orders.offered(ctx)] == offered
    assert bool(runner.spoken(ctx).moments) == bool(offered)


def test_without_zones_there_is_nowhere_to_leave(tmp_path):
    table = _fight(tmp_path, [], STRID, table=RUNS.replace("{action: move, toward: dack}, ", ""))
    assert table.engine.rules.orders(table.state, table.state.current_node_id, "Ada") == {}
    assert table.choose(ORDER, seat="Ada").resolution.action is None


def test_another_seat_cannot_give_an_order_now(tmp_path):
    table = _fight(tmp_path, [])
    result = table.say("Om vakten går slår jag honom", seat="Bo")
    assert _asked(result) == "Vänta, nu är det Ada som står på tur."
    assert all(one.order is None for one in _mode(table).combatants.values())


# -- a moment of the game's own ---------------------------------------------------


ARRIVES = """\
schema: galdr/game_rules@1
orders:
  kommer:
    menu: order_actions
    whom: target
    where: not weapon.ranged
    cost: {reaction: 1}
    words:
      verbs: [kommer, kommer fram]
      anyone: någon
      given: "Om {{ slot.who }} kommer {{ slot.does }}."
      goes_off: "{{ slot.name }} väntade på {{ slot.who }}."
      hint: "Du kan slå den som kommer."
rules:
  move:
    params: {mover: actor, to: zone, withdrawing: bool}
    do:
      - place: {target: mover, zone: to}
      - moment: {id: kommer, who: mover}
"""
COMES = RUNS.replace("toward: dack", "toward: kaj")


def _own(tmp_path: Path, rules: str) -> Path:
    path = _package(tmp_path, ZONED, COMES)
    (path / "rules.yaml").write_text(rules, encoding="utf-8")
    return path


def test_a_game_can_have_a_moment_of_its_own(tmp_path):
    table = Table(_own(tmp_path, ARRIVES))
    _force(table.engine, [*FACES, 15, 3])
    table.choose("anfall", seat="Ada")
    # Its moment and the ruleset's are told apart by what the line calls them.
    assert _given(table.say("Om vakten kommer slår jag honom", seat="Ada")) \
        == "Om vakten kommer slår du till med värjan."
    _all_pass(table)
    assert (_one(table, "vakt").zone, _one(table, "vakt").hp) == ("kaj", 2)
    assert "Ada väntade på vakten." in _told(table)


def test_something_else_in_the_game_can_be_called_moment(tmp_path):
    path = _own(tmp_path, ARRIVES)
    (path / "state.yaml").write_text(
        "schema: galdr/state@2\nflags: {slut: {type: bool, default: false}}\n"
        "counters: {moment: {start: 0, min: 0, max: 3, narrator: hidden}}\n", encoding="utf-8")
    assert load_package(path).package.rules.orders.keys() == {"kommer"}


@pytest.mark.parametrize(("old", "new", "message"), [
    (ARRIVES[ARRIVES.index("    words:"):ARRIVES.index("rules:")], "",
     "rules.yaml: the ruleset has no order kommer, so it needs words of its own."),
    ("      - moment: {id: kommer, who: mover}\n", "",
     ("rules.yaml: nothing in the game has the effect moment with kommer, so an order for it can "
      "never be carried out.")),
    ("Om {{ slot.who }} kommer", "Om {{ slot.vem }} kommer", "rules.yaml: "),
])
def test_a_moment_of_its_own_that_could_not_be_played_stops_the_load(tmp_path, old, new, message):
    assert ARRIVES.count(old) == 1
    with pytest.raises(PackageError) as stopped:
        load_package(_own(tmp_path, ARRIVES.replace(old, new)))
    found = [f"{one.file}: {one.message}" for one in stopped.value.issues]
    assert any(one.startswith(message) for one in found), found


# -- the roll, the journal and the save ------------------------------------------


def test_inspiration_can_be_spent_on_an_orders_roll_and_nothing_stops_it(tmp_path):
    table = _fight(tmp_path, [4, 15, 3], waits=True)
    table.choose(ORDER, seat="Ada")
    table.state.party["ada"].marks[KEY] = True
    before = _mode(table).model_dump_json()
    table.choose("pass_turn", seat="Ada")
    asked = table.choose("pass_turn", seat="Bo")
    roll = asked.window
    assert (roll.by, roll.target, roll.stoppable, roll.inspiration) == ("ada", "vakt", False, "held")
    assert _one(table, "vakt").zone == "kaj" and _one(table, "ada").budget["reaction"] == 1
    assert json.loads(_mode(table).model_dump_json())["order"] == json.loads(before)["order"]
    table.say("med inspiration", seat="Ada")
    assert _one(table, "vakt").hp == 2 and _one(table, "vakt").zone == "bro"
    assert table.state.party["ada"].marks[KEY] is False


def test_the_roll_of_an_order_is_not_read_back_as_what_someone_chose(tmp_path):
    # Ada shoves the guard away herself, and that sets off the order she has given.
    table = _fight(tmp_path, [15, 3], waits=True, items=SHOVE, party=PARTY.replace(
        "[varja, bage, flaska]", "[varja, stake]"))
    table.choose(ORDER, seat="Ada")
    result = table.choose("stake/knuffa/vakt/bro", seat="Ada")
    assert result.window is None and "readback" not in result.announced
    assert _one(table, "vakt").hp == 2


def test_an_order_that_is_carried_out_is_replayed_from_its_journal(tmp_path):
    path = _package(tmp_path)

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(tmp_path / "kvall.jsonl"))
    state = first.create_session(rng_seed=7)

    async def play() -> None:
        await first.process_turn(state.session_id, InputEvent.start())
        await first.process_turn(state.session_id, InputEvent(
            kind=InputKind.CHOOSE, action_id="anfall", seat="Ada"))
        while state.mode.seat != "ada":
            await first.process_turn(state.session_id, InputEvent(
                kind=InputKind.CHOOSE, action_id="pass_turn", seat=state.mode.seat))
        await first.process_turn(state.session_id, InputEvent(
            kind=InputKind.SAY, text="Om vakten går slår jag honom", seat="Ada"))
        for _ in range(4):
            if state.mode is not None:
                await first.process_turn(state.session_id, InputEvent(
                    kind=InputKind.CHOOSE, action_id="pass_turn", seat=state.mode.seat))

    asyncio.run(play())
    records = read_journal(tmp_path / "kvall.jsonl")
    # The guard has nothing to strike with, so the blow is Ada's.
    assert any(roll.name == "hit" for one in records for roll in one.rolls)
    again = asyncio.run(replay_journal(engine(), records))
    assert (again.mode and again.mode.model_dump()) == (state.mode and state.mode.model_dump())


def test_a_save_keeps_an_order_and_is_refused_when_the_game_has_lost_it(tmp_path):
    table = _fight(tmp_path, [])
    table.choose(ORDER, seat="Ada")
    state = GameState.model_validate_json(table.state.model_dump_json())
    assert state.mode.combatants["ada"].order == _one(table, "ada").order
    book = table.engine.rules.book
    assert runner.lost(book, state) == ""
    state.mode.combatants["ada"].order.moment = "arrives"
    assert runner.lost(book, state) == (
        "the encounter strid with a standing order its rules no longer have")
