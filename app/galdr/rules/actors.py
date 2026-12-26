"""Actors: the player characters, and the creatures no player plays.

A player character is a ``Character``: a name, ability scores, hit points,
an inventory and the weights its actions add before its scores crystallize.
The player characters come from ``party.yaml``, with their start scores,
hit points and level, and the ruleset's default for every ability the file
leaves out (MODELL-05). A game without ``party.yaml``, format 1 included,
has one player character, ``PARTY_OF_ONE``.

A creature has a stat block from ``content/statblocks.yaml`` instead
(``Creatures``). A cast member with one keeps its hit points for the whole
save, in and between encounters (decision 41), and so the conditions that
last; any other creature exists only during its encounter. No creature is in
the party (decision 40).

Every effect that acts on an actor names it with a target selector:
``speaker``, the player character who spoke, which is the default, or a
player character's id. ``target_actor`` resolves it. ``damage`` and ``heal``
may also name a cast member with a stat block.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from galdr.core.state import PARTY_OF_ONE, Character, GameState
from galdr.pkg.schemas import PartyFile, StatBlock
from galdr.rules.rulesets import Ruleset
from galdr.rules.store import checked_hp

if TYPE_CHECKING:
    from galdr.pkg.compiler import CompiledPackage

__all__ = ["DEFAULT_HP", "PARTY_OF_ONE", "SPEAKER", "ActorError", "Creatures", "hp_band",
           "party_actors", "target_actor"]

# The hit points of a player character whose party.yaml gives none, as format 1's.
DEFAULT_HP = 20
# The target selector for the player character who spoke.
SPEAKER = "speaker"


class ActorError(Exception):
    """A target names no actor, or a turn has no speaker to target."""


def party_actors(party: PartyFile | None, ruleset: Ruleset, name: str) -> dict[str, Character]:
    """The player characters a session starts with.

    Args:
        party: The game's ``party.yaml``; None for a party of one.
        ruleset: The game's ruleset, for the default scores.
        name: The name of a party of one.

    Returns:
        Each player character by actor id, in ``party.yaml``'s order.
    """
    if party is None or not party.pcs:
        return {PARTY_OF_ONE: Character(name=name, stats=ruleset.default_scores(),
                                        hp=DEFAULT_HP, max_hp=DEFAULT_HP)}
    actors = {}
    for actor_id, pc in party.pcs.items():
        hp = pc.hp_max or DEFAULT_HP
        actors[actor_id] = Character(
            name=pc.name, stats={**ruleset.default_scores(), **pc.abilities}, hp=hp, max_hp=hp,
            level=party.level,
        )
    return actors


class Creatures:
    """The creatures of a package that no player plays, by actor id.

    Args:
        compiled: The compiled package.

    Attributes:
        blocks: The stat blocks by id.
        lasting: The cast members with a stat block, each with its block's id.
    """

    def __init__(self, compiled: CompiledPackage) -> None:
        self._cast = compiled.cast.members
        self._named = {
            encounter.id: {one.id or one.ref: one.name for one in encounter.combatants if one.name}
            for encounter in (compiled.encounters or {}).values()
        }
        self._listed = {
            encounter.id: {one.id or one.ref: one.ref for one in encounter.combatants}
            for encounter in (compiled.encounters or {}).values()
        }
        self.blocks = compiled.statblocks or {}
        self.lasting = {
            ident: member.statblock for ident, member in self._cast.items()
            if member.statblock is not None
        }

    def block(self, state: GameState, ident: str) -> StatBlock | None:
        """A creature's stat block; None for anyone who has none now."""
        ref = self.kind(state, ident)
        return self.blocks[ref] if ref is not None else None

    def absent(self, state: GameState, ident: str) -> bool:
        """Whether the encounter being played lists someone who is not in it.

        So it is for a combatant whose ``when`` did not hold as it began.
        """
        fight = state.mode
        return fight is not None and ident not in fight.combatants \
            and ident in self._listed.get(fight.id, {})

    def kind(self, state: GameState, ident: str) -> str | None:
        """The id of an actor's stat block; None for a player character, or for nobody."""
        ref = self.lasting.get(ident)
        if ref is None and state.mode is not None and ident in state.mode.combatants:
            ref = state.mode.combatants[ident].block
        return ref

    def name(self, state: GameState, ident: str) -> str | None:
        """A creature's name: a cast member's own, else the encounter's for it, else its block's."""
        block = self.block(state, ident)
        if block is None and self.absent(state, ident):
            assert state.mode is not None
            block = self.blocks[self._listed[state.mode.id][ident]]
        if block is None:
            return None
        if ident in self.lasting:
            return self._cast[ident].name
        assert state.mode is not None
        return self._named.get(state.mode.id, {}).get(ident, block.name)

    def hp(self, state: GameState, ident: str) -> int:
        """A creature's hit points now; its stat block's when nothing has changed them."""
        block = self.block(state, ident)
        assert block is not None
        if ident in self.lasting:
            now = state.cast_hp.get(ident)
        else:
            assert state.mode is not None
            now = state.mode.combatants[ident].hp
        # A saved value may be over the most the stat block gives after an update.
        return block.hp.fixed if now is None else min(now, block.hp.fixed)

    def write_hp(self, state: GameState, ident: str, value: int) -> None:
        """Set a creature's hit points through the gate, where they are kept.

        Raises:
            StoreError: The value is not a whole number from 0 to the most.
        """
        block = self.block(state, ident)
        assert block is not None
        value = checked_hp(value, block.hp.fixed)
        if ident in self.lasting:
            state.cast_hp[ident] = value
        else:
            assert state.mode is not None
            state.mode.combatants[ident].hp = value


def hp_band(hp: int, max_hp: int) -> str:
    """How hurt someone is, as a value of the ``hp_band`` enum."""
    if hp >= max_hp:
        return "unhurt"
    if hp * 2 >= max_hp:
        return "hurt"
    return "badly_hurt" if hp > 0 else "down"


def target_actor(state: GameState, selector: str | None, speaker: str | None) -> str:
    """The actor id a target selector names in a turn.

    Args:
        state: The session.
        selector: ``speaker``, a player character's id, or None for ``speaker``.
        speaker: The player character who spoke, if any.

    Returns:
        The actor id.

    Raises:
        ActorError: The id names no player character, or the turn has no
            speaker and the party has more than one character.
    """
    selector = selector or SPEAKER
    if selector != SPEAKER:
        if selector not in state.party:
            raise ActorError(f"no player character has the id {selector}")
        return selector
    if speaker is not None:
        return speaker
    if len(state.party) == 1:
        return next(iter(state.party))
    raise ActorError("the turn has no speaker, and the party has more than one character")
