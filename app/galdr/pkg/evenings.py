"""The evenings of a package: which one follows which, and which scenes each can lead to.

``game.yaml: evenings`` lists them in order. A scene lies in a folder, but the
folder does not say which evening it is played in: a ``goto`` can lead from
one evening's folder into another's. ``played_in`` therefore follows every way
on from each evening's first scene, up to the scenes that end play. It takes
every way as open, whatever its conditions say, so an evening it does not list
for a scene never comes to that scene. A scene it lists several for belongs to
whichever the session is on (``GameState.evening``).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING

from galdr.pkg.loader import PackageIssue, SourceDoc
from galdr.pkg.schemas import Effect, Evening, GameFile, nested

if TYPE_CHECKING:
    from galdr.pkg.compiler import CompiledPackage

__all__ = ["OVER_FOR_NOW", "evening_after", "evening_issues", "evening_lints", "next_starts",
           "played_in"]

# What a scene's ``end`` holds when the story goes on the next evening.
OVER_FOR_NOW = "evening"
_ENCOUNTERS = "encounters/"


def evening_after(game: GameFile, ident: str) -> Evening | None:
    """The evening that follows one, or None after the last."""
    ids = [evening.id for evening in game.evenings]
    following = ids.index(ident) + 1 if ident in ids else len(ids)
    return game.evenings[following] if following < len(ids) else None


def played_in(package: CompiledPackage) -> dict[str, list[str]]:
    """The evenings that can come to each scene and encounter, in the game's order.

    Args:
        package: The compiled package.

    Returns:
        The evenings by scene and by ``encounters/<id>``. What no evening comes
        to is not there.
    """
    onward = {ref: set(_onward(package, ref)) for ref in package.scenes}
    onward |= {f"{_ENCOUNTERS}{ident}": {way.goto for way in encounter.exits.values()}
               for ident, encounter in (package.encounters or {}).items()}
    found: dict[str, list[str]] = {}
    for evening in package.game.evenings:
        met, left = {evening.start}, [evening.start]
        while left:
            new = onward[left.pop()] - met
            met |= new
            left += new
        for ref in met:
            found.setdefault(ref, []).append(evening.id)
    return found


def next_starts(package: CompiledPackage) -> dict[str, set[str]]:
    """The scenes that begin the evening after one, by the scene that can end that one."""
    game = package.game
    return {ref: {after.start for ident in there
                  if (after := evening_after(game, ident)) is not None}
            for ref, there in played_in(package).items()
            if ref in package.scenes and package.scenes[ref].end == OVER_FOR_NOW}


def _onward(package: CompiledPackage, ref: str) -> Iterator[str]:
    """The scenes and encounters a scene can lead to in the same evening."""
    scene = package.scenes[ref]
    listed = [trigger.do for trigger in scene.triggers]
    if not scene.end:  # nobody acts where play ends, and only a trigger can still lead on
        listed += [effects for action in scene.actions
                   for effects in (action.do, *action.outcomes.values())]
        yield from scene.exits.values()
        if scene.route is not None:
            yield scene.route.goto
    for effect in _all(listed):
        if effect.goto is not None:
            yield effect.goto
        if effect.start is not None:
            yield f"{_ENCOUNTERS}{effect.start.encounter}"


def _all(listed: Iterable[list[Effect]]) -> Iterator[Effect]:
    for effects in listed:
        yield from nested(effects)


def evening_issues(package: CompiledPackage,
                   docs: Mapping[str, SourceDoc]) -> list[PackageIssue]:
    """What is wrong with how a package's evenings follow each other.

    Args:
        package: The compiled package.
        docs: Its loaded files by relative path, for the lines.

    Returns:
        One issue when there are several evenings and the game starts in
        another scene than the first of them, and one for each scene with
        ``end: evening`` that only the last evening comes to. One that no
        evening comes to counts as its folder's.
    """
    game, issues = package.game, []

    def issue(file: str, path: tuple[str | int, ...], code: str, message: str) -> None:
        doc = docs[file]
        issues.append(PackageIssue(code=code, file=file, line=doc.line_of(path), message=message))

    ids = [evening.id for evening in game.evenings]
    if len(ids) > 1 and game.evenings[0].start != game.start:
        issue("game.yaml", ("evenings", 0, "start"), "err.invalid_ref",
              f"the game starts in {game.start}, and its first evening, '{ids[0]}', in "
              f"{game.evenings[0].start}; they are the same scene in a game with several evenings.")
    played = played_in(package)
    for ref, scene in package.scenes.items():
        if scene.end != OVER_FOR_NOW:
            continue
        folder = ref.rpartition("/")[0]
        there = played.get(ref) or ([folder] if folder in ids else [])
        if len(ids) < 2 or there == ids[-1:]:
            last = f"the evening '{ids[-1]}'" if ids else "an evening"
            issue(f"scenes/{ref}.yaml", ("end",), "err.invalid",
                  f"the scene ends {last}, and no evening comes after it in game.yaml: evenings; "
                  "write 'end: true' where the story is over.")
    return issues


def evening_lints(package: CompiledPackage) -> Iterator[str]:
    """What stops nothing but is most likely a mistake in how the evenings follow each other."""
    game, played = package.game, played_in(package)
    ids = [evening.id for evening in game.evenings]
    enders = [ref for ref, scene in package.scenes.items() if scene.end == OVER_FOR_NOW]
    for ref in enders:
        there = played.get(ref, [])
        if len(there) > 1 and ids[-1] in there:
            yield (f"scene {ref}: it ends the evening, and the last evening, {ids[-1]}, can come "
                   "to it too; the story is then over there")
    for before, evening in zip(ids, game.evenings[1:], strict=False):
        if not any(before in played.get(ref, []) for ref in enders):
            yield (f"game.yaml: the evening {evening.id} is never played, since no scene that the "
                   f"evening {before} comes to has end: evening")
