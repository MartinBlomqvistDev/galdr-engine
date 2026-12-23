"""Golden baseline: today's prompts and seeded journals, compared byte for byte.

The goldens are captured with ``python -m tests.golden.capture`` (see that
module). Each test recomputes the files in memory and compares them with the
stored bytes, and checks that the stored set has no stale files.

The goldens of CALLOUSED as it is played live in ``tests/golden/calloused``, and
those of its earlier prologue, the format 1 file, in
``tests/golden/calloused_format1``. Fröväktarna evening 1
lives outside the repository: ``GALDR_EXTRA_PACKAGES`` names the folder (or an
``os.pathsep``-separated list of folders) holding ``frovaktarna_kvall1.json``,
and its goldens are read from ``golden_kvall1`` in the same folder. The
evening 1 test is skipped when the variable is unset. Since that folder has no
version control, the stored evening 1 files are first checked against the
committed manifest ``tests/golden/kvall1_sha256.json``, so a silently replaced
baseline fails instead of passing against new behaviour.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest
from galdr.pkg.game import load_game

from tests.golden.capture import (
    CALLOUSED_GOLDEN,
    CALLOUSED_LOGGED,
    CALLOUSED_PACKAGE,
    CALLOUSED_SEEDS,
    FORMAT1_GOLDEN,
    FORMAT1_SCENARIO,
    FORMAT1_SEEDS,
    FORMAT1_STATE_VARIANTS,
    KVALL1_FILE,
    KVALL1_GOLDEN_DIRNAME,
    KVALL1_MANIFEST,
    KVALL1_SEEDS,
    ensure_writable,
    render_goldens,
)

EXTRA_ENV = "GALDR_EXTRA_PACKAGES"


def _stored_files(golden_dir: Path) -> set[str]:
    """Relative POSIX paths of every stored golden file under a directory."""
    return {
        p.relative_to(golden_dir).as_posix()
        for p in golden_dir.rglob("*")
        if p.is_file()
    }


def _assert_matches(expected: dict[str, str], golden_dir: Path) -> None:
    """Compare a rendered golden set with the stored files byte for byte.

    Args:
        expected: Relative path to freshly rendered content.
        golden_dir: Directory holding the stored goldens.
    """
    assert golden_dir.is_dir(), f"golden directory missing: {golden_dir}"
    stored = _stored_files(golden_dir)
    assert stored == set(expected), (
        f"golden file set differs; missing: {sorted(set(expected) - stored)}, "
        f"stale: {sorted(stored - set(expected))}"
    )
    mismatched = [
        rel for rel, content in expected.items()
        if (golden_dir / rel).read_bytes() != content.encode("utf-8")
    ]
    assert not mismatched, f"golden files differ from today's output: {mismatched}"


def _load_manifest() -> dict[str, str]:
    """The committed evening 1 manifest: relative path to hex SHA-256."""
    return json.loads(KVALL1_MANIFEST.read_text(encoding="utf-8"))


def _assert_matches_manifest(manifest: dict[str, str], golden_dir: Path) -> None:
    """Check stored goldens against a committed manifest of SHA-256 hashes.

    Args:
        manifest: Relative path to the expected hex SHA-256.
        golden_dir: Directory holding the stored goldens.
    """
    assert golden_dir.is_dir(), f"golden directory missing: {golden_dir}"
    stored = _stored_files(golden_dir)
    assert stored == set(manifest), (
        f"stored goldens differ from the manifest; missing: {sorted(set(manifest) - stored)}, "
        f"unlisted: {sorted(stored - set(manifest))}"
    )
    changed = [
        rel for rel, digest in manifest.items()
        if hashlib.sha256((golden_dir / rel).read_bytes()).hexdigest() != digest
    ]
    assert not changed, f"stored goldens no longer match the committed manifest: {changed}"


def _extra_package_dir() -> Path | None:
    """The folder holding the evening 1 scenario, or None when the variable is unset."""
    raw = os.environ.get(EXTRA_ENV, "").strip()
    if not raw:
        return None
    candidates = [Path(p) for p in raw.split(os.pathsep) if p.strip()]
    for folder in candidates:
        if (folder / KVALL1_FILE).is_file():
            return folder
    pytest.fail(f"{EXTRA_ENV} is set but no listed folder holds {KVALL1_FILE}: {raw}")


def _render_calloused() -> dict[str, str]:
    return render_goldens(CALLOUSED_PACKAGE, CALLOUSED_SEEDS, logged=CALLOUSED_LOGGED)


def _render_format1() -> dict[str, str]:
    return render_goldens(FORMAT1_SCENARIO, FORMAT1_SEEDS, FORMAT1_STATE_VARIANTS)


def test_calloused_goldens_match():
    _assert_matches(_render_calloused(), CALLOUSED_GOLDEN)


def test_calloused_walks_take_every_action_and_see_both_outcomes_of_every_check():
    taken = {
        (turn["from"], turn["action"], turn["dice"] and turn["dice"]["success"])
        for seed in CALLOUSED_SEEDS
        for turn in _stored_journal(seed)["turns"][1:]
    }
    written = {
        (scene.id, action.id, outcome)
        for scene in load_game(CALLOUSED_PACKAGE).package.compiled.scenes.values()
        for action in scene.actions
        for outcome in ((True, False) if action.check else (None,))
    }
    assert taken == written


def test_what_calloused_asks_the_narrator_holds_the_line_once_and_no_roll_or_hour():
    """A request has the player's line once, no numbers of a roll and no line about the hour."""
    asked = 0
    for seed in CALLOUSED_LOGGED:
        log = json.loads(
            (CALLOUSED_GOLDEN / f"messages/journals/seed_{seed:02d}.json").read_text("utf-8"))
        for said, turn in zip(_stored_journal(seed)["turns"], log["turns"], strict=True):
            for call in turn["calls"]:
                system, *before, now = [message["content"] for message in call["messages"]]
                assert now.count(said["action"]) == 1 and said["action"] not in system
                if said["dice"]:
                    assert not re.search(rf"\b(DC|{said['dice']['total']})\b", now), now
                for text in (system, *before, now):
                    assert not re.search(r"Time:|Ambient|Environmental|[åäöÅÄÖ]", text), text
                asked += 1
    assert asked > 20


