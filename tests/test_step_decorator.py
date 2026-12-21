import asyncio
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import Trace, storage

HERE = "tests/test_step_decorator.py"


@dataclass
class Order:
    order_id: str
    total: int


@pytest.fixture
def live(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(Path(__file__).parents[1])
    db = tmp_path / "d.db"
    with LiveServer(db) as server:
        trace = Trace("steps", url=f"http://127.0.0.1:{server.port}", timeout=5)
        yield trace, (lambda: storage.read_session_events(db, trace.session_id))


def test_named_step_captures_the_return_value(live) -> None:
    trace, events = live

    @trace.step("priced")
    def price(order: dict) -> dict:
        return {**order, "total": 90}

    assert price({"id": "o1"}) == {"id": "o1", "total": 90}
    [event] = events()
    assert event["step"] == "priced"
    assert event["payload"] == {"id": "o1", "total": 90}
    assert event["source_file"] == HERE


def test_bare_decorator_uses_the_function_name_and_keeps_metadata(live) -> None:
    trace, events = live

    @trace.step
    def load_order() -> Order:
        """Load one order."""
        return Order("o2", 100)

    @trace.step()
    def check() -> dict:
        return {"ok": True}

    assert load_order() == Order("o2", 100)
    check()
    assert load_order.__name__ == "load_order"
    assert load_order.__doc__ == "Load one order."
    assert [(e["step"], e["payload"]) for e in events()] == [
        ("load_order", {"order_id": "o2", "total": 100}),
        ("check", {"ok": True}),
    ]


@pytest.mark.parametrize(
    ("value", "payload"),
    [(42, {"return": 42}), ([1, 2], {"return": [1, 2]}), (None, {"return": None}),
     ((1, "a"), {"return": [1, "a"]})],
    ids=["int", "list", "none", "tuple"],
)
def test_non_object_returns_are_wrapped(live, value, payload) -> None:
    trace, events = live
    step = trace.step("value")(lambda: value)
    assert step() is value
    assert events()[0]["payload"] == payload


def test_unconvertible_return_is_passed_through_and_not_captured(live) -> None:
    trace, events = live
    marker = object()
    step = trace.step("odd")(lambda: marker)
    assert step() is marker
    assert events() == []
    # The rejected capture used no seq number.
    trace.step("next")(lambda: {"a": 1})()
    assert [e["seq"] for e in events()] == [0]


def test_exceptions_pass_through_and_capture_nothing(live) -> None:
    trace, events = live

    @trace.step("boom")
    def boom() -> dict:
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        boom()
    assert events() == []


def test_coroutine_functions_are_awaited_then_captured(live) -> None:
    trace, events = live

    @trace.step("fetched")
    async def fetch(n: int) -> dict:
        await asyncio.sleep(0)
        return {"n": n}

    assert asyncio.run(fetch(3)) == {"n": 3}
    [event] = events()
    assert (event["step"], event["payload"]) == ("fetched", {"n": 3})


def test_each_call_takes_the_next_seq(live) -> None:
    trace, events = live
    double = trace.step("double")(lambda x: {"x": x * 2})
    for i in range(3):
        double(i)
    trace.capture("manual", {"end": True})
    assert [(e["seq"], e["step"]) for e in events()] == [
        (0, "double"), (1, "double"), (2, "double"), (3, "manual"),
    ]


def test_decorated_function_still_works_with_no_server(capsys) -> None:
    trace = Trace("offline", url="http://127.0.0.1:9", timeout=0.05)
    add = trace.step("add")(lambda a, b: {"sum": a + b})
    assert add(1, 2) == {"sum": 3}
    assert "no server" in capsys.readouterr().err


def test_step_name_must_be_a_string() -> None:
    with pytest.raises(TypeError):
        Trace("t").step(3)


def test_capture_return_never_raises(monkeypatch) -> None:
    trace = Trace("t")

    def explode(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(trace, "_capture_json", explode)
    assert trace.step("s")(lambda: {"a": 1})() == {"a": 1}


def test_builtin_without_a_file_records_the_decorating_file(live) -> None:
    trace, events = live
    step = trace.step("sorted")(sorted)
    assert step([3, 1]) == [1, 3]
    [event] = events()
    assert (event["payload"], event["source_file"]) == ({"return": [1, 3]}, HERE)
