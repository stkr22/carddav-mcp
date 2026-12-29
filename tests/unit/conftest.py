import os

import pytest


@pytest.fixture(autouse=True)
def no_settings_from_outside(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the settings of the machine. Whoever builds a ``Config`` would get them for every field left out."""
    for name in list(os.environ):
        if name.upper().startswith(("CARDDAV_", "MCP_")) or name.upper() == "ELICITATION":
            monkeypatch.delenv(name)
