from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def private_database(tmp_path: Path, monkeypatch) -> Path:
    """A Trace without a url saves to DIFFKITSUNE_DB, so no test may leave it
    pointing at the developer's own database."""
    path = tmp_path / "default-home" / "default.db"
    monkeypatch.setenv("DIFFKITSUNE_DB", str(path))
    monkeypatch.delenv("DIFFKITSUNE_REDACT_KEYS", raising=False)
    monkeypatch.delenv("DIFFKITSUNE_DISABLED", raising=False)
    return path
