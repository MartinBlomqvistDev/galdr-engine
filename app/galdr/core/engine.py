"""GALDR Engine — the main orchestration loop.

Coordinates all subsystems in a fixed 8-step order. The ordering is
not arbitrary; each step depends on the result of the previous one.
See process_input() for the reasoning behind each step's position.

Target: <2s end-to-end latency (p95) from player input to voice response.
"""

from __future__ import annotations

import logging
import secrets
import time
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from galdr.core.dice import skill_check, SkillCheckResult
from galdr.core.nodes import NarrativeNode, NodeAction, Scenario
from galdr.core.prompt_director import (
    build_context_messages,
    build_dice_narrative,
    build_system_prompt,
)
from galdr.core.state import Ability, GameState
from galdr.ambient.context import build_ambient_context
from galdr.geo.geofence import GeoPoint, check_proximity, calculate_reverb
from galdr.guardrails.filter import ContentFilter
from galdr.services.interfaces import LLMService, TTSService, VoiceParams

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Engine Response
# ---------------------------------------------------------------------------

class EngineResponse(BaseModel):
    """Komplett respons från motorn tillbaka till spelaren."""
    text: str = ""
    audio: bytes = b""
    node_id: str = ""
    available_actions: list[dict[str, str]] = Field(default_factory=list)
    dice_result: SkillCheckResult | None = None
    state_changes: list[str] = Field(default_factory=list)
    latency_ms: int = 0
    step_latencies: dict[str, float] = Field(default_factory=dict)

    model_config = {"arbitrary_types_allowed": True}


# ---------------------------------------------------------------------------
# Intent matching result
# ---------------------------------------------------------------------------

class IntentOutcome(str, Enum):
    """What the intent model made of the player's line."""
    MATCH = "match"  # it named one of the available actions
    NONE = "none"    # it said explicitly that no action matches
    ERROR = "error"  # the call failed or the answer named nothing known


class IntentResult(BaseModel):
    """The intent model's verdict on one line of player input."""
    outcome: IntentOutcome
    action: NodeAction | None = None


class TurnResolution(BaseModel):
    """What the deterministic part of a turn decided, before any narration.

    Attributes:
        action: The matched action, or None when the input matched nothing.
        dice: The skill check, when the action rolled one.
        from_node: The node the turn started in.
        node_id: The node the session stands in after the turn.
        effects: Descriptions of the state changes, in the order applied.
        blocked: The node the action would have led to when its entry
            conditions refused the player; empty otherwise.
    """
    action: NodeAction | None = None
    dice: SkillCheckResult | None = None
    from_node: str
    node_id: str
    effects: list[str] = Field(default_factory=list)
    blocked: str = ""

    @property
    def moved(self) -> bool:
        """True when the turn moved the session to another node."""
        return self.node_id != self.from_node


# Characters stripped from both ends of the intent model's answer: whitespace,
# Markdown code marks, quotes and sentence punctuation.
_ANSWER_TRIM = " \t\r\n`'\".,;:!?*"


# Characters stripped from both ends of a player's line before an exact match.
_INPUT_TRIM = " \t\r\n.,;:!?'\"`*()"
# A word shorter than this never counts in the offline word matcher.
MIN_CONTENT_WORD_LENGTH = 4

