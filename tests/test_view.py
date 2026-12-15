import hashlib
import html
import io
import json
import re
from pathlib import Path

import pytest

from diffkitsune import cli, storage
from diffkitsune.diff import diff_session


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"
GOLDEN_PATH = Path(__file__).parent / "fixtures" / "view_acceptance.html"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "diffkitsune.db"
    storage.init_db(path)
    for event in load_cases()["acceptance_session"]["events"]:
        storage.insert_event(path, event)
    return path


def add_session(db: Path, session_id: str, payloads: list, steps: list[str] | None = None,
                source_file: str = "app.py") -> None:
    for seq, payload in enumerate(payloads):
        storage.insert_event(db, {
            "session_id": session_id, "session_name": "demo", "seq": seq,
            "step": steps[seq] if steps else f"s{seq}", "source_file": source_file,
            "payload": payload,
        })


def view(db: Path, session_id: str, out: Path, *extra: str) -> tuple[int, str, str]:
    code, printed = run("--db", str(db), "view", session_id, "--out", str(out), *extra)
    page = out.read_text(encoding="utf-8") if out.exists() else ""
    return code, printed, page


def visible_text(page: str) -> str:
    body = page[page.index("<body"):]
    return html.unescape(re.sub(r"<[^>]+>", " ", body))


# Content


def test_view_writes_the_page_and_prints_its_path(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "page.html"

    code, printed, page = view(db, "sess_acceptance_001", out)

    assert code == 0
    assert printed.strip() == str(out)
    assert page.startswith("<!DOCTYPE html>")
    text = visible_text(page)
    assert "First mutation" in text
    assert "billing_failed" in text and "file_c.py" in text
    for path in ("/user/role", "/user/plan", "/user/discount"):
        assert path in text


def test_page_matches_the_golden_file(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "page.html"

    view(db, "sess_acceptance_001", out)

    assert out.read_text(encoding="utf-8") == GOLDEN_PATH.read_text(encoding="utf-8")


def test_default_path_is_in_the_current_directory(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    code, printed = run("--db", str(db), "view", "sess_acceptance_001")

    assert code == 0
    assert printed.strip() == "diffkitsune-sess_acceptance_001.html"
    assert (tmp_path / "diffkitsune-sess_acceptance_001.html").exists()


def test_first_mutation_agrees_with_the_diff_engine(db: Path, tmp_path: Path) -> None:
    add_session(db, "sess_many", [{"a": 1, "b": {"c": [1]}}, {"a": 1, "b": {"c": [1]}},
                                  {"a": 2, "z": None, "b": {"c": [2]}}, {"a": "2"}])
    result = diff_session("sess_many", storage.read_session_events(db, "sess_many"))

    _, _, page = view(db, "sess_many", tmp_path / "p.html")

    first = page[page.index('class="first"'):page.index("</section>", page.index('class="first"'))]
    assert f'data-path="{result["path"]}"' in first
    assert f'data-step="{result["step"]}"' in first
    assert f'data-seq="{result["from_seq"]}-{result["to_seq"]}"' in first


def test_each_changed_step_folds_its_full_payload(db: Path, tmp_path: Path) -> None:
    _, _, page = view(db, "sess_acceptance_001", tmp_path / "p.html")

    folded = re.findall(r"<details>.*?</details>", page, re.S)
    assert len(folded) == 1
    assert "[REDACTED]" in html.unescape(folded[0])
    assert '"role": null' in html.unescape(folded[0])


def test_gaps_and_truncation_are_shown(db: Path, tmp_path: Path) -> None:
    for seq, payload in [(0, {"a": 0, "b": 0}), (2, {"a": 1, "b": 1})]:
        storage.insert_event(db, {"session_id": "sess_gap", "session_name": "g", "seq": seq,
                                  "step": f"s{seq}", "source_file": None, "payload": payload})

    _, _, page = view(db, "sess_gap", tmp_path / "p.html", "--max", "1")

    text = visible_text(page)
    assert "no events between seq 0 and 2" in text
    assert "1 more difference not shown" in text


@pytest.mark.parametrize(
    ("payloads", "expected"),
    [([{"a": 1}], "needs at least two stored events"), ([{"a": 1}, {"a": 1}], "same payload")],
)
def test_sessions_without_changes_still_get_a_page(db: Path, tmp_path: Path, payloads, expected) -> None:
    add_session(db, "sess_quiet", payloads)

    code, _, page = view(db, "sess_quiet", tmp_path / "p.html")

    assert code == 0
    assert expected in visible_text(page)


# Safety


HOSTILE = '<script>alert("x")</script></html><img src=x onerror=alert(1)>'


def test_hostile_values_render_as_text(db: Path, tmp_path: Path) -> None:
    add_session(db, "sess_evil", [{"k": "ok", "q": 1}, {"k": HOSTILE, HOSTILE: "'\"&", "q": 1}],
                steps=["start", "<b>step</b>"], source_file='"><script>x</script>.py')

    _, _, page = view(db, "sess_evil", tmp_path / "p.html")

    assert "<script" not in page.lower()
    assert "<img" not in page.lower()
    assert "onerror=alert" not in page.replace("onerror=alert(1)&gt;", "")
    text = visible_text(page)
    assert json.dumps(HOSTILE) in text
    assert "<b>step</b>" in text
    assert '"><script>x</script>.py' in text


def test_page_loads_nothing_and_runs_nothing(db: Path, tmp_path: Path) -> None:
    _, _, page = view(db, "sess_acceptance_001", tmp_path / "p.html")

    assert ("<meta http-equiv=\"Content-Security-Policy\" "
            "content=\"default-src 'none'; style-src 'unsafe-inline'\">") in page
    assert "<script" not in page.lower()
    assert not re.search(r"(src|href)=", page)
    assert "http://" not in page and "https://" not in page


# Files and errors


def test_existing_file_is_kept_without_force(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "p.html"
    out.write_text("mine", encoding="utf-8")

    code, printed, page = view(db, "sess_acceptance_001", out)

    assert code == 1
    assert "exists" in printed and "--force" in printed
    assert page == "mine"


def test_force_overwrites(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "p.html"
    out.write_text("mine", encoding="utf-8")

    code, _, page = view(db, "sess_acceptance_001", out, "--force")

    assert code == 0
    assert page.startswith("<!DOCTYPE html>")


def test_unknown_session_writes_nothing(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "p.html"

    code, printed, _ = view(db, "sess_nope", out)

    assert code == 1
    assert printed.startswith("not_found")
    assert not out.exists()


def test_missing_database_is_never_created(tmp_path: Path) -> None:
    db = tmp_path / "missing.db"
    out = tmp_path / "p.html"

    code, printed, _ = view(db, "sess_any", out)

    assert code == 1
    assert printed.startswith("not_found")
    assert not db.exists() and not out.exists()


def test_view_never_changes_the_database(db: Path, tmp_path: Path) -> None:
    wal = db.with_name(db.name + "-wal")

    def digest() -> tuple[str, str]:
        wal_bytes = wal.read_bytes() if wal.exists() else b""
        return hashlib.sha256(db.read_bytes()).hexdigest(), hashlib.sha256(wal_bytes).hexdigest()

    before = digest()
    view(db, "sess_acceptance_001", tmp_path / "p.html")

    assert digest() == before
