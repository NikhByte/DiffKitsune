import sys
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import Trace, storage
from diffkitsune.diff import diff_session

EXAMPLE_DIR = Path(__file__).parents[1] / "examples" / "checkout"


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(EXAMPLE_DIR))
    for name in ("gateway", "auth", "billing"):
        sys.modules.pop(name, None)
    import gateway

    return gateway


def test_example_pipeline_finds_the_billing_mutation(tmp_path: Path, gateway) -> None:
    db = tmp_path / "diffkitsune.db"
    with LiveServer(db) as server:
        session_id = gateway.main(Trace("checkout", url=f"http://127.0.0.1:{server.port}", timeout=5))

    events = storage.read_session_events(db, session_id)
    result = diff_session(session_id, events)

    assert [e["seq"] for e in events] == [0, 1, 2]
    assert [Path(e["source_file"]).name for e in events] == ["gateway.py", "auth.py", "billing.py"]
    assert (result["from_seq"], result["to_seq"], result["step"]) == (1, 2, "billing_failed")
    assert Path(result["source_file"]).name == "billing.py"
    assert {(d["path"], d["kind"]) for d in result["differences"]} == {
        ("/user/discount", "added"),
        ("/user/plan", "removed"),
        ("/user/role", "type_changed"),
    }
    assert b"fake-example-secret" not in db.read_bytes()
    assert events[0]["payload"]["authorization"] == "[REDACTED]"