# Function words that never count in the offline word matcher, in the two
# languages the shipped games are written in. Without them a free question
# such as "what was that" hits any action whose text holds "whatever" or
# "that". Words that can carry a move in a scene ("still", "down", "back")
# are deliberately absent. The list belongs in per-language data once a game
# declares its language.
FUNCTION_WORDS: frozenset[str] = frozenset({
    # English
    "about", "after", "again", "also", "anyone", "anything", "been", "before",
    "being", "both", "could", "does", "doing", "done", "each", "even", "ever",
    "from", "have", "having", "here", "hers", "herself", "himself", "into",
    "itself", "just", "more", "most", "much", "must", "only", "other",
    "others", "ourselves", "really", "same", "should", "some", "someone",
    "something", "such", "than", "that", "their", "theirs", "them",
    "themselves", "then", "there", "these", "they", "this", "those", "very",
    "want", "were", "what", "whatever", "when", "where", "which", "while",
    "whom", "whose", "will", "with", "would", "your", "yours", "yourself",
    # Swedish
    "alla", "allt", "bara", "blev", "blir", "denna", "deras", "dessa", "detta",
    "dina", "ditt", "efter", "egentligen", "eller", "finns", "hade", "hans",
    "hennes", "honom", "inte", "kunde", "mina", "mitt", "mycket", "måste",
    "någon", "något", "några", "också", "samma", "sedan", "sina", "sitt",
    "skulle", "utan", "vara", "varför", "varit", "vilka", "vilken", "vilket",
    "våra", "vårt",
})


def _content_words(text: str) -> set[str]:
    """Lower-case words of a text with punctuation and function words removed.

    Letters, digits and underscores make up words; everything else separates
    them, so "slip?" and "slip" are the same word and an action id stays one
    word.

    Args:
        text: Any text.

    Returns:
        The words of at least ``MIN_CONTENT_WORD_LENGTH`` characters that are
        not in ``FUNCTION_WORDS``.
    """
    cleaned = "".join(ch if ch.isalnum() or ch == "_" else " " for ch in text.lower())
    return {
        word for word in cleaned.split()
        if len(word) >= MIN_CONTENT_WORD_LENGTH and word not in FUNCTION_WORDS
    }


def normalize_intent_answer(answer: str) -> str:
    """Reduce the intent model's raw answer to a bare, lower-case id.

    Args:
        answer: The model's text, e.g. ``"`go_still`."`` or ``"None."``.

    Returns:
        The answer without surrounding whitespace, backticks, quotes or
        punctuation, lower-cased, e.g. ``"go_still"`` or ``"none"``.
    """
    return answer.strip(_ANSWER_TRIM).lower()


# ---------------------------------------------------------------------------
# GALDR Engine
# ---------------------------------------------------------------------------

