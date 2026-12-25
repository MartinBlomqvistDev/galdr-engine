"""The prompt composer: the narrator's messages from data, in three classes.

Every slot of the narrator's prompt belongs to a class (section 4.6 of the
engine plan):

- **stable**, the same bytes for the whole game: the language rule, the
  engine's invariants, the game's identity and rules, and the tone of each
  result tier;
- **scene**, the same bytes within a scene: who is present, with each cast
  member's direction and ``cover`` line, and the scene's heading, direction
  and word cap;
- **turn**, the last user message: the player's line, the outcome and the
  context lines.

Stable and scene slots make the system message and turn slots the last user
message, with the dialog history between them. The system message, which is
the prefix a model provider can reuse, is therefore byte-identical between
turns in a scene, and its stable part between scenes. ``validate_order``
rejects a slot whose class comes before the class of a slot already placed,
such as a stable slot after a scene or turn slot.

Every fixed word comes from the language package under ``prompt``: the
language rule, the invariants, the headings, the tiers and the word cap.
The scene heading and the word cap are rendered in every scene. Nothing here
names a game: identity, rules, cast and scenes come from the game's data.
A cast member's ``never_reveal`` text never reaches the composer, since
``CastDirection`` has no field for it; the model gets the ``cover`` line
instead.

The same composer serves a game package (``compose_package``, from its
``build/compiled.json``) and a format 1 scenario (``scenario_direction`` and
``node_direction``).

With ``direction.version: 2`` a game's narrator tags every passage with its
speaker (``prompt.output_format``), as the history it reads is tagged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from enum import IntEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from galdr.pkg.lang import REGISTRY, Lang, load_lang, with_rule_words
from galdr.rules.rulesets import CLASSIC, game_ruleset, load_ruleset

if TYPE_CHECKING:
    from galdr.core.nodes import NarrativeNode, Scenario
    from galdr.core.turn import TurnResolution
    from galdr.pkg.compiler import CompiledPackage

# Separates the slots of one message.
SLOT_SEPARATOR = "\n\n"

# The invariant left out when the game lets the narrator say numbers.
NUMBERS_INVARIANT = "prompt.invariants.no_numbers"

# The language keys of the engine's invariants, in the registry's order.
INVARIANT_KEYS: tuple[str, ...] = tuple(k for k in REGISTRY if k.startswith("prompt.invariants."))


def _classic_tiers() -> list[str]:
    return load_ruleset(CLASSIC).tier_ids


class PromptClass(IntEnum):
    """How long a slot's bytes stay the same; slots are placed in this order."""

    STABLE = 0
    SCENE = 1
    TURN = 2


class PromptSlot(BaseModel):
    """One rendered part of the narrator's prompt.

    Attributes:
        name: The slot's name, such as ``identity`` or ``scene``.
        prompt_class: The slot's class.
        text: The rendered text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    prompt_class: PromptClass
    text: str


class PromptOrderError(ValueError):
    """A slot comes after a slot of a later class."""


class GameDirection(BaseModel):
    """What the game tells the narrator for the whole game.

    Attributes:
        identity: Who the narrator is and what the game is.
        rules: The game's rules for the narrator, in order.
        numbers_aloud: Whether the narrator may say numbers; when False the
            engine's invariant against numbers is part of the prompt.
        tiers: The tiers of the game's ruleset, in its order, whose tone
            the prompt gives; ``galdr-classic``'s for format 1.
        tagged: Whether the narrator is told to begin each passage with its
            speaker's tag and to make up nothing the players could use (a
            package's ``direction.version: 2``).
    """

    model_config = ConfigDict(extra="forbid")

    identity: str = ""
    rules: list[str] = Field(default_factory=list)
    numbers_aloud: bool = False
    tiers: list[str] = Field(default_factory=_classic_tiers)
    tagged: bool = False


class CastDirection(BaseModel):
    """A cast member as the model may see it.

    There is no field for ``never_reveal``: that text goes to the output
    guard only and never to a model.

    Attributes:
        name: The member's name.
        direction: How the model plays the member.
        cover: What the model is told in place of the member's secret.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    direction: str = ""
    cover: str = ""


