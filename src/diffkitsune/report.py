"""The boxed report `diffkitsune diff` prints: run health, worry checks and an agent prompt.

Everything here is derived from the stored events and their diff. The same
session always gives the same report; nothing is guessed and nothing is sent.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, TextIO

from diffkitsune.cli import _count, _ignored, _place, _range_text
from diffkitsune.diff import (
    ADDED,
    CHANGED,
    FIRST_MUTATION_RANK,
    REMOVED,
    TYPE_CHANGED,
    escape_pointer_token,
    expand_arrays,
    json_type,
)

DEFAULT_WIDTH = 86  # when the output is not a terminal, so piped output never varies
MIN_WIDTH = 40
MAX_WIDTH = 120
MAX_PATH_WIDTH = 40
LISTED_CONCERNS = 3
# Stands for the --db argument in printed commands. The path itself is left
# out, so the same session reads the same from any database file.
DB_PLACEHOLDER = "DB_FILE"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_JOINERS = "\u200c\u200d"  # zero-width, and part of many emoji and scripts

Groups = Mapping[tuple, list[dict[str, Any]]]


# Text measured in terminal columns


def box_width(out: TextIO) -> int:
    """The terminal's width within sensible limits, or a fixed width for anything else."""
    isatty = getattr(out, "isatty", None)
    if not (isatty and isatty()):
        return DEFAULT_WIDTH
    columns = shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns
    return max(MIN_WIDTH, min(columns, MAX_WIDTH))


def _char_width(char: str) -> int:
    if char in _JOINERS or unicodedata.category(char) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def display_width(text: str) -> int:
    """How many terminal columns the text takes, ignoring colour codes."""
    text = _ANSI_RE.sub("", text)
    return len(text) if text.isascii() else sum(map(_char_width, text))


def clean(text: str, encoding: str = "utf-8") -> str:
    """Escape what would break a box: control and invisible characters, and
    characters the output cannot encode."""
    if not text.isprintable():
        text = "".join(
            char if char.isprintable() or char in _JOINERS or unicodedata.category(char) in ("Zs", "Cn", "Co")
            else char.encode("unicode_escape").decode("ascii")
            for char in text
        )
    return text.encode(encoding, "backslashreplace").decode(encoding)


def _take(text: str, width: int) -> str:
    """The longest start of the text that fits in `width` columns."""
    if text.isascii():
        return text[:width]
    used = 0
    for index, char in enumerate(text):
        used += _char_width(char)
        if used > width:
            return text[:index]
    return text


def _dots(style: Any) -> str:
    return "\u2026" if style.unicode else "..."


def _clip(text: str, width: int, style: Any) -> str:
    if display_width(text) <= width:
        return text
    return _take(text, width - len(_dots(style))) + _dots(style)


def _clip_start(text: str, width: int, style: Any) -> str:
    """Like _clip but keeps the end, where a path has its file name and line."""
    if display_width(text) <= width:
        return text
    return _dots(style) + _take(text[::-1], width - len(_dots(style)))[::-1]


def _wrap(text: str, width: int) -> list[str]:
    """Break text at spaces, and inside a word only when the word is too wide."""
    lines: list[str] = []
    current: str | None = None
    for word in text.split(" "):
        if current is not None and display_width(current) + 1 + display_width(word) <= width:
            current += " " + word
            continue
        if current is not None:
            lines.append(current)
        while display_width(word) > width:
            head = _take(word, width)
            lines.append(head)
            word = word[len(head):]
        current = word
    lines.append(current or "")
    return lines


