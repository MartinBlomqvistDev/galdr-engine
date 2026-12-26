"""The ``galdr`` command: validate, compile, migrate and play packages, export their schemas.

Run from ``app/`` as ``python -m galdr.cli``, or as ``galdr`` once the
project is installed:

    galdr validate path/to/game          # check and write build/compiled.json
    galdr validate path/to/lang/sv-SE    # check an engine language package
    galdr schema scene                   # JSON Schema of one file kind
    galdr schema --all schemas/          # every kind, one file each
    galdr schema --reference             # the Markdown field reference
    galdr migrate old.json path/to/game  # a format 1 scenario to a package folder
    galdr prove path/to/game             # every way it can be played, and what holds
    galdr test path/to/game              # its playthroughs, its lines, its ruleset's cases
    galdr edit path/to/game              # a map in the browser that follows its files
    galdr play path/to/game --seed 7     # play a package or a scenario as text
    galdr cost evening.jsonl             # what a journal cost, with the forecast
    galdr replay path/to/game evening.jsonl          # play a journal again and check it
    galdr mask evening.jsonl public.jsonl --language sv-SE  # empty the players' words
    galdr eval --profile mock --prompt p.txt --out eval/  # intent and narrator runs

``validate`` prints every issue with its file and line and exits with 1 when
there is any; otherwise it prints the package id and its content hash,
after any lint warnings (``galdr.pkg.lint``), which stop nothing.
``prove`` walks every way a package can be played with the real rules and no
model, judges its ``proofs.yaml``, lets a few personas play it at random and
reports what can go wrong (``galdr.prove``); it exits with 1 unless every
proof is proven, nothing is an error and no run failed. A failed run is
written to ``build/failed/`` in the package, and ``--replay`` plays it again.
With ``--no-walk`` only the personas and the encounters of ``proofs.yaml`` are
played, for a game whose walk never ends, and it exits with 1 when something
is broken. ``--run-turns`` is how long an evening of theirs may be.
``test`` runs the package's own tests (``galdr.prove.playtest``) and exits with
1 when something did not give what it must; it calls no model unless
``--profile`` names one.
``edit`` draws the package as a map on this machine and shows what the narrator
reads in a turn; it writes no package file and calls no model (``galdr.edit``).
``migrate`` writes a format 1 scenario as a package, then compiles it and
checks that the engine can play it; it lists every part it does not take.
``play`` is the text runner (``galdr.runtime.text_runner``). ``cost``
prices every turn of a journal with the runtime profile it ran on
(``galdr.runtime.metering``). ``replay`` plays each session of a journal
again on the mock services and stops at the first turn that differs;
``mask`` writes a copy without the players' words, for publishing
(``galdr.runtime.journal``). ``eval`` plays labelled intent lines, generated
turns and the fixed evaluation prompt against one or more profiles and writes
the results and a blind test (``galdr.runtime.evaluation``).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
from pathlib import Path
from typing import TextIO

from galdr.config import SettingsError
from galdr.core.engine import SeatingError
from galdr.core.saves import names_a_group
from galdr.pkg.compiler import (
    CheckedPackage,
    CompiledPackage,
    compile_package,
    validate_lang_pack,
    write_compiled,
)
from galdr.pkg.game import load_game, scene_view
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError, PackageIssue
from galdr.pkg.migrate_v1 import migrate, write_package
from galdr.pkg.schemas import FILE_SCHEMAS, field_reference
from galdr.prove.playtest import render as render_tests
from galdr.prove.playtest import run_tests
from galdr.prove.random_walker import play_at_random
from galdr.prove.random_walker import replay as replay_run
from galdr.prove.report import render, report
from galdr.prove.slices import slices
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.trials import try_encounters
from galdr.prove.walker import Limits, unwalked, walk
from galdr.runtime.evaluation import (
    EvalError,
    IntentItem,
    TurnItem,
    evaluate_profile,
    load_eval_prompt,
    load_set,
    write_results,
)
from galdr.runtime.journal import (
    ReplayMismatch,
    TurnRecord,
    mask_journal,
    read_journal,
    replay_journal,
)
from galdr.runtime.metering import cost_report
from galdr.runtime.profiles import load_profile
from galdr.runtime.providers import MissingKeyError, build_services
from galdr.runtime.text_runner import play, read_stdin
from galdr.runtime.voices import unbound_voices
from galdr.services.interfaces import MissingPackageError

SCHEMA_KINDS: dict[str, type] = {**FILE_SCHEMAS, "compiled": CompiledPackage}


def _write(stream: TextIO, text: str) -> None:
    """Write UTF-8 text even where the console's code page cannot hold it."""
    if isinstance(stream, io.TextIOWrapper):
        stream.flush()
        stream.buffer.write(text.encode("utf-8"))
        stream.buffer.flush()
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
        scene_view(compiled)  # what this engine version cannot play is an issue here too
        unbound = [issue for name in args.profile or []
                   for issue in unbound_voices(compiled, load_profile(name), name)]
        if unbound:
            raise PackageError(unbound)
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


