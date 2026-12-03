"""The ``galdr`` command: validate and compile packages, export their schemas.

Run from ``app/`` as ``python -m galdr.cli``, or as ``galdr`` once the
project is installed:

    galdr validate path/to/game          # check and write build/compiled.json
    galdr validate path/to/lang/sv-SE    # check an engine language package
    galdr schema scene                   # JSON Schema of one file kind
    galdr schema --all schemas/          # every kind, one file each
    galdr schema --reference             # the Markdown field reference

``validate`` prints every issue with its file and line and exits with 1 when
there is any; otherwise it prints the package id and its content hash.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

from galdr.pkg.compiler import (
    CompiledPackage,
    compile_package,
    validate_lang_pack,
    write_compiled,
)
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import FILE_SCHEMAS, field_reference

SCHEMA_KINDS: dict[str, type] = {**FILE_SCHEMAS, "compiled": CompiledPackage}


def _write(stream: TextIO, text: str) -> None:
    """Write UTF-8 text even where the console's code page cannot hold it."""
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        stream.flush()
        buffer.write(text.encode("utf-8"))
        buffer.flush()
    else:
        stream.write(text)


def _validate(args: argparse.Namespace) -> int:
    target: Path = args.path
    try:
        if (target / "lang.yaml").is_file() and not (target / "game.yaml").exists():
            pack = validate_lang_pack(target)
            _write(sys.stdout, f"OK: language package {pack.locale}\n")
            return 0
        compiled = compile_package(target)
        path = write_compiled(compiled, target)
    except PackageError as exc:
        lines = [issue.render() for issue in exc.issues]
        count = len(lines)
        lines.append(f"{count} issue{'s' if count != 1 else ''}; nothing was compiled.")
        _write(sys.stderr, "\n".join(lines) + "\n")
        return 1
    _write(
        sys.stdout,
        f"OK: {compiled.game.id} {compiled.game.version} {compiled.content_hash}\n"
        f"Wrote {path}\n",
    )
    return 0


def _schema(args: argparse.Namespace) -> int:
    if args.reference:
        _write(sys.stdout, field_reference())
        return 0
    if args.all is not None:
        out: Path = args.all
        out.mkdir(parents=True, exist_ok=True)
        for kind, model in SCHEMA_KINDS.items():
            text = json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False) + "\n"
            (out / f"{kind}.schema.json").write_text(text, encoding="utf-8", newline="\n")
        _write(sys.stdout, f"Wrote {len(SCHEMA_KINDS)} schemas to {out}\n")
        return 0
    if args.kind is None:
        _write(sys.stderr, "name a kind, or use --all or --reference\n")
        return 2
    schema = SCHEMA_KINDS[args.kind].model_json_schema()
    _write(sys.stdout, json.dumps(schema, indent=2, ensure_ascii=False) + "\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for the ``galdr`` command."""
    parser = argparse.ArgumentParser(prog="galdr", description="GALDR package tools.")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser(
        "validate",
        help="check a game package and write build/compiled.json, or check a language package",
    )
    validate.add_argument("path", type=Path, help="the package folder")
    validate.set_defaults(run=_validate)

    schema = commands.add_parser("schema", help="export the JSON Schema of a package file kind")
    schema.add_argument("kind", nargs="?", choices=sorted(SCHEMA_KINDS), help="the file kind")
    schema.add_argument("--all", type=Path, metavar="DIR", help="write every kind to DIR")
    schema.add_argument(
        "--reference", action="store_true", help="print the Markdown field reference"
    )
    schema.set_defaults(run=_schema)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``galdr`` command.

    Args:
        argv: The arguments after the program name; ``None`` reads them from
            the command line.

    Returns:
        The exit code: 0 on success, 1 when a package has issues, 2 on a
        usage error.
    """
    args = build_parser().parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    raise SystemExit(main())
