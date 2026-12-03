"""Global test isolation.

The suite must not depend on a developer's .env: scripts/config.py calls load_dotenv() at
import time and declares env_file=".env" on AppConfig, so real credentials would reach tests,
and get_config() is lru_cached, so the first caller would poison the rest. The fixture is
autouse: isolation you have to remember to opt into is isolation that will be forgotten.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def isolate_env_from_dotenv(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Stop a developer's real .env from reaching AppConfig."""
    from scripts.config import AppConfig, get_config

    # Disable pydantic-settings' own .env read.
    monkeypatch.setitem(AppConfig.model_config, "env_file", None)

    # load_dotenv() already pushed values into os.environ at import time;
    # remove every key AppConfig would read.
    for field_name in AppConfig.model_fields:
        monkeypatch.delenv(field_name.upper(), raising=False)

    get_config.cache_clear()
    yield
    get_config.cache_clear()
