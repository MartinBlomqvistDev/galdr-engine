"""A turn is resolved first and told after: what is told changes nothing a rule reads (step 8)."""

import asyncio
from pathlib import Path

from galdr.core.engine import GaldrEngine
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.game import load_game
from galdr.rules.rng import session_rng
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package

APP = Path(__file__).resolve().parents[1]
FIXTURE_SHIP = APP.parent / "packages" / "games" / "fixture_ship"


def _engine() -> GaldrEngine:
    game = load_game(FIXTURE_SHIP)
    ai = MockAIService()
    return GaldrEngine(game.scenario, ai, ai, package=game.package)


def _stands(engine: GaldrEngine, state: GameState) -> str:
    """Everything a rule can read after a turn: the session but its history, and the seats' memory."""
    session = state.model_dump_json(
        exclude={"session_id", "created_at", "updated_at", "dialog_history"})
    ident = state.session_id
    return repr((session, engine._seats.get(ident), engine._pending.get(ident)))


def _say(text: str) -> InputEvent:
    return InputEvent(kind=InputKind.SAY, text=text)


RUN = [
    InputEvent.start(),
    InputEvent.choose("oppna_luckan", "Märta, hjälp mig med luckan"),
    InputEvent.let_go(),                # the roll waited
    *[InputEvent.choose("rakna_lararna")] * 3,
    _say("vad händer här egentligen?"),
    _say("vi går upp på däcket"),       # a trigger sends the group down the gangway to the quay
    _say("vad kan vi göra"),
    _say("vi går upp på däcket"),       # and now it stops on the deck
    _say("jag skriver i loggen"),
    InputEvent.choose("kasta_loss"),    # read back
    _say("nej"),
    InputEvent.choose("kasta_loss"),
    _say("ja"),
    _say("hallå?"),
]


def test_a_turn_that_is_not_told_leaves_the_session_as_a_told_one():
    told, untold = _engine(), _engine()
    a = told.create_session(rng_seed=4)
    b = untold.resume(a.model_copy(deep=True))
    results: list[TurnResult] = []
    for number, event in enumerate(RUN):
        results.append(asyncio.run(told.process_turn(a.session_id, event)))
        asyncio.run(untold.resolve_input(
            b, event, TurnResult(session_id=b.session_id, event=event)))
        assert _stands(told, a) == _stands(untold, b), (number, event.text or event.action_id)

    # The run went the way it was written for.
    said = [segment.text for result in results for segment in result.segments]
    assert "Hör ni? Tidvattnet har vänt." in said
    assert results[7].path == ["dacket", "landgangen", "kajen"]
    assert results[9].path == ["dacket"]
    assert results[9].segments[0].text.startswith("Däcket gungar")
    assert a.variables["flag.loggrad"] == "jag skriver i loggen"
    assert results[11].resolution.asked and results[12].resolution.stopped == "kasta_loss"
    assert a.current_node_id == "pa_drift" and results[14].ended


def test_who_an_opening_lets_talk_to_the_table_is_known_before_it_is_read(tmp_path):
    table = Table(package(tmp_path, {
        "start": "title: Kajen\npresent: [narrator, torga]\nopening: [{torga: Ni kom.}]\n"
                 "actions: [{id: svara, label: Svara, available_when: addressee == torga, do: []}]\n",
    }))
    engine, state = table.engine, table.engine.create_session(rng_seed=1)
    event = InputEvent.start()
    asyncio.run(engine.resolve_input(state, event, TurnResult(session_id="", event=event)))
    node = engine.scenario.get_node("start")
    assert [a.id for a in engine.available_actions(state, node)] == ["svara"]


def test_a_session_rolls_its_own_dice_and_nothing_a_game_is_played_with_can_change_that():
    assert _engine().rules.book.dice is session_rng
    prover = APP / "galdr" / "prove"
    for path in [*APP.glob("*.py"), *(APP / "galdr").rglob("*.py")]:
        if path.is_relative_to(prover) or path.name == "rng.py":
            continue
        source = path.read_text(encoding="utf-8")
        assert "book.dice =" not in source and "ForcedRng" not in source, path.name