def _preview(value: Any, width: int, style: Any) -> str:
    """A value as one line of JSON, cut to `width` columns."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    start = clean(text[: width * 4], style.encoding)  # a huge value is cut before it is measured
    if len(text) > width * 4:
        return _take(start, width - len(_dots(style))) + _dots(style)
    return _clip(start, width, style)


# What the report says


def _null_paths(payload: Any) -> Iterator[str]:
    """Every JSON Pointer in the payload that holds null."""
    waiting = [("", payload)]
    while waiting:
        path, value = waiting.pop()
        for key, item in value.items() if isinstance(value, dict) else enumerate(value):
            if item is None or isinstance(item, (dict, list)):
                inner = f"{path}/{escape_pointer_token(str(key))}"
                if item is None:
                    yield inner
                else:
                    waiting.append((inner, item))


def _null_since(paths: set[str], events: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """The first seq at which each path held null, for the paths that ever did.

    Each payload is walked once, whatever the number of paths, so a step that
    clears many fields of a long session stays fast.
    """
    found: dict[str, int] = {}
    if paths:
        for event in sorted(events, key=lambda event: event["seq"]):
            for path in _null_paths(event["payload"]):
                if path in paths:
                    found.setdefault(path, event["seq"])
    return found


def _brief(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= 24 else text[:21] + "..."


def _view_flags(result: Mapping[str, Any]) -> str:
    """The options that make another diff command look at the same changes."""
    flags = ""
    if result.get("path_filter") is not None:
        flags += f" --path {shlex.quote(result['path_filter'])}"
    flags += "".join(f" --ignore {shlex.quote(pattern)}" for pattern in result.get("ignored") or [])
    low, high = result.get("seq_range") or (None, None)
    if low is not None:
        flags += f" --from-seq {low}"
    if high is not None:
        flags += f" --to-seq {high}"
    return flags


def analyze_diff(
    result: dict[str, Any],
    session_name: str | None,
    event_count: int,
    expanded_groups: Groups,
    db_path: str | None = None,
    events: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Health score, concerns, what to check, and a prompt for a coding agent.

    `events` is the whole session. A field that already held null in an
    earlier event is allowed to be null again, so it raises no concern.
    """
    session_id = result["session_id"]
    score = 100
    concerns: list[dict[str, str]] = []
    fixes: list[str] = []
    deductions: list[str] = []

    def deduct(penalty: int, label: str) -> None:
        nonlocal score
        score -= penalty
        deductions.append(f"-{penalty} {label}")

    def concern(level: str, texts: list[str], noun: str) -> None:
        concerns.extend({"level": level, "text": text} for text in texts[:LISTED_CONCERNS])
        if len(texts) > LISTED_CONCERNS:
            more = _count(len(texts) - LISTED_CONCERNS, noun)
            concerns.append({"level": level, "text": f"and {more} more, listed under changes by step"})

    gaps = result.get("gaps", [])
    if gaps:
        deduct(min(30, 15 * len(gaps)), "gaps")
        for gap in gaps:  # every one: this is the only place the report names them
            text = f"gap: no events between seq {gap['after_seq']} and {gap['before_seq']}"
            concerns.append({"level": "high", "text": text})
        fixes.append("Check why a trace.capture() was dropped or skipped (timeout or exception).")

    null_drops: list[tuple[int, str, str, str, Any]] = []
    type_flips: list[tuple[str, str, str, str, str]] = []
    removals: list[tuple[str, str, str]] = []
    unknown_files = False
    for (_from_seq, to_seq, step, place), changes in expanded_groups.items():
        for change in changes:
            path, before, after = change["path"], change["before"], change["after"]
            unknown_files |= change.get("source_file") in (None, "", "<stdin>")
            if change["kind"] == REMOVED:
                removals.append((step, place, path))
            elif change["kind"] == TYPE_CHANGED and before is not None:
                if after is None:
                    null_drops.append((to_seq, step, place, path, before))
                else:
                    type_flips.append((step, place, path, json_type(before), json_type(after)))

    null_since = _null_since({drop[3] for drop in null_drops}, events)
    null_drops = [drop for drop in null_drops if null_since.get(drop[3], drop[0]) >= drop[0]]

    if null_drops:
        deduct(min(35, 15 * len(null_drops)), "null drop")
        concern("high", [
            f"{path} turned null at {step} ({place}), was {_brief(before)}"
            for _, step, place, path, before in null_drops
        ], "null drop")
        _, step, place, path, _ = null_drops[0]
        fixes.append(f"Inspect {place} around step '{step}' where {path} became null.")

    if type_flips:
        deduct(min(20, 10 * len(type_flips)), "type flip")
        concern("warn", [
            f"{path} changed type {old}->{new} at {step} ({place})"
            for step, place, path, old, new in type_flips
        ], "type flip")
        step, place, path, _, _ = type_flips[0]
        fixes.append(f"Verify whether {path} in {place} ('{step}') was meant to change type.")

    if removals:
        deduct(min(20, 8 * len(removals)), "removed")
        concern("warn", [f"{path} removed at {step} ({place})" for step, place, path in removals], "removal")
        step, place, path = removals[0]
        fixes.append(f"Confirm {path} removal at step '{step}' ({place}) is intentional.")

    if result.get("truncated"):
        deduct(5, "truncated")
        concern("info", [f"Diff truncated: {result.get('omitted', 0)} more differences omitted"], "note")
        fixes.append("Re-run with --path or a higher --max to see the omitted changes.")

    if unknown_files:
        deduct(5, "no file")
        concern("info", ["A source file is <stdin> or unknown, so there is no .py file to point to"], "note")
        fixes.append("Run from a .py file or pass source_file=fn to trace.capture() to name the file.")

    score = max(0, score)
    grade = "Healthy" if score >= 85 else "Check" if score >= 60 else "Action needed"

    program = "diffkitsune" + (f" --db {shlex.quote(db_path)}" if db_path else "")
    quoted_id = shlex.quote(session_id)
    if db_path == DB_PLACEHOLDER:
        where = f" ({DB_PLACEHOLDER} is the file given with --db)"
    else:
        where = f" (db: {db_path})" if db_path else ""
    if result["status"] == "changed":
        command = f"{program} diff {quoted_id}{_view_flags(result)}"
        ignoring = f" {_ignored(result)}" if result.get("ignored") else ""
        cli_hint = f"{command} --verbose"
        agent_prompt = (
            f"Inspect DiffKitsune session {session_id}{where}{ignoring}. "
            f"Use DiffKitsune MCP (diff_session / show_session), or if MCP is unavailable run: "
            f"`{command} --json`. "
            f"First change: {result['path']} at '{result['step']}' ({_place(result)}). "
            f"Explain if expected or a bug, and propose the minimal fix."
        )
    else:
        cli_hint = f"{program} show {quoted_id}"
        agent_prompt = (
            f"Inspect DiffKitsune session {session_id}{where} "
            f"via MCP (show_session) or run: `{cli_hint}`. "
            f"Verify all {event_count} recorded steps stayed consistent."
        )

    return {
        "score": score,
        "grade": grade,
        "deductions": deductions,
        "concerns": concerns,
        "fixes": fixes,
        "agent_prompt": agent_prompt,
        "cli_hint": cli_hint,
        "session_name": session_name or "(unnamed)",
        "session_id": session_id,
    }


