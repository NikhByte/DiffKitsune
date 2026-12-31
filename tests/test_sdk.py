import copy
import dataclasses
import datetime
import decimal
import enum
import json
import os
import pathlib
import socket
import threading
import time
import typing
import uuid
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import Trace, storage

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "diffkitsune.db"


@pytest.fixture
def server(db: Path):
    with LiveServer(db) as live:
        yield live


def trace_for(server: LiveServer, name: str = "checkout", **kwargs) -> Trace:
    # A generous timeout: on a slow CI runner the default 0.25 s can expire and
    # a capture the test expects to be stored comes back unavailable.
    kwargs.setdefault("timeout", 5)
    return Trace(name, url=f"http://127.0.0.1:{server.port}", **kwargs)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# Session and sequence


def test_new_trace_has_random_session_id_and_starts_at_seq_0(server: LiveServer) -> None:
    first = trace_for(server)
    second = trace_for(server)

    result = first.capture("start", {"a": 1})

    assert first.session_id != second.session_id
    assert first.session_id.startswith("sess_")
    assert result == {"status": "stored", "session_id": first.session_id, "seq": 0}


def test_each_capture_takes_the_next_seq(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    seqs = [trace.capture(f"step_{i}", {"i": i})["seq"] for i in range(3)]

    assert seqs == [0, 1, 2]
    events = storage.read_session_events(db, trace.session_id)
    assert [e["step"] for e in events] == ["step_0", "step_1", "step_2"]
    assert {e["session_name"] for e in events} == {"checkout"}


def test_concurrent_captures_get_unique_seqs(server: LiveServer, db: Path) -> None:
    trace = trace_for(server, timeout=5)
    results: list[dict] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        result = trace.capture("parallel", {"n": n})
        with lock:
            results.append(result)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(r["seq"] for r in results) == list(range(8))
    assert all(r["status"] == "stored" for r in results)
    assert len(storage.read_session_events(db, trace.session_id)) == 8


# Source file


def test_source_file_defaults_to_the_calling_file(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    trace.capture("start", {})

    (event,) = storage.read_session_events(db, trace.session_id)
    assert os.path.abspath(event["source_file"]) == os.path.abspath(__file__)


def test_explicit_source_file_wins(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    trace.capture("start", {}, source_file="billing.py")

    (event,) = storage.read_session_events(db, trace.session_id)
    assert event["source_file"] == "billing.py"


# Outcomes


def test_server_outcomes_come_back_as_statuses(server: LiveServer) -> None:
    trace = trace_for(server)
    trace.capture("start", {"a": 1}, source_file="a.py")

    # Replay the same seq with the same and with different content.
    replay = Trace(trace.name, url=f"http://127.0.0.1:{server.port}", timeout=5)
    replay.session_id = trace.session_id

    assert replay.capture("start", {"a": 1}, source_file="a.py")["status"] == "duplicate"
    replay._next_seq = 0
    assert replay.capture("start", {"a": 2}, source_file="a.py")["status"] == "conflict"


def test_server_rejection_is_returned_not_raised(server: LiveServer) -> None:
    trace = trace_for(server)

    result = trace.capture("s" * 101, {})

    assert result["status"] == "rejected"
    assert result["error"] == "invalid_step"
    assert result["seq"] == 0


@pytest.mark.parametrize("payload", [[1, 2], "text", None, 3])
def test_non_object_payload_is_rejected_locally_without_using_a_seq(
    server: LiveServer, db: Path, payload
) -> None:
    trace = trace_for(server)

    result = trace.capture("bad", payload)

    assert (result["status"], result["error"], result["seq"]) == ("rejected", "invalid_payload", None)
    assert trace.capture("good", {})["seq"] == 0


@pytest.mark.parametrize(
    "payload",
    [{"when": object()}, {"x": float("nan")}, {1: "a", "1": "b"}, {"n": {None: 1, "null": 2}},
     {True: 1, "true": 2}],
)
def test_unserializable_payload_is_rejected_locally(server: LiveServer, payload) -> None:
    trace = trace_for(server)

    result = trace.capture("bad", payload)

    assert (result["status"], result["error"]) == ("rejected", "invalid_payload")
    assert trace.capture("good", {})["seq"] == 0



def test_non_string_keys_are_stored_as_their_json_names(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    assert trace.capture("keys", {7: "a", 2.5: "b", True: "c", None: "d"})["status"] == "stored"

    (event,) = storage.read_session_events(db, trace.session_id)
    assert event["payload"] == {"7": "a", "2.5": "b", "true": "c", "null": "d"}

def test_payload_is_never_modified(server: LiveServer, db: Path) -> None:
    payload = load_cases()["acceptance_session"]["events"][0]["payload"]
    original = copy.deepcopy(payload)
    trace = trace_for(server)

    trace.capture("start", payload)

    assert payload == original
    (event,) = storage.read_session_events(db, trace.session_id)
    assert event["payload"]["credentials"]["password"] == "[REDACTED]"


# Payload conversion


@dataclasses.dataclass
class Address:
    city: str
    tags: frozenset


@dataclasses.dataclass
class Order:
    order_id: uuid.UUID
    total: decimal.Decimal
    placed: datetime.datetime
    address: Address


class Point(typing.NamedTuple):
    x: int
    y: int


class Colour(enum.Enum):
    RED = "red"
    DARK = ("dark", 2)


class Level(enum.IntEnum):
    HIGH = 3


class FakeModel:
    """Duck-typed stand-in for a Pydantic v2 model."""

    def __init__(self, **values) -> None:
        self.values = values

    def model_dump(self) -> dict:
        return dict(self.values)


def stored_payload(db: Path, trace: Trace) -> dict:
    (event,) = storage.read_session_events(db, trace.session_id)
    return event["payload"]


def test_dataclass_payload_is_sent_as_its_fields(server: LiveServer, db: Path) -> None:
    order = Order(
        order_id=uuid.UUID("12345678-1234-5678-1234-567812345678"),
        total=decimal.Decimal("19.90"),
        placed=datetime.datetime(2026, 12, 15, 9, 30, tzinfo=datetime.UTC),
        address=Address(city="Pune", tags=frozenset({"b", "a"})),
    )
    trace = trace_for(server)

    result = trace.capture("placed", order)

    assert result["status"] == "stored"
    assert stored_payload(db, trace) == {
        "order_id": "12345678-1234-5678-1234-567812345678",
        "total": "19.90",
        "placed": "2026-12-15T09:30:00+00:00",
        "address": {"city": "Pune", "tags": ["a", "b"]},
    }


def test_common_values_convert_at_any_depth(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    trace.capture("mixed", {
        "point": Point(1, 2),
        "day": datetime.date(2026, 12, 15),
        "at": datetime.time(9, 5),
        "path": pathlib.PurePosixPath("/tmp/a.csv"),
        "colour": Colour.RED,
        "dark": Colour.DARK,
        "level": Level.HIGH,
        "pair": (1, "two"),
        "ids": {3, 1, 2},
        "model": FakeModel(name="ada", when=datetime.date(2026, 1, 2)),
    })

    assert stored_payload(db, trace) == {
        "point": {"x": 1, "y": 2},
        "day": "2026-12-15",
        "at": "09:05:00",
        "path": "/tmp/a.csv",
        "colour": "red",
        "dark": ["dark", 2],
        "level": 3,
        "pair": [1, "two"],
        "ids": [1, 2, 3],
        "model": {"name": "ada", "when": "2026-01-02"},
    }


def test_model_dump_object_as_root(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    assert trace.capture("model", FakeModel(plan="pro"))["status"] == "stored"
    assert stored_payload(db, trace) == {"plan": "pro"}


def test_converted_values_are_still_scrubbed(server: LiveServer, db: Path) -> None:
    trace = trace_for(server)

    trace.capture("login", FakeModel(user="ada", password="hunter2"))

    assert stored_payload(db, trace) == {"user": "ada", "password": "[REDACTED]"}


def test_conversion_never_modifies_the_callers_object(server: LiveServer) -> None:
    address = Address(city="Pune", tags=frozenset({"x"}))
    payload = {"address": address, "items": [1, (2, 3)], "seen": {"b", "a"}}
    original = copy.deepcopy(payload)

    trace_for(server).capture("start", payload)

    assert payload == original
    assert payload["address"] is address


def _cycle() -> dict:
    loop: dict = {}
    loop["self"] = loop
    return loop


class Boom:
    def model_dump(self) -> dict:
        raise RuntimeError("boom")


@pytest.mark.parametrize(
    "payload",
    [
        {"when": object()},
        {"mixed": {1, "a"}},
        {"mixed": {None, 1}},
        _cycle(),
        {"model": Boom()},
        {(1, 2): "tuple key"},
        {Colour.RED: "enum key"},
        Point(1, 2)._replace(x=float("inf")),
    ],
    ids=["object", "unsortable-set", "none-in-set", "cycle", "model-dump-raises",
         "tuple-key", "enum-key", "infinite-float"],
)
def test_unconvertible_payload_is_rejected_without_using_a_seq(server: LiveServer, payload) -> None:
    trace = trace_for(server)

    result = trace.capture("bad", payload)

    assert (result["status"], result["error"], result["seq"]) == ("rejected", "invalid_payload", None)
    assert trace.capture("good", {})["seq"] == 0


@pytest.mark.parametrize("payload", [(1, 2), {1, 2}, datetime.date(2026, 1, 1), Colour.RED])
def test_payload_whose_converted_root_is_not_an_object_is_rejected(server: LiveServer, payload) -> None:
    result = trace_for(server).capture("bad", payload)

    assert (result["status"], result["message"]) == ("rejected", "payload must be a JSON object")


def test_shared_value_that_is_not_a_cycle_is_accepted(server: LiveServer, db: Path) -> None:
    shared = {"a": 1}
    trace = trace_for(server)

    trace.capture("shared", {"left": shared, "right": shared})

    assert stored_payload(db, trace) == {"left": {"a": 1}, "right": {"a": 1}}


# Outage behaviour


def test_stopped_server_returns_unavailable_quickly() -> None:
    trace = Trace("checkout", url=f"http://127.0.0.1:{free_port()}")

    started = time.monotonic()
    result = trace.capture("start", {"a": 1})

    assert result["status"] == "unavailable"
    assert result["seq"] == 0
    assert time.monotonic() - started < 1.0


def test_silent_server_times_out_as_unavailable() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        trace = Trace("checkout", url=f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=0.2)

        started = time.monotonic()
        result = trace.capture("start", {"a": 1})
        elapsed = time.monotonic() - started
    finally:
        listener.close()

    assert result["status"] == "unavailable"
    assert result["error"] == "no_reply"
    assert elapsed < 1.0


def test_proxy_settings_are_ignored(
    server: LiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)

    assert trace_for(server).capture("start", {})["status"] == "stored"


# Unreachable-server warning


def test_unreachable_server_warns_once_per_trace(capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    url = f"http://127.0.0.1:{free_port()}"
    trace = Trace("checkout", url=url)

    first = trace.capture("start", {"password": "hunter2"})
    second = trace.capture("next", {"a": 1})

    err = capsys.readouterr().err
    assert err == (
        f"diffkitsune: no server at {url}; nothing is being recorded for "
        f"session {trace.session_id}. Start it with: diffkitsune up\n"
    )
    assert "hunter2" not in err
    assert first["status"] == second["status"] == "unavailable"


def test_each_trace_warns_on_its_own(capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    url = f"http://127.0.0.1:{free_port()}"

    Trace("a", url=url).capture("start", {})
    Trace("b", url=url).capture("start", {})

    assert capsys.readouterr().err.count("diffkitsune: no server") == 2


def test_timeout_says_the_event_may_be_recorded(capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        trace = Trace("checkout", url=url, timeout=0.2)
        trace.capture("s", {})
        trace.capture("s", {})
    finally:
        listener.close()

    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert f"no usable reply from {url}" in err and "may or may not be recorded" in err
    assert "no server" not in err


def test_slow_save_is_not_reported_as_a_missing_server(
    server: LiveServer, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    saved = threading.Event()
    real_insert = storage.insert_event

    def slow_insert(*args):
        time.sleep(0.6)
        result = real_insert(*args)
        saved.set()
        return result

    monkeypatch.setattr(storage, "insert_event", slow_insert)
    trace = trace_for(server, timeout=0.2)
    result = trace.capture("start", {"a": 1})

    assert (result["status"], result["error"], result["seq"]) == ("unavailable", "no_reply", 0)
    assert "no server" not in capsys.readouterr().err
    assert saved.wait(5)  # the server stored it after the SDK stopped waiting


def test_stopped_server_still_warns_after_a_slow_one(capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    trace = Trace("checkout", url=f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=0.2)
    trace.capture("s", {})
    listener.close()

    assert trace.capture("s", {})["error"] == "server_unavailable"
    err = capsys.readouterr().err
    assert err.count("no usable reply") == 1 and err.count("no server at") == 1


@pytest.mark.parametrize("value", ["1", "yes"])
def test_quiet_env_var_silences_the_warning(capsys, monkeypatch, value: str) -> None:
    monkeypatch.setenv("DIFFKITSUNE_QUIET", value)
    result = Trace("checkout", url=f"http://127.0.0.1:{free_port()}").capture("start", {})

    assert capsys.readouterr().err == ""
    assert result["status"] == "unavailable"


@pytest.mark.parametrize("value", ["", "0"])
def test_quiet_off_values_still_warn(capsys, monkeypatch, value: str) -> None:
    monkeypatch.setenv("DIFFKITSUNE_QUIET", value)
    Trace("checkout", url=f"http://127.0.0.1:{free_port()}").capture("start", {})

    assert "diffkitsune: no server" in capsys.readouterr().err


def test_reachable_server_never_warns(server: LiveServer, capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    # A generous timeout: on a slow CI runner the default 0.25 s can expire and
    # rightly warn, which is not what this test is about.
    trace = trace_for(server, timeout=5)

    trace.capture("start", {"a": 1})
    trace.capture("start", {"a": 1}, source_file="x.py")  # seq 1, stored
    trace.capture("bad", [1])  # rejected locally

    assert capsys.readouterr().err == ""


def test_server_503_does_not_warn(capsys, monkeypatch) -> None:
    import http.server

    class Busy(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"status": "unavailable", "error": "storage_unavailable"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    httpd = http.server.HTTPServer(("127.0.0.1", 0), Busy)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        result = Trace("checkout", url=f"http://127.0.0.1:{httpd.server_port}", timeout=5).capture("s", {})
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert result["status"] == "unavailable"
    assert capsys.readouterr().err == ""


def test_broken_stderr_does_not_raise(monkeypatch) -> None:
    class Broken:
        def write(self, text: str) -> int:
            raise OSError("closed")

        def flush(self) -> None:
            raise OSError("closed")

    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    monkeypatch.setattr("sys.stderr", Broken())

    result = Trace("checkout", url=f"http://127.0.0.1:{free_port()}").capture("start", {})

    assert result["status"] == "unavailable"


# Configuration


@pytest.mark.parametrize("timeout", [0, -1, True, "0.25"])
def test_timeout_must_be_positive(timeout) -> None:
    with pytest.raises(ValueError):
        Trace("checkout", timeout=timeout)


@pytest.mark.parametrize(
    "url",
    ["http://example.com:8420", "https://127.0.0.1:8420", "http://10.0.0.5:8420", "ftp://localhost"],
)
def test_only_local_http_servers_are_allowed(url: str) -> None:
    with pytest.raises(ValueError):
        Trace("checkout", url=url)


def test_defaults_match_the_contract() -> None:
    trace = Trace("checkout", url="http://127.0.0.1:8420/")

    assert trace.timeout == Trace("checkout").timeout == 0.25
    assert trace._endpoint == "http://127.0.0.1:8420/api/telemetry"
