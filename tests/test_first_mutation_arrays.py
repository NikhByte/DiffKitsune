"""The first mutation when one step both changes a value and edits an array."""

from diffkitsune.compare import compare_sessions
from diffkitsune.diff import diff_session


def _events(session_id, payloads):
    return [
        {"session_id": session_id, "session_name": "s", "seq": seq, "step": f"step_{seq}",
         "source_file": "app.py", "created_at_utc": "2026-12-21T00:00:00.000Z", "payload": payload}
        for seq, payload in enumerate(payloads)
    ]


BEFORE = {"items": [{"sku": "A"}, {"sku": "B"}], "user": {"role": "member"}}
DROPPED = {"items": [{"sku": "B"}], "user": {"role": None}}


def test_changed_value_beats_an_array_that_only_lost_an_item():
    result = diff_session("s1", _events("s1", [BEFORE, DROPPED]))
    assert result["path"] == "/user/role"
    assert result["kind"] == "type_changed"


def test_array_that_only_gained_an_item_ranks_as_an_addition():
    after = {"items": [{"sku": "A"}, {"sku": "B"}, {"sku": "C"}], "zone": "x"}
    result = diff_session("s1", _events("s1", [{"items": BEFORE["items"]}, after]))
    assert result["path"] == "/items"


def test_array_with_a_changed_item_still_counts_as_a_change():
    after = {"items": [{"sku": "A"}, {"sku": "Z"}], "user": {"role": None}}
    result = diff_session("s1", _events("s1", [BEFORE, after]))
    assert result["path"] == "/items"


def test_compare_picks_the_changed_value_too():
    result = compare_sessions("a", _events("a", [BEFORE]), "b", _events("b", [DROPPED]))
    assert result["first_divergence"]["path"] == "/user/role"