class GaldrEngine:
    """Core narrative engine — orchestrates state, mechanics, and AI generation.
    
    Implements Dependency Injection for AI services to support modular
    backending and deterministic test mocking. The engine never reads the
    settings: every service it uses is passed in here.
    """

    def __init__(
        self,
        scenario: Scenario,
        llm: LLMService,
        tts: TTSService,
        intent_llm: LLMService | None = None,
    ):
        """Create an engine for one scenario.

        Args:
            scenario: The loaded scenario.
            llm: The narrator model.
            tts: The speech synthesis service.
            intent_llm: The model that matches free speech to an action. None
                means the offline word matcher alone resolves player input.
        """
        self.scenario = scenario
        self.sessions: dict[str, GameState] = {}
        self.llm = llm
        self.tts = tts
        self.intent_llm = intent_llm

    # ----- Session management -----

    def create_session(
        self, character_name: str = "Traveler", rng_seed: int | None = None
    ) -> GameState:
        """Start a session at the scenario's start node.

        Every session gets a dice seed, drawn at random when none is given,
        and the seed is logged so the session's dice can be replayed.

        Args:
            character_name: The player character's name.
            rng_seed: The dice seed, or None to draw one.

        Returns:
            The new session state.
        """
        seed = rng_seed if rng_seed is not None else secrets.randbits(32)
        state = GameState(rng_seed=seed)
        state.character.name = character_name
        state.current_node_id = self.scenario.start_node
        self.sessions[state.session_id] = state
        logger.info("New session: %s (%s), seed %d", state.session_id, character_name, seed)
        return state

    def get_session(self, session_id: str) -> GameState | None:
        return self.sessions.get(session_id)

    # ----- Main loop -----

    async def process_input(
        self,
        session_id: str,
        player_input: str,
        player_lat: float | None = None,
        player_lon: float | None = None,
    ) -> EngineResponse:
        """Process player input and return a complete engine response."""
        start_time = time.perf_counter()
        step_times: dict[str, float] = {}

        state = self.get_session(session_id)
        if not state:
            return EngineResponse(text="Session not found.", latency_ms=0)

        if player_lat is not None:
            state.player_lat = player_lat
            state.player_lon = player_lon

        node = self.scenario.get_node(state.current_node_id)
        if not node:
            return EngineResponse(
                text=f"Node '{state.current_node_id}' not found in scenario.",
                latency_ms=0,
            )

        state.record_dialog("player", player_input, node_id=node.id)

        combined_context = await self._scene_context(state, node, step_times)
        resolution = await self._resolve_turn(state, node, player_input, step_times)
        node = self.scenario.get_node(resolution.node_id) or node
        dice_result = resolution.dice
        state_changes = resolution.effects

        # Step 5: LLM generation
        t0 = time.perf_counter()
        ai_response = await self._generate_response(
            state, node, player_input, dice_result, combined_context
        )
        step_times["llm_gen"] = (time.perf_counter() - t0) * 1000

        # Step 6: Content filter
        t0 = time.perf_counter()
        content_filter = ContentFilter(node.forbidden_topics)
        filter_result = content_filter.check(ai_response)
        final_text = filter_result.text
        step_times["content_filter"] = (time.perf_counter() - t0) * 1000

        if final_text:
            state.record_dialog(
                node.voice.character_name, final_text,
                node_id=node.id, emotion=node.voice.emotion,
            )

        # Step 7: TTS
        t0 = time.perf_counter()
        audio = b""
        voice_params = VoiceParams(
            character_name=node.voice.character_name,
            emotion=node.voice.emotion,
            style=node.voice.style,
        )
        
        if state.player_lat and node.geo_lat:
            player_point = GeoPoint(state.player_lat, state.player_lon or 0)
            prox = check_proximity(player_point, node)
            if prox:
                voice_params.reverb = calculate_reverb(
                    prox.distance_meters, node.geo_radius_meters
                )
        
        audio = await self.tts.synthesize(final_text, voice_params) if final_text else b""
        step_times["tts"] = (time.perf_counter() - t0) * 1000

        available = node.get_available_actions(state)
        action_list = [{"id": a.id, "label": a.label} for a in available]

        latency = int((time.perf_counter() - start_time) * 1000)
        logger.info(f"Response generated in {latency}ms (session: {session_id})")

        return EngineResponse(
            text=final_text,
            audio=audio,
            node_id=node.id,
            available_actions=action_list,
            dice_result=dice_result,
            state_changes=[s for s in state_changes if s],
            latency_ms=latency,
            step_latencies=step_times
        )

    # ----- Streaming input processing -----

    async def process_input_stream(
        self,
        session_id: str,
        player_input: str,
        player_lat: float | None = None,
        player_lon: float | None = None,
    ):
        """Run steps 1-4 (GPS, intent, mechanics, transition) and return immediately.

        Returns (EngineResponse, async_token_generator).
        The token generator is LAZY — no LLM call happens until the caller
        iterates it. If the caller discards the generator (e.g. because the
        new node has scripted opening_text), no LLM call is made at all.

        TTFA improvement: callers pipe the token generator through
        galdr.utils.sentence_splitter.split_sentences and speak each
        sentence as it completes, instead of waiting for the full response.
        """
        start_time = time.perf_counter()
        step_times: dict[str, float] = {}

        state = self.get_session(session_id)
        if not state:
            async def _err():
                yield "Session not found."
            return EngineResponse(text="Session not found.", latency_ms=0), _err()

        if player_lat is not None:
            state.player_lat = player_lat
            state.player_lon = player_lon

        node = self.scenario.get_node(state.current_node_id)
        if not node:
            async def _err2():
                yield f"Node '{state.current_node_id}' not found."
            return EngineResponse(latency_ms=0), _err2()

        state.record_dialog("player", player_input, node_id=node.id)

        combined_context = await self._scene_context(state, node, step_times)
        resolution = await self._resolve_turn(state, node, player_input, step_times)
        node = self.scenario.get_node(resolution.node_id) or node
        dice_result = resolution.dice
        state_changes = resolution.effects

        available = node.get_available_actions(state)
        pre_latency = int((time.perf_counter() - start_time) * 1000)
        logger.info("[STREAM] steps 1-4 done in %dms; LLM stream is lazy", pre_latency)

        partial = EngineResponse(
            text="",
            audio=b"",
            node_id=node.id,
            available_actions=[{"id": a.id, "label": a.label} for a in available],
            dice_result=dice_result,
            state_changes=[s for s in state_changes if s],
            latency_ms=pre_latency,
            step_latencies=step_times,
        )

        return partial, self._generate_response_stream(
            state, node, player_input, dice_result, combined_context
        )

    async def _generate_response_stream(
        self,
        state: GameState,
        node: NarrativeNode,
        player_input: str,
        dice_result,
        context: str,
    ):
        """Async generator — yields LLM tokens as they arrive.

        Records dialog to state once the stream is complete or abandoned, and
        only what was yielded. When the model fails before anything was
        yielded, the scenario's fallback line is yielded instead; when it fails
        after text was already yielded, nothing is added.
        """
        messages = self._build_messages(state, node, player_input, dice_result, context)
        max_tokens = self._max_tokens(node)
        collected: list[str] = []

        try:
            async for chunk in self.llm.generate_text_stream(messages=messages, max_tokens=max_tokens):
                collected.append(chunk)
                yield chunk

        except Exception as e:
            logger.error("LLM stream error: %s", e)
            if not collected:
                fallback = self._generate_fallback()
                if fallback:
                    collected.append(fallback)
                    yield fallback
        finally:
            if collected:
                full_text = "".join(collected)
                state.record_dialog(
                    node.voice.character_name, full_text,
                    node_id=node.id, emotion=node.voice.emotion,
                )

    # ----- Node entry -----

    async def enter_node(self, session_id: str) -> EngineResponse:
        """Trigger a node's opening text — called on first visit or after a transition."""
        start_time = time.perf_counter()
        step_times: dict[str, float] = {}

        state = self.get_session(session_id)
        if not state:
            return EngineResponse(text="Session not found.")

        node = self.scenario.get_node(state.current_node_id)
        if not node:
            return EngineResponse(text="Node not found.")

        t0 = time.perf_counter()
        state_changes: list[str] = []
        for c in node.on_enter:
            state_changes.append(c.apply(state))
        state.visit_location(node.id, node.title)
        step_times["mechanics"] = (time.perf_counter() - t0) * 1000

        # Use the scripted opening text if one exists; otherwise generate
        t0 = time.perf_counter()
        if node.opening_text:
            text = node.opening_text
        else:
            text = await self._generate_response(
                state, node,
                "[Spelaren anländer till denna plats. Beskriv scenen och bjud in till interaktion.]",
                None, "",
            )
        step_times["llm_gen"] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        content_filter = ContentFilter(node.forbidden_topics)
        filter_result = content_filter.check(text)
        final_text = filter_result.text
        step_times["content_filter"] = (time.perf_counter() - t0) * 1000

        if final_text:
            state.record_dialog(
                node.voice.character_name, final_text,
                node_id=node.id, emotion=node.voice.emotion,
            )

        t0 = time.perf_counter()
        audio = b""
        voice_params = VoiceParams(
            character_name=node.voice.character_name,
            emotion=node.voice.emotion,
            style=node.voice.style,
        )
        audio = await self.tts.synthesize(final_text, voice_params) if final_text else b""
        step_times["tts"] = (time.perf_counter() - t0) * 1000

        available = node.get_available_actions(state)
        latency = int((time.perf_counter() - start_time) * 1000)

        return EngineResponse(
            text=final_text,
            audio=audio,
            node_id=node.id,
            available_actions=[{"id": a.id, "label": a.label} for a in available],
            state_changes=[s for s in state_changes if s],
            latency_ms=latency,
            step_latencies=step_times
        )

    # ----- Internal helpers -----

    async def _scene_context(
        self, state: GameState, node: NarrativeNode, step_times: dict[str, float]
    ) -> str:
        """Step 1: the geofence and ambient lines for the narrator.

        Both are computed against the node the turn starts in.

        Args:
            state: The session state.
            node: The node the turn starts in.
            step_times: Step latencies in ms; ``gps_ambient`` is added.

        Returns:
            The context lines joined by newlines, or an empty string.
        """
        t0 = time.perf_counter()
        geo_context = await self._check_geofence(state, node)
        ambient_context = await build_ambient_context(state.player_lat, state.player_lon)
        step_times["gps_ambient"] = (time.perf_counter() - t0) * 1000
        return "\n".join(filter(None, [geo_context, ambient_context]))

    async def _resolve_turn(
        self,
        state: GameState,
        node: NarrativeNode,
        player_input: str,
        step_times: dict[str, float],
    ) -> TurnResolution:
        """Steps 2 to 4: match the input, apply the mechanics, move between nodes.

        The turn counts once in ``player_turns`` and in ``turns_in_node``,
        which starts again from 0 when the turn enters another node.

        The target node's entry conditions are checked before the action's
        consequences are applied. When they refuse the player, the turn stays
        in the node, the branch's consequences are not applied, and the
        blocked transition is logged and reported. The roll and the stat
        weights still count: the player made the choice.

        Args:
            state: The session state; it is changed in place.
            node: The node the turn starts in.
            player_input: The player's line.
            step_times: Step latencies in ms; ``intent_match``, ``mechanics``
                and ``transition`` are added.

        Returns:
            What the turn decided.
        """
        # Step 2: Intent matching
        t0 = time.perf_counter()
        matched_action = await self._match_action(player_input, node, state)
        step_times["intent_match"] = (time.perf_counter() - t0) * 1000

        # Step 3: Mechanics
        t0 = time.perf_counter()
        dice_result = None
        state_changes: list[str] = []
        next_node_id = state.current_node_id

        blocked = ""

        if matched_action:
            consequences = matched_action.consequences
            next_node_id = matched_action.target_node or state.current_node_id
            if matched_action.skill_check:
                dice_result = skill_check(
                    state, matched_action.skill_check, matched_action.dc
                )
                if not dice_result.success:
                    consequences = matched_action.failure_consequences
                    next_node_id = matched_action.failure_node or state.current_node_id
            if next_node_id != state.current_node_id:
                target = self.scenario.get_node(next_node_id)
                if target is None or not target.can_enter(state):
                    blocked = next_node_id
                    logger.warning(
                        "Transition blocked: action %s in %s cannot enter %s; "
                        "its consequences were not applied",
                        matched_action.id, node.id, next_node_id,
                    )
                    next_node_id = state.current_node_id
                    consequences = []
            for c in consequences:
                state_changes.append(c.apply(state))
            if matched_action.stat_weights:
                for stat, weight in matched_action.stat_weights.items():
                    state.character.stat_accumulator[stat.value] = (
                        state.character.stat_accumulator.get(stat.value, 0.0) + weight
                    )
                logger.info("[STAT ACCUM] action=%s -> %s", matched_action.id, state.character.stat_accumulator)
        state.player_turns += 1
        state.turns_in_node += 1
        step_times["mechanics"] = (time.perf_counter() - t0) * 1000

        # Step 4: Node transition
        t0 = time.perf_counter()
        if next_node_id != state.current_node_id:
            new_node = self.scenario.get_node(next_node_id)
            assert new_node is not None  # checked above, before the consequences
            state.current_node_id = next_node_id
            state.turns_in_node = 0
            for c in new_node.on_enter:
                state_changes.append(c.apply(state))
            state.visit_location(new_node.id, new_node.title)
        step_times["transition"] = (time.perf_counter() - t0) * 1000

        return TurnResolution(
            action=matched_action,
            dice=dice_result,
            from_node=node.id,
            node_id=state.current_node_id,
            effects=[s for s in state_changes if s],
            blocked=blocked,
        )

    def _build_messages(
        self,
        state: GameState,
        node: NarrativeNode,
        player_input: str,
        dice_result: SkillCheckResult | None,
        context: str,
    ) -> list[dict[str, str]]:
        """The message list for one narrator call.

        The system prompt for the node, the recent dialog history, and a user
        message with the player's line followed by the dice narrative and the
        context lines.

        Args:
            state: The session state.
            node: The node the narration belongs to.
            player_input: The player's line, or a stage direction on entry.
            dice_result: The turn's skill check, if any.
            context: The geofence and ambient lines, or an empty string.

        Returns:
            The messages, system first and user last.
        """
        system_prompt = build_system_prompt(self.scenario, node, state)
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        messages.extend(build_context_messages(state, max_history=8))

        # Dice result and geo/ambient context go in as stage directions
        extra: list[str] = []
        if dice_result:
            extra.append(build_dice_narrative(dice_result))
        if context:
            extra.append(context)

        user_content = player_input
        if extra:
            user_content = player_input + "\n\n" + "\n".join(extra)
        messages.append({"role": "user", "content": user_content})
        return messages

    @staticmethod
    def _max_tokens(node: NarrativeNode) -> int:
        """The narrator's token limit for a node, from its word limit."""
        return max(80, int(node.max_response_length * 1.5))

    async def _match_action(
        self,
        player_input: str,
        node: NarrativeNode,
        state: GameState,
    ) -> NodeAction | None:
        """Match the player's line to an available action, or to none.

        With an intent model, its answer decides: a named action is taken, and
        an explicit "none" leaves the turn in the node without a roll. The
        offline word matcher runs only when the model call fails or its answer
        names nothing known, and when no intent model was passed in.
        """
        available = node.get_available_actions(state)
        if not available:
            return None

        if self.intent_llm is None:
            return self._match_action_offline(player_input, available)

        result = await self._match_action_llm(player_input, available)
        match result.outcome:
            case IntentOutcome.MATCH:
                return result.action
            case IntentOutcome.NONE:
                return None
            case _:
                return self._match_action_offline(player_input, available)

    @staticmethod
    def _match_action_offline(
        player_input: str,
        available: list[NodeAction],
    ) -> NodeAction | None:
        """Offline matching, no LLM required. Priority order:

        1. A number: the 1-based index into the available actions.
        2. An action id, ignoring case and surrounding punctuation.
        3. Content words: an input word of at least
           ``MIN_CONTENT_WORD_LENGTH`` letters hits a word of an action when
           either of the two starts with the other, so "wait" hits
           "waiting" but "searched" does not hit "searching". Each action
           scores its hits on the label and id first and its hits on all of
           label, description and id second. The action with the highest score
           wins, but only when no other action has the same score. Label hits
           rank first because a description may name the other actions, as
           "not searching the wall" does in the_dark.

        Short words ("I", "no", "am") and the words in ``FUNCTION_WORDS``
        ("what", "that", "egentligen") never match, so free questions such as
        "where am I" or "what was that" resolve to nothing instead of an
        action with a roll.

        Args:
            player_input: The player's line.
            available: The actions the player can take now.

        Returns:
            The matched action, or None.
        """
        text = player_input.lower().strip(_INPUT_TRIM)

        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(available):
                return available[idx]

        for action in available:
            if action.id.lower() == text:
                return action

        input_words = _content_words(text)
        if not input_words or not available:
            return None

        def hits(action_words: set[str]) -> int:
            return sum(
                1 for iw in input_words
                if any(iw.startswith(aw) or aw.startswith(iw) for aw in action_words)
            )

        scores: list[tuple[tuple[int, int], NodeAction]] = []
        for action in available:
            label_words = _content_words(f"{action.label} {action.id}")
            all_words = label_words | _content_words(action.description)
            scores.append(((hits(label_words), hits(all_words)), action))

        best = max(score for score, _ in scores)
        winners = [action for score, action in scores if score == best]
        if best == (0, 0) or len(winners) > 1:
            return None
        return winners[0]

    async def _match_action_llm(
        self,
        player_input: str,
        available: list[NodeAction],
    ) -> IntentResult:
        """Ask the intent model which available action the player means.

        Args:
            player_input: The player's line.
            available: The actions the player can take now.

        Returns:
            A match with the action, an explicit none, or an error when the
            call raised or the answer is neither an action id nor "none".
        """
        assert self.intent_llm is not None
        action_descriptions = "\n".join(
            f"- ID: {a.id} | Label: {a.label} | Description: {a.description}"
            for a in available
        )

        prompt = (
            f"The player said: \"{player_input}\"\n\n"
            f"Available actions:\n{action_descriptions}\n\n"
            f"Which action best matches the player's intent? "
            f"Consider synonyms and creative phrasings (e.g. 'headbutt' matches 'charge at it'). "
            f"Reply with ONLY the action ID, or 'none' if nothing matches.\n"
            f"Answer:"
        )

        try:
            raw = await self.intent_llm.generate_text(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=20,
                temperature=0,
            )
        except Exception as e:
            logger.error(f"Intent recognition failed: {e}")
            return IntentResult(outcome=IntentOutcome.ERROR)

        intent = normalize_intent_answer(raw)
        if intent == "none":
            return IntentResult(outcome=IntentOutcome.NONE)
        for action in available:
            if action.id.lower() == intent:
                return IntentResult(outcome=IntentOutcome.MATCH, action=action)
        logger.warning("Intent model answered %r, which names no available action", raw)
        return IntentResult(outcome=IntentOutcome.ERROR)

    async def _generate_response(
        self,
        state: GameState,
        node: NarrativeNode,
        player_input: str,
        dice_result: SkillCheckResult | None,
        context: str,
    ) -> str:
        """Orchestrates LLM generation with current narrative and mechanical context."""
        messages = self._build_messages(state, node, player_input, dice_result, context)
        max_tokens = self._max_tokens(node)
        try:
            return await self.llm.generate_text(messages=messages, max_tokens=max_tokens)
        except Exception as e:
            logger.error(f"LLM error: {e}")
            return self._generate_fallback()

    def _generate_fallback(self) -> str:
        """The line spoken when the narrator model fails.

        Never the node's direction and never dice numbers: only the scenario's
        authored ``fallback_line``. Without one the engine says nothing.

        Returns:
            The scenario's ``fallback_line``, or an empty string.
        """
        if not self.scenario.fallback_line:
            logger.error("Narrator failed and the scenario has no fallback_line; saying nothing")
        return self.scenario.fallback_line

    async def _check_geofence(self, state: GameState, node: NarrativeNode) -> str:
        """Build a geofence context string to inject into the prompt, if GPS is available."""
        if state.player_lat is None or node.geo_lat is None:
            return ""

        player = GeoPoint(state.player_lat, state.player_lon or 0)
        result = check_proximity(player, node)
        if not result:
            return ""

        if result.within_radius:
            return (
                f"[Spelaren är {result.distance_meters:.0f}m från målpunkten. "
                f"De har anlänt! Välkomna dem till platsen.]"
            )
        elif result.signal_strength > 0.3:
            return (
                f"[Spelaren är {result.distance_meters:.0f}m bort. "
                f"Signalen stärks – de närmar sig. Bygg spänning.]"
            )
        return ""