def _stored_journal(seed: int) -> dict:
    return json.loads((CALLOUSED_GOLDEN / f"journals/seed_{seed:02d}.json").read_text("utf-8"))


def test_the_earlier_prologue_matches_its_goldens():
    _assert_matches(_render_format1(), FORMAT1_GOLDEN)


def test_the_earlier_prologue_matches_its_goldens_when_played_from_its_migrated_package(tmp_path):
    from galdr.pkg.migrate_v1 import migrate, write_package

    files = migrate(FORMAT1_SCENARIO, evening="prologue", keep_hints_as_comments=True)
    write_package(files, tmp_path / "calloused")
    rendered = render_goldens(tmp_path / "calloused", FORMAT1_SEEDS, FORMAT1_STATE_VARIANTS)
    _assert_matches(rendered, FORMAT1_GOLDEN)


def test_calloused_goldens_render_identically_twice():
    assert _render_calloused() == _render_calloused()


def test_format1_state_prompts_reach_every_player_context_branch():
    texts = [
        content for rel, content in _render_format1().items()
        if rel.startswith("prompts_state/")
    ]
    joined = "\n".join(texts)
    for needle in (
        "PRESSURE 4-6",
        "PRESSURE 7-9",
        "PRESSURE 10: COLLAPSE",
        "Lo has left; do not mention Lo",
        "Lo is cold, minimal interaction",
        "Lo fully trusts the player",
        "HP: 11/20",
        "Inventory: Console fragment",
        "## Narrative State",
    ):
        assert needle in joined, needle


@pytest.mark.parametrize("source", [CALLOUSED_PACKAGE, FORMAT1_SCENARIO], ids=lambda p: p.stem)
def test_prompts_cover_every_node(source):
    rendered = render_goldens(source, ())
    nodes = set(load_game(source).scenario.nodes)
    assert {rel for rel in rendered if rel.startswith("prompts/")} == {
        f"prompts/{node}.txt" for node in nodes}
    assert {rel for rel in rendered if rel.startswith("messages/nodes/")} == {
        f"messages/nodes/{node}.json" for node in nodes}


@pytest.mark.parametrize(("render", "seeds"), [
    (_render_calloused, CALLOUSED_LOGGED), (_render_format1, FORMAT1_SEEDS)])
def test_message_goldens_cover_every_turn(render, seeds):
    rendered = render()
    kinds: set[str] = set()
    for seed in seeds:
        journal = json.loads(rendered[f"journals/seed_{seed:02d}.json"])
        log = json.loads(rendered[f"messages/journals/seed_{seed:02d}.json"])
        assert [t["turn"] for t in log["turns"]] == [t["turn"] for t in journal["turns"]]
        for entry, turn in zip(log["turns"], journal["turns"]):
            generated = [s for s in turn["speech"] if s.startswith("generated:")]
            assert len(entry["calls"]) == len(generated), (seed, entry["turn"])
            kinds.update(s.split(":")[0] for s in turn["speech"])
            for call in entry["calls"]:
                roles = [m["role"] for m in call["messages"]]
                assert roles[0] == "system" and roles[-1] == "user", (seed, entry["turn"])
    assert kinds == {"authored", "generated"}


def test_kvall1_goldens_match():
    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    golden_dir = folder / KVALL1_GOLDEN_DIRNAME
    _assert_matches_manifest(_load_manifest(), golden_dir)
    _assert_matches(render_goldens(folder / KVALL1_FILE, KVALL1_SEEDS), golden_dir)


