"""Local HTTP ingestion server: POST /api/telemetry and GET /health.

The endpoint reads the raw body itself so the size cap is enforced while
streaming, before any JSON parsing. Responses and log lines never include
request bodies or field values.
"""

import errno
import logging
import os
import re
import socket
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from diffkitsune import storage
from diffkitsune.scrub import parse_extra_keys
from diffkitsune.validation import (
    MAX_REQUEST_BYTES,
    ValidationError,
    parse_body,
    validate_event,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8420

HTTP_STATUS = {
    storage.STORED: 201,
    storage.DUPLICATE: 200,
    storage.CONFLICT: 409,
}

LOCAL_HOST_HEADER = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d+)?", re.IGNORECASE)

logger = logging.getLogger("diffkitsune.server")


def _error(http_status: int, status: str, code: str, message: str) -> JSONResponse:
    logger.info("telemetry %d %s", http_status, code)
    return JSONResponse(
        status_code=http_status,
        content={"status": status, "error": code, "message": message},
    )


def _rejected(http_status: int, code: str, message: str) -> JSONResponse:
    return _error(http_status, "rejected", code, message)


class LocalHostOnly:
    """Refuse requests whose Host header is not this machine.

    A website can point its own domain at 127.0.0.1 (DNS rebinding) and make a
    browser send requests here. Those still carry the website's name as Host.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            host = Headers(scope=scope).get("host", "")
            if not LOCAL_HOST_HEADER.fullmatch(host):
                response = _rejected(403, "host_not_allowed",
                                     "the Host header must be 127.0.0.1, localhost or [::1]")
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _is_json_content_type(header: str | None) -> bool:
    if not header:
        return False
    media_type, *params = (part.strip().lower() for part in header.split(";"))
    if media_type != "application/json":
        return False
    for param in params:
        name, _, value = param.partition("=")
        if name.strip() == "charset" and value.strip().strip('"') not in ("utf-8", "utf8"):
            return False
    return True


async def _read_capped_body(request: Request) -> bytes | None:
    """Return the body, or None as soon as it grows past MAX_REQUEST_BYTES."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_REQUEST_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _database_ready(db_path: Path) -> bool:
    """Query the database read-only; never creates or changes anything."""
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            connection.execute("SELECT 1 FROM events LIMIT 1").fetchall()
    except sqlite3.Error:
        return False
    return True


def create_app(db_path: str | Path, redact_keys: frozenset[str] | None = None) -> FastAPI:
    """Build the app for one database, applying the migration first.

    redact_keys are extra key names to scrub; when None they are read once
    from DIFFKITSUNE_REDACT_KEYS.
    """
    db_path = Path(db_path)
    if redact_keys is None:
        redact_keys = parse_extra_keys(os.environ.get("DIFFKITSUNE_REDACT_KEYS"))
    storage.init_db(db_path)

    app = FastAPI(
        title="DiffKitsune",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(LocalHostOnly)

    @app.post("/api/telemetry")
    async def capture(request: Request) -> JSONResponse:
        if not _is_json_content_type(request.headers.get("content-type")):
            return _rejected(415, "unsupported_media_type", "content type must be application/json")

        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_REQUEST_BYTES:
            return _rejected(413, "payload_too_large", f"request exceeds {MAX_REQUEST_BYTES} bytes")
        raw = await _read_capped_body(request)
        if raw is None:
            return _rejected(413, "payload_too_large", f"request exceeds {MAX_REQUEST_BYTES} bytes")

        try:
            event = validate_event(parse_body(raw))
        except ValidationError as error:
            return _rejected(400, error.code, error.message)

        try:
            result: dict[str, Any] = await run_in_threadpool(
                storage.insert_event, db_path, event, redact_keys
            )
        except sqlite3.OperationalError:
            return _error(503, "unavailable", "storage_unavailable", "storage is temporarily unavailable")
        except sqlite3.Error:
            logger.exception("telemetry storage error")
            return _error(500, "error", "internal_error", "the event could not be stored")
        except Exception as error:
            # Scrubbing and hashing run before the write; if they fail, nothing is stored.
            logger.warning("telemetry scrub failed: %s", type(error).__name__)
            return _rejected(400, "scrub_failed", "payload could not be scrubbed safely")

        logger.info("telemetry %d %s", HTTP_STATUS[result["status"]], result["status"])
        return JSONResponse(status_code=HTTP_STATUS[result["status"]], content=result)

    @app.get("/health")
    async def health() -> JSONResponse:
        if await run_in_threadpool(_database_ready, db_path):
            return JSONResponse(status_code=200, content={"status": "ok", "database": "ready"})
        return JSONResponse(
            status_code=503, content={"status": "unavailable", "database": "unavailable"}
        )

    return app


class PortInUse(OSError):
    """Another program, often a DiffKitsune server, already listens on the port."""

    def __init__(self, port: int) -> None:
        super().__init__(errno.EADDRINUSE, f"port {port} is already in use")
        self.port = port


def bind(host: str, port: int) -> socket.socket:
    """Bind the listening socket, raising PortInUse when the port is taken."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            raise PortInUse(port) from None
        raise
    return sock


def run(db_path: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    """Serve the app with uvicorn until interrupted.

    The socket is bound before uvicorn starts, so a taken port is one clear
    PortInUse error instead of uvicorn's startup and shutdown log.
    """
    import uvicorn

    app = create_app(db_path)
    sock = bind(host, port)
    try:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        # uvicorn does not announce sockets it was handed, so say where we listen.
        logger.info("listening on http://%s:%d (press Ctrl+C to quit)", host, sock.getsockname()[1])
        uvicorn.Server(uvicorn.Config(app, host=host, port=port)).run(sockets=[sock])
    except KeyboardInterrupt:
        pass  # Ctrl+C: uvicorn has already shut down cleanly, then raises it again
    finally:
        sock.close()
