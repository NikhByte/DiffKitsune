import io
import json
from contextlib import closing
from pathlib import Path

import pytest

from diffkitsune import cli, storage, transfer

AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def event(seq: int, payload: dict, session_id: str = "sess_a", name: str = "checkout") -> dict:
    return {"session_id": session_id, "session_name": name, "seq": seq, "step": f"step{seq}",
            "source_file": "app.py", "payload": payload}


@pytest.fixture
def source(tmp_path: Path) -> Path:
    db = tmp_path / "source.db"
    storage.init_db(db)
    storage.insert_events(db, [event(0, {"total": 100, "password": "hunter2"}),
                               {**event(1, {"total": 50}), "source_line": 12},
                               event(2, {"total": 50, "note": "ünïcode"})])
    return db


def export_to(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / "out.json"
    code, output = run("--db", str(source), "export", "sess_a", "--out", str(target))
    assert code == 0
    assert output == f"{target}  (3 events)\n"
    return target


def test_export_document(source: Path, tmp_path: Path) -> None:
    document = json.loads(export_to(source, tmp_path).read_text(encoding="utf-8"))
    assert document["format"] == "diffkitsune-session"
    assert document["format_version"] == 2
    assert document["exported_by"].startswith("diffkitsune ")
    assert (document["session_id"], document["session_name"]) == ("sess_a", "checkout")
    assert [e["seq"] for e in document["events"]] == [0, 1, 2]
    first = document["events"][0]
    assert set(first) == {"seq", "step", "session_name", "source_file", "source_line", "created_at_utc",
                          "payload"}
    assert [e["source_line"] for e in document["events"]] == [None, 12, None]
    assert first["payload"] == {"password": "[REDACTED]", "total": 100}
    assert "hunter2" not in json.dumps(document)
    assert document["events"][2]["payload"]["note"] == "ünïcode"


def test_round_trip_keeps_events_and_times(source: Path, tmp_path: Path) -> None:
    exported = export_to(source, tmp_path)
    target = tmp_path / "target.db"
    code, output = run("--db", str(target), "import", str(exported))
    assert code == 0
    assert output == "Imported 3 events into sess_a. See it with: diffkitsune diff sess_a\n"
    assert storage.read_session_events(target, "sess_a") == storage.read_session_events(source, "sess_a")
    assert run("--db", str(target), "diff", "sess_a")[1] == run("--db", str(source), "diff", "sess_a")[1]


def test_import_again_is_a_no_op(source: Path, tmp_path: Path) -> None:
    exported = export_to(source, tmp_path)
    assert run("--db", str(source), "import", str(exported)) == (
        0, "Session sess_a is already here; nothing new to import.\n")


def test_conflict_imports_nothing_and_as_renames(source: Path, tmp_path: Path) -> None:
    exported = export_to(source, tmp_path)
    document = json.loads(exported.read_text(encoding="utf-8"))
    document["events"][2]["payload"]["total"] = 999
    document["events"].append({**document["events"][2], "seq": 3})
    exported.write_text(json.dumps(document), encoding="utf-8")

    code, output = run("--db", str(source), "import", str(exported))
    assert code == 1
    assert output.startswith("conflict: session sess_a already has a different event at seq 2;")
    assert "nothing imported" in output
    assert len(storage.read_session_events(source, "sess_a")) == 3

    code, output = run("--db", str(source), "import", str(exported), "--as", "sess_b")
    assert code == 0
    assert "Imported 4 events into sess_b." in output
    assert storage.read_session_events(source, "sess_b")[2]["payload"]["total"] == 999


def test_partial_overlap_stores_only_the_new_events(source: Path, tmp_path: Path) -> None:
    exported = export_to(source, tmp_path)
    with closing(storage.connect(source)) as connection:
        connection.execute("DELETE FROM events WHERE seq = 2")
    code, output = run("--db", str(source), "import", str(exported))
    assert (code, output.split(" into")[0]) == (0, "Imported 1 event")


def test_import_scrubs_again(tmp_path: Path, monkeypatch) -> None:
    document = {"format": "diffkitsune-session", "format_version": 1, "session_id": "sess_x",
                "events": [{"seq": 0, "step": "s", "session_name": "n", "source_file": None,
                            "created_at_utc": "2026-01-02T03:04:05.006Z",
                            "payload": {"token": "abc", "key": AWS_KEY, "customer_ref": "c-77"}}]}
    path = tmp_path / "in.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    db = tmp_path / "d.db"
    monkeypatch.setenv("DIFFKITSUNE_REDACT_KEYS", "customer_ref")
    assert run("--db", str(db), "import", str(path))[0] == 0
    [stored] = storage.read_session_events(db, "sess_x")
    assert stored["payload"] == {"token": "[REDACTED]", "key": "[REDACTED]", "customer_ref": "[REDACTED]"}
    assert stored["created_at_utc"] == "2026-01-02T03:04:05.006Z"


def test_export_to_stdout_and_import_from_stdin(source: Path, tmp_path: Path, monkeypatch) -> None:
    code, text = run("--db", str(source), "export", "sess_a", "--out", "-")
    assert code == 0
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode("utf-8"))))
    assert run("--db", str(tmp_path / "t.db"), "import", "-")[0] == 0


