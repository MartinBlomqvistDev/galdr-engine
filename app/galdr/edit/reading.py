"""A package's files as a map: its scenes, the ways between them and what is wrong.

Each file is read on its own, so that one half-written scene hides nothing but itself: a file that
cannot be read keeps what it last held, and the map says which file it is. A way may lead to a
scene that is not written yet.

A scene with direction and a ``route`` and nothing else is a piece of direction between two
scenes. It is folded into the ways that pass through it (``Way.via``), and its card is marked
``folded``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from galdr.pkg.compiler import BUILD_DIR
from galdr.pkg.loader import PackageError, load_yaml_file, validate_doc
from galdr.pkg.schemas import Action, Check, Effect, EncounterFile, GameFile, SceneFile

WayKind = Literal["action", "route", "trigger", "enter", "walk"]
Stamp = tuple[int, int]


class Way(BaseModel):
    """One way from a scene to another, as it is written.

    Attributes:
        kind: What leads on: an ``action``, the scene's ``route``, a ``trigger``, ``on_enter``
            (``enter``) or a walk to a room (``walk``).
        id: The action's or trigger's id, or the room's; empty for ``route`` and ``enter``.
        label: What the menu says, for an action.
        outcome: The outcome it is written under, such as ``success``; empty without a check.
        when: The conditions it is written under, outermost first.
        encounter: The encounter that is fought on the way, if one is.
        exit: The exit of that encounter.
        via: The folded scene it passes through, if it does.
    """

    kind: WayKind
    id: str = ""
    label: str = ""
    outcome: str = ""
    when: list[str] = []
    encounter: str = ""
    exit: str = ""
    via: str = ""


class Link(BaseModel):
    """Every way from one scene to another."""

    source: str
    target: str
    ways: list[Way]


class Outcome(BaseModel):
    """What one outcome of an action holds; ``outcome`` is empty for an action without a check."""

    outcome: str = ""
    leads_to: list[str] = []
    stays: bool = True  # it can end without leading on
    lines: list[str] = []


class ActionCard(BaseModel):
    """An action, as the map shows it."""

    id: str
    label: str
    narration: str = ""
    examples: list[str] = []
    available_when: str = ""
    ability: str = ""
    skill: str = ""
    dc: int | None = None
    outcomes: list[Outcome] = []


class Event(BaseModel):
    """A trigger with something written to say."""

    id: str
    when: str
    lines: list[str]


class SceneCard(BaseModel):
    """A scene, as the map shows it.

    Attributes:
        ref: The scene, as ``evening/scene``.
        part: The evening's folder.
        file: The file, relative to the package.
        place: The room it is in, or the place its old-style layer names.
        stale: The file has something wrong in it now, and this is what it last held.
        arrival: The written lines that can be said when the scene is entered.
        events: The scene's triggers that have written lines.
        folded: The scene is direction between two others and is drawn on the way.
    """

    ref: str
    id: str
    part: str
    file: str
    title: str
    place: str = ""
    end: bool = False
    direction: str = ""
    opening: list[tuple[str, str]] = []
    arrival: list[str] = []
    events: list[Event] = []
    max_words: int | None = None
    enter_when: str = ""
    actions: list[ActionCard] = []
    stale: bool = False
    folded: bool = False


class Finding(BaseModel):
    """Something to look at, as a code the page has words for.

    Attributes:
        code: What it is, such as ``no_way_in``.
        scene: The scene it is about.
        severe: The game cannot be played as it was meant.
        detail: A name or a quotation that belongs to it.
    """

    code: str
    scene: str
    severe: bool = False
    detail: str = ""


@dataclass
class Sources:
    """What the files hold: the last version of each that could be read.

    Attributes:
        game: ``game.yaml``, or None when it could never be read.
        scenes: The scenes by reference.
        encounters: The encounters by id.
        stale: The files that cannot be read as they are now.
    """

    game: GameFile | None = None
    scenes: dict[str, SceneFile] = field(default_factory=dict)
    encounters: dict[str, EncounterFile] = field(default_factory=dict)
    stale: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _End:
    """One place a list of effects can lead."""

    to: str
    outcome: str = ""
    when: tuple[str, ...] = ()
    encounter: str = ""
    exit: str = ""


def stamps(package_dir: Path) -> dict[str, Stamp]:
    """The package's YAML files with when each was written and how long it is.

    Folders that begin with a dot and ``build/`` are left out, as the compiler leaves them out.
    """
    found: dict[str, Stamp] = {}
    for path in sorted(package_dir.rglob("*.yaml")):
        rel = path.relative_to(package_dir).as_posix()
        if rel.startswith(f"{BUILD_DIR}/") or any(p.startswith(".") for p in rel.split("/")):
            continue
        try:
            stat = path.stat()
        except OSError:  # removed since it was listed
            continue
        found[rel] = (stat.st_mtime_ns, stat.st_size)
    return found


class Reader:
    """Reads a package's files and keeps the last version of each that could be read.

    Args:
        package_dir: The package folder.
    """

    def __init__(self, package_dir: Path) -> None:
        self.package_dir = package_dir
        self._seen: dict[str, Stamp] = {}
        self._kept: dict[str, GameFile | SceneFile | EncounterFile] = {}
        self._stale: set[str] = set()

    def read(self, files: Mapping[str, Stamp]) -> Sources:
        """Read the files that have changed since the last time.

        Args:
            files: The package's files (``stamps``).

        Returns:
            What the files hold.
        """
        for rel in set(self._seen) - set(files):
            self._kept.pop(rel, None)
            self._stale.discard(rel)
        for rel, stamp in files.items():
            model = _model(rel)
            if model is None or self._seen.get(rel) == stamp:
                continue
            try:
                self._kept[rel] = validate_doc(load_yaml_file(self.package_dir / rel, rel), model)
                self._stale.discard(rel)
            except (PackageError, OSError):
                self._stale.add(rel)
        self._seen = dict(files)
        return self.sources()

    def sources(self) -> Sources:
        """What the files held when they were last read."""
        sources = Sources(stale=set(self._stale))
        for rel, kept in sorted(self._kept.items()):
            if isinstance(kept, GameFile):
                sources.game = kept
            elif isinstance(kept, SceneFile):
                sources.scenes[scene_of(rel)] = kept
            else:
                sources.encounters[kept.id] = kept
        return sources


def _model(rel: str) -> type[GameFile | SceneFile | EncounterFile] | None:
    if rel == "game.yaml":
        return GameFile
    if rel.startswith("scenes/"):
        return SceneFile
    return EncounterFile if rel.startswith("encounters/") else None


def scene_of(rel: str) -> str:
    """The scene a file holds, as ``evening/scene``; empty for a file that is not a scene."""
    return rel.removeprefix("scenes/").removesuffix(".yaml") if rel.startswith("scenes/") else ""


def _ends(effects: list[Effect], encounters: Mapping[str, EncounterFile]) -> Iterator[_End]:
    """Every place a list of effects can lead, with what it is written under."""
    for effect in effects:
        if effect.goto:
            yield _End(effect.goto)
        if effect.start:
            fight = encounters.get(effect.start.encounter)
            for name, way in (fight.exits if fight else {}).items():
                yield _End(way.goto, encounter=effect.start.encounter, exit=name)
        if effect.if_ is not None:
            for branch, when in ((effect.then, effect.if_), (effect.else_, f"not ({effect.if_})")):
                for end in _ends(branch or [], encounters):
                    yield replace(end, when=(str(when), *end.when))
        if effect.check:
            for outcome, inner in effect.check.outcomes.items():
                for end in _ends(inner, encounters):
                    yield replace(end, outcome=end.outcome or outcome)
        if effect.for_each:
            yield from _ends(effect.for_each.do, encounters)


def _leads_on(effects: list[Effect]) -> bool:
    """Whether the effects always lead on; a fight leads on by the way it ends."""
    return any(
        effect.goto or effect.start
        or (effect.if_ is not None and _leads_on(effect.then or [])
            and _leads_on(effect.else_ or []))
        for effect in effects
    )


def _said(effects: list[Effect]) -> list[str]:
    """The written lines in a list of effects."""
    said = []
    for effect in effects:
        if effect.line:
            said.append(effect.line.text)
        said += _said((effect.then or []) + (effect.else_ or []))
    return said


def _full(ref: str, part: str) -> str:
    return ref if "/" in ref else f"{part}/{ref}"


def _outcomes(action: Action) -> dict[str, list[Effect]]:
    return dict(action.outcomes) if action.check else {"": list(action.do)}


def _action(action: Action, part: str, encounters: Mapping[str, EncounterFile]) -> ActionCard:
    outcomes = []
    for name, effects in _outcomes(action).items():
        ends = list(_ends(effects, encounters))
        outcomes.append(Outcome(
            outcome=name, leads_to=list(dict.fromkeys(_full(end.to, part) for end in ends)),
            stays=not _leads_on(effects), lines=_said(effects),
        ))
    check: Check | None = action.check
    return ActionCard(
        id=action.id, label=action.label, narration=action.narration,
        examples=list(action.examples), available_when=str(action.available_when or ""),
        ability=(check and check.ability) or "", skill=(check and check.skill) or "",
        dc=check.dc if check else None, outcomes=outcomes,
    )


def _place(scene: SceneFile, game: GameFile | None) -> str:
    if scene.location:
        room = (game.rooms or {}).get(scene.location) if game else None
        return room.name if room else scene.location
    return scene.legacy.biome.name if scene.legacy and scene.legacy.biome else ""


def _between(scene: SceneFile) -> bool:
    """Whether the scene is direction and a way on, and nothing a player stops at."""
    return bool(scene.direction.strip() and scene.route) and not (
        scene.opening or scene.actions or scene.triggers or scene.on_enter or scene.exits
        or scene.end or scene.enter_when
    )


def _ways(ref: str, scene: SceneFile,
          encounters: Mapping[str, EncounterFile]) -> Iterator[tuple[str, Way]]:
    """Every way out of a scene, each with where it leads."""
    part = ref.rpartition("/")[0]

    def found(effects: list[Effect], outcome: str = "", **about: str) -> Iterator[tuple[str, Way]]:
        for end in _ends(effects, encounters):
            yield _full(end.to, part), Way(
                outcome=outcome or end.outcome, when=list(end.when), encounter=end.encounter,
                exit=end.exit, **about,
            )

    yield from found(list(scene.on_enter), kind="enter")
    for action in scene.actions:
        for outcome, effects in _outcomes(action).items():
            yield from found(effects, outcome, kind="action", id=action.id, label=action.label)
    for trigger in scene.triggers:
        for to, way in found(list(trigger.do), kind="trigger", id=trigger.id):
            yield to, way.model_copy(update={"when": [str(trigger.when), *way.when]})
    for room, to in scene.exits.items():
        yield _full(to, part), Way(kind="walk", id=room)
    if scene.route:
        yield _full(scene.route.goto, part), Way(kind="route")


def draw(sources: Sources) -> tuple[list[SceneCard], list[Link]]:
    """The scenes and the ways between them.

    Args:
        sources: What the files hold.

    Returns:
        A card per scene and a link per pair of scenes with a way between them. A folded scene
        has a card and no links of its own.
    """
    cards = {ref: SceneCard(
        ref=ref, id=ref.rpartition("/")[2], part=ref.rpartition("/")[0],
        file=f"scenes/{ref}.yaml", title=scene.title, place=_place(scene, sources.game),
        end=scene.end, direction=scene.direction,
        opening=[line for segment in scene.opening for line in segment.items()],
        arrival=_said(list(scene.on_enter)),
        events=[Event(id=trigger.id, when=str(trigger.when), lines=lines)
                for trigger in scene.triggers if (lines := _said(list(trigger.do)))],
        max_words=scene.max_words, enter_when=str(scene.enter_when or ""),
        actions=[_action(a, ref.rpartition("/")[0], sources.encounters) for a in scene.actions],
        stale=f"scenes/{ref}.yaml" in sources.stale,
    ) for ref, scene in sources.scenes.items()}
    out = {ref: list(_ways(ref, scene, sources.encounters))
           for ref, scene in sources.scenes.items()}
    into: dict[str, set[str]] = {}
    for ref, ways in out.items():
        for to, _ in ways:
            into.setdefault(to, set()).add(ref)
    between = {ref for ref, scene in sources.scenes.items() if _between(scene)}
    folded: dict[str, str] = {}
    for ref in between:
        to = out[ref][0][0]
        # A chain keeps all but its first piece as scenes, and a detour back to where it came
        # from has no line to be drawn on.
        if ref in into and to not in between and to not in into[ref]:
            folded[ref] = to
            cards[ref].folded = True
    links: dict[tuple[str, str], Link] = {}
    for ref, ways in out.items():
        if ref in folded:
            continue
        for to, way in ways:
            if to in folded:
                to, way = folded[to], way.model_copy(update={"via": to})
            links.setdefault((ref, to), Link(source=ref, target=to, ways=[])).ways.append(way)
    return list(cards.values()), list(links.values())


def look(sources: Sources, cards: list[SceneCard], links: list[Link]) -> list[Finding]:
    """What the scenes and ways alone show: dead ends, scenes nothing leads to, empty scenes.

    A way to a scene that is not written is left to the compiler, which says it with its line.
    """
    starts = {_full(evening.start, evening.id) for evening in sources.game.evenings} \
        if sources.game else set()
    if sources.game:
        starts.add(sources.game.start)
    onward: dict[str, set[str]] = {}
    for link in links:
        onward.setdefault(link.source, set()).add(link.target)
        onward[link.source].update(way.via for way in link.ways if way.via)
    met, queue = set(starts), list(starts)
    while queue:
        for to in onward.get(queue.pop(), set()) - met:
            met.add(to)
            queue.append(to)
    found = []
    for card in cards:
        if starts and card.ref not in met:
            found.append(Finding(code="no_way_in", scene=card.ref, severe=True))
        if not card.end and not card.folded and not onward.get(card.ref, set()) - {card.ref}:
            found.append(Finding(code="no_way_on", scene=card.ref, severe=True))
        if not (card.opening or card.direction.strip() or card.arrival or card.events):
            found.append(Finding(code="empty", scene=card.ref))
    return found
