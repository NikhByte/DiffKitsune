"""Tests for the boxed diff report, health score, worry checks, and agent prompt."""

import io

from diffkitsune.cli import _Style
from diffkitsune.report import analyze_diff, render_diff_report


def _base_changed_result(kind="type_changed", before="admin", after=None, gaps=None, truncated=False):
    return {
        "status": "changed",
        "session_id": "sess_demo1234",
        "from_seq": 1,
        "to_seq": 2,
        "step": "billing_failed",
        "source_file": "billing.py",
        "path": "/user/role",
        "kind": kind,
        "before": before,
        "after": after,
        "before_present": True,
        "after_present": True,
        "differences": [{
            "from_seq": 1, "to_seq": 2, "step": "billing_failed", "source_file": "billing.py",
            "path": "/user/role", "kind": kind, "before": before, "after": after,
            "before_present": True, "after_present": True,
        }],
        "gaps": gaps or [],
        "truncated": truncated,
        "omitted": 3 if truncated else 0,
    }


def test_clean_run_scores_100_and_reports_no_concerns():
    result = {
        "status": "no_changes",
        "session_id": "sess_ok",
        "differences": [],
        "gaps": [],
        "truncated": False,
    }
    info = analyze_diff(result, "checkout", 4, {})
    assert info["score"] == 100
    assert info["grade"] == "Healthy"
    assert info["concerns"] == []
    assert "show_session" in info["agent_prompt"]


def test_null_drop_and_gap_lower_health_and_populate_fixes():
    result = _base_changed_result(
        kind="type_changed", before="admin", after=None,
        gaps=[{"after_seq": 0, "before_seq": 2}], truncated=True,
    )
    groups = {(1, 2, "billing_failed", "billing.py"): result["differences"]}
    info = analyze_diff(result, "checkout", 3, groups)
    assert info["score"] == 65
    assert info["grade"] == "Check"
    assert any(c["level"] == "high" and "null" in c["text"] for c in info["concerns"])
    assert any("gap: no events between seq 0 and 2" in c["text"] for c in info["concerns"])
    assert any("billing.py" in f for f in info["fixes"])
    assert "diff_session" in info["agent_prompt"]


def test_render_diff_report_contains_all_boxes():
    result = _base_changed_result()
    groups = {(1, 2, "billing_failed", "billing.py"): result["differences"]}
    out = "\n".join(render_diff_report(result, "checkout", 3, groups, _Style(io.StringIO())))
    for title in (
        "DIFFKITSUNE REPORT",
        "First mutation",
        "THINGS TO WORRY ABOUT",
        "CHANGES BY STEP",
        "SHARE WITH CODING AGENT",
    ):
        assert title in out
    assert "Run health:" in out
    assert "What to check / fix:" in out
    assert "diffkitsune diff sess_demo1234 --verbose" in out


def test_stdin_file_adds_info_note():
    result = _base_changed_result(kind="changed", before=1, after=2)
    result["source_file"] = "<stdin>"
    result["differences"][0]["source_file"] = "<stdin>"
    groups = {(1, 2, "step_a", "<stdin>"): result["differences"]}
    info = analyze_diff(result, "demo", 2, groups)
    assert info["score"] == 95
    assert any("<stdin>" in c["text"] for c in info["concerns"])


def test_agent_prompt_includes_custom_db_and_cli_fallback():
    result = _base_changed_result()
    groups = {(1, 2, "billing_failed", "billing.py"): result["differences"]}
    info = analyze_diff(result, "checkout", 3, groups, db_path="/tmp/custom.db")
    assert "/tmp/custom.db" in info["agent_prompt"]
    assert "diffkitsune --db /tmp/custom.db diff sess_demo1234 --json" in info["agent_prompt"]
    assert "diffkitsune --db /tmp/custom.db diff sess_demo1234 --verbose" == info["cli_hint"]