def test_export_default_name_and_force(source: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert run("--db", str(source), "export", "sess_a")[0] == 0
    assert Path("diffkitsune-sess_a.json").exists()
    code, output = run("--db", str(source), "export", "sess_a")
    assert (code, output) == (1, "error: diffkitsune-sess_a.json exists; use --force to overwrite it\n")
    assert run("--db", str(source), "export", "sess_a", "--force")[0] == 0


def test_export_unknown_session(source: Path, tmp_path: Path) -> None:
    assert run("--db", str(source), "export", "nope") == (1, "not_found: no session with id nope\n")
    assert run("--db", str(tmp_path / "missing.db"), "export", "nope")[0] == 1


def test_export_unwritable(source: Path, tmp_path: Path, capsys) -> None:
    assert run("--db", str(source), "export", "sess_a", "--out", str(tmp_path / "no" / "x.json"))[0] == 1
    assert "could not write" in capsys.readouterr().err


def test_import_unreadable_file(tmp_path: Path, capsys) -> None:
    assert run("--db", str(tmp_path / "d.db"), "import", str(tmp_path / "missing.json"))[0] == 1
    assert "could not read" in capsys.readouterr().err


GOOD_EVENT = {"seq": 0, "step": "s", "session_name": "n", "source_file": None,
              "created_at_utc": "2026-01-02T03:04:05.006Z", "payload": {}}


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "not a DiffKitsune session export"),
        ({"format": "other"}, "not a DiffKitsune session export"),
        ({"format": "diffkitsune-session", "format_version": 3}, "unsupported format_version"),
        ({"format": "diffkitsune-session", "format_version": True}, "unsupported format_version"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [{**GOOD_EVENT, "source_line": 3}]}, "event 0: must be an object"),
        ({"format": "diffkitsune-session", "format_version": 2, "session_id": "s",
          "events": [{**GOOD_EVENT, "source_line": 0}]}, "event 0: source_line must be a whole number"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s", "events": []},
         "events must be a non-empty list"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s", "events": [[]]},
         "event 0: must be an object"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [{**GOOD_EVENT, "extra": 1}]}, "event 0: must be an object"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "",
          "events": [GOOD_EVENT]}, "event 0: session_id must be 1 to 128 characters"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [{**GOOD_EVENT, "payload": []}]}, "event 0: payload must be a JSON object"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [{**GOOD_EVENT, "created_at_utc": "yesterday"}]}, "event 0: created_at_utc"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [GOOD_EVENT, GOOD_EVENT]}, "event 1: seq 0 appears twice"),
        ({"format": "diffkitsune-session", "format_version": 1, "session_id": "s",
          "events": [{**GOOD_EVENT, "payload": {"blob": "x" * 300_000}}]}, "event 0: larger than"),
    ],
)
def test_bad_documents_import_nothing(tmp_path: Path, document, message: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    db = tmp_path / "d.db"
    code, output = run("--db", str(db), "import", str(path))
    assert code == 1
    assert message in output
    assert output.rstrip().endswith("nothing imported")
    assert not db.exists() or storage.list_sessions(db) == []


def test_invalid_json_file(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    code, output = run("--db", str(tmp_path / "d.db"), "import", str(path))
    assert (code, output) == (1, f"error: {path}: request body contains a duplicate key\n")


def test_as_must_be_a_valid_id(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--db", str(tmp_path / "d.db"), "import", "x.json", "--as", "s" * 129])
    assert raised.value.code == 2


def test_insert_events_stop_on_conflict_rolls_back(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    storage.insert_event(db, event(1, {"a": 1}))
    results = storage.insert_events(db, [event(0, {"a": 0}), event(1, {"a": 2})], stop_on_conflict=True)
    assert [r["status"] for r in results] == ["stored", "conflict"]
    assert [e["seq"] for e in storage.read_session_events(db, "sess_a")] == [1]


def test_export_session_uses_the_first_name() -> None:
    events = [{**event(0, {}, name="first"), "source_line": None, "created_at_utc": "t"},
              {**event(1, {}, name="second"), "source_line": None, "created_at_utc": "t"}]
    document = transfer.export_session(events)
    assert document["session_name"] == "first"
    assert [e["session_name"] for e in document["events"]] == ["first", "second"]


def test_export_layout_is_one_event_per_line(source: Path, tmp_path: Path) -> None:
    lines = export_to(source, tmp_path).read_text(encoding="utf-8").splitlines()
    assert lines[0] == "{" and lines[-1] == "}"
    assert lines[1] == '  "format": "diffkitsune-session",'
    events = [line for line in lines if line.startswith('    {"seq": ')]
    assert len(events) == 3