def _prove(args: argparse.Namespace) -> int:
    try:
        checked, game = open_table(args.path)
    except PackageError as exc:
        return _issues(exc.issues, "nothing was proved.")
    engine = ProofEngine(game)
    if args.replay is not None:
        return _replay_run(checked, engine, args.replay)
    if args.no_walk and not args.runs and args.fights == 0:
        _write(sys.stderr, "--no-walk with --runs 0 and --fights 0 leaves nothing to play\n")
        return 2
    try:
        engine.away = engine.absent(args.away or ())
    except SeatingError as exc:
        _write(sys.stderr, f"{exc}\n")
        return 2
    # First, since the walk need not assume an exit of an encounter that a run has met.
    played = play_at_random(
        checked, engine, seed=args.seed, runs=args.runs, turns=args.run_turns,
        journals=args.path.expanduser().resolve() / "build" / "failed",
        progress=lambda done, of: _write(sys.stderr, f"{done} of {of} random evenings played\n")
        if done % 50 == 0 else None) if args.runs else None
    if args.no_walk:
        seen = unwalked(checked, engine)
        tried = try_encounters(checked, engine, args.seed, args.fights)
        found = report(checked, engine, seen, played, None, tried)
        _write(sys.stdout, render(found))
        return 0 if found.ok else 1
    limits = Limits(turns=args.turns, early=True) if args.states is None \
        else Limits(states=args.states, turns=args.turns)
    seen = walk(checked, engine, limits, lambda done, known: (
        _write(sys.stderr, f"{done} states played, {known} known\n")),
        played.fought if played is not None else frozenset())
    if seen.cut:
        _write(sys.stderr, f"cut at {len(seen.places)} states; each never and at that is still "
                           "open gets a walk of its own\n")
    alone = slices(checked, engine, seen, played.broke if played is not None else None)
    tried = try_encounters(checked, engine, args.seed, args.fights)
    found = report(checked, engine, seen, played, alone, tried)
    _write(sys.stdout, render(found))
    return 0 if found.ok else 1


def _replay_run(checked: CheckedPackage, engine: ProofEngine, path: Path) -> int:
    """Play a failed run's journal again and say what it comes to."""
    if not path.is_file():
        _write(sys.stderr, f"no journal at {path}\n")
        return 2
    try:
        records = read_journal(path)
        found = replay_run(checked, engine, records)
    except ReplayMismatch as exc:
        _write(sys.stdout, f"differs at {exc}\n")
        return 1
    except ValueError as exc:
        _write(sys.stderr, f"{path.name} is not the journal of a run: {exc}\n")
        return 2
    masked = sum(record.masked for record in records)
    if masked:
        _write(sys.stdout, f"The words of {masked} masked turn{'s' if masked != 1 else ''} are "
                           "not in the journal: what depends on them was not tried\n")
    if found is None:
        _write(sys.stdout, f"{len(records)} turns replayed the same, and nothing fails\n")
        return 0
    failure, turn = found
    _write(sys.stdout, f"FAILED {failure.code} in {failure.scene}: {failure.message}, at turn "
                       f"{turn}\n")
    return 1


def _edit(args: argparse.Namespace) -> int:
    from galdr.edit.server import serve

    if not (args.path / "game.yaml").is_file():
        _write(sys.stderr, f"{args.path}: no game.yaml here; name a package folder\n")
        return 2
    serve(args.path, args.port, browser=not args.no_browser)
    return 0


