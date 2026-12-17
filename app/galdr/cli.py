"""The ``galdr`` command: validate, compile, migrate and play packages, export their schemas.

Run from ``app/`` as ``python -m galdr.cli``, or as ``galdr`` once the
project is installed:

    galdr validate path/to/game          # check and write build/compiled.json
    galdr validate path/to/lang/sv-SE    # check an engine language package
    galdr schema scene                   # JSON Schema of one file kind
    galdr schema --all schemas/          # every kind, one file each
    galdr schema --reference             # the Markdown field reference
    galdr migrate old.json path/to/game  # a format 1 scenario to a package folder
    galdr play path/to/game --seed 7     # play a package or a scenario as text
    galdr cost evening.jsonl             # what a journal cost, with the forecast

``validate`` prints every issue with its file and line and exits with 1 when
there is any; otherwise it prints the package id and its content hash,
after any lint warnings (``galdr.pkg.lint``), which stop nothing.
``migrate`` writes a format 1 scenario as a package, then compiles it and
checks that the engine can play it; it lists every part it does not take.
``play`` is the text runner (``galdr.runtime.text_runner``). ``cost``
prices every turn of a journal with the runtime profile it ran on
(``galdr.runtime.metering``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import TextIO

from galdr.config import SettingsError
from galdr.pkg.bridge import load_game
from galdr.pkg.compiler import (
    CompiledPackage,
    compile_package,
    validate_lang_pack,
    write_compiled,
)
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError, PackageIssue
from galdr.pkg.migrate_v1 import migrate, write_package
from galdr.pkg.schemas import FILE_SCHEMAS, field_reference
from galdr.runtime.journal import read_journal
from galdr.runtime.metering import cost_report
from galdr.runtime.profiles import load_profile
from galdr.runtime.providers import MissingKeyError
from galdr.runtime.text_runner import play, read_stdin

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


def _issues(issues: list[PackageIssue], what: str) -> int:
    """Print every issue with its file and line, then a count and what happened."""
    lines = [issue.render() for issue in issues]
    count = len(lines)
    lines.append(f"{count} issue{'s' if count != 1 else ''}; {what}")
    _write(sys.stderr, "\n".join(lines) + "\n")
    return 1


def _warnings(package: CompiledPackage) -> None:
    """Print every lint warning; a warning stops nothing."""
    warnings = lint(package)
    if warnings:
        _write(sys.stderr, "".join(f"warning: {line}\n" for line in warnings))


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
        return _issues(exc.issues, "nothing was compiled.")
    _warnings(compiled)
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


def _migrate(args: argparse.Namespace) -> int:
    target: Path = args.package
    if target.exists() and any(target.iterdir()) and not args.force:
        _write(sys.stderr, f"{target} is not empty; use --force to write into it\n")
        return 2
    try:
        files = migrate(args.scenario, args.evening, args.keep_hints_as_comments)
    except PackageError as exc:
        return _issues(exc.issues, "nothing was written.")
    write_package(files, target)
    try:
        game = load_game(target)
    except PackageError as exc:
        return _issues(exc.issues, "the package was written but does not play.")
    assert game.package is not None
    compiled = game.package.compiled
    _warnings(compiled)
    _write(
        sys.stdout,
        f"OK: {compiled.game.id} {compiled.game.version} {compiled.content_hash}\n"
        f"Wrote {len(files)} files to {target}\n",
    )
    return 0


def _play(args: argparse.Namespace) -> int:
    path: Path = args.path.expanduser().resolve()
    if not path.exists():
        _write(sys.stderr, f"no game at {path}\n")
        return 2
    try:
        profile = load_profile(args.profile)
    except PackageError as exc:
        return _issues(exc.issues, "the game was not played.")
    if args.mock_reply and profile.roles.narrate.provider != "mock":
        _write(sys.stderr, "--mock-reply needs a profile with the mock narrator\n")
        return 2
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    journal = args.journal.expanduser().resolve() if args.journal else None

    try:
        asyncio.run(play(
            path, read_stdin, sys.stdout, seed=args.seed, profile=args.profile,
            show_direction=args.show_direction, journal_path=journal,
            mock_replies=args.mock_reply,
        ))
    except PackageError as exc:
        return _issues(exc.issues, "the game was not played.")
    except (MissingKeyError, SettingsError) as exc:
        _write(sys.stderr, f"{exc}\n")
        return 2
    except KeyboardInterrupt:
        _write(sys.stdout, "\n")
    return 0


def _kr(value: float) -> str:
    return f"{value:8.2f} kr"


def _cost(args: argparse.Namespace) -> int:
    path: Path = args.journal.expanduser().resolve()
    if not path.is_file():
        _write(sys.stderr, f"no journal at {path}\n")
        return 2
    try:
        records = read_journal(path)
    except ValueError as exc:
        _write(sys.stderr, f"{path.name} is not a turn journal: {exc}\n")
        return 2
    if args.profile is None and any(not r.profile for r in records):
        _write(sys.stderr, "the journal has turns that name no runtime profile; give --profile\n")
        return 2
    try:
        report = cost_report(records, args.profile or "mock", ceiling_sek=args.ceiling)
    except PackageError as exc:
        return _issues(exc.issues, "the journal was not priced.")
    out = sys.stdout
    span = ""
    if report.started and report.ended:
        minutes = int((report.ended - report.started).total_seconds() // 60)
        span = (f", {report.started:%Y-%m-%d %H:%M} to {report.ended:%H:%M} "
                f"({minutes // 60} h {minutes % 60} min)")
    _write(out, f"{path.name}: {report.turns} turns{span}\n")
    for name, as_of in report.profiles.items():
        _write(out, f"prices: {name} as of {as_of}\n")
    for label, value in (
        ("narrator", report.cost.narrate), ("intent", report.cost.intent),
        ("synthesis", report.cost.synthesis), ("recognition", report.cost.recognition),
        ("before VAT", report.cost.total), ("VAT", report.vat_sek), ("total", report.total_sek),
    ):
        _write(out, f"{label:<12}{_kr(value)}\n")
    if report.forecast_sek is not None:
        line = f"forecast for the evening: {report.forecast_sek:.2f} kr"
        if report.threshold_sek is not None and report.ceiling_sek is not None:
            line += (f"; the guard switches at {report.threshold_sek:.2f} kr "
                     f"of the ceiling {report.ceiling_sek:.2f} kr")
        _write(out, line + "\n")
    elif report.ceiling_sek is not None:
        _write(out, f"ceiling: {report.ceiling_sek:.2f} kr\n")
    for switch in report.switches:
        failed = f"; it failed: {switch.error}" if switch.error else ""
        _write(out, (
            f"switched from {switch.from_profile} to {switch.to_profile} at {switch.at:%H:%M} "
            f"(forecast {switch.forecast_sek:.2f} kr){failed}\n"
        ))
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

    migrate_ = commands.add_parser(
        "migrate", help="write a format 1 scenario JSON as a game package folder"
    )
    migrate_.add_argument("scenario", type=Path, help="the format 1 scenario JSON")
    migrate_.add_argument("package", type=Path, help="the package folder to write")
    migrate_.add_argument(
        "--evening", default="evening1", help="the evening folder the scenes go to"
    )
    migrate_.add_argument(
        "--keep-hints-as-comments",
        action="store_true",
        help="keep lore and loot hints the legacy prompt never read as comments",
    )
    migrate_.add_argument(
        "--force", action="store_true", help="write into a folder that holds files"
    )
    migrate_.set_defaults(run=_migrate)

    play_ = commands.add_parser("play", help="play a game as text at the keyboard")
    play_.add_argument(
        "path", type=Path, help="a package folder, its compiled.json or a format 1 scenario JSON"
    )
    play_.add_argument(
        "--seed", type=int, default=None, help="dice seed (default: random, printed)"
    )
    play_.add_argument(
        "--profile", default="mock",
        help="runtime profile: a name in config/runtime or a .yaml path (default: mock, no keys)",
    )
    play_.add_argument(
        "--show-direction", action="store_true", help="print every request the narrator gets"
    )
    play_.add_argument(
        "--mock-reply", action="append", default=None, metavar="TEXT",
        help="the mock narrator's next reply, word for word; repeat for later replies",
    )
    play_.add_argument(
        "--journal", type=Path, default=None,
        help="write every turn to this JSONL file (holds the players' lines in full)",
    )
    play_.set_defaults(run=_play)

    cost = commands.add_parser(
        "cost", help="what a turn journal cost, VAT included, and the forecast for the evening"
    )
    cost.add_argument("journal", type=Path, help="the JSONL turn journal")
    cost.add_argument(
        "--profile", default=None,
        help="runtime profile for turns that name none, such as journals written before metering",
    )
    cost.add_argument(
        "--ceiling", type=float, default=None, metavar="SEK",
        help="the game's ceiling in kronor with VAT (default: the profile's budget)",
    )
    cost.set_defaults(run=_cost)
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
