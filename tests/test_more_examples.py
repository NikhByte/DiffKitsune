import io
import sys
from pathlib import Path

import pytest
from conftest import box
from test_server import LiveServer

from diffkitsune import Trace, cli, storage
from diffkitsune.diff import diff_session

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.fixture
def load(monkeypatch: pytest.MonkeyPatch):
    def loader(folder: str, module: str, *others: str):
        monkeypatch.syspath_prepend(str(EXAMPLES / folder))
        for name in (module, *others):
            sys.modules.pop(name, None)
        return __import__(module)

    return loader


@pytest.fixture
def server(tmp_path: Path):
    with LiveServer(tmp_path / "d.db") as live:
        live.db = tmp_path / "d.db"
        yield live


def run_cli(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def first_mutation(db: Path, session_id: str) -> dict:
    return diff_session(session_id, storage.read_session_events(db, session_id))


def test_etl_example_points_at_the_amount_parser(load, server) -> None:
    pipeline = load("etl", "pipeline", "normalise", "report")

    session_id = pipeline.main(Trace("etl", url=f"http://127.0.0.1:{server.port}", timeout=5))

    result = first_mutation(server.db, session_id)
    assert (result["step"], result["path"]) == ("normalised", "/rows")
    assert result["source_file"].endswith("normalise.py")
    code, output = run_cli("--db", str(server.db), "diff", session_id)
    [first] = box(output, "First mutation")
    assert first.split() == ["~", "/rows/0/amount", '"1,200.50"', "\u2192", "200.5", "(type", "changed)"]


def test_signup_example_points_at_the_defaults_layer(load, server) -> None:
    handler = load("signup", "handler", "middleware")

    session_id = handler.main(Trace("signup", url=f"http://127.0.0.1:{server.port}", timeout=5))

    result = first_mutation(server.db, session_id)
    assert (result["step"], result["path"], result["before"], result["after"]) == (
        "apply_defaults", "/locale", "fr-FR", "en-US")
    assert result["source_file"].endswith("middleware.py")
    (received, *_rest) = storage.read_session_events(server.db, session_id)
    assert received["payload"]["password"] == "[REDACTED]"


def test_batch_example_has_one_order_with_a_negative_total(load, server) -> None:
    orders = load("batch", "orders", "pricing")

    sessions = orders.main(f"http://127.0.0.1:{server.port}")

    assert len(sessions) == 40
    negative = [s for s in sessions
                if storage.read_session_events(server.db, s)[-1]["payload"]["total"] < 0]
    assert len(negative) == 1
    assert storage.read_session_events(server.db, negative[0])[0]["payload"]["id"] == "ord_002"