def _test(args: argparse.Namespace) -> int:
    try:
        checked, game = open_table(args.path)
    except PackageError as exc:
        return _issues(exc.issues, "nothing was tested.")
    # Every profile is loaded and its services built before the first line, so
    # a missing key or package stops the command before any profile is paid for.
    profiles = {}
    for name in args.profile or []:
        try:
            profiles[name] = build_services(load_profile(name))
        except PackageError as exc:
            return _issues(exc.issues, "nothing was tested.")
        except (MissingKeyError, MissingPackageError, SettingsError) as exc:
            _write(sys.stderr, f"{name}: {exc}\n")
            return 2
        if profiles[name].intent is None:
            _write(sys.stderr, f"{name} has no intent model; offline is that matcher\n")
            return 2
    found = run_tests(checked, game, profiles)
    _write(sys.stdout, render_tests(found))
    return 0 if found.ok else 1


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
        files = migrate(args.scenario, args.evening)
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
    if args.group is not None and not names_a_group(args.group):
        _write(sys.stderr, "--group takes letters, digits, - and _ only\n")
        return 2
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
            mock_replies=args.mock_reply, group=args.group, away=args.away or (),
        ))
    except PackageError as exc:
        return _issues(exc.issues, "the game was not played.")
    except (MissingKeyError, MissingPackageError, SeatingError, SettingsError) as exc:
        _write(sys.stderr, f"{exc}\n")
        return 2
    except KeyboardInterrupt:
        _write(sys.stdout, "\n")
    return 0


def _replay(args: argparse.Namespace) -> int:
    from galdr.core.engine import GaldrEngine
    from galdr.services.mock_service import MockAIService

    path: Path = args.journal.expanduser().resolve()
    if not path.is_file():
        _write(sys.stderr, f"no journal at {path}\n")
        return 2
    try:
        game = load_game(args.game.expanduser().resolve())
        records = read_journal(path)
    except PackageError as exc:
        return _issues(exc.issues, "the journal was not replayed.")
    except ValueError as exc:
        _write(sys.stderr, f"{path.name} is not a turn journal: {exc}\n")
        return 2
    sessions: dict[str, list[TurnRecord]] = {}
    for record in records:
        sessions.setdefault(record.session_id, []).append(record)
    failed = 0
    for session_id, turns in sessions.items():
        ai = MockAIService()
        engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
        notes: list[str] = []
        try:
            asyncio.run(replay_journal(engine, turns, notes))
        except ReplayMismatch as exc:
            failed += 1
            _write(sys.stdout, f"{session_id}: differs at {exc}\n")
            continue
        _write(sys.stdout, f"{session_id}: {len(turns)} turns replayed the same\n")
        for note in notes:
            _write(sys.stdout, f"  {note}\n")
    return 1 if failed else 0


def _mask(args: argparse.Namespace) -> int:
    from galdr.pkg.lang import SAID_ALONE, load_lang

    path: Path = args.journal.expanduser().resolve()
    if not path.is_file():
        _write(sys.stderr, f"no journal at {path}\n")
        return 2
    try:
        lang = load_lang(args.language)
        records = read_journal(path)
    except PackageError as exc:
        return _issues(exc.issues, "the journal was not masked.")
    except ValueError as exc:
        _write(sys.stderr, f"{path.name} is not a turn journal: {exc}\n")
        return 2
    phrases = [*(phrase for key in SAID_ALONE for phrase in lang.phrases(key)),
               *lang.pack.yes_words, *lang.pack.no_words]
    masked = mask_journal(records, phrases)
    out: Path = args.out.expanduser().resolve()
    out.write_text("".join(r.model_dump_json() + "\n" for r in masked), encoding="utf-8")
    count = sum(r.masked for r in masked)
    _write(sys.stdout, f"Masked {count} of {len(masked)} turns into {out}\n")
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


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f} ms"


def _share(value: float | None) -> str:
    return "-" if value is None else f"{value:.0%}"