class SceneDirection(BaseModel):
    """What the narrator is told for one scene.

    Attributes:
        title: The scene's title, rendered in its heading.
        direction: The scene's direction.
        max_words: The word cap for a generated reply.
        present: The cast members the model may voice here.
        tags: The speaker tags of the present members, by id; empty for a
            format 1 node, which has no cast.
    """

    model_config = ConfigDict(extra="forbid")

    title: str
    direction: str = ""
    max_words: int = Field(ge=1)
    present: list[CastDirection] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class Composition(BaseModel):
    """A composed narrator request.

    Attributes:
        slots: Every slot, in order.
        messages: The chat messages: the system message from the stable and
            scene slots, the history, and the user message from the turn
            slots.
    """

    slots: list[PromptSlot]
    messages: list[dict[str, str]]

    @property
    def prefix(self) -> str:
        """The system message: the stable and scene slots."""
        return self.messages[0]["content"]

    @property
    def prefix_hash(self) -> str:
        """The SHA-256 of the prefix, as ``sha256:<hex>``."""
        return "sha256:" + hashlib.sha256(self.prefix.encode("utf-8")).hexdigest()


def validate_order(slots: Sequence[PromptSlot]) -> None:
    """Check that the slots come stable first, then scene, then turn.

    Args:
        slots: The slots in the order they will be placed.

    Raises:
        PromptOrderError: A slot's class comes before the class of a slot
            placed earlier, such as a stable slot after a turn slot.
    """
    latest: PromptSlot | None = None
    for slot in slots:
        if latest is not None and slot.prompt_class < latest.prompt_class:
            raise PromptOrderError(
                f"the {slot.prompt_class.name.lower()} slot '{slot.name}' comes after the "
                f"{latest.prompt_class.name.lower()} slot '{latest.name}'; stable slots come "
                "first, then scene slots, then turn slots"
            )
        if latest is None or slot.prompt_class > latest.prompt_class:
            latest = slot


def _heading(lang: Lang, key: str, title: str = "") -> str:
    """A Markdown heading from ``prompt.headings.<key>``, with a title after a colon."""
    heading = lang.text(f"prompt.headings.{key}")
    return f"## {heading}: {title}" if title else f"## {heading}"


def _join(*parts: str) -> str:
    """The non-empty parts, one per line."""
    return "\n".join(part.strip("\n") for part in parts if part.strip())


def stable_slots(lang: Lang, game: GameDirection) -> list[PromptSlot]:
    """The slots that stay the same for the whole game.

    Args:
        lang: The game's language package.
        game: The game's direction.

    Returns:
        The language rule and the invariants; the identity and the rules
        when the game has them; the tone of each result tier.
    """
    invariants = [
        lang.text(key) for key in INVARIANT_KEYS
        if not (game.numbers_aloud and key == NUMBERS_INVARIANT)
    ]
    if game.tagged:
        invariants.append(lang.text("prompt.made_up"))
    slots = [
        PromptSlot(
            name="language_rule", prompt_class=PromptClass.STABLE,
            text=lang.text("prompt.language_rule"),
        ),
        PromptSlot(name="invariants", prompt_class=PromptClass.STABLE, text=_join(*invariants)),
    ]
    if game.identity.strip():
        slots.append(PromptSlot(
            name="identity", prompt_class=PromptClass.STABLE,
            text=_join(_heading(lang, "identity"), game.identity),
        ))
    if game.rules:
        slots.append(PromptSlot(
            name="rules", prompt_class=PromptClass.STABLE,
            text=_join(_heading(lang, "rules"), *(f"- {rule}" for rule in game.rules)),
        ))
    slots.append(PromptSlot(
        name="tiers", prompt_class=PromptClass.STABLE,
        text=_join(_heading(lang, "tiers"),
                   *(f"- {lang.ruleset_word(f'prompt.tiers.{tier}')}" for tier in game.tiers)),
    ))
    if game.tagged:
        slots.append(PromptSlot(
            name="format", prompt_class=PromptClass.STABLE,
            text=_join(_heading(lang, "format"), lang.text("prompt.output_format")),
        ))
    return slots


