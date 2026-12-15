import copy
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest

from diffkitsune import Trace, storage
from test_server import LiveServer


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
    replay = Trace(trace.name, url=f"http://127.0.0.1:{server.port}")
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


@pytest.mark.parametrize("payload", [{"when": object()}, {"x": float("nan")}])
def test_unserializable_payload_is_rejected_locally(server: LiveServer, payload) -> None:
    trace = trace_for(server)

    result = trace.capture("bad", payload)

    assert (result["status"], result["error"]) == ("rejected", "invalid_payload")
    assert trace.capture("good", {})["seq"] == 0


def test_payload_is_never_modified(server: LiveServer, db: Path) -> None:
    payload = load_cases()["acceptance_session"]["events"][0]["payload"]
    original = copy.deepcopy(payload)
    trace = trace_for(server)

    trace.capture("start", payload)

    assert payload == original
    (event,) = storage.read_session_events(db, trace.session_id)
    assert event["payload"]["credentials"]["password"] == "[REDACTED]"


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
    assert elapsed < 1.0


def test_proxy_settings_are_ignored(
    server: LiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)

    assert trace_for(server).capture("start", {})["status"] == "stored"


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
    trace = Trace("checkout")

    assert trace.timeout == 0.25
    assert trace._endpoint == "http://127.0.0.1:8420/api/telemetry"
