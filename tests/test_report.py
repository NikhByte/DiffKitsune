"""The boxed diff report: health score, worry checks, agent prompt and layout."""

import io
import os
import shlex
from pathlib import Path

import pytest
from conftest import box, unboxed

from diffkitsune import cli, storage
from diffkitsune.report import (
    DEFAULT_WIDTH,
    MAX_WIDTH,
    MIN_WIDTH,
    analyze_diff,
    box_width,
    clean,
    display_width,
    render_diff_report,
)


def _changed(kind="type_changed", before="admin", after=None, source_file="billing.py", **extra):
    change = {
        "from_seq": 1, "to_seq": 2, "step": "billing_failed", "source_file": source_file, "source_line": 42,
        "path": "/user/role", "kind": kind, "before": before, "after": after,
        "before_present": True, "after_present": True,
    }
    return {"status": "changed", "session_id": "sess_demo1234", **change, "differences": [change],
            "gaps": [], "truncated": False, "omitted": 0, **extra}


def _groups(result):
    return cli._changes(result["differences"])


def _analyze(result, **options):
    return analyze_diff(result, "checkout", 3, _groups(result), **options)


def _event(seq, payload, step=None, source_file="app.py", line=42, name="demo"):
    return {"session_id": "sess_r", "session_name": name, "seq": seq, "step": step or f"s{seq}",
            "source_file": source_file, "source_line": line, "payload": payload}


@pytest.fixture
def diff(tmp_path: Path):
    """Store events and return what `diffkitsune diff` prints for them."""
    def run(events, *argv, out=None):
        db = tmp_path / "report.db"
        storage.init_db(db)
        storage.insert_events(db, events)
        out = out or io.StringIO()
        assert cli.main(["--db", str(db), "diff", "sess_r", *argv], out=out) == 0
        return out.getvalue()

    return run


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _assert_aligned(output: str, width: int) -> None:
    for line in output.splitlines():
        assert line == "" or display_width(line) == width, line
        assert line[:1] in ("", *"\u256d\u2502\u2570") and line[-1:] in ("", *"\u256e\u2502\u256f")


# Health and concerns


def test_clean_run_scores_100_and_reports_no_concerns():
    result = {"status": "no_changes", "session_id": "sess_ok", "gaps": []}
    info = analyze_diff(result, "checkout", 4, {})
    assert (info["score"], info["grade"], info["concerns"]) == (100, "Healthy", [])
    assert "show_session" in info["agent_prompt"]


def test_null_drop_and_gap_lower_health_and_populate_fixes():
    info = _analyze(_changed(gaps=[{"after_seq": 0, "before_seq": 2}], truncated=True, omitted=3))
    assert (info["score"], info["grade"]) == (65, "Check")
    texts = [(c["level"], c["text"]) for c in info["concerns"]]
    assert ("high", "gap: no events between seq 0 and 2") in texts
    assert ("high", '/user/role turned null at billing_failed (billing.py:42), was "admin"') in texts
    assert any("billing.py:42" in fix for fix in info["fixes"])
    assert "diff_session" in info["agent_prompt"] and "(billing.py:42)" in info["agent_prompt"]


def test_type_flips_use_json_type_names():
    info = _analyze(_changed(before="5", after=5))
    assert info["concerns"][0]["text"].startswith("/user/role changed type string->number at billing_failed")


@pytest.mark.parametrize("source_file", ["<stdin>", None])
def test_a_source_that_is_not_a_file_adds_a_note(source_file):
    info = _analyze(_changed(kind="changed", before=1, after=2, source_file=source_file))
    assert info["score"] == 95
    assert [c["level"] for c in info["concerns"]] == ["info"]


def test_a_field_that_started_as_null_may_be_null_again(diff):
    phases = [None, "start", None, "stop", None]
    output = diff([_event(seq, {"phase": phase}) for seq, phase in enumerate(phases)])
    assert "[HIGH]" not in output and "null drop" not in output
    assert "Run health: [██████████] 100%" in output


def test_a_field_that_never_was_null_is_flagged_only_the_first_time(diff):
    roles = ["admin", None, "admin", None]
    output = diff([_event(seq, {"user": {"role": role}}) for seq, role in enumerate(roles)])
    assert output.count("[HIGH]") == 1
    assert "/user/role turned null at s1 (app.py:42)" in output


