import io
import json
from pathlib import Path

import pytest

from diffkitsune import cli, mcp_server, storage


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    payloads = [
        {"user": {"role": "admin", "a/b": [10, 20]}, "total": 100},
        {"user": {"role": None, "a/b": [10, 20]}, "total": 90, "note": "ünï"},
    ]
    for session_id in ("run_a", "run_b"):
        storage.insert_events(
            path,
            [
                {
                    "session_id": session_id,
                    "session_name": "checkout",
                    "seq": seq,
                    "step": step,
                    "source_file": "app.py" if seq == 0 else None,
                    "payload": payload,
                }
                for seq, (step, payload) in enumerate(zip(["received", "priced"], payloads, strict=True))
            ],
        )
    storage.insert_events(
        path,
        [
            {
                "session_id": "run_b",
                "session_name": "checkout",
                "seq": 2,
                "step": "extra",
                "source_file": "app.py",
                "payload": {},
            }
        ],
    )
    return path


def test_show_lists_the_steps(db: Path) -> None:
    code, output = run("--db", str(db), "show", "run_a")
    assert code == 0
    lines = output.splitlines()
    assert lines[0] == "checkout  run_a"
    assert lines[1].split() == ["SEQ", "STEP", "CREATED", "(UTC)", "FILE"]
    assert lines[2].split()[0:2] == ["0", "received"] and lines[2].endswith("app.py")
    assert lines[3].endswith("(unknown file)")


def test_show_prints_one_payload(db: Path) -> None:
    code, output = run("--db", str(db), "show", "run_a", "1")
    assert code == 0
    header, body = output.split("\n", 1)
    assert header.startswith("checkout  run_a  seq 1") and "priced" in header
    assert json.loads(body) == {"user": {"role": None, "a/b": [10, 20]}, "total": 90, "note": "ünï"}


@pytest.mark.parametrize(
    ("pointer", "value"),
    [("/total", 90), ("/user/role", None), ("/user/a~1b/1", 20), ("", None)],
)
def test_show_path(db: Path, pointer: str, value) -> None:
    code, output = run("--db", str(db), "show", "run_a", "1", "--path", pointer)
    assert code == 0
    body = json.loads(output.split("\n", 1)[1])
    assert body == (
        value if pointer else json.loads(run("--db", str(db), "show", "run_a", "1")[1].split("\n", 1)[1])
    )


@pytest.mark.parametrize("pointer", ["/missing", "/user/a~1b/2", "/user/a~1b/01", "/total/x", "/user/a~1b/-"])
def test_show_path_not_found(db: Path, pointer: str) -> None:
    assert run("--db", str(db), "show", "run_a", "1", "--path", pointer) == (
        1,
        f"not_found: seq 1 has nothing at {pointer}\n",
    )


def test_show_errors(db: Path, tmp_path: Path) -> None:
    assert run("--db", str(db), "show", "nope") == (1, "not_found: no session with id nope\n")
    assert run("--db", str(db), "show", "run_a", "7") == (1, "not_found: session run_a has no seq 7\n")
    assert run("--db", str(db), "show", "run_a", "--path", "/total") == (1, "error: --path needs a SEQ\n")
    assert run("--db", str(tmp_path / "missing.db"), "show", "s")[0] == 1
    assert not (tmp_path / "missing.db").exists()
    for bad in (["run_a", "-1"], ["run_a", "x"], ["run_a", "0", "--path", "total"]):
        with pytest.raises(SystemExit) as raised:
            cli.main(["--db", str(db), "show", *bad])
        assert raised.value.code == 2


def test_diff_json_matches_the_mcp_result(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "run_a", "--json")
    assert code == 0
    result = json.loads(output)
    assert result == mcp_server.diff_session_tool(db, "run_a")
    assert (result["status"], result["path"], result["step"]) == ("changed", "/total", "priced")


def test_compare_json_matches_the_mcp_result(db: Path) -> None:
    code, output = run("--db", str(db), "compare", "run_a", "run_b", "--json")
    assert code == 0
    result = json.loads(output)
    assert result == mcp_server.compare_sessions_tool(db, "run_a", "run_b")
    assert result["status"] == "same" and result["only_in_b"] == [{"seq": 2, "step": "extra"}]


def test_json_not_found(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "nope", "--json")
    assert (code, json.loads(output)) == (1, {"status": "not_found", "session_id": "nope"})
    code, output = run("--db", str(db), "compare", "run_a", "nope", "--json")
    assert (code, json.loads(output)) == (1, {"status": "not_found", "missing": ["nope"]})
