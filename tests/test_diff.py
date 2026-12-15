import ast
import json
import random
from pathlib import Path

import pytest

import diffkitsune.diff as diff_module
from diffkitsune.diff import DEFAULT_MAX_DIFFERENCES, diff_payloads, diff_session

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def make_events(*payloads: dict, seqs: list[int] | None = None) -> list[dict]:
    seqs = seqs if seqs is not None else list(range(len(payloads)))
    return [
        {"seq": seq, "step": f"step_{seq}", "source_file": f"file_{seq}.py", "payload": payload}
        for seq, payload in zip(seqs, payloads, strict=True)
    ]


def only(before: dict, after: dict) -> dict:
    (difference,) = diff_payloads(before, after)
    return difference


# Fixtures


def test_acceptance_session_matches_expected_diff_exactly() -> None:
    acceptance = load_cases()["acceptance_session"]

    result = diff_session(acceptance["session_id"], acceptance["events"])

    assert result["status"] == "changed"
    assert result["differences"] == acceptance["expected_diff"]
    assert result["gaps"] == []
    assert result["truncated"] is False
    assert result["omitted"] == 0


def test_acceptance_first_mutation_prefers_a_changed_value_in_the_first_transition() -> None:
    acceptance = load_cases()["acceptance_session"]

    result = diff_session(acceptance["session_id"], acceptance["events"])

    for field, value in acceptance["expected_first_mutation"].items():
        assert result[field] == value
    # /user/discount (added) sorts first by path, but the changed value wins.
    assert result["path"] == "/user/role"
    assert result["kind"] == "type_changed"
    assert [d["path"] for d in result["differences"]] == [
        "/user/discount", "/user/plan", "/user/role"
    ]


def _first(before: dict, after: dict) -> tuple[str, str]:
    events = [
        {"seq": 0, "step": "a", "source_file": None, "payload": before},
        {"seq": 1, "step": "b", "source_file": None, "payload": after},
    ]
    result = diff_session("s", events)
    return result["path"], result["kind"]


def test_first_mutation_prefers_removed_over_added() -> None:
    assert _first({"b": 1}, {"a": 1}) == ("/b", "removed")


def test_first_mutation_falls_back_to_added() -> None:
    assert _first({}, {"b": 1, "a": 2}) == ("/a", "added")


def test_first_mutation_never_skips_an_earlier_transition() -> None:
    events = [
        {"seq": 0, "step": "a", "source_file": None, "payload": {"x": 1}},
        {"seq": 1, "step": "b", "source_file": None, "payload": {"x": 1, "new": True}},
        {"seq": 2, "step": "c", "source_file": None, "payload": {"x": 2, "new": True}},
    ]
    result = diff_session("s", events)
    assert (result["to_seq"], result["path"], result["kind"]) == (1, "/new", "added")


def test_atomic_list_fixture() -> None:
    case = load_cases()["atomic_list_diff_case"]

    assert diff_payloads(case["before"], case["after"]) == case["expected"]


# Kinds and presence


def test_string_to_null_is_type_changed() -> None:
    assert only({"role": "admin"}, {"role": None}) == {
        "path": "/role",
        "kind": "type_changed",
        "before": "admin",
        "after": None,
        "before_present": True,
        "after_present": True,
    }


def test_removed_field_and_field_set_to_null_are_different() -> None:
    removed = only({"a": None}, {})
    became_null = only({"a": 1}, {"a": None})

    assert removed["kind"] == "removed"
    assert (removed["before_present"], removed["after_present"]) == (True, False)
    assert became_null["kind"] == "type_changed"
    assert (became_null["before_present"], became_null["after_present"]) == (True, True)


def test_added_field_uses_null_placeholder_with_presence_false() -> None:
    assert only({}, {"a": None}) == {
        "path": "/a",
        "kind": "added",
        "before": None,
        "after": None,
        "before_present": False,
        "after_present": True,
    }


def test_same_type_new_value_is_changed() -> None:
    assert only({"plan": "pro"}, {"plan": "free"})["kind"] == "changed"


def test_nested_objects_recurse_to_the_changed_leaf() -> None:
    difference = only({"user": {"address": {"city": "Pune"}}}, {"user": {"address": {"city": "Delhi"}}})

    assert difference["path"] == "/user/address/city"


def test_object_to_array_is_type_changed() -> None:
    assert only({"a": {}}, {"a": []})["kind"] == "type_changed"


def test_equal_payloads_have_no_differences() -> None:
    payload = {"a": [1, {"b": None}], "c": {"d": True}}

    assert diff_payloads(payload, json.loads(json.dumps(payload))) == []


# D4: numbers


def test_int_to_float_is_changed_not_type_changed() -> None:
    assert only({"n": 1}, {"n": 1.0})["kind"] == "changed"


@pytest.mark.parametrize("before, after", [(1, True), (0, False), (True, 1)])
def test_bool_is_never_a_number(before, after) -> None:
    assert only({"n": before}, {"n": after})["kind"] == "type_changed"


def test_list_with_int_and_float_items_is_changed() -> None:
    assert only({"a": [1]}, {"a": [1.0]})["kind"] == "changed"


