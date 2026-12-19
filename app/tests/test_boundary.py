"""The boundary between engine and game: no game's id, role or ability names in ``app/galdr``.

A game is data. The engine code under ``app/galdr`` names no game and no
character, so that a new game needs no engine change. The one exception is
the legacy composer, ``galdr/regi/legacy_calloused.py``, which holds the
original prompt of the one migrated game that still uses it, frozen until
that game moves to the composer; other modules may name it by its module
name. Format 1 state code still has the counter ``lo_trust``, which declared
state replaces; that is a field name, not a role name, and is not matched.

The names come from the games themselves: every package's game id, folder
name and cast names other than the narrator's, every format 1 scenario's id
and speaking characters, and evening 1 of Fröväktarna when
``GALDR_EXTRA_PACKAGES`` points at it. Two names no file declares are added:
the role Lo, a character of CALLOUSED who never speaks with her own voice,
and Fröväktarna, the game evening 1 belongs to.

Nor does the engine name an ability: the abilities are the rulesets', so
every ability every package in ``packages/rulesets`` declares is matched
as a whole word in any case. A word that only contains one, such as
``signal_strength``, is not.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from galdr.pkg.loader import load_yaml_file

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
ENGINE = APP / "galdr"
LEGACY_COMPOSER = ENGINE / "regi" / "legacy_calloused.py"
LEGACY_MODULE = "legacy_calloused"
PACKAGE_ROOTS = (ROOT / "packages" / "games", APP / "tests" / "fixtures" / "packages")
RULESET_ROOT = ROOT / "packages" / "rulesets"
UNDECLARED_ROLES = ("Lo",)
UNDECLARED_GAMES = ("frovaktarna", "fröväktarna")


def _names() -> tuple[set[str], set[str]]:
    """Game ids and role names, from every game the repository can see."""
    games = set(UNDECLARED_GAMES)
    roles = set(UNDECLARED_ROLES)
    for root in PACKAGE_ROOTS:
        for game_file in root.glob("*/game.yaml"):
            games.add(game_file.parent.name)
            games.add(str(load_yaml_file(game_file, "game.yaml").data["id"]))
            cast_file = game_file.parent / "cast.yaml"
            cast = load_yaml_file(cast_file, "cast.yaml").data
            roles |= {
                member["name"] for key, member in cast.items()
                if key not in ("schema", "narrator")
            }
    scenarios = list((APP / "scenarios").glob("*.json"))
    for folder in os.environ.get("GALDR_EXTRA_PACKAGES", "").split(os.pathsep):
        if folder.strip():
            scenarios += list(Path(folder).glob("*.json"))
    for path in scenarios:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "nodes" not in data:
            continue
        games.add(data["id"])
        narrator = data.get("default_voice", {}).get("character_name", "Narrator")
        roles |= {
            node["voice"]["character_name"] for node in data["nodes"].values()
            if "voice" in node and node["voice"].get("character_name", narrator) != narrator
        }
    return games, roles


def _hits(text: str, games: set[str], roles: set[str]) -> list[str]:
    text = text.replace(LEGACY_MODULE, "")
    found = [
        game for game in games
        if re.search(rf"(?<![a-z0-9]){re.escape(game)}(?![a-z0-9_])", text, re.IGNORECASE)
    ]
    found += [role for role in roles if re.search(rf"\b{re.escape(role)}\b", text)]
    return sorted(found)


def test_the_names_come_from_the_games():
    games, roles = _names()
    assert {"calloused", "calloused_prologue", "fixture_ship", "lighthouse_en"} <= games
    assert {"Märta Lind", "Edith Moor", "Lo"} <= roles


def test_no_game_id_or_role_name_in_the_engine_outside_the_legacy_composer():
    games, roles = _names()
    offenders = {
        path.relative_to(APP).as_posix(): hits
        for path in sorted(ENGINE.rglob("*.py"))
        if path != LEGACY_COMPOSER
        and (hits := _hits(path.read_text(encoding="utf-8"), games, roles))
    }
    assert offenders == {}


def _abilities() -> set[str]:
    """Every ability any ruleset package declares."""
    return {
        str(name)
        for path in RULESET_ROOT.glob("*/abilities.yaml")
        for name in load_yaml_file(path, "abilities.yaml").data["abilities"]
    }


def _ability_hits(text: str, abilities: set[str]) -> list[str]:
    return sorted(a for a in abilities if re.search(rf"\b{re.escape(a)}\b", text, re.IGNORECASE))


def test_no_ability_name_in_the_engine():
    abilities = _abilities()
    assert {"strength", "wisdom", "charisma"} <= abilities
    offenders = {
        path.relative_to(APP).as_posix(): hits
        for path in sorted(ENGINE.rglob("*.py"))
        if (hits := _ability_hits(path.read_text(encoding="utf-8"), abilities))
    }
    assert offenders == {}


def test_the_boundary_test_finds_an_ability():
    abilities = _abilities()
    assert _ability_hits("# roll Wisdom here", abilities) == ["wisdom"]
    assert _ability_hits("signal_strength = 3", abilities) == []


def test_the_boundary_test_finds_a_name():
    games, roles = _names()
    assert _hits("# kept for CALLOUSED", games, roles) == ["calloused"]
    assert _hits('name = "Märta Lind"', games, roles) == ["Märta Lind"]
    assert _hits("Lo has left", games, roles) == ["Lo"]
    assert _hits("from galdr.regi.legacy_calloused import x; lo_trust = 3", games, roles) == []
