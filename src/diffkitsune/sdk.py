"""Synchronous capture client: saves to the local database, or through a server.

Only the standard library is used, so instrumented programs gain no
dependencies. capture() never raises into the caller: every failure comes
back as a result with status "rejected" or "unavailable".
"""

import dataclasses
import datetime
import decimal
import enum
import errno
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


def _caller_source_line(depth: int) -> int | None:
    """The line being run in the frame `depth` levels above the caller of this function."""
    return sys._getframe(depth + 1).f_lineno or None


def _object_source_line(obj: Any) -> int | None:
    """The first line of a function or method (its first decorator, if any), else None."""
    while isinstance(obj, functools.partial):
        obj = obj.func
    if inspect.ismethod(obj):
        obj = obj.__func__
    return obj.__code__.co_firstlineno or None if inspect.isfunction(obj) else None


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
            # JSON keys are strings, so 1 and "1" would become the same key.
            name = key if isinstance(key, str) else json.dumps(key)
            if name in converted:
                raise _Unsupported("two keys become the same JSON key")
            converted[name] = _to_json(item, inner)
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


def _direct_settings() -> tuple[pathlib.Path, frozenset[str]]:
    """The database a Trace saves to, and the extra key names to redact.

    Imported here, so a program that only talks to a server never loads SQLite.
    """
    from diffkitsune.scrub import parse_extra_keys
    from diffkitsune.storage import DEFAULT_DB_PATH, resolve_db_path

    try:
        # Made absolute now, because the program may change its working directory.
        path = pathlib.Path(os.path.abspath(resolve_db_path(create_parent=False)))
    except (RuntimeError, OSError):  # no home or working directory; the first save says so
        path = pathlib.Path(DEFAULT_DB_PATH)
    return path, parse_extra_keys(os.environ.get("DIFFKITSUNE_REDACT_KEYS"))


def _save_body(body: bytes, db_path: pathlib.Path, extra_keys: frozenset[str], wait: float) -> dict[str, Any]:
    from diffkitsune.ingest import ingest

    if not db_path.is_absolute():
        raise OSError(errno.ENOENT, "there is no home folder; set DIFFKITSUNE_DB to a file path")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return ingest(body, db_path, extra_keys, wait)


def _describe(error: BaseException, wait: float) -> tuple[str, str]:
    """The stable error name and a one-line reason for a failed direct save.

    SQLite and the operating system name files, tables and rules in their
    messages, never stored values.
    """
    import sqlite3

    from diffkitsune.storage import SchemaTooNew, is_busy

    if isinstance(error, SchemaTooNew):
        return "schema_too_new", str(error)
    if is_busy(error):
        return "storage_timeout", f"another program kept the database locked for {wait:g} s"
    if isinstance(error, OSError):
        return "storage_unavailable", error.strerror or type(error).__name__
    if isinstance(error, (sqlite3.Error, RuntimeError)):
        return "storage_unavailable", str(error)
    return "client_error", type(error).__name__


def _switched_on(variable: str) -> bool:
    return os.environ.get(variable, "") not in ("", "0")


