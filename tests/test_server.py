import http.client
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn

from diffkitsune import storage
from diffkitsune.server import create_app

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"
FAKE_SECRETS = [
    "fake-secret-for-tests",
    "fake-api-key",
    "fake-password",
    "fake-token",
]


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class LiveServer:
    """A real uvicorn server on a free localhost port, in a background thread."""

    def __init__(self, db_path: Path, **app_options) -> None:
        config = uvicorn.Config(
            create_app(db_path, **app_options),
            host="127.0.0.1",
            port=0,
            log_config=None,
            lifespan="off",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "LiveServer":
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.01)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        # The first request starts the worker threads and opens the database.
        # Make it here, so a client with a short timeout (the SDK waits 0.25 s)
        # never pays for it on a slow machine.
        status, _, _ = self.request("GET", "/health")
        if status != 200:
            raise RuntimeError(f"server not healthy: {status}")
        return self

    def __exit__(self, *exc_info) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str | None = "application/json",
        chunked: bool = False,
    ) -> tuple[int, dict, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {}
        if content_type is not None:
            headers["Content-Type"] = content_type
        try:
            if chunked:
                pieces = [body[i : i + 16_384] for i in range(0, len(body), 16_384)]
                connection.request(method, path, body=iter(pieces), headers=headers, encode_chunked=True)
            else:
                connection.request(method, path, body=body, headers=headers)
        except (BrokenPipeError, ConnectionResetError):
            # The server may answer and close before the whole body is sent.
            pass
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, json.loads(raw), raw

    def post(self, event, **kwargs) -> tuple[int, dict, bytes]:
        body = event if isinstance(event, bytes) else json.dumps(event).encode()
        return self.request("POST", "/api/telemetry", body, **kwargs)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "diffkitsune.db"


@pytest.fixture
def server(db: Path):
    with LiveServer(db) as live:
        yield live


def row_count(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]


def oversized_request() -> bytes:
    case = load_cases()["generated_cases"][0]
    request = json.loads(json.dumps(case["base_request"]))
    request["payload"][case["generation"]["payload_field"]] = case["generation"]["character"] * 262_144
    body = json.dumps(request).encode()
    assert len(body) >= case["generation"]["minimum_serialized_request_bytes"]
    return body


EVENT = load_cases()["acceptance_session"]["events"][0]


# Capture outcomes


def test_new_event_returns_201_stored(server: LiveServer, db: Path) -> None:
    status, body, _ = server.post(EVENT)

    assert status == 201
    assert body == {"status": "stored", "session_id": "sess_acceptance_001", "seq": 0}
    assert row_count(db) == 1


def test_identical_retry_returns_200_duplicate(server: LiveServer, db: Path) -> None:
    server.post(EVENT)

    status, body, _ = server.post(EVENT)

    assert (status, body["status"]) == (200, "duplicate")
    assert row_count(db) == 1


def test_conflict_returns_409_and_keeps_the_original(server: LiveServer, db: Path) -> None:
    case = next(
        case for case in load_cases()["request_cases"] if case["expected_status"] == "conflict"
    )
    server.post(EVENT)

    status, body, _ = server.post(case["request"])

    assert (status, body["status"]) == (case["expected_http_status"], "conflict")
    assert storage.read_session_events(db, "sess_acceptance_001")[0]["step"] == "gateway_received"
    assert storage.read_session_events(db, "sess_acceptance_001")[0]["payload"]["user"]["id"] == 482


# Rejections


REJECTED_CASES = [
    case for case in load_cases()["request_cases"] if case["expected_status"] == "rejected"
]


@pytest.mark.parametrize("case", REJECTED_CASES, ids=lambda case: case["name"])
def test_fixture_rejections_return_400_and_store_nothing(
    server: LiveServer, db: Path, case: dict
) -> None:
    status, body, _ = server.post(case["request"])

    assert status == case["expected_http_status"]
    assert body["status"] == "rejected"
    assert set(body) == {"status", "error", "message"}
    if "expected_error" in case:
        assert body["error"] == case["expected_error"]
    assert row_count(db) == 0


def test_contract_error_shape_for_array_payload(server: LiveServer) -> None:
    status, body, _ = server.post(dict(EVENT, payload=[1, 2, 3]))

    assert status == 400
    assert body == {
        "status": "rejected",
        "error": "invalid_payload",
        "message": "payload must be a JSON object",
    }


@pytest.mark.parametrize(
    "raw",
    [b"{not json", b'{"a": NaN}', b'{"seq": 1, "seq": 2}', b"\xff"],
)
def test_malformed_json_returns_400(server: LiveServer, db: Path, raw: bytes) -> None:
    status, body, _ = server.post(raw)

    assert (status, body["error"]) == (400, "invalid_json")
    assert row_count(db) == 0


@pytest.mark.parametrize(
    "content_type",
    [None, "text/plain", "application/x-www-form-urlencoded", "application/json; charset=latin-1"],
)
def test_wrong_content_type_returns_415(server: LiveServer, db: Path, content_type) -> None:
    status, body, _ = server.post(EVENT, content_type=content_type)

    assert (status, body["error"]) == (415, "unsupported_media_type")
    assert row_count(db) == 0


def test_json_with_utf8_charset_is_accepted(server: LiveServer) -> None:
    status, _, _ = server.post(EVENT, content_type="application/json; charset=utf-8")

    assert status == 201


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
def test_oversized_request_returns_413_and_stores_nothing(
    server: LiveServer, db: Path, chunked: bool
) -> None:
    status, body, _ = server.post(oversized_request(), chunked=chunked)

    assert (status, body["error"]) == (413, "payload_too_large")
    assert row_count(db) == 0


def test_request_exactly_at_the_limit_is_accepted(server: LiveServer) -> None:
    event = dict(EVENT, payload={"blob": ""})
    padding = 262_144 - len(json.dumps(event).encode())
    event["payload"]["blob"] = "x" * padding
    body = json.dumps(event).encode()
    assert len(body) == 262_144

    status, _, _ = server.post(body)

    assert status == 201


def test_scrub_failure_is_rejected_and_stores_nothing(
    server: LiveServer, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_scrub(value):
        raise RecursionError

    monkeypatch.setattr(storage, "scrub", failing_scrub)

    status, body, _ = server.post(EVENT)

    assert (status, body["error"]) == (400, "scrub_failed")
    assert row_count(db) == 0


def test_busy_database_returns_503(
    server: LiveServer, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "BUSY_TIMEOUT_MS", 100)
    with closing(sqlite3.connect(db, isolation_level=None)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        status, body, _ = server.post(EVENT)
        blocker.execute("ROLLBACK")

    assert status == 503
    assert body["status"] == "unavailable"
    assert body["error"] == "storage_unavailable"
    assert row_count(db) == 0


# Secrets


def test_fake_secrets_never_reach_disk_responses_or_logs(
    server: LiveServer, db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    responses = b""
    with closing(sqlite3.connect(db)) as keep_open:
        keep_open.execute("SELECT COUNT(*) FROM events").fetchone()
        for event in load_cases()["acceptance_session"]["events"]:
            responses += server.post(event)[2]
        responses += server.post(EVENT)[2]  # duplicate
        responses += server.post(dict(EVENT, payload={"password": "fake-password", "x": 1}))[2]  # conflict
        responses += server.post(dict(EVENT, extra="fake-token"))[2]  # rejected
        responses += server.post(dict(EVENT, seq="fake-api-key"))[2]  # rejected
        wal = db.with_name(db.name + "-wal")
        assert wal.exists()
        disk = db.read_bytes() + wal.read_bytes()

    logs = caplog.text.encode()
    assert logs  # the server did log something
    for secret in FAKE_SECRETS:
        assert secret.encode() not in disk
        assert secret.encode() not in responses
        assert secret.encode() not in logs


# Health


def test_health_is_ok_when_the_database_can_be_queried(server: LiveServer) -> None:
    status, body, _ = server.request("GET", "/health")

    assert (status, body) == (200, {"status": "ok", "database": "ready"})


def test_health_returns_503_when_the_database_is_gone(server: LiveServer, db: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)

    status, body, raw = server.request("GET", "/health")

    assert status == 503
    assert body["status"] == "unavailable"
    assert str(db).encode() not in raw
    assert not db.exists()


def test_health_does_not_change_data(server: LiveServer, db: Path) -> None:
    server.post(EVENT)
    with closing(sqlite3.connect(db)) as connection:
        before = connection.execute("SELECT * FROM events").fetchall()

    server.request("GET", "/health")

    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT * FROM events").fetchall() == before


# Defaults


def test_default_address_is_localhost_8420() -> None:
    from diffkitsune.server import DEFAULT_HOST, DEFAULT_PORT

    assert (DEFAULT_HOST, DEFAULT_PORT) == ("127.0.0.1", 8420)


# Host header


def send_with_host(server: LiveServer, method: str, path: str, host: str) -> tuple[int, dict]:
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
    body = json.dumps({"session_id": "sess_h", "session_name": "n", "seq": 0, "step": "s",
                       "source_file": None, "payload": {}})
    try:
        connection.request(method, path, body=body if method == "POST" else None,
                           headers={"Host": host, "Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8420", "localhost.evil.example", "127.0.0.1.evil.example",
    "127.0.0.1@evil.example", "localhost:8420.evil.example", "",
])
def test_requests_for_another_host_are_refused(tmp_path: Path, host: str) -> None:
    db_path = tmp_path / "host.db"
    with LiveServer(db_path) as server:
        status, reply = send_with_host(server, "POST", "/api/telemetry", host)
        assert (status, reply["status"], reply["error"]) == (403, "rejected", "host_not_allowed")
        assert send_with_host(server, "GET", "/health", host)[0] == 403
    assert storage.read_session_events(db_path, "sess_h") == []


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8420", "localhost:9000", "LOCALHOST", "[::1]:8420"])
def test_requests_for_this_machine_are_accepted(tmp_path: Path, host: str) -> None:
    with LiveServer(tmp_path / "host.db") as server:
        assert send_with_host(server, "POST", "/api/telemetry", host)[0] == 201
