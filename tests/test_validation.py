import json
from pathlib import Path

import pytest

from diffkitsune.validation import ValidationError, parse_body, validate_event

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"
SECRET = "do-not-echo-this-value"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def valid_event(**overrides) -> dict:
    event = {
        "session_id": "sess_94f2",
        "session_name": "checkout",
        "seq": 2,
        "step": "billing_failed",
        "source_file": "billing.py",
        "payload": {"role": None, "plan": "pro"},
    }
    event.update(overrides)
    return event


def rejection(body) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        validate_event(body)
    return caught.value


# Valid requests


def test_contract_example_is_valid() -> None:
    assert validate_event(valid_event()) == {**valid_event(), "source_line": None}


def test_source_file_is_optional_and_may_be_null() -> None:
    event = valid_event()
    del event["source_file"]

    assert validate_event(event)["source_file"] is None
    assert validate_event(valid_event(source_file=None))["source_file"] is None


def test_boundary_lengths_are_accepted() -> None:
    event = valid_event(
        session_id="s" * 128,
        session_name="n" * 100,
        step="t" * 100,
        source_file="f" * 500,
        source_line=2**63 - 1,
        seq=0,
        payload={},
    )

    assert validate_event(event) == event


# Fixture request cases


REJECTED_CASES = [
    case for case in load_cases()["request_cases"] if case["expected_status"] == "rejected"
]


@pytest.mark.parametrize("case", REJECTED_CASES, ids=lambda case: case["name"])
def test_fixture_rejections(case: dict) -> None:
    error = rejection(case["request"])

    if "expected_error" in case:
        assert error.code == case["expected_error"]


# Field rules


@pytest.mark.parametrize("field", ["session_id", "session_name", "seq", "step", "payload"])
def test_each_required_field_is_required(field: str) -> None:
    event = valid_event()
    del event[field]

    assert rejection(event).code == f"missing_{field}"


@pytest.mark.parametrize(
    "field, value",
    [
        ("session_id", ""),
        ("session_id", "s" * 129),
        ("session_id", 5),
        ("session_name", ""),
        ("session_name", "n" * 101),
        ("session_name", None),
        ("step", ""),
        ("step", "t" * 101),
        ("step", ["a"]),
        ("source_file", "f" * 501),
        ("source_file", 3),
        ("source_line", 0),
        ("source_line", 2**63),
        ("source_line", True),
        ("source_line", 4.0),
        ("source_line", "42"),
    ],
)
def test_field_rules(field: str, value) -> None:
    assert rejection(valid_event(**{field: value})).code == f"invalid_{field}"


@pytest.mark.parametrize("seq", [-1, True, False, 1.0, "1", None])
def test_seq_must_be_a_non_negative_integer(seq) -> None:
    assert rejection(valid_event(seq=seq)).code == "invalid_seq"


@pytest.mark.parametrize("payload", [[1, 2], "text", 3, None, True])
def test_payload_root_must_be_an_object(payload) -> None:
    error = rejection(valid_event(payload=payload))

    assert error.code == "invalid_payload"
    assert error.message == "payload must be a JSON object"


def test_unknown_top_level_field_is_named() -> None:
    error = rejection(valid_event(paylod={}))

    assert error.code == "unknown_field"
    assert "paylod" in error.message


@pytest.mark.parametrize("body", [[], "text", 1, None])
def test_body_must_be_an_object(body) -> None:
    assert rejection(body).code == "invalid_request"


def test_error_messages_never_contain_submitted_values() -> None:
    bad_events = [
        valid_event(session_id=SECRET * 10),
        valid_event(step=SECRET * 10),
        valid_event(seq=SECRET),
        valid_event(payload=SECRET),
        valid_event(source_file=SECRET * 30),
    ]

    for event in bad_events:
        assert SECRET not in str(rejection(event))


# Body parsing


def test_parse_body_returns_the_decoded_object() -> None:
    assert parse_body(json.dumps(valid_event()).encode()) == valid_event()


@pytest.mark.parametrize(
    "raw",
    [
        b"{not json",
        b"",
        b"\xff\xfe{}",
        b'{"a": NaN}',
        b'{"a": Infinity}',
        b'{"a": -Infinity}',
        b'{"a": 1, "a": 2}',
        b'{"payload": {"token": "x", "token": "y"}}',
        b"[" * 200_000 + b"]" * 200_000,
    ],
)
def test_malformed_bodies_are_invalid_json(raw: bytes) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_body(raw)

    assert caught.value.code == "invalid_json"


def test_parse_error_message_does_not_echo_the_body() -> None:
    with pytest.raises(ValidationError) as caught:
        parse_body(('{"password": "' + SECRET + '"').encode())

    assert SECRET not in str(caught.value)