# D5: whole objects


def test_added_object_is_one_difference() -> None:
    assert diff_payloads({}, {"user": {"id": 1, "role": "admin"}}) == [
        {
            "path": "/user",
            "kind": "added",
            "before": None,
            "after": {"id": 1, "role": "admin"},
            "before_present": False,
            "after_present": True,
        }
    ]


def test_removed_object_is_one_difference() -> None:
    (difference,) = diff_payloads({"user": {"id": 1}}, {})

    assert (difference["path"], difference["kind"], difference["before"]) == (
        "/user",
        "removed",
        {"id": 1},
    )


# JSON Pointer paths


def test_slash_and_tilde_in_keys_are_escaped() -> None:
    paths = [d["path"] for d in diff_payloads({}, {"a/b": 1, "m~n": 2, "~/": 3})]

    assert paths == ["/a~1b", "/m~0n", "/~0~1"]


def test_sort_uses_the_full_escaped_path() -> None:
    # Key order would put "/a/x" first; the full path puts "/a!" first.
    paths = [d["path"] for d in diff_payloads({"a": {"x": 1}}, {"a": {"x": 2}, "a!": 1})]

    assert paths == ["/a!", "/a/x"]


# Session results


def test_no_events_is_not_found() -> None:
    assert diff_session("missing", []) == {"status": "not_found", "session_id": "missing"}


def test_one_event_is_insufficient_data() -> None:
    assert diff_session("s", make_events({"a": 1})) == {
        "status": "insufficient_data",
        "session_id": "s",
    }


def test_identical_events_are_no_changes() -> None:
    assert diff_session("s", make_events({"a": 1}, {"a": 1}, {"a": 1})) == {
        "status": "no_changes",
        "session_id": "s",
        "gaps": [],
    }


def test_differences_sort_by_seq_before_path() -> None:
    events = make_events({"z": 1, "a": 1}, {"z": 2, "a": 1}, {"z": 2, "a": 2})

    result = diff_session("s", events)

    assert [(d["to_seq"], d["path"]) for d in result["differences"]] == [(1, "/z"), (2, "/a")]
    assert (result["to_seq"], result["path"]) == (1, "/z")


def test_each_difference_names_the_destination_step_and_file() -> None:
    result = diff_session("s", make_events({"a": 1}, {"a": 2}))

    (difference,) = result["differences"]
    assert (difference["from_seq"], difference["to_seq"]) == (0, 1)
    assert (difference["step"], difference["source_file"]) == ("step_1", "file_1.py")


# D7: gaps


def test_gaps_are_reported_and_neighbours_still_compared() -> None:
    events = make_events({"a": 0}, {"a": 2}, {"a": 5}, seqs=[0, 2, 5])

    result = diff_session("s", events)

    assert result["gaps"] == [
        {"after_seq": 0, "before_seq": 2},
        {"after_seq": 2, "before_seq": 5},
    ]
    assert [(d["from_seq"], d["to_seq"]) for d in result["differences"]] == [(0, 2), (2, 5)]


def test_gaps_are_reported_when_nothing_changed() -> None:
    result = diff_session("s", make_events({"a": 1}, {"a": 1}, seqs=[0, 3]))

    assert result["gaps"] == [{"after_seq": 0, "before_seq": 3}]


def test_repeated_seq_is_an_error() -> None:
    with pytest.raises(ValueError):
        diff_session("s", make_events({"a": 1}, {"a": 2}, seqs=[1, 1]))


# D6: bound


def test_results_over_the_bound_are_truncated_with_omitted_count() -> None:
    before = {f"k{i}": 0 for i in range(5)}
    after = {f"k{i}": 1 for i in range(5)}

    result = diff_session("s", make_events(before, after), max_differences=2)

    assert [d["path"] for d in result["differences"]] == ["/k0", "/k1"]
    assert result["truncated"] is True
    assert result["omitted"] == 3
    assert result["path"] == "/k0"


def test_default_bound_is_1000() -> None:
    before = {f"k{i:04d}": 0 for i in range(1001)}
    after = {f"k{i:04d}": 1 for i in range(1001)}

    result = diff_session("s", make_events(before, after))

    assert DEFAULT_MAX_DIFFERENCES == 1000
    assert len(result["differences"]) == 1000
    assert result["omitted"] == 1


@pytest.mark.parametrize("bound", [0, -1])
def test_bound_below_one_is_rejected(bound: int) -> None:
    with pytest.raises(ValueError):
        diff_session("s", make_events({"a": 1}, {"a": 2}), max_differences=bound)


# Determinism


def test_shuffled_input_gives_identical_output() -> None:
    acceptance = load_cases()["acceptance_session"]
    expected = diff_session(acceptance["session_id"], acceptance["events"])
    rng = random.Random(0)

    for _ in range(10):
        events = list(acceptance["events"])
        rng.shuffle(events)
        assert diff_session(acceptance["session_id"], events) == expected


def test_diff_module_does_not_import_sqlite() -> None:
    tree = ast.parse(Path(diff_module.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in getattr(node, "names", [])
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }

    assert not imported & {"sqlite3", "diffkitsune"}
