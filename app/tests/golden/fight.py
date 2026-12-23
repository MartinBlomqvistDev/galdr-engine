"""Golden fights: the two encounters of fixture_ship, played on seeded dice.

``tests/golden/fixture_ship/<encounter>.txt`` holds an encounter as it goes for
each of the seeds in ``FIGHTS``, chosen so that they end in different ways.
Nothing is forced: every die, every draw between equals and every move of the
others comes from the session's seed, the ruleset, the game's ``rules.yaml``
and its tactics. For each turn a file has what Hanna does, the dice in the order
they are rolled, what happened, what the announcer and the cast say, and the hit
points afterwards.

The files change when a rule does. Run from ``app/`` and read the difference::

    python -m tests.golden.fight
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from galdr.core.turn import Segment, TurnResult

from tests.small_game import Table

ROOT = Path(__file__).resolve().parents[3]
SHIP = ROOT / "packages" / "games" / "fixture_ship"
GOLDEN = Path(__file__).parent / "fixture_ship"


@dataclass(frozen=True)
class Fight:
    """How an encounter is begun and what Hanna does in it.

    Attributes:
        begin: What is said on the way there, the last of which begins it.
        wishes: What she does with a turn: the first of these that she can.
        seeds: The seed of each session, and the exit its fight ends by.
    """
    begin: tuple[str, ...]
    wishes: tuple[str, ...]
    seeds: dict[int, str]


FIGHTS = {
    # Three on two at the rail, with a clock that Märta calls out.
    "dodlage": Fight(
        ("Vi går till däcket", "Vi möter tullarna"),
        ("ryta/tullare_1", "attack/batshake/tullare_2", "attack/batshake/tullare_1", "pass_turn"),
        {1: "timeout", 3: "victory"}),
    # Alone, over three zones, against somebody who comes close himself.
    "snokaren": Fight(
        ("Jag hejdar snokaren",),
        ("knuffa/snokare", "attack/batshake/snokare", "move/landgang", "pass_turn"),
        {1: "defeat", 2: "victory", 3: "timeout"}),
}


def _lines(table: Table, act: str, result: TurnResult) -> list[str]:
    """A turn as the golden file has it; the mock narrator's own words are left out."""
    def said(segment: Segment) -> bool:
        return segment.source != "generated"

    lines = [f"> {act}"]
    if result.dice is not None:
        lines.append(f"  check: {', '.join(map(str, result.dice.rolls))}")
    lines += [f"  {roll.name}: {', '.join(map(str, roll.faces))}" for roll in result.rolls]
    lines += [f"  * {effect}" for effect in result.effects]
    lines += [f"  {one.speaker}: {one.text}" for one in result.segments if said(one)]
    if table.state.mode is None:
        return [*lines, f"  = {result.left[0][1]}"]
    ctx = table.engine.rules.context(table.state, table.state.current_node_id)
    return [*lines, "  = " + ", ".join(f"{name} {ctx.field('actor', name, 'hp')}"
                                       for name in table.state.mode.order)]


def play(fight: Fight, seed: int) -> tuple[list[str], str]:
    """Play a fight on a seed.

    Args:
        fight: The fight.
        seed: The session's seed.

    Returns:
        The fight's lines, and the exit it ended by.
    """
    table = Table(SHIP, seed=seed)
    for act in fight.begin:
        result = table.say(act)
    lines = _lines(table, act, result)
    while table.state.mode is not None:
        if result.window is not None:
            act, result = "ja", table.say("Ja")
        else:
            menu = {action["id"] for action in result.available_actions}
            act = next(wish for wish in fight.wishes if wish in menu)
            result = table.choose(act)
        assert not result.error, result.error
        lines += _lines(table, act, result)
    return lines, result.left[0][1]


def render(name: str) -> str:
    """A golden file, whole."""
    fight = FIGHTS[name]
    return "\n\n".join("\n".join([f"seed {seed}", *play(fight, seed)[0]])
                       for seed in fight.seeds) + "\n"


if __name__ == "__main__":
    GOLDEN.mkdir(exist_ok=True)
    for one in FIGHTS:
        (GOLDEN / f"{one}.txt").write_text(render(one), encoding="utf-8", newline="\n")