def test_kvall1_goldens_match_when_played_from_its_migrated_package(tmp_path):
    """Evening 1 migrated with galdr migrate plays its goldens byte for byte."""
    from galdr.pkg.migrate_v1 import migrate, write_package

    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    write_package(migrate(folder / KVALL1_FILE, evening="kvall1"), tmp_path / "kvall1")
    golden_dir = folder / KVALL1_GOLDEN_DIRNAME
    _assert_matches_manifest(_load_manifest(), golden_dir)
    _assert_matches(render_goldens(tmp_path / "kvall1", KVALL1_SEEDS), golden_dir)


def test_kvall1_manifest_lists_every_seed():
    manifest = _load_manifest()
    journals = {rel for rel in manifest if rel.startswith("journals/")}
    assert journals == {f"journals/seed_{seed:02d}.json" for seed in KVALL1_SEEDS}
    assert any(rel.startswith("prompts/") for rel in manifest)
    assert all(len(digest) == 64 and int(digest, 16) >= 0 for digest in manifest.values())


def test_capture_refuses_to_overwrite_goldens(tmp_path):
    out = tmp_path / KVALL1_GOLDEN_DIRNAME
    ensure_writable(out, force=False)
    out.mkdir()
    ensure_writable(out, force=False)
    (out / "prompts").mkdir()
    (out / "prompts" / "node.txt").write_text("baseline\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        ensure_writable(out, force=False)
    ensure_writable(out, force=True)


def test_kvall1_free_questions_match_no_action():
    """Questions to Pia and Ruth that used to resolve to an action with a roll."""
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.pkg.lang import load_lang

    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    scenario = Scenario.load_from_file(folder / KVALL1_FILE)
    matcher = load_lang(scenario.language).pack.matcher
    for node_id, line in [
        ("pia", "vad mäter du på?"),
        ("ruth_radio", "vem är du egentligen"),
        ("ruth_radio", "what is the pay"),
        ("pia", "vem är du egentligen"),
        ("pia", "finns det någon här"),
        ("pia", "inte nu"),
        ("pia", "ja"),
        ("pia", "nej"),
    ]:
        actions = scenario.nodes[node_id].actions
        assert GaldrEngine._match_action_offline(line, actions, matcher) is None, (node_id, line)


def test_kvall1_is_played_with_the_swedish_language_package():
    """Evening 1 tells its narrator the outcome in Swedish, not in English."""
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.services.mock_service import MockAIService

    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    scenario = Scenario.load_from_file(folder / KVALL1_FILE)
    ai = MockAIService()
    assert GaldrEngine(scenario, ai, ai).lang.locale == "sv-SE"
    calls = json.loads(
        (folder / KVALL1_GOLDEN_DIRNAME / "messages" / "journals" / "seed_01.json").read_text(
            encoding="utf-8"
        )
    )
    users = [
        call["messages"][-1]["content"]
        for turn in calls["turns"] for call in turn["calls"]
    ]
    assert users and all("[Utfall]" in text and "[Outcome]" not in text for text in users)


def test_kvall1_prompt_has_no_english_no_calloused_no_lo_and_no_dice_numbers():
    """Evening 1's narrator prompt comes from the composer, in Swedish only.

    Every part of every request is checked, the user message in full: evening
    1 turns on no outside source, so no ambient line reaches it.
    """
    import asyncio
    import re

    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.core.turn import InputEvent
    from galdr.pkg.lang import load_lang
    from galdr.services.mock_service import MockAIService

    folder = _extra_package_dir()
    if folder is None:
        pytest.skip(f"{EXTRA_ENV} is not set")
    scenario = Scenario.load_from_file(folder / KVALL1_FILE)
    english = set(load_lang("en-GB").pack.guards.language_check.marker_words)

    def words(text: str) -> set[str]:
        return set(re.findall(r"[^\W\d_]+", text.lower()))

    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    systems = {engine.system_prompt(n, engine.create_session()) for n in scenario.nodes.values()}
    rolled = 0
    for node in scenario.nodes.values():
        state = engine.create_session(rng_seed=4)
        state.current_node_id = node.id
        system = engine.system_prompt(node, state)
        assert not words(system) & english, node.id
        assert "calloused" not in system.lower() and "lo" not in words(system), node.id
        for action in node.actions:
            if action.skill_check is None:
                continue
            session = engine.create_session(rng_seed=4)
            session.current_node_id = node.id
            ai.requests.clear()
            result = asyncio.run(
                engine.process_turn(session.session_id, InputEvent.choose(action.id))
            )
            assert result.dice is not None
            rolled += 1
            for request in ai.requests:
                turn = request[-1]["content"]
                assert request[0]["content"] in systems, (node.id, action.id)
                assert not any(ch.isdigit() for ch in turn), (node.id, action.id)
                assert "DC" not in turn and "[Ambient" not in turn, (node.id, action.id)
                assert not words(turn) & english, (node.id, action.id)
    assert rolled > 0
