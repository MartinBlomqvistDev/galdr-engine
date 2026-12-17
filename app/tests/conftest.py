"""Keep the tests off the machine's own settings: no app/.env and no keys from the environment."""

from __future__ import annotations

import pytest

from galdr import config

# Every test reads the environment alone unless it names a file, so the
# results never depend on, and never read, the keys in a private app/.env.
config.ENV_FILE = None


@pytest.fixture(autouse=True)
def _no_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every setting and retired key from the environment for one test."""
    for name in (*(field.upper() for field in config.Settings.model_fields), *config.RETIRED_KEYS):
        monkeypatch.delenv(name, raising=False)
