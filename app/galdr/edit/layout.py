"""Where the boxes stand on the map.

The scenes of an evening are laid out in columns by how far into it they are, and the columns run
in rows, every other one backwards, so that the whole tree fits a screen. Once laid out nothing
moves by itself: a new scene gets the nearest free place beside the scene that leads to it, also
when the way is written after the scene.

What a person has moved is kept in ``.editor/<evening>.layout.json`` in the package. It is written
only when somebody moves a box or asks for a new layout.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import pairwise
from pathlib import Path

from pydantic import BaseModel, ValidationError

from galdr.edit.reading import Link

FOLDER = ".editor"
WIDTH, HEIGHT = 300, 200  # a scene's box, as the page draws it
COLUMN, ROW = WIDTH + 250, HEIGHT + 110
SCREEN = 1.5  # width to height of what the whole tree should fill
_SWEEPS = 8

Point = tuple[int, int]


class LayoutFile(BaseModel):
    """``.editor/<evening>.layout.json``: the place of each scene's upper left corner, by id."""

    scenes: dict[str, Point] = {}


class Layout:
    """The places of every scene in a package.

    Args:
        package_dir: The package folder.
    """

    def __init__(self, package_dir: Path) -> None:
        self.folder = package_dir / FOLDER
        self._places: dict[str, dict[str, Point]] = {}
        self._loose: set[str] = set()  # placed before any way led to them

    def places(self, part: str, scenes: list[str], links: list[Link], start: str) -> dict[
        str, Point
    ]:
        """Where the scenes of an evening stand, with a place for each new one.

        Args:
            part: The evening's folder.
            scenes: Its scenes that are drawn as boxes, by reference.
            links: The ways of the package.
            start: The evening's first scene.

        Returns:
            The place of each scene.
        """
        if part not in self._places:
            self._places[part] = {f"{part}/{name}": place
                                  for name, place in self._read(part).scenes.items()}
        kept = self._places[part]
        inside = [link for link in links if link.source in scenes and link.target in scenes
                  and link.source != link.target]
        if not any(scene in kept for scene in scenes):
            kept |= arrange(scenes, inside, start)
        for scene in {link.target for link in inside} & self._loose:
            self._loose.discard(scene)
            kept.pop(scene, None)
        waiting = [scene for scene in scenes if scene not in kept]
        while waiting:
            # One that a placed scene leads to comes first, so that a new branch grows outwards.
            near = {scene: next((link.source for link in inside
                                 if link.target == scene and link.source in kept), "")
                    for scene in waiting}
            scene = next((scene for scene in waiting if near[scene]), waiting[0])
            taken = [kept[other] for other in scenes if other in kept]
            kept[scene] = beside(kept.get(near[scene]), taken)
            if not near[scene]:
                self._loose.add(scene)
            waiting.remove(scene)
        return {scene: kept[scene] for scene in scenes}

    def move(self, part: str, moved: Mapping[str, Point]) -> None:
        """Put scenes where a person dragged them and write the evening's places down."""
        self._places.setdefault(part, {}).update(moved)
        self._loose -= set(moved)
        self._write(part)

    def arrange_again(self, part: str, scenes: list[str], links: list[Link], start: str) -> None:
        """Lay an evening out anew and write it down."""
        self._places[part] = arrange(scenes, [
            link for link in links if link.source in scenes and link.target in scenes], start)
        self._write(part)

    def _file(self, part: str) -> Path:
        return self.folder / f"{part}.layout.json"

    def _read(self, part: str) -> LayoutFile:
        try:
            return LayoutFile.model_validate_json(self._file(part).read_text(encoding="utf-8"))
        except (OSError, ValidationError):  # none yet, or one that cannot be read
            return LayoutFile()

    def _write(self, part: str) -> None:
        self.folder.mkdir(exist_ok=True)
        names = {ref.rpartition("/")[2]: place for ref, place in self._places[part].items()}
        text = LayoutFile(scenes=dict(sorted(names.items()))).model_dump_json(indent=2)
        self._file(part).write_text(text + "\n", encoding="utf-8", newline="\n")


def beside(source: Point | None, taken: list[Point]) -> Point:
    """The nearest free place to a scene, to its right first; below everything without one."""
    if source is None:
        return (min((x for x, _ in taken), default=0),
                max((y for _, y in taken), default=-ROW) + ROW)
    steps = [(column, row) for column in range(-4, 5) for row in range(-6, 7)]
    steps.sort(key=lambda step: (abs(step[0]) + abs(step[1]), -step[0], -step[1]))
    for column, row in steps:
        x, y = source[0] + column * COLUMN, source[1] + row * ROW
        if all(abs(x - tx) >= WIDTH + 60 or abs(y - ty) >= HEIGHT + 40 for tx, ty in taken):
            return x, y
    return source[0], max(y for _, y in taken) + ROW