def scene_slots(lang: Lang, scene: SceneDirection, tagged: bool = False) -> list[PromptSlot]:
    """The slots that stay the same within one scene.

    Args:
        lang: The game's language package.
        scene: The scene's direction.
        tagged: Whether the answer is tagged also with one member present.

    Returns:
        The present cast, each member as an item that starts with its name
        on a line of its own after "- ", followed by its direction and cover
        line, so the model sees where one member ends and the next begins;
        and the scene with its heading, direction and word cap. The heading
        and the word cap are there in every scene. A package's scene with
        more than one cast member present lists the speaker tags the model
        may use there; with one, every line is that member's, and the tag is
        listed only in a game whose answers are always tagged.
    """
    members = [_join(f"- {m.name}", m.direction, m.cover) for m in scene.present]
    if len(scene.tags) > 1 or tagged:
        tags = lang.pack.list_join.sep.join(f"[{tag}]" for tag in scene.tags)
        members.append(lang.text("prompt.speaker_tags", tags=tags))
    return [
        PromptSlot(
            name="cast", prompt_class=PromptClass.SCENE,
            text=_join(_heading(lang, "cast"), *members),
        ),
        PromptSlot(
            name="scene", prompt_class=PromptClass.SCENE,
            text=_join(
                _heading(lang, "scene", scene.title),
                scene.direction,
                lang.text("prompt.word_cap", words=scene.max_words),
            ),
        ),
    ]


def free_line(
    lang: Lang, *, table: bool, turn_of: str = "", actions: Sequence[str] = (),
    rooms: Sequence[str] = (),
) -> list[str]:
    """How a line that is none of the game's actions is answered (``direction.version: 2``).

    Args:
        lang: The game's language package.
        table: Whether the game has more than one player.
        turn_of: Whose turn it still is in an encounter, or empty.
        actions: The labels of what can be done here now.
        rooms: The names of the rooms the players can walk to from here.

    Returns:
        The lines, which stand in the outcome in place of ``prompt.no_action``.
    """
    lines = [lang.text("prompt.free_line"), lang.text(
        "prompt.free_line_rooms", rooms=lang.words.join(list(rooms), lang.words.and_))
        if rooms else lang.text("prompt.free_line_leave")]
    if table:
        lines.append(lang.text("prompt.free_line_player"))
    if turn_of:
        lines += [lang.text("prompt.encounter.same_turn", name=turn_of),
                  lang.text("prompt.encounter.free_line")]
    if actions:
        lines += [lang.text("prompt.free_line_actions"), *(f"- {label}" for label in actions)]
    return lines