def test_an_earlier_null_counts_when_it_is_outside_the_range_or_in_a_replaced_parent(diff):
    payloads = [{"job": {"phase": None}}, {"n": 1}, {"job": {"phase": "start"}}, {"job": {"phase": None}}]
    events = [_event(seq, payload) for seq, payload in enumerate(payloads)]
    assert "[HIGH]" not in diff(events)
    assert "[HIGH]" not in diff(events, "--from-seq", "2")


def test_earlier_nulls_are_found_in_arrays_and_under_escaped_keys(diff):
    payloads = [{"a/b": [{"m~n": value}]} for value in (None, "x", None)]
    assert "[HIGH]" not in diff([_event(seq, payload) for seq, payload in enumerate(payloads)])


def test_every_gap_is_listed_and_long_lists_of_concerns_say_how_many_are_left_out(diff):
    events = [_event(seq * 2, {f"k{i}": i for i in range(5)} if seq == 0 else {}) for seq in range(6)]
    output = diff(events)
    assert output.count("gap: no events between seq") == 5
    worries = "\n".join(box(output, "THINGS TO WORRY ABOUT"))
    assert worries.count("removed at s2") == 3 and "and 2 removals more" in worries


# Commands


def test_agent_prompt_includes_custom_db_and_cli_fallback():
    info = _analyze(_changed(), db_path="/tmp/my data/custom.db")
    assert "(db: /tmp/my data/custom.db)" in info["agent_prompt"]
    assert "`diffkitsune --db '/tmp/my data/custom.db' diff sess_demo1234 --json`" in info["agent_prompt"]
    assert info["cli_hint"] == "diffkitsune --db '/tmp/my data/custom.db' diff sess_demo1234 --verbose"


def test_commands_repeat_the_filters():
    info = _analyze(_changed(path_filter="/rows/*/a", ignored=["/at"], seq_range=[1, 9]))
    command = "diffkitsune diff sess_demo1234 --path '/rows/*/a' --ignore /at --from-seq 1 --to-seq 9"
    assert info["cli_hint"] == f"{command} --verbose"
    args = cli.build_parser().parse_args(shlex.split(info["cli_hint"])[1:])
    assert (args.path, args.ignore, args.from_seq, args.to_seq) == ("/rows/*/a", ["/at"], 1, 9)


def test_commands_name_a_database_from_the_environment_but_not_from_the_option(
    private_database: Path, tmp_path: Path, monkeypatch
):
    storage.resolve_db_path()
    storage.init_db(private_database)
    storage.insert_events(private_database, [_event(0, {"n": 1}), _event(1, {"n": 2})])

    def share(*argv):
        out = io.StringIO()
        cli.main([*argv, "diff", "sess_r"], out=out)
        return "".join(box(out.getvalue(), "SHARE WITH CODING AGENT"))

    assert str(private_database) in share().replace(" ", "")
    by_option = share("--db", str(private_database))
    assert str(private_database) not in by_option
    assert "diffkitsune --db DB_FILE diff" in by_option and "the file given with --db" in by_option
    monkeypatch.delenv("DIFFKITSUNE_DB")
    monkeypatch.setenv("HOME", str(tmp_path))
    default = tmp_path / ".diffkitsune" / "diffkitsune.db"
    default.parent.mkdir()
    private_database.rename(default)
    assert "--db" not in share()


# Layout


def test_report_contains_all_boxes_in_order(diff):
    output = diff([_event(0, {"role": "admin"}), _event(1, {"role": None})])
    titles = ["DIFFKITSUNE REPORT", "First mutation", "THINGS TO WORRY ABOUT", "CHANGES BY STEP",
              "SHARE WITH CODING AGENT"]
    places = [output.index(title) for title in titles]
    assert places == sorted(places)
    assert "What to check / fix:" in output
    _assert_aligned(output, DEFAULT_WIDTH)


def test_an_added_field_is_shown_as_added_in_the_first_mutation(diff):
    assert box(diff([_event(0, {}), _event(1, {"new": 1})]), "First mutation") == ["    + /new  1"]


AWKWARD = [
    _event(0, {"名前": "アリス" * 30, "a\nb": 1, "deep": {"p" * 90: 1, "q" * 90: "x"}, "fox": "🦊"},
           name="tab\there"),
    _event(1, {"名前": "ボブ" * 30, "a\nb": "\u202e\x7f\x9b", "deep": {"p" * 90: 2}, "fox": "🦊🦊",
               "e\u0301": 1},
           step="line\nbreak\r" + "步" * 60, source_file="/srv/" + "長い/" * 40 + "app.py", name="tab\there"),
    _event(3, {"名前": None, "a\nb": [1, {"z": "👩\u200d💻"}]}, step="\x1b[31mred", source_file=None,
           line=None, name="tab\there"),
]