def arrange(scenes: list[str], links: list[Link], start: str) -> dict[str, Point]:
    """Lay scenes out so that the ways run on through the rows.

    Args:
        scenes: The scenes.
        links: The ways between them.
        start: The scene that stands first.

    Returns:
        The place of each scene.
    """
    onward = {scene: [link.target for link in links
                      if link.source == scene and link.target != scene] for scene in scenes}
    forward = _forward(scenes, onward, start)
    depth = _depths(scenes, forward)
    columns = _order(scenes, forward, depth)
    if not columns:
        return {}
    per_row = min(range(1, len(columns) + 1), key=lambda n: _spread(columns, n))
    places: dict[str, Point] = {}
    top = 0
    for first in range(0, len(columns), per_row):
        row = columns[first:first + per_row]
        height = max(map(len, row))
        for index, column in enumerate(row):
            backwards = (first // per_row) % 2
            x = (per_row - 1 - index if backwards else index) * COLUMN
            offset = (height - len(column)) * ROW // 2
            for slot, scene in enumerate(column):
                if scene:
                    places[scene] = (x, top + offset + slot * ROW)
        top += height * ROW
    return places


def _forward(scenes: list[str], onward: Mapping[str, list[str]], start: str) -> dict[
    str, list[str]
]:
    """The ways without those that lead back to a scene on the way there."""
    kept: dict[str, list[str]] = {scene: [] for scene in scenes}
    done: set[str] = set()
    for root in dict.fromkeys([start, *scenes]):
        if root in done or root not in kept:
            continue
        path, stack = [root], [iter(onward[root])]
        done.add(root)
        while stack:
            to = next(stack[-1], None)
            if to is None:
                stack.pop()
                path.pop()
            elif to not in path:
                kept[path[-1]].append(to)
                if to not in done:
                    done.add(to)
                    path.append(to)
                    stack.append(iter(onward[to]))
    return kept


def _depths(scenes: Iterable[str], forward: Mapping[str, list[str]]) -> dict[str, int]:
    """How many steps into the evening each scene is, by the longest way there."""
    depth = dict.fromkeys(scenes, 0)
    for _ in depth:
        moved = False
        for scene, targets in forward.items():
            for to in targets:
                if depth[to] <= depth[scene]:
                    depth[to] = depth[scene] + 1
                    moved = True
        if not moved:
            break
    return depth


def _order(scenes: list[str], forward: Mapping[str, list[str]],
           depth: Mapping[str, int]) -> list[list[str]]:
    """The columns, each scene near the scenes it hangs together with.

    A way that passes a column gets an empty slot there (an empty string in the result), so that
    it does not run through a box.
    """
    columns: list[list[tuple[str, ...]]] = [[] for _ in range(max(depth.values(), default=-1) + 1)]
    for scene in scenes:
        columns[depth[scene]].append((scene,))
    near: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for scene, targets in forward.items():
        for to in dict.fromkeys(targets):
            chain = [(scene,), *((scene, to, str(level))
                                 for level in range(depth[scene] + 1, depth[to])), (to,)]
            for level, slot in enumerate(chain[1:-1], start=depth[scene] + 1):
                columns[level].append(slot)
            for one, other in pairwise(chain):
                near.setdefault(one, []).append(other)
                near.setdefault(other, []).append(one)
    for sweep in range(_SWEEPS):
        order = range(1, len(columns)) if sweep % 2 == 0 else range(len(columns) - 2, -1, -1)
        for level in order:
            beside_it = columns[level - 1 if sweep % 2 == 0 else level + 1]
            where = {slot: index - len(beside_it) / 2 for index, slot in enumerate(beside_it)}
            middle = {slot: _mean([where[other] for other in near.get(slot, []) if other in where])
                      for slot in columns[level]}
            columns[level].sort(key=middle.__getitem__)
    return [[slot[0] if len(slot) == 1 else "" for slot in column] for column in columns]


def _mean(numbers: list[float]) -> float:
    return sum(numbers) / len(numbers) if numbers else 0.0


def _spread(columns: list[list[str]], per_row: int) -> float:
    """How large a screen the rows need, measured along its short side."""
    rows = [columns[i:i + per_row] for i in range(0, len(columns), per_row)]
    return max(per_row * COLUMN / SCREEN, sum(max(map(len, row)) for row in rows) * ROW)