def build_outcome_direction(
    resolution: TurnResolution | None, actor: str, lang: Lang, free: Sequence[str] = (),
    only_this: bool = False, told: bool = False,
) -> str:
    """State what the engine decided this turn, in words and without numbers.

    Every word comes from the language package: the heading and lines under
    ``prompt.outcome``, the actor line ``prompt.outcome_actor``, the result
    tiers under ``prompt.tiers``, the ability names under ``prompt.abilities``,
    what the rules decided in an encounter under ``prompt.encounter`` and
    ``prompt.no_action``.

    Args:
        resolution: The turn's resolution, or None when there was none.
        actor: Who acted.
        lang: The scenario's language package.
        free: What stands in place of ``prompt.no_action`` when no action
            was resolved, as ``free_line`` gives it.
        only_this: Say that nothing else in the player's line has happened
            (``direction.version: 2``).
        told: Written lines have told the result, so neither its tier nor
            that it happens is said: next to them it only invites telling it
            again, or otherwise.

    Returns:
        An outcome block: actor, the matched action's label, whom the line
        was said to and the action's description, and the result tier or
        what the rules decided, line by line; or whom the line was said to
        and that no action was resolved. What the game's effects direct
        comes last.
    """
    heading = lang.text("prompt.outcome.heading")
    said_to = [lang.text("prompt.outcome.addressee", name=resolution.addressee)] \
        if resolution is not None and resolution.addressee else []
    directions = resolution.directions if resolution is not None else []
    if resolution is None or resolution.action is None:
        return "\n".join(
            [heading, *said_to, *(free or [lang.text("prompt.no_action")]), *directions])
    action = resolution.action
    lines = [
        heading,
        lang.text("prompt.outcome_actor", actor=actor),
        lang.text("prompt.outcome.action", label=action.label),
        *said_to,
    ]
    if action.description:
        lines.append(lang.text("prompt.outcome.meaning", description=action.description))
    if told:
        pass
    elif resolution.dice is None and not resolution.facts:
        lines.append(lang.text("prompt.outcome.no_roll"))
    elif resolution.dice is not None:
        tier = lang.ruleset_word(f"prompt.tiers.{resolution.dice.tier}")
        ability = lang.ruleset_word(f"prompt.abilities.{resolution.dice.ability}")
        lines.append(lang.text("prompt.outcome.rolled", ability=ability, tier=tier))
    if resolution.facts:
        lines += [lang.text("prompt.encounter.heading"), *resolution.facts]
    if resolution.blocked:
        lines.append(lang.text("prompt.outcome.blocked"))
    if only_this:
        lines.append(lang.text("prompt.outcome.only_this"))
    return "\n".join([*lines, *directions])