def test_borders_stay_aligned_with_wide_and_control_characters(diff):
    output = diff(AWKWARD)
    _assert_aligned(output, DEFAULT_WIDTH)
    assert "\x1b" not in output and "\t" not in output and "\u202e" not in output and "\x7f" not in output
    assert "tab\\there" in output and "/a\\nb" in output
    [title] = [line for line in output.splitlines() if "First mutation" in line]
    assert "app.py:42" in title and "line\\nbreak" in title
    text = "".join(line.strip() for line in unboxed(output))
    assert "/deep/" + "p" * 90 in text and "/deep/" + "q" * 90 in text  # long paths are never cut


@pytest.mark.parametrize("width", [MIN_WIDTH, 57, 80, MAX_WIDTH])
@pytest.mark.parametrize("colour", [True, False])
def test_the_report_fits_the_terminal(diff, monkeypatch, width, colour):
    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.delenv("NO_COLOR", raising=False)
    if not colour:
        monkeypatch.setenv("NO_COLOR", "1")
    output = diff(AWKWARD, out=_Terminal())
    assert ("\x1b[" in output) is colour
    for line in output.splitlines():
        assert line == "" or display_width(line) == width, line


def test_width_limits(monkeypatch):
    for columns, expected in (("10", MIN_WIDTH), ("100", 100), ("500", MAX_WIDTH)):
        monkeypatch.setenv("COLUMNS", columns)
        assert box_width(_Terminal()) == expected
        assert box_width(io.StringIO()) == DEFAULT_WIDTH


def test_huge_seq_numbers_still_leave_room_for_the_step_and_file(diff):
    low = 2**62
    output = diff([_event(low, {"n": 1}), _event(low + 1, {"n": 2}, step="billing_failed")])
    _assert_aligned(output, DEFAULT_WIDTH)
    [title] = [line for line in output.splitlines() if "First mutation" in line]
    assert "billing_failed" in title and "app.py:42" in title


def test_long_values_are_cut_and_both_sides_stay_visible(diff):
    [line] = box(diff([_event(0, {"v": "x" * 9000}), _event(1, {"v": "short"})]), "First mutation")
    assert line.endswith('xxx… → "short"')
    [line] = box(diff([_event(2, {"v": "y" * 50}), _event(3, {"v": "z" * 9000})], "--from-seq", "2"),
                 "First mutation")
    assert '"yyy' in line and '"zzz' in line and line.count("…") == 2


def test_no_changes_report(diff):
    same = [_event(0, {"n": 1}), _event(1, {"n": 1})]
    output = diff(same)
    assert "no_changes: every step has the same payload" in output and "First mutation" not in output
    assert "Nothing alarming detected" in output
    assert "recorded steps stayed consistent" in " ".join(unboxed(output))
    assert "nothing changed under /x" in diff(same, "--path", "/x")


def test_an_ascii_stream_gets_only_ascii(tmp_path):
    db = tmp_path / "ascii.db"
    storage.init_db(db)
    storage.insert_events(db, AWKWARD)
    for argv in (["--from-seq", "0", "--to-seq", "3"], ["--path", "/nothing"]):
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        assert cli.main(["--db", str(db), "diff", "sess_r", *argv], out=out) == 0
        text = out.buffer.getvalue().decode("ascii")
        assert {len(line) for line in text.splitlines()} == {0, DEFAULT_WIDTH}
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    cli.main(["--db", str(db), "diff", "sess_r", "--from-seq", "0", "--to-seq", "3"], out=out)
    assert "| seq 0-3" in out.buffer.getvalue().decode("ascii")


def test_clean_keeps_emoji_joiners_and_escapes_the_rest():
    assert clean("👩\u200d💻 é") == "👩\u200d💻 é"
    assert clean("a\tb\x00\u2028\ud800") == "a\\tb\\x00\\u2028\\ud800"
    assert clean("é→", "latin-1") == "é\\u2192"
    texts = ("abc", "日本", "🦊", "e\u0301", "\x1b[1mx\x1b[0m")
    assert [display_width(text) for text in texts] == [3, 4, 2, 1, 1]


def test_rendering_needs_only_a_result():
    result = _changed()
    lines = render_diff_report(result, None, 3, _groups(result), cli._Style(io.StringIO()))
    assert "(unnamed)  sess_demo1234" in "\n".join(lines)
    assert os.linesep not in "".join(lines)
