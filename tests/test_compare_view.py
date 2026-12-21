import io
import re
from pathlib import Path

import pytest

from diffkitsune import cli, storage


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def store(db: Path, session_id: str, events: list[tuple[str, dict, str]], name: str = "checkout") -> None:
    storage.insert_events(db, [
        {"session_id": session_id, "session_name": name, "seq": seq, "step": step,
         "source_file": source, "payload": payload}
        for seq, (step, payload, source) in enumerate(events)
    ])


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    store(path, "good", [("received", {"role": "admin", "tags": ["a"]}, "gateway.py"),
                         ("billing", {"role": "admin", "paid": True}, "billing.py")])
    store(path, "bad", [("received", {"role": "admin", "tags": ["a"]}, "gateway.py"),
                        ("billing", {"role": None, "paid": False}, "billing.py"),
                        ("refund", {"role": None}, "billing.py")])
    return path


def page(db: Path, tmp_path: Path, *extra: str) -> str:
    target = tmp_path / "cmp.html"
    code, output = run("--db", str(db), "view", "good", "--against", "bad", "--out", str(target), *extra)
    assert (code, output) == (0, f"{target}\n")
    return target.read_text(encoding="utf-8")


def test_page_names_the_first_divergence_like_compare(db: Path, tmp_path: Path) -> None:
    html = page(db, tmp_path)
    first = re.search(r'<section class="first"[^>]*>', html).group(0)
    assert 'data-step="billing"' in first and 'data-path="/paid"' in first
    _, text = run("--db", str(db), "compare", "good", "bad")
    assert "billing" in [line for line in text.splitlines() if "First divergence" in line][0]
    assert "<title>checkout: A vs B · DiffKitsune</title>" in html
    assert "2 steps paired · 1 differs · 1 only in B" in html
    assert "only in B: seq 2 refund" in html
    assert "A seq 1 · B seq 1" in html
    assert "Payload in A at seq 1" in html and "Payload in B at seq 1" in html


def test_page_is_safe(db: Path, tmp_path: Path) -> None:
    store(db, "evil", [("received", {"role": "admin", "tags": ["a"]}, "gateway.py"),
                       ("billing", {"role": "</pre><script>alert(1)</script>"}, '"><b>x.py')],
          name="<img src=x>")
    target = tmp_path / "evil.html"
    assert run("--db", str(db), "view", "good", "--against", "evil", "--out", str(target))[0] == 0
    html = target.read_text(encoding="utf-8")
    assert "<script" not in html.lower() and "<img" not in html and '"><b>' not in html
    assert "default-src 'none'" in html
    assert "http://" not in html and "https://" not in html


def test_same_runs(db: Path, tmp_path: Path) -> None:
    target = tmp_path / "same.html"
    assert run("--db", str(db), "view", "good", "--against", "good", "--out", str(target))[0] == 0
    html = target.read_text(encoding="utf-8")
    assert "same: every paired step has the same payload" in html
    assert 'class="first"' not in html


def test_path_filter_and_max(db: Path, tmp_path: Path) -> None:
    html = page(db, tmp_path, "--path", "/role")
    assert 'data-path="/role"' in html and "only /role" in html
    html = page(db, tmp_path, "--force", "--max", "1")
    assert "truncated: 1 more difference not shown" in html


def test_default_name_and_unknown_session(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert run("--db", str(db), "view", "good", "--against", "bad") == (0, "diffkitsune-good-vs-bad.html\n")
    missing = run("--db", str(db), "view", "good", "--against", "nope")
    assert missing == (1, "not_found: no session with id nope\n")
    assert not Path("diffkitsune-good-vs-nope.html").exists()