def outcome_turn_slots(
    lang: Lang,
    beat: str,
    actor: str,
    player_line: str,
    resolution: TurnResolution | None,
    context: str,
    state_lines: Sequence[str] = (),
    party_lines: Sequence[str] = (),
    arriving: str = "",
    facts: Sequence[str] = (),
    directions: Sequence[str] = (),
    words: int | None = None,
    said: Sequence[str] = (),
    leaving: bool = False,
    free: Sequence[str] = (),
    known: Sequence[str] = (),
    only_this: bool = False,
    asked: str = "",
) -> list[PromptSlot]:
    """The turn slots: what happened this turn, without numbers.

    Args:
        lang: The game's language package.
        beat: ``reply`` (an answer to the player's line), ``outcome`` (a
            short outcome before a scene's written opening), ``arrival``
            (entering a scene without written text) or ``fight`` (what was
            decided as a trigger began an encounter).
        actor: Who acted.
        player_line: The player's line; unused on arrival, which has ``asked``,
            and for a fight.
        resolution: The turn's resolution, None on a signal.
        context: The geofence and ambient lines, or an empty string.
        state_lines: The visible state in words, as ``state.yaml`` renders it.
        party_lines: Each player character and how hurt they are, in words.
        arriving: Who came to this scene after the outcome, moved on by a
            trigger; empty when no one did.
        facts: What the rules decided, for a fight.
        directions: What the effects of a scene the turn came to direct.
        words: The word cap of this reply alone, below the scene's; None for
            the scene's.
        said: What has been said aloud since the player's line, as the
            history gives it.
        leaving: For an ``outcome``: it is told in the scene the players
            leave.
        free: How a line that is no action is answered, as ``free_line``
            gives it.
        known: The visible state that the table knew before this turn. It
            stands last in the state, as told already.
        only_this: Whether the outcome says that nothing else in the line
            has happened (``direction.version: 2``). On arrival it says what
            to tell of the place.
        asked: The player's line with the name of who said it, for an arrival
            that is the answer to it; empty when something has been told since.

    Returns:
        The visible state and the party first, when given. Then on arrival
        the arrival line after what the player ``asked``, and for a fight what
        was decided; otherwise the player's line once with the actor's
        name and the outcome block, what has been said since, before an
        opening the note to keep it short, and the arrival line when a
        trigger moved the group here after it. The directions follow what they belong to, then this
        reply's own word cap, and the context lines come last.
    """
    turn = PromptClass.TURN
    slots: list[PromptSlot] = []
    told = [lang.text("prompt.state_known"), *known] if known else []
    if state_lines or told:
        slots.append(PromptSlot(name="state", prompt_class=turn,
                                text=_join(_heading(lang, "state"), *state_lines, *told)))
    if party_lines:
        slots.append(PromptSlot(name="party", prompt_class=turn,
                                text=_join(_heading(lang, "party"), *party_lines)))
    if beat == "arrival":
        if asked:
            slots.append(PromptSlot(name="player", prompt_class=turn, text=asked))
        slots.append(PromptSlot(
            name="arrival", prompt_class=turn,
            text=_join(lang.text("prompt.outcome.arrival", actor=actor), *(
                [lang.text("prompt.outcome.arrival_seen")] if only_this else [])),
        ))
    elif beat == "fight" and facts:
        slots.append(PromptSlot(name="outcome", prompt_class=turn, text="\n".join([
            lang.text("prompt.outcome.heading"), lang.text("prompt.encounter.heading"), *facts,
            lang.text("prompt.encounter.only"),
        ])))
    elif beat != "fight":
        slots += [
            PromptSlot(
                name="player", prompt_class=turn,
                text=lang.text("prompt.history_line", name=actor, text=player_line),
            ),
            PromptSlot(
                name="outcome", prompt_class=turn,
                text=build_outcome_direction(
                    resolution, actor, lang, free, only_this, told=only_this and bool(said)),
            ),
        ]
        if said:
            slots.append(PromptSlot(name="said", prompt_class=turn,
                                    text=_join(lang.text("prompt.outcome.said"), *said)))
        if beat == "outcome":
            note = "leaving_note" if leaving else "entry_note"
            slots.append(PromptSlot(
                name="entry_note", prompt_class=turn, text=lang.text(f"prompt.outcome.{note}"),
            ))
        if arriving:
            slots.append(PromptSlot(
                name="arrival", prompt_class=turn,
                text=lang.text("prompt.outcome.arrival", actor=arriving),
            ))
    if directions:
        slots.append(PromptSlot(name="direct", prompt_class=turn, text=_join(*directions)))
    if words is not None:
        slots.append(PromptSlot(name="cap", prompt_class=turn,
                                text=lang.text("prompt.word_cap_encounter", words=words)))
    if context:
        slots.append(PromptSlot(name="context", prompt_class=turn, text=context))
    return slots


def compose(
    lang: Lang,
    game: GameDirection,
    scene: SceneDirection,
    turn: Sequence[PromptSlot],
    history: Sequence[dict[str, str]] = (),
) -> Composition:
    """Compose the narrator's messages for one call.

    Args:
        lang: The game's language package.
        game: The game's direction, for the stable slots.
        scene: The scene's direction, for the scene slots.
        turn: The turn slots, such as ``outcome_turn_slots`` gives.
        history: Earlier messages, placed between the system message and the
            turn's user message.

    Returns:
        The slots and the messages.

    Raises:
        PromptOrderError: A slot comes after a slot of a later class, such
            as a turn slot passed with a stable class.
    """
    slots = [*stable_slots(lang, game), *scene_slots(lang, scene, game.tagged), *turn]
    validate_order(slots)
    system = SLOT_SEPARATOR.join(s.text for s in slots if s.prompt_class < PromptClass.TURN)
    user = SLOT_SEPARATOR.join(s.text for s in slots if s.prompt_class == PromptClass.TURN)
    messages = [
        {"role": "system", "content": system},
        *(dict(message) for message in history),
        {"role": "user", "content": user},
    ]
    return Composition(slots=slots, messages=messages)


