"""Edge cases and performance budgets for the 1.0 release."""

import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_server import LiveServer

import diffkitsune
from diffkitsune import Trace, cli, storage
from diffkitsune.diff import diff_session


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "diffkitsune.db"


@pytest.fixture
def corrupt_db(tmp_path: Path) -> Path:
    path = tmp_path / "corrupt.db"
    path.write_bytes(b"this is not a database " * 40)
    return path


# Unicode and awkward keys, end to end


def test_unicode_and_pointer_characters_survive_capture_diff_and_view(db: Path, tmp_path: Path) -> None:
    with LiveServer(db) as server:
        trace = Trace("ünïcode ✓", url=f"http://127.0.0.1:{server.port}", timeout=5)
        trace.capture("début", {"名前": "アリス", "a/b": 1, "m~n": "x", "emoji": "🦊"})
        trace.capture("fin", {"名前": "ボブ", "a/b": 2, "m~n": "x", "emoji": "🦊"})

    result = diff_session(trace.session_id, storage.read_session_events(db, trace.session_id))
    assert {d["path"] for d in result["differences"]} == {"/名前", "/a~1b"}

    code, output = run("--db", str(db), "diff", trace.session_id)
    assert code == 0 and '"アリス" → "ボブ"' in output and "/a~1b" in output

    page = tmp_path / "u.html"
    assert run("--db", str(db), "view", trace.session_id, "--out", str(page))[0] == 0
    text = page.read_text(encoding="utf-8")
    assert "アリス" in text and "ünïcode ✓" in text and "🦊" in text


# Concurrency


def test_eight_threads_capturing_at_once_lose_no_events(db: Path) -> None:
    with LiveServer(db) as server:
        url = f"http://127.0.0.1:{server.port}"
        shared = Trace("shared", url=url, timeout=5)
        own = [Trace(f"own{i}", url=url, timeout=5) for i in range(8)]
        results: list[dict] = []
        lock = threading.Lock()

        def work(index: int) -> None:
            for n in range(25):
                for trace in (shared, own[index]):
                    result = trace.capture("step", {"thread": index, "n": n})
                    with lock:
                        results.append(result)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert {r["status"] for r in results} == {"stored"}
    assert [e["seq"] for e in storage.read_session_events(db, shared.session_id)] == list(range(200))
    for trace in own:
        assert len(storage.read_session_events(db, trace.session_id)) == 25


# Broken databases


@pytest.mark.parametrize("command", [["sessions"], ["diff", "sess_x"], ["view", "sess_x"]])
def test_corrupt_database_gives_a_clear_error(
    corrupt_db: Path, tmp_path: Path, command, capsys, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)

    code, _ = run("--db", str(corrupt_db), *command)

    assert code == 1
    assert capsys.readouterr().err.strip() == "error: could not read the database: DatabaseError"
    assert not list(tmp_path.glob("*.html"))


def test_up_on_a_corrupt_database_exits_with_a_clear_error(corrupt_db: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import sys; from diffkitsune.cli import main; sys.exit(main())",
         "--db", str(corrupt_db), "up", "--port", "1"],
        capture_output=True, text=True, timeout=30,
    )

    assert completed.returncode == 1
    assert completed.stderr.strip() == "error: could not open the database: DatabaseError"
    assert "Traceback" not in completed.stderr


def test_version_flag_prints_the_package_version() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import sys; from diffkitsune.cli import main; sys.exit(main())", "--version"],
        capture_output=True, text=True, timeout=30,
    )

    assert completed.returncode == 0
    assert completed.stdout.strip() == f"diffkitsune {diffkitsune.__version__}"


# Performance budgets (1,000 events of about 10 KB)


def under_coverage() -> bool:
    """True when coverage is measuring this run, by either of its two methods:
    a trace function, or sys.monitoring (its default on Python 3.14)."""
    if sys.gettrace() is not None:
        return True
    monitoring = getattr(sys, "monitoring", None)
    return monitoring is not None and monitoring.get_tool(monitoring.COVERAGE_ID) is not None


def test_performance_budgets(db: Path, tmp_path: Path) -> None:
    payload = {"items": [{"sku": f"sku_{i}", "qty": i, "note": "x" * 60} for i in range(100)],
               "user": {"id": 1, "role": "admin", "n": 0}}
    assert 9_000 < len(json.dumps(payload)) < 11_000

    with LiveServer(db) as server:
        trace = Trace("perf", url=f"http://127.0.0.1:{server.port}", timeout=5)
        started = time.monotonic()
        for n in range(1000):
            payload["user"]["n"] = n
            assert trace.capture("step", payload)["status"] == "stored"
        per_event = (time.monotonic() - started) / 1000

    direct = Trace("perf", timeout=5)
    started = time.monotonic()
    for n in range(1000):
        payload["user"]["n"] = n
        assert direct.capture("step", payload)["status"] == "stored"
    per_event = max(per_event, (time.monotonic() - started) / 1000)

    started = time.monotonic()
    code, _ = run("--db", str(db), "diff", trace.session_id)
    diff_seconds = time.monotonic() - started

    started = time.monotonic()
    view_code, _ = run("--db", str(db), "view", trace.session_id, "--out", str(tmp_path / "p.html"))
    view_seconds = time.monotonic() - started

    assert code == view_code == 0
    # Coverage slows Python down severalfold; keep the budgets meaningful under it.
    slack = 4 if under_coverage() else 1
    per_event, diff_seconds, view_seconds = (
        per_event / slack, diff_seconds / slack, view_seconds / slack
    )
    assert per_event < 0.010, f"capture took {per_event * 1000:.1f} ms per event"
    assert diff_seconds < 2.0, f"diff took {diff_seconds:.2f} s"
    assert view_seconds < 2.0, f"view took {view_seconds:.2f} s"


def test_performance_budgets_for_compare_export_and_import(tmp_path: Path) -> None:
    db = tmp_path / "runs.db"
    storage.init_db(db)
    payload = {"items": [{"sku": f"sku_{i}", "qty": i, "note": "x" * 60} for i in range(100)],
               "user": {"id": 1, "role": "admin", "n": 0}}
    for session_id, flip in (("run_a", None), ("run_b", 700)):
        storage.insert_events(db, [
            {"session_id": session_id, "session_name": "perf", "seq": n, "step": f"step{n % 10}",
             "source_file": "app.py",
             "payload": {**payload, "user": {"id": 1, "n": n, "role": "admin" if n != flip else None}}}
            for n in range(1000)
        ])

    def timed(*argv: str) -> float:
        started = time.monotonic()
        code, _ = run(*argv)
        assert code == 0, argv
        return time.monotonic() - started

    exported = tmp_path / "a.json"
    seconds = {
        "compare": timed("--db", str(db), "compare", "run_a", "run_b"),
        "view --against": timed("--db", str(db), "view", "run_a", "--against", "run_b",
                                "--out", str(tmp_path / "c.html")),
        "export": timed("--db", str(db), "export", "run_a", "--out", str(exported)),
        "import": timed("--db", str(tmp_path / "other.db"), "import", str(exported)),
    }
    slack = 4 if under_coverage() else 1
    for name, value in seconds.items():
        assert value / slack < 2.0, f"{name} took {value:.2f} s"
