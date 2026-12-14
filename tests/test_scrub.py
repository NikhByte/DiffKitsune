import copy
import json
from pathlib import Path

from diffkitsune.scrub import REDACTED, scrub


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def value_at(document: dict, pointer: str):
    for part in pointer.lstrip("/").split("/"):
        document = document[part]
    return document


def test_acceptance_payload_matches_expected_scrubbed_values() -> None:
    acceptance = load_cases()["acceptance_session"]
    payload = acceptance["events"][0]["payload"]

    scrubbed = scrub(payload)

    for pointer, expected in acceptance["expected_scrubbed_values"].items():
        assert value_at(scrubbed, pointer) == expected
    assert scrubbed["user"] == payload["user"]


def test_keys_match_exactly_in_any_case() -> None:
    payload = {
        "Authorization": "basic abc",
        "API_KEY": "abc",
        "ApiKey": "abc",
        "Refresh_Token": "abc",
        "token_count": 3,
        "password_hint": "favourite colour",
        "secretary": "Ada",
    }

    assert scrub(payload) == {
        "Authorization": REDACTED,
        "API_KEY": REDACTED,
        "ApiKey": REDACTED,
        "Refresh_Token": REDACTED,
        "token_count": 3,
        "password_hint": "favourite colour",
        "secretary": "Ada",
    }


def test_secret_key_replaces_a_whole_object_or_list() -> None:
    payload = {"client_secret": {"value": "abc"}, "secret": ["a", "b"]}

    assert scrub(payload) == {"client_secret": REDACTED, "secret": REDACTED}


def test_bearer_strings_are_redacted_under_any_key_and_inside_lists() -> None:
    payload = {
        "header": "Bearer abc",
        "nested": {"forwarded": "bearer xyz"},
        "items": ["ok", "BEARER def", {"auth": "Bearer ghi"}],
    }

    assert scrub(payload) == {
        "header": REDACTED,
        "nested": {"forwarded": REDACTED},
        "items": ["ok", REDACTED, {"auth": REDACTED}],
    }


def test_strings_that_only_resemble_bearer_are_kept() -> None:
    payload = {"a": "Bearer", "b": "Bearerabc", "c": "the Bearer abc", "d": ""}

    assert scrub(payload) == payload


def test_unrelated_values_are_unchanged() -> None:
    payload = {
        "id": 482,
        "ratio": 0.5,
        "active": True,
        "role": None,
        "tags": ["a", 1, None, False],
        "user": {"plan": "pro", "limits": {"daily": 10}},
    }

    assert scrub(payload) == payload


def test_input_is_not_modified() -> None:
    payload = load_cases()["acceptance_session"]["events"][0]["payload"]
    original = copy.deepcopy(payload)

    scrub(payload)

    assert payload == original