# How it looks


def _health_bar(score: int, unicode_ok: bool, width: int = 10) -> str:
    filled = round(score * width / 100)
    full, empty = ("\u2588", "\u2591") if unicode_ok else ("#", "-")
    return f"[{full * filled}{empty * (width - filled)}]"


def _box(title: str, lines: list[str], inner: int, style: Any, border: str,
         title_color: str = "bold") -> list[str]:
    """Draw a border around lines that are at most `inner` columns wide."""
    tl, tr, bl, br, h, v = "\u256d\u256e\u2570\u256f\u2500\u2502" if style.unicode else "++++-|"
    fill = h * (inner - 1 - display_width(title))
    return [
        style(f"{tl}{h}", border) + style(f" {title} ", title_color) + style(f"{fill}{tr}", border),
        *(style(v, border) + f" {line}{' ' * (inner - display_width(line))} " + style(v, border)
          for line in lines),
        style(f"{bl}{h * (inner + 2)}{br}", border),
    ]


def _hanging(first: str, text: str, inner: int) -> list[str]:
    """Wrap text after a plain prefix, with later lines indented below it."""
    indent = display_width(first)
    wrapped = _wrap(text, inner - indent)
    return [first + wrapped[0], *(" " * indent + line for line in wrapped[1:])]


def _step_lines(seqs: str, step: str, place: str, inner: int, style: Any) -> list[str]:
    if display_width(f"{seqs}  {step}  {place}") <= inner:
        return [f"{style(seqs, 'dim')}  {style(step, 'bold')}  {style(place, 'dim')}"]
    return [style(line, color) for text, color in ((f"{seqs}  {step}", "bold"), (place, "dim"))
            for line in _wrap(text, inner)]


