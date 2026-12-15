"""Synchronous capture client for a local DiffKitsune server.

Only the standard library is used, so instrumented programs gain no
dependencies. capture() never raises into the caller: every failure comes
back as a result with status "rejected" or "unavailable".
"""

import json
import os
import sys
import threading
import urllib.error
import urllib.request
import uuid
from typing import Any
from urllib.parse import urlsplit

DEFAULT_URL = "http://127.0.0.1:8420"
DEFAULT_TIMEOUT = 0.25
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_SOURCE_FILE_LENGTH = 500

STORED = "stored"
DUPLICATE = "duplicate"
CONFLICT = "conflict"
REJECTED = "rejected"
UNAVAILABLE = "unavailable"


def _caller_source_file(depth: int) -> str:
    """Name the file of the frame `depth` levels above the caller of this function.

    The path is relative to the working directory when the file is inside it,
    otherwise absolute; a path over 500 characters falls back to the file name.
    """
    filename = sys._getframe(depth + 1).f_code.co_filename
    path = os.path.abspath(filename)
    try:
        relative = os.path.relpath(path)
    except ValueError:
        relative = path
    if not relative.startswith(os.pardir + os.sep) and relative != os.pardir:
        path = relative
    if len(path) > MAX_SOURCE_FILE_LENGTH:
        path = os.path.basename(path)[:MAX_SOURCE_FILE_LENGTH]
    return path


class Trace:
    """One debugging session: a random session ID and its own seq counter.

    trace = Trace("checkout")
    trace.capture("gateway_received", payload)
    """

    def __init__(self, name: str, url: str = DEFAULT_URL, timeout: float = DEFAULT_TIMEOUT) -> None:
        if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0):
            raise ValueError("timeout must be a positive number of seconds")
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
            raise ValueError("url must be an http:// address on this machine")

        self.name = name
        self.session_id = "sess_" + uuid.uuid4().hex
        self.timeout = timeout
        self._endpoint = url.rstrip("/") + "/api/telemetry"
        self._next_seq = 0
        self._lock = threading.Lock()
        # An empty ProxyHandler makes sure local captures never go through a proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _allocate_seq(self) -> int:
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
            return seq

    def capture(self, step: str, payload: dict, source_file: str | None = None) -> dict[str, Any]:
        """Send one snapshot and return {"status", "session_id", "seq", ...}.

        The payload is serialized, never modified. A payload that is not a
        JSON object, or cannot be serialized, is rejected locally and uses
        no seq number.
        """
        try:
            if source_file is None:
                source_file = _caller_source_file(1)
            if not isinstance(payload, dict):
                return self._local_rejection("invalid_payload", "payload must be a JSON object")
            try:
                payload_json = json.dumps(payload, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                return self._local_rejection("invalid_payload", "payload is not JSON-serializable")

            # Serialize the payload before taking a seq, so a bad payload uses none.
            seq = self._allocate_seq()
            envelope = json.dumps(
                {
                    "session_id": self.session_id,
                    "session_name": self.name,
                    "seq": seq,
                    "step": step,
                    "source_file": source_file,
                }
            )
            body = (envelope[:-1] + ',"payload":' + payload_json + "}").encode("utf-8")
            return self._send(body, seq)
        except Exception:
            # Last line of defence: DiffKitsune must never break the host program.
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": None,
                    "error": "client_error"}

    def _local_rejection(self, code: str, message: str) -> dict[str, Any]:
        return {"status": REJECTED, "session_id": self.session_id, "seq": None,
                "error": code, "message": message}

    def _send(self, body: bytes, seq: int) -> dict[str, Any]:
        request = urllib.request.Request(
            self._endpoint,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as error:
            try:
                reply = json.loads(error.read())
            except Exception:
                reply = {}
            finally:
                error.close()
            if error.code == 409:
                return {"status": CONFLICT, "session_id": self.session_id, "seq": seq}
            if error.code == 503 or error.code >= 500:
                return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                        "error": reply.get("error", "server_error")}
            return {"status": REJECTED, "session_id": self.session_id, "seq": seq,
                    "error": reply.get("error", f"http_{error.code}"),
                    "message": reply.get("message", "")}
        except (OSError, ValueError):
            # Connection refused, timeouts and unreadable replies all mean the
            # server could not take the event right now.
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                    "error": "server_unavailable"}

        status = reply.get("status") if isinstance(reply, dict) else None
        if status not in (STORED, DUPLICATE):
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                    "error": "unexpected_response"}
        return {"status": status, "session_id": self.session_id, "seq": seq}