class Trace:
    """One debugging session: a random session ID and its own seq counter.

    trace = Trace("checkout")
    trace.capture("gateway_received", payload)

    Snapshots are saved straight to the local database: DIFFKITSUNE_DB, or
    ~/.diffkitsune/diffkitsune.db. With url, they are sent to the
    `diffkitsune up` server at that address instead. A capture waits at most
    `timeout` seconds either way.
    """

    def __init__(self, name: str, url: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0):
            raise ValueError("timeout must be a positive number of seconds")
        if url is not None:
            parts = urlsplit(url)
            if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
                raise ValueError("url must be an http:// address on this machine")

        self.name = name
        self.session_id = "sess_" + uuid.uuid4().hex
        self.timeout = timeout
        self._next_seq = 0
        self._lock = threading.Lock()
        self._warned: set[str] = set()  # the kinds of problem already reported
        self._send_line = True  # False once the server turns out to predate source_line
        self._recorded = 0  # captures the server stored or already had
        self._pid = os.getpid()
        self._stuck = 0  # direct saves still running after their capture gave up
        if url is None:
            self._db_path, self._extra_keys = _direct_settings()
        else:
            self._db_path = None
            self._url = url.rstrip("/")
            self._endpoint = self._url + "/api/telemetry"
            # An empty ProxyHandler makes sure local captures never go through a proxy.
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _after_fork(self) -> None:
        """Start afresh in a forked child, where no other thread of this Trace exists."""
        if self._pid != os.getpid():
            self._lock = threading.Lock()
            self._stuck = 0
            self._pid = os.getpid()

    def _allocate_seq(self) -> int:
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
            return seq

    def capture(self, step: str, payload: Any, source_file: Any = None) -> dict[str, Any]:
        """Record one snapshot and return {"status", "session_id", "seq", ...}.

        The payload is converted to a new JSON value and never modified.
        Dataclasses, named tuples, objects with model_dump(), dates, UUIDs,
        Decimals, paths, enums, tuples and sets are accepted. A payload that
        is not a JSON object after conversion, or cannot be converted, is
        rejected locally and uses no seq number.

        source_file defaults to the calling file. It may be a path string, or
        a function, method, class, module or callable object, in which case
        the file that defines it is recorded. The line of the call, or of the
        function given as source_file, is recorded with it.
        """
        try:
            if _switched_on("DIFFKITSUNE_DISABLED"):
                return self._disabled()
            if source_file is None:
                source_file, source_line = _caller_source_file(1), _caller_source_line(1)
            elif isinstance(source_file, str):
                source_line = None
            else:
                # A function, method, class or module: record where it is defined.
                defined = source_file
                source_file, source_line = _object_source_file(defined), _object_source_line(defined)
                if source_file is None:
                    source_file, source_line = _caller_source_file(1), _caller_source_line(1)
            try:
                converted = _to_json(payload)
            except (_Unsupported, RecursionError):
                return self._local_rejection("invalid_payload", "payload is not JSON-serializable")
            if not isinstance(converted, dict):
                return self._local_rejection("invalid_payload", "payload must be a JSON object")
            return self._capture_json(step, converted, source_file, source_line)
        except Exception:
            # Last line of defence: DiffKitsune must never break the host program.
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": None,
                    "error": "client_error"}

    def _capture_json(
        self, step: str, converted: dict, source_file: str, source_line: int | None
    ) -> dict[str, Any]:
        """Record a payload that is already a converted JSON object."""
        try:
            self._after_fork()
            try:
                payload_json = json.dumps(converted, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                return self._local_rejection("invalid_payload", "payload is not JSON-serializable")

            # Serialize the payload before taking a seq, so a bad payload uses none.
            seq = self._allocate_seq()
            envelope = {
                "session_id": self.session_id,
                "session_name": self.name,
                "seq": seq,
                "step": step,
                "source_file": source_file,
            }

            def body(fields: dict[str, Any]) -> bytes:
                return (json.dumps(fields)[:-1] + ',"payload":' + payload_json + "}").encode("utf-8")

            if source_line is None or not self._send_line:
                return self._deliver(body(envelope), seq)
            result = self._deliver(body({**envelope, "source_line": source_line}), seq)
            if result["status"] == REJECTED and result["error"] == "unknown_field":
                # A 1.0 server stored nothing because it does not know source_line.
                self._send_line = False
                result = self._deliver(body(envelope), seq)
            return result
        except Exception:
            # Last line of defence: DiffKitsune must never break the host program.
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": None,
                    "error": "client_error"}

    def step(self, name: Any = None) -> Any:
        """Decorator that captures a function's return value after each call.

        @trace.step("priced")      # step named "priced"
        @trace.step                # step named after the function
        def price(order): ...

        A return value that converts to a JSON object is the payload; any
        other value is captured as {"return": value}. The file that defines
        the function is recorded as source_file, with the line its definition
        starts at. The function's result and
        exceptions pass through unchanged; when it raises, nothing is captured.
        Coroutine functions are supported.
        """
        if callable(name) and not isinstance(name, str):
            return self.step(None)(name)
        if name is not None and not isinstance(name, str):
            raise TypeError("step name must be a string")

        def decorate(func: Any) -> Any:
            step_name = name or getattr(func, "__name__", None) or "step"
            source_file, source_line = _object_source_file(func), _object_source_line(func)
            if source_file is None:
                source_file, source_line = _caller_source_file(1), _caller_source_line(1)

            if inspect.iscoroutinefunction(func):
                @functools.wraps(func)
                async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                    result = await func(*args, **kwargs)
                    self._capture_return(step_name, result, source_file, source_line)
                    return result

                return async_wrapper

            @functools.wraps(func)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                result = func(*args, **kwargs)
                self._capture_return(step_name, result, source_file, source_line)
                return result

            return wrapper

        return decorate

    def _capture_return(
        self, step: str, value: Any, source_file: str, source_line: int | None
    ) -> dict[str, Any]:
        """Capture a return value, wrapping anything but a JSON object as {"return": value}."""
        try:
            if _switched_on("DIFFKITSUNE_DISABLED"):
                return self._disabled()
            try:
                converted = _to_json(value)
            except (_Unsupported, RecursionError):
                return self._local_rejection("invalid_payload", "return value is not JSON-serializable")
            if not isinstance(converted, dict):
                converted = {"return": converted}
            return self._capture_json(step, converted, source_file, source_line)
        except Exception:
            return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": None,
                    "error": "client_error"}

    def _warn_once(self, kind: str, message: str) -> None:
        """Write one line to stderr the first time this Trace meets this kind of problem."""
        with self._lock:
            if kind in self._warned:
                return
            self._warned.add(kind)
        if _switched_on("DIFFKITSUNE_QUIET"):
            return
        try:
            sys.stderr.write(f"diffkitsune: {message}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _disabled(self) -> dict[str, Any]:
        return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": None,
                "error": "disabled", "message": "DIFFKITSUNE_DISABLED is set; nothing is recorded"}

    def _local_rejection(self, code: str, message: str) -> dict[str, Any]:
        return {"status": REJECTED, "session_id": self.session_id, "seq": None,
                "error": code, "message": message}

    def _deliver(self, body: bytes, seq: int) -> dict[str, Any]:
        return self._send(body, seq) if self._db_path is None else self._save(body, seq)

    def _save(self, body: bytes, seq: int) -> dict[str, Any]:
        """Save to the database in a thread of its own, and wait at most `timeout` for it.

        SQLite can limit how long it waits for another program, but not how
        long the disk takes, so only a thread keeps the host from waiting.
        """
        from diffkitsune.validation import ValidationError

        failed = {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq}
        if self._stuck:
            # Never let threads pile up behind a disk that does not answer.
            return {**failed, "error": "storage_timeout",
                    "message": "an earlier snapshot is still being saved; this one was not recorded"}

        done: list[Any] = []
        gave_up = False

        def work() -> None:
            try:
                outcome = _save_body(body, self._db_path, self._extra_keys, self.timeout)
            except BaseException as error:
                outcome = error
            with self._lock:
                done.append(outcome)
                if gave_up:
                    self._stuck -= 1

        thread = threading.Thread(target=work, name="diffkitsune-save", daemon=True)
        try:
            thread.start()
        except RuntimeError as error:  # no more threads, or the interpreter is shutting down
            done.append(error)
        else:
            thread.join(self.timeout)
        with self._lock:
            if not done:
                gave_up = True
                self._stuck += 1
        if gave_up:
            self._warn_not_saved(f"no answer within {self.timeout:g} s, so it may or may not be recorded")
            return {**failed, "error": "storage_timeout",
                    "message": "the database did not answer in time; the snapshot may still have been stored"}

        [outcome] = done
        if isinstance(outcome, ValidationError):
            return {**failed, "status": REJECTED, "error": outcome.code, "message": outcome.message}
        if isinstance(outcome, BaseException):
            code, reason = _describe(outcome, self.timeout)
            self._warn_not_saved(reason)
            return {**failed, "error": code, "message": f"the snapshot was not recorded: {reason}"}
        if outcome["status"] in (STORED, DUPLICATE):
            with self._lock:
                self._recorded += 1
        return outcome

    def _warn_not_saved(self, reason: str) -> None:
        self._warn_once(
            "not_saved",
            f"could not save a snapshot of session {self.session_id} to {self._db_path}: {reason}. "
            f"If this repeats, run: diffkitsune doctor",
        )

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
        except OSError as error:
            # urllib wraps errors from connecting and sending, but not from waiting for the reply.
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(reason, (TimeoutError, ConnectionResetError, ConnectionAbortedError,
                                   BrokenPipeError)):
                # Something is listening and may have saved the event before we stopped waiting.
                self._warn_once(
                    "no_reply",
                    f"no usable reply from {self._url} (timeout {self.timeout:g} s); a snapshot of session "
                    f"{self.session_id} may or may not be recorded. If this repeats, run: "
                    f"diffkitsune doctor, or pass a longer timeout to Trace",
                )
                return {"status": UNAVAILABLE, "session_id": self.session_id, "seq": seq,
                        "error": "no_reply",
                        "message": "the server did not reply in time; the event may still have been stored"}
            self._warn_once(
                "no_server",
                f"no server at {self._url}; nothing is being recorded for "
                f"session {self.session_id}. Start it with: diffkitsune up",
            )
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
        with self._lock:
            self._recorded += 1
        return {"status": status, "session_id": self.session_id, "seq": seq}
