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


def unboxed(output: str) -> list[str]:
    """The text inside the boxes of a `diffkitsune diff` report, borders removed."""
    return [line[2:-2].rstrip() if line[:1] in ("\u2502", "|") else line for line in output.splitlines()]


def box(output: str, title: str) -> list[str]:
    """The text inside the one box whose title contains `title`."""
    lines = output.splitlines()
    [start] = [index for index, line in enumerate(lines) if line[:1] in ("\u256d", "+") and title in line]
    end = next(index for index in range(start + 1, len(lines)) if lines[index][:1] in ("\u2570", "+"))
    return unboxed("\n".join(lines[start + 1:end]))