def _eval(args: argparse.Namespace) -> int:
    for given in (args.intent, args.turns, args.prompt, args.game):
        if given is not None and not given.exists():
            _write(sys.stderr, f"no file at {given}\n")
            return 2
    if args.intent is None and args.turns is None and args.prompt is None:
        _write(sys.stderr, "give at least one of --intent, --turns and --prompt\n")
        return 2
    if (args.intent or args.turns) and args.game is None:
        _write(sys.stderr, "--intent and --turns need --game\n")
        return 2
    try:
        intent = load_set(args.intent, IntentItem) if args.intent else []
        turns = load_set(args.turns, TurnItem) if args.turns else []
        prompt = load_eval_prompt(args.prompt) if args.prompt else None
    except EvalError as exc:
        _write(sys.stderr, f"{exc}\n")
        return 2
    # Every profile is loaded and its services built before the first run, so
    # a missing key or package stops the command before any profile is paid for.
    ready = []
    for name in args.profile or ["mock"]:
        try:
            profile = load_profile(name)
            ready.append((name, profile, build_services(profile)))
        except PackageError as exc:
            return _issues(exc.issues, "the evaluation stopped.")
        except (MissingKeyError, MissingPackageError, SettingsError) as exc:
            _write(sys.stderr, f"{name}: {exc}\n")
            return 2
    results = []
    for name, profile, services in ready:
        try:
            results.append(asyncio.run(evaluate_profile(
                name, profile, args.game, intent, turns, prompt, seed=args.seed,
                services_factory=lambda _profile, built=services: built,
            )))
        except PackageError as exc:
            return _issues(exc.issues, "the evaluation stopped.")
        except EvalError as exc:
            _write(sys.stderr, f"{exc}\n")
            return 2
    paths = write_results(results, args.out.expanduser().resolve(), args.seed)
    out = sys.stdout
    failed_profiles: list[str] = []
    for result in results:
        s = result.summary
        _write(out, f"{s.profile} (prices as of {s.prices_as_of})\n")
        if s.intent_lines and s.intent_errors:
            _write(out, (
                f"  intent: {s.intent_errors} of {s.intent_model_calls} model calls failed, "
                "so no accuracy is given; the errors are logged above\n"
            ))
        elif s.intent_lines:
            _write(out, (
                f"  intent: {s.intent_correct}/{s.intent_lines} right ({_share(s.intent_accuracy)}), "
                f"sure labels {_share(s.sure_accuracy)} of {s.sure_lines}, "
                f"uncertain labels {_share(s.uncertain_accuracy)} of {s.uncertain_lines}; "
                f"{s.intent_model_calls} model calls, p50 {_ms(s.intent_p50_ms)}, "
                f"p90 {_ms(s.intent_p90_ms)}\n"
            ))
        if s.narration_items:
            _write(out, (
                f"  narrator: {s.narration_items} answers, first token p50 "
                f"{_ms(s.first_token_p50_ms)}, p90 {_ms(s.first_token_p90_ms)}\n"
            ))
        if s.narration_errors:
            _write(out, (
                f"  narrator: {s.narration_errors} of {s.narration_items} answers came from a "
                "failed call; see error in results.json\n"
            ))
        if s.intent_errors or s.narration_errors:
            failed_profiles.append(s.profile)
        _write(out, (
            f"  tokens {s.prompt_tokens} in, {s.completion_tokens} out; "
            f"cost {s.cost_sek:.2f} kr with VAT\n"
        ))
    _write(out, "Wrote " + ", ".join(str(path) for path in paths) + "\n")
    if failed_profiles:
        _write(sys.stderr, (
            f"calls failed for {', '.join(failed_profiles)}; those figures are not a "
            "measurement of the profile\n"
        ))
        return 1
    return 0


def _positive(text: str) -> int:
    """A whole number of at least 1, for an option."""
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{number} is less than 1")
    return number


