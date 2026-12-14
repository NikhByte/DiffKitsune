import json
from pathlib import Path


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_acceptance_session_has_ordered_three_step_mutation() -> None:
    cases = load_cases()
    acceptance = cases["acceptance_session"]
    events = acceptance["events"]

    assert len(events) == 3
    assert [event["seq"] for event in events] == [0, 1, 2]
    assert len({event["session_id"] for event in events}) == 1
    assert acceptance["expected_first_mutation"] == {
        "from_seq": 1,
        "to_seq": 2,
        "step": "billing_failed",
        "source_file": "file_c.py",
    }


def test_expected_diff_is_stable_and_covers_all_change_kinds() -> None:
    expected_diff = load_cases()["acceptance_session"]["expected_diff"]
    paths = [difference["path"] for difference in expected_diff]
    kinds = {difference["kind"] for difference in expected_diff}

    assert paths == sorted(paths)
    assert kinds == {"added", "removed", "type_changed"}
    assert all(difference["from_seq"] == 1 for difference in expected_diff)
    assert all(difference["to_seq"] == 2 for difference in expected_diff)
    assert all("before_present" in difference for difference in expected_diff)
    assert all("after_present" in difference for difference in expected_diff)


def test_acceptance_fixture_contains_fake_secrets_and_redaction_expectations() -> None:
    acceptance = load_cases()["acceptance_session"]
    first_payload = acceptance["events"][0]["payload"]

    assert first_payload["authorization"].startswith("Bearer ")
    assert first_payload["credentials"]["api_key"]
    assert first_payload["credentials"]["password"]
    assert first_payload["credentials"]["token"]
    assert acceptance["expected_scrubbed_values"] == {
        "/authorization": "[REDACTED]",
        "/credentials/api_key": "[REDACTED]",
        "/credentials/password": "[REDACTED]",
        "/credentials/token": "[REDACTED]",
    }


def test_out_of_order_fixture_separates_arrival_and_read_order() -> None:
    case = load_cases()["out_of_order_case"]

    assert [event["seq"] for event in case["arrival_order"]] == [2, 0, 1]
    assert case["expected_read_order"] == [0, 1, 2]


def test_list_diff_fixture_is_atomic() -> None:
    case = load_cases()["atomic_list_diff_case"]

    assert case["expected"] == [
        {
            "path": "/items",
            "kind": "changed",
            "before": ["a", "b"],
            "after": ["a", "c"],
            "before_present": True,
            "after_present": True,
        }
    ]


def test_request_cases_cover_duplicate_conflict_and_rejection() -> None:
    request_cases = load_cases()["request_cases"]
    names = {case["name"] for case in request_cases}
    statuses = {case["expected_status"] for case in request_cases}

    assert len(names) == len(request_cases)
    assert {"duplicate", "conflict", "rejected"} <= statuses
    assert all(case["expected_new_rows"] == 0 for case in request_cases)
    assert {
        "missing_session_id_is_rejected",
        "missing_payload_is_rejected",
    } <= names


def test_oversized_case_exceeds_contract_limit() -> None:
    oversized = load_cases()["generated_cases"][0]

    assert oversized["name"] == "request_larger_than_256_kib_is_rejected"
    assert oversized["generation"]["minimum_serialized_request_bytes"] > 262_144
    assert oversized["expected_http_status"] == 413