def scenario_direction(scenario: Scenario) -> GameDirection:
    """The game direction of a format 1 scenario: its ``global_system_prompt``.

    Args:
        scenario: A format 1 scenario.

    Returns:
        The direction, with the global prompt as identity and no rules.
    """
    return GameDirection(identity=scenario.global_system_prompt)


def node_direction(node: NarrativeNode) -> SceneDirection:
    """The scene direction of a format 1 node.

    Args:
        node: A node of a format 1 scenario.

    Returns:
        The node's title; its ``system_prompt``, ``context_hint`` and its
        biome's name and description as direction; ``max_response_length``
        as word cap; and the node's voice as the one member present, by
        name. The voice's emotion and style are speech settings, not
        direction, and stay out of the prompt.
    """
    biome = node.biome
    return SceneDirection(
        title=node.title,
        direction=_join(
            node.system_prompt,
            node.context_hint,
            _join(biome.name, biome.description) if biome else "",
        ),
        max_words=node.max_response_length,
        present=[CastDirection(name=node.voice.character_name)],
    )


def package_lang(package: CompiledPackage) -> Lang:
    """The engine language package for a game, with the game's overrides.

    Args:
        package: The compiled game.

    Returns:
        The language of ``game.yaml: language`` with the overrides of the
        game's ``lang/<language>.yaml``, the stems it adds to the safety
        floor and the words of its ``rules.yaml``.
    """
    language = package.game.language
    override = package.lang.get(language)
    if override is None:
        return with_rule_words(load_lang(language), package.rules)
    return with_rule_words(
        load_lang(language, override.override, floor_stems=override.safety_floor_stems),
        package.rules)


def package_direction(package: CompiledPackage) -> GameDirection:
    """The game direction of a package: ``game.yaml: direction`` and ``turn_policy``.

    Args:
        package: The compiled game.

    Returns:
        The identity, the rules, whether numbers may be said and whether
        answers are tagged.
    """
    game = package.game
    return GameDirection(
        identity=game.direction.identity,
        rules=list(game.direction.rules),
        numbers_aloud=game.turn_policy.numbers_aloud,
        tiers=game_ruleset(package).tier_ids,
        tagged=game.direction.version == 2,
    )


def package_scene(package: CompiledPackage, scene_ref: str) -> SceneDirection:
    """The scene direction of one scene of a package.

    Args:
        package: The compiled game.
        scene_ref: The scene, as ``evening/scene``.

    Returns:
        The scene's title and direction, its ``max_words`` or the game's
        ``limits.max_words``, and its ``present`` cast with each member's
        name, direction and cover line. ``never_reveal`` is not read. With
        ``direction.one_voice`` the first member's tag is the only one.

    Raises:
        KeyError: The package has no such scene.
    """
    scene = package.scenes[scene_ref]
    members = package.cast.members
    return SceneDirection(
        title=scene.title,
        direction=scene.direction,
        max_words=scene.max_words or package.game.limits.max_words,
        present=[
            CastDirection(
                name=members[member].name,
                direction=members[member].direction,
                cover=members[member].cover or "",
            )
            for member in scene.present
        ],
        tags=scene.present[:1] if package.game.direction.one_voice else list(scene.present),
    )


def compose_package(
    package: CompiledPackage,
    scene_ref: str,
    turn: Sequence[PromptSlot],
    history: Sequence[dict[str, str]] = (),
    lang: Lang | None = None,
) -> Composition:
    """Compose the narrator's messages for a scene of a game package.

    Args:
        package: The compiled game.
        scene_ref: The scene, as ``evening/scene``.
        turn: The turn slots.
        history: Earlier messages.
        lang: The game's language; None loads it with ``package_lang``.

    Returns:
        The slots and the messages.

    Raises:
        KeyError: The package has no such scene.
    """
    return compose(
        lang or package_lang(package),
        package_direction(package),
        package_scene(package, scene_ref),
        turn,
        history,
    )
