"""The safe YAML loader: plain JSON values, with the line of every key and item.

Package files are YAML so that a dramatist can write several lines of
Swedish direction with comments in between (decision 3). YAML 1.1, which
PyYAML follows by default, reads ``on``, ``off``, ``yes``, ``no``, ``y`` and
``n`` as booleans, ``1:20`` as the number 80, ``010`` as 8 and
``2026-11-27`` as a date. This loader reads a much smaller set of plain
scalars:

- ``true`` and ``false`` are the only booleans;
- ``null``, ``Null``, ``NULL``, ``~`` and an empty value are null;
- decimal whole numbers, with an optional sign, are integers;
- decimal numbers with a point or an exponent are floats;
- everything else is text, so ``on``, ``yes``, ``2026-11-27`` and ``1:20``
  stay as written.

The result holds only values JSON can hold, because the compiler writes
JSON. Explicit tags other than the standard ones, anchors and aliases, and
duplicate keys stop the load with the file and line. Mapping keys are text
or whole numbers.

``validate_doc`` checks a loaded file against its schema and turns every
Pydantic error into a ``PackageIssue`` that names the file, the line and,
for an unknown field, the closest field the schema has.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

# A value the loader produces: what JSON can hold.
JsonData = None | bool | int | float | str | list["JsonData"] | dict[str | int, "JsonData"]
# A position in a loaded file: mapping keys and list indexes from the root.
DataPath = tuple[str | int, ...]

_STR = "tag:yaml.org,2002:str"
_INT = "tag:yaml.org,2002:int"
_FLOAT = "tag:yaml.org,2002:float"
_BOOL = "tag:yaml.org,2002:bool"
_NULL = "tag:yaml.org,2002:null"
_MAP = "tag:yaml.org,2002:map"
_SEQ = "tag:yaml.org,2002:seq"

M = TypeVar("M", bound=BaseModel)


class PackageIssue(BaseModel):
    """One thing wrong with a package, located in its source.

    Attributes:
        code: A stable code, such as ``err.unknown_field`` or
            ``err.unknown_ref``. Language packages will carry a message per
            code in the dramatist's language.
        file: The file, relative to the package directory, with ``/``.
        line: The line, counted from 1, or ``None`` when the issue is not
            tied to one line.
        message: What is wrong, in English.
        suggestion: The closest valid name, for an unknown field or
            reference.
    """

    code: str
    file: str
    line: int | None = None
    message: str
    suggestion: str | None = None

    def render(self) -> str:
        """Return the issue as one line: file, line, message and suggestion."""
        where = f"{self.file}:{self.line}" if self.line is not None else self.file
        text = f"{where}: {self.message}"
        if self.suggestion:
            text += f" Did you mean '{self.suggestion}'?"
        return text


class PackageError(Exception):
    """A package cannot be loaded. Every issue found is listed, not only the first.

    Attributes:
        issues: The issues, in the order they were found.
    """

    def __init__(self, issues: list[PackageIssue]) -> None:
        self.issues = issues
        super().__init__("\n".join(issue.render() for issue in issues))


@dataclass
class SourceDoc:
    """A loaded file: its data and the line of every key and list item.

    Attributes:
        file: The file, relative to the package directory, with ``/``.
        data: The loaded value.
        lines: The line, counted from 1, of every mapping key and list item,
            by its path from the root. The root itself is ``()``.
    """

    file: str
    data: JsonData
    lines: dict[DataPath, int] = field(default_factory=dict)

    def line_of(self, path: DataPath) -> int | None:
        """Return the line of ``path``, or of its closest ancestor in the file.

        Args:
            path: Keys and indexes from the root.

        Returns:
            The line counted from 1, or ``None`` for an empty file.
        """
        for end in range(len(path), -1, -1):
            line = self.lines.get(path[:end])
            if line is not None:
                return line
        return None


class _Resolver(yaml.resolver.BaseResolver):
    """Decides the type of a plain scalar; see the module docstring."""


_Resolver.add_implicit_resolver(_BOOL, re.compile(r"^(?:true|false)$"), None)
_Resolver.add_implicit_resolver(_NULL, re.compile(r"^(?:~|null|Null|NULL|)$"), None)
_Resolver.add_implicit_resolver(_INT, re.compile(r"^[-+]?[0-9]+$"), None)
_Resolver.add_implicit_resolver(
    _FLOAT,
    re.compile(
        r"^[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?$"
        r"|^[-+]?[0-9]+[eE][-+]?[0-9]+$"
    ),
    None,
)


class _LoadFailed(Exception):
    """Raised while composing or converting; carries the line and message."""

    def __init__(self, line: int, message: str) -> None:
        self.line = line
        self.message = message
        super().__init__(message)


class _Composer(
    yaml.reader.Reader,
    yaml.scanner.Scanner,
    yaml.parser.Parser,
    yaml.composer.Composer,
    _Resolver,
):
    """Parses YAML into a node graph with marks; nothing is constructed."""

    def __init__(self, stream: str) -> None:
        yaml.reader.Reader.__init__(self, stream)
        yaml.scanner.Scanner.__init__(self)
        yaml.parser.Parser.__init__(self)
        yaml.composer.Composer.__init__(self)
        _Resolver.__init__(self)

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        """Compose one node, refusing an anchor or an alias where it is written."""
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise _LoadFailed(
                event.start_mark.line + 1,
                "anchors and aliases (&name, *name) are not supported; write the value out",
            )
        return super().compose_node(parent, index)


def _line(node: yaml.Node) -> int:
    return node.start_mark.line + 1


def _scalar(node: yaml.ScalarNode) -> JsonData:
    value = node.value
    try:
        match node.tag:
            case "tag:yaml.org,2002:str":
                return value
            case "tag:yaml.org,2002:null":
                if value not in ("", "~", "null", "Null", "NULL"):
                    raise ValueError
                return None
            case "tag:yaml.org,2002:bool":
                if value not in ("true", "false"):
                    raise ValueError
                return value == "true"
            case "tag:yaml.org,2002:int":
                return int(value)
            case "tag:yaml.org,2002:float":
                number = float(value)
                if number != number or number in (float("inf"), float("-inf")):
                    raise ValueError
                return number
    except ValueError:
        raise _LoadFailed(_line(node), f"'{value}' cannot be read as {node.tag}") from None
    raise _LoadFailed(
        _line(node),
        f"the tag '{node.tag}' is not supported; write the value as plain text, "
        "a number, true, false or null",
    )


class _Converter:
    """Turns a node graph into plain values and records the line of each path."""

    def __init__(self) -> None:
        self.lines: dict[DataPath, int] = {}

    def convert(self, node: yaml.Node, path: DataPath) -> JsonData:
        if isinstance(node, yaml.ScalarNode):
            return _scalar(node)
        if isinstance(node, yaml.SequenceNode):
            if node.tag != _SEQ:
                raise _LoadFailed(_line(node), f"the tag '{node.tag}' is not supported")
            items: list[JsonData] = []
            for index, child in enumerate(node.value):
                self.lines[(*path, index)] = _line(child)
                items.append(self.convert(child, (*path, index)))
            return items
        if isinstance(node, yaml.MappingNode):
            if node.tag != _MAP:
                raise _LoadFailed(_line(node), f"the tag '{node.tag}' is not supported")
            mapping: dict[str | int, JsonData] = {}
            for key_node, value_node in node.value:
                key = self._key(key_node)
                if key in mapping:
                    first = self.lines[(*path, key)]
                    raise _LoadFailed(
                        _line(key_node), f"the key '{key}' appears twice; first on line {first}"
                    )
                self.lines[(*path, key)] = _line(key_node)
                mapping[key] = self.convert(value_node, (*path, key))
            return mapping
        raise _LoadFailed(_line(node), "unsupported YAML node")

    def _key(self, node: yaml.Node) -> str | int:
        if isinstance(node, yaml.ScalarNode) and node.tag in (_STR, _INT):
            value = _scalar(node)
            assert isinstance(value, str | int)
            return value
        shown = node.value if isinstance(node, yaml.ScalarNode) else "a list or mapping"
        raise _LoadFailed(
            _line(node),
            f"a key must be text or a whole number, not {shown!r}; "
            "put it in quotes if it is meant as text",
        )


def load_yaml_text(text: str, file: str) -> SourceDoc:
    """Load one YAML document with the restricted types and line marks.

    Args:
        text: The YAML source.
        file: The name to report in issues, relative to the package.

    Returns:
        The loaded document. An empty document loads as ``None``.

    Raises:
        PackageError: The text is not valid YAML, holds a tag, anchor,
            alias or duplicate key this loader refuses, or holds more than
            one document.
    """
    composer = _Composer(text)
    try:
        node = composer.get_single_node()
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line = mark.line + 1 if mark is not None else None
        problem = ", ".join(part for part in (exc.context, exc.problem) if part) or "invalid YAML"
        raise PackageError(
            [PackageIssue(code="err.yaml_syntax", file=file, line=line, message=problem)]
        ) from None
    except _LoadFailed as exc:
        raise PackageError(
            [PackageIssue(code="err.yaml_value", file=file, line=exc.line, message=exc.message)]
        ) from None
    finally:
        composer.dispose()
    if node is None:
        return SourceDoc(file=file, data=None, lines={(): 1})
    converter = _Converter()
    converter.lines[()] = _line(node)
    try:
        data = converter.convert(node, ())
    except _LoadFailed as exc:
        raise PackageError(
            [PackageIssue(code="err.yaml_value", file=file, line=exc.line, message=exc.message)]
        ) from None
    return SourceDoc(file=file, data=data, lines=converter.lines)


def load_yaml_file(path: Path, file: str) -> SourceDoc:
    """Read a UTF-8 file and load it with ``load_yaml_text``.

    Args:
        path: The file on disk.
        file: The name to report in issues, relative to the package.

    Returns:
        The loaded document.

    Raises:
        PackageError: The file is not UTF-8 or not valid for the loader.
    """
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PackageError(
            [
                PackageIssue(
                    code="err.encoding", file=file, message=f"the file is not UTF-8 ({exc.reason})"
                )
            ]
        ) from None
    return load_yaml_text(text, file)


def suggest(name: str, candidates: set[str] | list[str]) -> str | None:
    """Return the candidate closest to a misspelt name, if any is close.

    Args:
        name: The name as written.
        candidates: The valid names.

    Returns:
        The closest valid name, or ``None`` when none is close enough.
    """
    matches = difflib.get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    return matches[0] if matches else None


@lru_cache(maxsize=None)
def _json_schema(model: type[BaseModel]) -> dict[str, Any]:
    return model.model_json_schema()


def _expand(nodes: list[dict[str, Any]], defs: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if "$ref" in node:
            stack.append(defs.get(node["$ref"].rsplit("/", 1)[-1], {}))
            continue
        for key in ("anyOf", "oneOf", "allOf"):
            stack.extend(node.get(key, []))
        out.append(node)
    return out


def _field_names_at(model: type[BaseModel], loc: tuple[str | int, ...]) -> set[str]:
    """Return the field names the schema allows at ``loc``.

    Pydantic puts the name of a union member into ``loc``; an element that
    fits nothing in the schema is taken as such a name and skipped.
    """
    schema = _json_schema(model)
    defs = schema.get("$defs", {})
    nodes = [schema]
    for elem in loc:
        following: list[dict[str, Any]] = []
        for node in _expand(nodes, defs):
            properties = node.get("properties", {})
            extra = node.get("additionalProperties")
            patterns = node.get("patternProperties", {})
            if isinstance(elem, str) and elem in properties:
                following.append(properties[elem])
            elif isinstance(extra, dict) and not isinstance(elem, bool):
                following.append(extra)
            elif patterns and not isinstance(elem, bool):
                following.extend(patterns.values())
            elif isinstance(elem, int) and isinstance(node.get("items"), dict):
                following.append(node["items"])
        if following:
            nodes = following
    names: set[str] = set()
    for node in _expand(nodes, defs):
        names |= set(node.get("properties", {}))
    return names


def _data_path(data: JsonData, loc: tuple[str | int, ...]) -> DataPath:
    """Return the part of ``loc`` that exists in ``data``, without union names."""
    path: list[str | int] = []
    current = data
    for elem in loc:
        if isinstance(current, dict) and elem in current:
            current = current[elem]
            path.append(elem)
        elif isinstance(current, list) and isinstance(elem, int) and 0 <= elem < len(current):
            current = current[elem]
            path.append(elem)
    return tuple(path)


def _issue(doc: SourceDoc, model: type[BaseModel], error: dict[str, Any]) -> PackageIssue:
    loc = tuple(error["loc"])
    path = _data_path(doc.data, loc)
    line = doc.line_of(path)
    kind = error["type"]
    if kind == "extra_forbidden" and loc:
        name = str(loc[-1])
        where = ".".join(str(p) for p in path)
        allowed = _field_names_at(model, loc[:-1])
        return PackageIssue(
            code="err.unknown_field",
            file=doc.file,
            line=line,
            message=f"unknown field '{name}' at {where}.",
            suggestion=suggest(name, allowed),
        )
    if kind == "missing" and loc:
        where = ".".join(str(p) for p in (*path, loc[-1]))
        return PackageIssue(
            code="err.missing_field",
            file=doc.file,
            line=line,
            message=f"the field {where} is required.",
        )
    message = str(error["msg"]).removeprefix("Value error, ")
    where = ".".join(str(p) for p in path)
    suggestion = error.get("ctx", {}).get("suggestion")
    return PackageIssue(
        code="err.invalid",
        file=doc.file,
        line=line,
        message=f"{where or 'the file'}: {message}.",
        suggestion=suggestion if isinstance(suggestion, str) else None,
    )


def validate_doc(doc: SourceDoc, model: type[M]) -> M:
    """Validate a loaded file against its schema.

    Args:
        doc: The loaded file.
        model: The schema of that kind of file.

    Returns:
        The validated model.

    Raises:
        PackageError: With one issue per schema error, each with the file and
            line, and for an unknown field the closest field the schema has.
    """
    try:
        return model.model_validate(doc.data)
    except ValidationError as exc:
        raise PackageError([_issue(doc, model, error) for error in exc.errors()]) from None
