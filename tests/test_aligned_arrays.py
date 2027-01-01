import io
import time
from pathlib import Path

from conftest import unboxed

from diffkitsune import cli, storage
from diffkitsune.diff import CHANGED, MAX_ARRAY_DEPTH, expand_arrays


def change(before, after, path="/xs") -> list[tuple]:
    difference = {"path": path, "kind": CHANGED, "before": before, "after": after,
                  "before_present": True, "after_present": True, "from_seq": 0, "to_seq": 1,
                  "step": "s", "source_file": "f.py"}
    return [(d["path"], d["kind"], d["before"], d["after"]) for d in expand_arrays(difference)]


def test_an_inserted_item_is_one_addition() -> None:
    assert change(["beta", "web"], ["beta", "signup", "web"]) == [("/xs/1", "added", None, "signup")]


def test_a_removed_item_is_one_removal() -> None:
    assert change(["a", "b", "c", "d"], ["a", "c", "d"]) == [("/xs/1", "removed", "b", None)]


def test_inserting_at_the_front_does_not_shift_everything() -> None:
    assert change([2, 3, 4], [1, 2, 3, 4]) == [("/xs/0", "added", None, 1)]


def test_replaced_items_pair_up_and_nest() -> None:
    before = [{"id": 1, "qty": 1}, {"id": 2, "qty": 5}, {"id": 3, "qty": 1}]
    after = [{"id": 1, "qty": 1}, {"id": 2, "qty": 6}, {"id": 3, "qty": 1}]

    assert change(before, after) == [("/xs/1/qty", "changed", 5, 6)]


def test_uneven_replacement_adds_or_removes_the_rest() -> None:
    assert change(["a", "x", "y", "d"], ["a", "z", "d"]) == [
        ("/xs/1", "changed", "x", "z"),
        ("/xs/2", "removed", "y", None),
    ]


def test_metadata_and_presence_flags_are_kept() -> None:
    difference = {"path": "/xs", "kind": CHANGED, "before": [1], "after": [1, 2],
                  "before_present": True, "after_present": True, "from_seq": 4, "to_seq": 5,
                  "step": "s5", "source_file": "f.py"}

    (item,) = expand_arrays(difference)

    assert item == {"path": "/xs/1", "kind": "added", "before": None, "after": 2,
                    "before_present": False, "after_present": True, "from_seq": 4, "to_seq": 5,
                    "step": "s5", "source_file": "f.py"}


def test_cli_shows_a_set_that_gains_one_tag_as_one_addition(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    for seq, tags in enumerate([["beta", "web"], ["beta", "signup", "web"]]):
        storage.insert_event(db, {"session_id": "sess_t", "session_name": "t", "seq": seq,
                                  "step": f"s{seq}", "source_file": "f.py", "payload": {"tags": tags}})
    out = io.StringIO()

    cli.main(["--db", str(db), "diff", "sess_t"], out=out)

    lines = [line.strip() for line in unboxed(out.getvalue())]
    assert '+ /tags/1  "signup"' in lines
    assert not any(line.startswith("~ /tags") for line in lines)


def test_fixed_shape_arrays_keep_the_index_view() -> None:
    assert change([" ", " ", " "], [" ", "X", " "]) == [("/xs/1", "changed", " ", "X")]


def test_very_long_arrays_are_compared_by_index(monkeypatch) -> None:
    from diffkitsune import diff

    monkeypatch.setattr(diff, "MAX_ALIGNED_ITEMS", 3)

    assert change([2, 3, 4, 5], [1, 2, 3, 4, 5]) == [
        ("/xs/0", "changed", 2, 1), ("/xs/1", "changed", 3, 2), ("/xs/2", "changed", 4, 3),
        ("/xs/3", "changed", 5, 4), ("/xs/4", "added", None, 5),
    ]


def nested(depth: int, value) -> list:
    for _ in range(depth):
        value = [value]
    return value


def test_deeply_nested_arrays_are_split_quickly() -> None:
    difference = {"path": "/a", "kind": CHANGED, "before": nested(60, 1), "after": nested(60, 2)}

    started = time.monotonic()
    (item,) = expand_arrays(difference)

    assert time.monotonic() - started < 1  # used to double with every level
    assert (item["path"], item["before"], item["after"]) == ("/a" + "/0" * 60, 1, 2)


def test_arrays_nested_past_the_limit_are_kept_whole() -> None:
    difference = {"path": "/a", "kind": CHANGED, "before": nested(900, 1), "after": nested(900, 2)}

    (item,) = expand_arrays(difference)

    assert item["path"] == "/a" + "/0" * MAX_ARRAY_DEPTH
    assert item["before"] == nested(900 - MAX_ARRAY_DEPTH, 1)
