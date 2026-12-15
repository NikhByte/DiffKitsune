"""Synchronous capture client for a local DiffKitsune server.

Only the standard library is used, so instrumented programs gain no
dependencies. capture() never raises into the caller: every failure comes
back as a result with status "rejected" or "unavailable".
"""

import dataclasses
import datetime
import decimal
import enum
import functools
import inspect
import json
import os
import pathlib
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
    """Name the file of the frame `depth` levels above the caller of this function."""
    return _display_path(sys._getframe(depth + 1).f_code.co_filename)


def _object_source_file(obj: Any) -> str | None:
    """Name the file a function, method, class or module is defined in, or None."""
    while isinstance(obj, functools.partial):
        obj = obj.func
    candidates = [obj]
    if not (inspect.isroutine(obj) or inspect.isclass(obj) or inspect.ismodule(obj)):
        candidates.append(type(obj))  # a callable instance: use its class
    for candidate in candidates:
        try:
            filename = inspect.getsourcefile(candidate) or inspect.getfile(candidate)
        except (TypeError, OSError):
            continue
        return _display_path(filename)
    return None


def _display_path(filename: str) -> str:
    """Relative to the working directory when the file is inside it, otherwise
    absolute; a path over 500 characters falls back to the file name."""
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


class _Unsupported(Exception):
    """A payload value has no JSON conversion."""


def _to_json(value: Any, path_ids: frozenset = frozenset()) -> Any:
    """Build a new JSON-ready value from `value` without touching the original.

    Conversions follow the Payload Conversion table in the contract; any
    other type raises _Unsupported, as does a reference cycle.
    """
    if isinstance(value, enum.Enum):
        return _to_json(value.value, path_ids)
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (uuid.UUID, decimal.Decimal, pathlib.PurePath)):
        return str(value)

    if id(value) in path_ids:
        raise _Unsupported("payload contains a reference cycle")
    inner = path_ids | {id(value)}

    if isinstance(value, dict):
        converted = {}
        for key, item in value.items():
            if isinstance(key, enum.Enum) or not (key is None or isinstance(key, (str, int, float, bool))):
                raise _Unsupported("object keys must be strings")
            converted[key] = _to_json(item, inner)
        return converted
    if isinstance(value, tuple) and hasattr(type(value), "_fields"):
        return {name: _to_json(item, inner) for name, item in zip(value._fields, value, strict=True)}
    if isinstance(value, (list, tuple)):
        return [_to_json(item, inner) for item in value]
    if isinstance(value, (set, frozenset)):
        try:
            return sorted(_to_json(item, inner) for item in value)
        except TypeError:
            raise _Unsupported("set items cannot be sorted") from None
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_json(getattr(value, f.name), inner) for f in dataclasses.fields(value)}
    if not isinstance(value, type) and callable(getattr(type(value), "model_dump", None)):
        try:
            dumped = value.model_dump()
        except Exception:
            raise _Unsupported("model_dump() failed") from None
        return _to_json(dumped, inner)
    raise _Unsupported(f"unsupported type {type(value).__name__}")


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
        self._url = url.rstrip("/")
        self._next_seq = 0
        self._lock = threading.Lock()
        self._warned = False
        # An empty ProxyHandler makes sure local captures never go through a proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _allocate_seq(self) -> int:
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
            return seq

    def capture(self, step: str, payload: Any, source_file: Any = None) -> dict[str, Any]:
        """Send one snapshot and return {"status", "session_id", "seq", ...}.

        The payload is converted to a new JSON value and never modified.
        Dataclasses, named tuples, objects with model_dump(), dates, UUIDs,
        Decimals, paths, enums, tuples and sets are accepted. A payload that
        is not a JSON object after conversion, or cannot be converted, is
        rejected locally and uses no seq number.

        source_file defaults to the calling file. It may be a path string, or
        a function, method, class, module or callable object, in which case
        the file that defines it is recorded.
        """
        try:
            if source_file is None:
                source_file = _caller_source_file(1)
            elif not isinstance(source_file, str):
                # A function, method, class or module: record where it is defined.
                source_file = _object_source_file(source_file) or _caller_source_file(1)
            try:
                converted = _to_json(payload)
            except (_Unsupported, RecursionError):
                return self._local_rejection("invalid_payload", "payload is not JSON-serializable")
            if not isinstance(converted, dict):
                return self._local_rejection("invalid_payload", "payload must be a JSON object")
            try:
                payload_json = json.dumps(converted, allow_nan=False)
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

    def _warn_unreachable(self) -> None:
        """Write one line to stderr the first time this Trace cannot reach the server."""
        with self._lock:
            if self._warned:
                return
            self._warned = True
        if os.environ.get("DIFFKITSUNE_QUIET", "") not in ("", "0"):
            return
        try:
            sys.stderr.write(
                f"diffkitsune: no server at {self._url}; nothing is being recorded for "
                f"session {self.session_id}. Start it with: diffkitsune up\n"
            )
            sys.stderr.flush()
        except Exception:
            pass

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
        except OSError:
            # Connection refused, connection errors and timeouts: nothing is listening.
            self._warn_unreachable()
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                    "error": "server_unavailable"}
        except ValueError:
            # The server answered, but not with a readable reply.
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                    "error": "server_unavailable"}

        status = reply.get("status") if isinstance(reply, dict) else None
        if status not in (STORED, DUPLICATE):
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                    "error": "unexpected_response"}
        return {"status": status, "session_id": self.session_id, "seq": seq}
