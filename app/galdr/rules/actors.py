"""Actors: the player characters and their opponents, under one contract.

An actor is a ``Character``: a name, ability scores, hit points, an
inventory and the weights its actions add before its scores crystallize.
The player characters come from ``party.yaml``, with their start scores,
hit points and level, and the ruleset's default for every ability the file
leaves out (MODELL-05). A game without ``party.yaml``, format 1 included,
has one player character, ``PARTY_OF_ONE``. Opponents come from the cast
under the same contract, with the ruleset's default scores, until
``content/`` gives them their own (step 7 and later).

Every effect that acts on an actor names it with a target selector:
``speaker``, the player character who spoke, which is the default, or a
player character's id. ``target_actor`` resolves it.
"""

from __future__ import annotations

from galdr.core.state import PARTY_OF_ONE, Character, GameState
from galdr.pkg.schemas import CastFile, PartyFile
from galdr.rules.rulesets import Ruleset

__all__ = ["DEFAULT_HP", "PARTY_OF_ONE", "SPEAKER", "ActorError", "cast_actor", "party_actors",
           "target_actor"]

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
        )
    return actors


def cast_actor(cast: CastFile, member_id: str, ruleset: Ruleset) -> Character:
    """A cast member as an actor: an opponent with the ruleset's default scores.

    Args:
        cast: The game's ``cast.yaml``.
        member_id: The member.
        ruleset: The game's ruleset.

    Returns:
        The actor.
    """
    member = cast.members[member_id]
    return Character(name=member.name, stats=ruleset.default_scores())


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
