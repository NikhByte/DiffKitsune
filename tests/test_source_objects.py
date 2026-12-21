import functools
import json
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import Trace, storage

HERE = "tests/test_source_objects.py"
SERVER_FILE = "tests/test_server.py"


def module_function() -> None:
    pass


class Layer:
    def method(self) -> None:
        pass

    def __call__(self, value):
        return value


@pytest.fixture
def capture(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(Path(__file__).parents[1])
    db = tmp_path / "d.db"
    with LiveServer(db) as server:
        trace = Trace("src", url=f"http://127.0.0.1:{server.port}", timeout=5)

        def send(source) -> str:
            result = trace.capture("s", {"a": 1}, source_file=source)
            assert result["status"] in ("stored", "duplicate"), result
            return storage.read_session_events(db, trace.session_id)[result["seq"]]["source_file"]

        yield send


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (module_function, HERE),
        (Layer, HERE),
        (Layer().method, HERE),
        (Layer(), HERE),
        (functools.partial(module_function), HERE),
        (LiveServer, SERVER_FILE),
        (json, json.__file__),
        ("given/by/hand.py", "given/by/hand.py"),
    ],
    ids=["function", "class", "bound-method", "callable-instance", "partial", "other-module-class",
         "module", "string"],
)
def test_source_file_accepts_code_objects(capture, source, expected) -> None:
    assert capture(source) == expected


def test_objects_without_a_file_fall_back_to_the_caller(capture) -> None:
    assert capture(len) == HERE
    assert capture(42) == HERE