def _change_lines(change: dict[str, Any], path_width: int, inner: int, style: Any) -> list[str]:
    """One change: symbol, full path and value. A long path gets lines of its own."""
    kind = change["kind"]
    symbol, color = {
        ADDED: ("+", "green"),
        REMOVED: (style.minus, "red"),
        CHANGED: ("~", "yellow"),
        TYPE_CHANGED: ("~", "magenta"),
    }[kind]
    path = clean(change["path"], style.encoding)
    bullet = f"    {style(symbol, color, 'bold')} "
    room = inner - 6
    beside = room - path_width - 2
    own_line = display_width(path) > path_width or beside < 30
    budget = room if own_line else beside

    if kind in (ADDED, REMOVED):
        value = style(_preview(change["after" if kind == ADDED else "before"], budget, style), color)
    else:
        tag = "  (type changed)" if kind == TYPE_CHANGED else ""
        budget -= len(tag) + len(style.arrow) + 2
        before, after = (_preview(change[side], budget, style) for side in ("before", "after"))
        before = _clip(before, max(budget // 2, budget - display_width(after)), style)
        after = _clip(after, budget - display_width(before), style)
        value = (f"{style(before, 'dim')} {style(style.arrow, 'dim')} "
                 f"{style(after, 'magenta' if kind == TYPE_CHANGED else 'green')}{style(tag, 'dim')}")

    if own_line:
        first, *rest = _wrap(path, room)
        return [bullet + style(first, "cyan"), *(f"      {style(line, 'cyan')}" for line in rest),
                f"      {value}"]
    padding = " " * (path_width - display_width(path))
    return [f"{bullet}{style(path, 'cyan')}{padding}  {value}"]


def _first_mutation_box(result: dict[str, Any], path_width: int, inner: int, style: Any) -> list[str]:
    """The title names the step and file:line, shortened only when the full ones follow below."""
    step, place = clean(result["step"], style.encoding), clean(_place(result), style.encoding)
    seqs = f"seq {result['from_seq']} {style.arrow} {result['to_seq']}"
    title = f"{style.mark} First mutation  {seqs}  "
    lines: list[str] = []
    room = inner - 1 - display_width(title) - 2
    if display_width(step) + display_width(place) > room:
        lines = _step_lines(seqs, step, place, inner, style)
        if room < 24:
            title = f"{style.mark} First mutation  "
            room = inner - 1 - display_width(title) - 2
        place = _clip_start(place, max(room // 2, room - display_width(step)), style)
        step = _clip(step, room - display_width(place), style)
    first = min(expand_arrays(result),
                key=lambda change: (FIRST_MUTATION_RANK[change["kind"]], change["path"]))
    lines += _change_lines(first, path_width, inner, style)
    return _box(f"{title}{step}  {place}", lines, inner, style, "yellow", "yellow")


def _summary(result: dict[str, Any], event_count: int, groups: Groups, style: Any) -> str:
    gaps = result.get("gaps", [])
    gap_text = _count(len(gaps), "gap") if gaps else "no gaps"
    path_filter = result.get("path_filter")
    parts = [_count(event_count, "event")]
    if result["status"] == "changed":
        parts += [f"{_count(len(groups), 'step')} changed",
                  _count(sum(map(len, groups.values())), "change"), gap_text]
        if path_filter is not None:
            parts.append(f"only {path_filter}")
    else:
        what = ("every step has the same payload" if path_filter is None
                else f"nothing changed under {path_filter}")
        parts += [f"no_changes: {what}", gap_text]
    if result.get("ignored"):
        parts.append(_ignored(result))
    if "seq_range" in result:
        text = _range_text(result)
        parts.append(text if style.unicode else text.replace("\u2013", "-"))
    return f" {style.dot} ".join(parts)


def render_diff_report(
    result: dict[str, Any],
    session_name: str | None,
    event_count: int,
    expanded_groups: Groups,
    style: Any,
    box_width: int = DEFAULT_WIDTH,
    db_path: str | None = None,
    events: Iterable[Mapping[str, Any]] = (),
) -> list[str]:
    """The report's lines, each exactly `box_width` terminal columns wide."""
    inner = box_width - 4
    info = analyze_diff(result, session_name, event_count, expanded_groups, db_path, events)
    changed = result["status"] == "changed"
    score = info["score"]
    score_color = "green" if score >= 85 else "yellow" if score >= 60 else "red"

    def wrapped(text: str, *colors: str) -> list[str]:
        return [style(line, *colors) for line in _wrap(clean(text, style.encoding), inner)]

    # 1. Session, summary and health
    name, session_id = (clean(info[key], style.encoding) for key in ("session_name", "session_id"))
    if display_width(f"{name}  {session_id}") <= inner:
        header = [f"{style(name, 'bold')}  {style(session_id, 'dim')}"]
    else:
        header = [*wrapped(name, "bold"), *wrapped(session_id, "dim")]
    header += wrapped(_summary(result, event_count, expanded_groups, style), "dim")
    grade = f"{style(f'{score}%', score_color, 'bold')} {style(info['grade'], score_color)}"
    health = f"Run health: {style(_health_bar(score, style.unicode), score_color)} {grade}"
    if display_width(health) > inner:
        health = f"Run health: {grade}"
    reasons = f"({', '.join(info['deductions']) or 'clean run'})"
    if display_width(health) + 2 + len(reasons) <= inner:
        header.append(f"{health}  {style(reasons, 'dim')}")
    else:
        header += [health, *wrapped(reasons, "dim")]
    boxes = [_box("DIFFKITSUNE REPORT", header, inner, style, "cyan")]

    # 2. First mutation
    path_width = 0
    if changed:
        widest = max(display_width(clean(change["path"], style.encoding))
                     for changes in expanded_groups.values() for change in changes)
        path_width = min(widest, MAX_PATH_WIDTH, inner // 2)
        boxes.append(_first_mutation_box(result, path_width, inner, style))

    # 3. Concerns
    worry: list[str] = []
    badges = {"high": ("[HIGH]", "red"), "warn": ("[WARN]", "yellow"), "info": ("[INFO]", "cyan")}
    for item in info["concerns"]:
        badge, color = badges[item["level"]]
        first, *rest = _hanging(f"{badge} ", clean(item["text"], style.encoding), inner)
        worry += [style(badge, color, "bold") + first[len(badge):], *rest]
    if not worry:
        check = "\u2713" if style.unicode else "OK"
        worry = wrapped(f"{check} Nothing alarming detected in this run.", "green", "bold")
    if info["fixes"]:
        worry += ["", style("What to check / fix:", "bold")]
        for fix in info["fixes"]:
            worry += _hanging(f"  {style(style.mark, 'cyan')} ", clean(fix, style.encoding), inner)
    border = "green" if not info["concerns"] else "red" if score < 60 else "yellow"
    boxes.append(_box("THINGS TO WORRY ABOUT", worry, inner, style, border))

    # 4. Every change
    if changed:
        steps: list[str] = []
        for (from_seq, to_seq, step, place), changes in expanded_groups.items():
            if steps:
                steps.append("")
            steps += _step_lines(f"{from_seq} {style.arrow} {to_seq}", clean(step, style.encoding),
                                 clean(place, style.encoding), inner, style)
            for change in changes:
                steps += _change_lines(change, path_width, inner, style)
        if result["truncated"]:
            steps += ["", *wrapped(f"... truncated: {result['omitted']} more differences not shown", "dim")]
        boxes.append(_box("CHANGES BY STEP", steps, inner, style, "dim"))

    # 5. Handoff
    share = [style("Paste into your coding agent:", "dim"), *wrapped(info["agent_prompt"], "cyan"), "",
             *wrapped(f"Full raw values: {info['cli_hint']}")]
    boxes.append(_box("SHARE WITH CODING AGENT", share, inner, style, "cyan"))

    lines = boxes[0]
    for box in boxes[1:]:
        lines += ["", *box]
    return lines