def _count(text: str) -> int:
    """A whole number of at least 0, for an option."""
    number = int(text)
    if number < 0:
        raise argparse.ArgumentTypeError(f"{number} is less than 0")
    return number


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for the ``galdr`` command."""
    parser = argparse.ArgumentParser(prog="galdr", description="GALDR package tools.")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser(
        "validate",
        help="check a game package and write build/compiled.json, or check a language package",
    )
    validate.add_argument("path", type=Path, help="the package folder")
    validate.add_argument(
        "--profile", action="append", default=None,
        help="a runtime profile the game is to be spoken with: every voice must have a name at "
             "its speech provider; may be given more than once",
    )
    validate.set_defaults(run=_validate)

    prove_ = commands.add_parser(
        "prove", help="walk every way a game package can be played and check its proofs.yaml"
    )
    prove_.add_argument("path", type=Path, help="the package folder")
    prove_.add_argument(
        "--states", type=_positive, default=None,
        help="the most states to keep of an evening, and go on from each of them "
             f"(default: {Limits.states}, and stop there when the game has more)",
    )
    prove_.add_argument(
        "--turns", type=_positive, default=Limits.turns,
        help=f"the most turns on a way (default: {Limits.turns})",
    )
    prove_.add_argument(
        "--runs", type=_count, default=100,
        help="how many evenings each persona plays at random; 0 plays none (default: 100)",
    )
    prove_.add_argument(
        "--run-turns", type=_positive, default=100,
        help="the most turns of such an evening, for a game that takes more (default: 100)",
    )
    prove_.add_argument(
        "--no-walk", action="store_true",
        help="leave the walk out and play only the random evenings and the encounters in "
             "proofs.yaml, for a game too large to walk; with --fights 0 only the evenings",
    )
    prove_.add_argument(
        "--fights", type=_count, default=None,
        help="the most times each encounter in proofs.yaml is played by one of its personas; 0 "
             "plays none (default: as many as the file says)",
    )
    prove_.add_argument(
        "--seed", type=int, default=0,
        help="the seed of the random evenings and of the first such encounter (default: 0)",
    )
    prove_.add_argument(
        "--replay", type=Path, default=None, metavar="JOURNAL",
        help="play a failed run's journal again instead, and say what it comes to",
    )
    prove_.add_argument(
        "--away", action="append", default=None, metavar="NAME",
        help="prove an evening when this player character's player is away; repeat for more. "
             "Without it everybody is at the table",
    )
    prove_.set_defaults(run=_prove)

    test = commands.add_parser(
        "test", help="run a game package's own tests: tests/ and its ruleset's cases"
    )
    test.add_argument("path", type=Path, help="the package folder")
    test.add_argument(
        "--profile", action="append", default=None,
        help="a runtime profile whose intent model reads the lines too, which costs money; "
             "may be given more than once",
    )
    test.set_defaults(run=_test)

    edit = commands.add_parser(
        "edit",
        help="draw a game package as a map in the browser, which follows its files as they change",
    )
    edit.add_argument("path", type=Path, help="the package folder")
    edit.add_argument("--port", type=_count, default=8790, help="the port on this machine")
    edit.add_argument("--no-browser", action="store_true", help="only print the address")
    edit.set_defaults(run=_edit)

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
    play_.add_argument(
        "--group", default=None,
        help="whose evening it is: a package is saved under this name after every turn, and the "
             "group's characters go with it from game to game (default: not saved)",
    )
    play_.add_argument(
        "--away", action="append", default=None, metavar="NAME",
        help="a player character whose player is not here this evening: the character comes along "
             "and plays by its own table in a fight; repeat for more",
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

    replay = commands.add_parser(
        "replay", help="play a turn journal again and check its dice, effects and scenes"
    )
    replay.add_argument(
        "game", type=Path, help="a package folder, its compiled.json or a format 1 scenario JSON"
    )
    replay.add_argument("journal", type=Path, help="the JSONL turn journal, masked or not")
    replay.set_defaults(run=_replay)

    mask = commands.add_parser(
        "mask", help="copy a turn journal without the players' words, for publishing"
    )
    mask.add_argument("journal", type=Path, help="the JSONL turn journal")
    mask.add_argument("out", type=Path, help="where to write the masked copy")
    mask.add_argument(
        "--language", required=True,
        help="the game's language; a line that is exactly one of its phrases is kept",
    )
    mask.set_defaults(run=_mask)

    eval_ = commands.add_parser(
        "eval",
        help="play labelled intent lines, generated turns and the evaluation prompt "
             "against runtime profiles, with a blind test of the answers",
    )
    eval_.add_argument(
        "--profile", action="append", default=None,
        help="a runtime profile, by name or .yaml path; repeat for each profile "
             "(default: mock)",
    )
    eval_.add_argument(
        "--game", type=Path, default=None,
        help="the game the intent lines and turns are played in: a package folder, "
             "its compiled.json or a format 1 scenario JSON",
    )
    eval_.add_argument(
        "--intent", type=Path, default=None, help="JSONL of labelled lines (id, node, text, label)"
    )
    eval_.add_argument(
        "--turns", type=Path, default=None, help="JSONL of turns to play (id, node, text)"
    )
    eval_.add_argument(
        "--prompt", type=Path, default=None, help="the fixed evaluation prompt file"
    )
    eval_.add_argument(
        "--out", type=Path, required=True,
        help="folder for results.json, blind.md and blind_key.json (holds the lines in full)",
    )
    eval_.add_argument(
        "--seed", type=int, default=1, help="dice seed of the first turn and of the shuffle"
    )
    eval_.set_defaults(run=_eval)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``galdr`` command.

    Args:
        argv: The arguments after the program name; ``None`` reads them from
            the command line.

    Returns:
        The exit code: 0 on success, 1 when a package has issues, a proof
        does not hold or a model call in ``eval`` failed, 2 on a usage error.
    """
    args = build_parser().parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    raise SystemExit(main())
