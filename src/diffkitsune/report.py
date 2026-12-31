"""Deterministic run-health summary, worry checks, and coding-agent handoff card.

Everything here is derived strictly from the stored diff result — no heuristics
pretending to be AI analysis, and no network or LLM calls.
"""

from __future__ import annotations

import json
import re
from typing import Any

from diffkitsune.diff import CHANGED, FIRST_MUTATION_RANK, REMOVED, TYPE_CHANGED, expand_arrays

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _visible_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _visible_len(text))


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "\u2026"


def short_json(value: Any, limit: int = 64) -> str:
    """Compact single-line JSON preview for box layouts."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return _clip(text, limit)


def _is_unknown_file(source_file: str | None) -> bool:
    return not source_file or source_file in ("<stdin>", "(unknown file)")


def analyze_diff(
    result: dict[str, Any],
    session_name: str | None,
    event_count: int,
    expanded_groups: dict[tuple, list[dict[str, Any]]],
    db_path: str | None = None,
) -> dict[str, Any]:
    """Build deterministic health score, concerns, fixes, and agent prompt."""
    status = result.get("status")
    session_id = result["session_id"]
    gaps = result.get("gaps", [])
    truncated = bool(result.get("truncated"))

    score = 100
    concerns: list[dict[str, str]] = []
    fixes: list[str] = []
    deductions: list[str] = []

    if gaps:
        penalty = min(30, 15 * len(gaps))
        score -= penalty
        deductions.append(f"-{penalty} gaps")
        for gap in gaps[:3]:
            concerns.append({
                "level": "high",
                "text": f"gap: no events between seq {gap['after_seq']} and {gap['before_seq']}",
            })
        fixes.append("Check why a trace.capture() was dropped or skipped (server timeout or exception).")

    null_drops: list[tuple[str, str, str, str]] = []
    type_flips: list[tuple[str, str, str, str, str]] = []
    removals: list[tuple[str, str, str]] = []
    unknown_files = False

    if status == "changed":
        for (_from_seq, _to_seq, step, source_file), changes in expanded_groups.items():
            if _is_unknown_file(source_file):
                unknown_files = True
            for change in changes:
                kind = change["kind"]
                path = change["path"]
                before = change.get("before")
                after = change.get("after")
                if kind == TYPE_CHANGED:
                    if before is not None and after is None:
                        null_drops.append((step, source_file, path, short_json(before, 24)))
                    elif before is not None and after is not None:
                        type_flips.append((
                            step, source_file, path,
                            type(before).__name__, type(after).__name__,
                        ))
                elif kind == REMOVED:
                    removals.append((step, source_file, path))

    if null_drops:
        penalty = min(35, 15 * len(null_drops))
        score -= penalty
        deductions.append(f"-{penalty} null drop")
        for step, src, path, prev in null_drops[:3]:
            concerns.append({
                "level": "high",
                "text": f"{path} turned null at {step} ({src}), was {prev}",
            })
        step, src, path, _ = null_drops[0]
        fixes.append(f"Inspect {src} around step '{step}' where {path} became null.")

    if type_flips:
        penalty = min(20, 10 * len(type_flips))
        score -= penalty
        deductions.append(f"-{penalty} type flip")
        for step, src, path, old_t, new_t in type_flips[:3]:
            concerns.append({
                "level": "warn",
                "text": f"{path} changed type {old_t}->{new_t} at {step} ({src})",
            })
        step, src, path, _, _ = type_flips[0]
        fixes.append(f"Verify whether {path} in {src} ('{step}') was meant to change type.")

    if removals:
        penalty = min(20, 8 * len(removals))
        score -= penalty
        deductions.append(f"-{penalty} removed")
        for step, src, path in removals[:3]:
            concerns.append({
                "level": "warn",
                "text": f"{path} removed at {step} ({src})",
            })
        step, src, path = removals[0]
        fixes.append(f"Confirm {path} removal at step '{step}' ({src}) is intentional.")

    if truncated:
        score -= 5
        deductions.append("-5 truncated")
        concerns.append({
            "level": "info",
            "text": f"Diff truncated: {result.get('omitted', 0)} more differences omitted",
        })
        fixes.append(f"Re-run with --path or --max to inspect omitted changes for {session_id}.")

    if unknown_files:
        score -= 5
        deductions.append("-5 no file")
        concerns.append({
            "level": "info",
            "text": "Caller source file is <stdin> / unknown — cannot point to a .py file",
        })
        fixes.append("Run from a .py file or pass source_file=fn to trace.capture() for exact blame.")

    score = max(0, min(100, score))
    if score >= 85:
        grade = "Healthy"
    elif score >= 60:
        grade = "Check"
    else:
        grade = "Action needed"

    # Build a compact, copy-pasteable prompt for AI coding agents.
    ignored = result.get("ignored") or []
    ignore_flag = "".join(f" --ignore {p}" for p in ignored)
    db_flag = f" --db {db_path}" if db_path else ""
    if status == "changed":
        first_step = result["step"]
        first_file = result["source_file"] or "(unknown file)"
        first_path = result["path"]
        agent_prompt = (
            f"Inspect DiffKitsune session {session_id}"
            f"{' (db: ' + db_path + ')' if db_path else ''}"
            f"{' ignoring ' + ', '.join(ignored) if ignored else ''}. "
            f"Use DiffKitsune MCP (diff_session / show_session), or if MCP is unavailable run: "
            f"diffkitsune{db_flag} diff {session_id}{ignore_flag} --json. "
            f"First change: {first_path} at '{first_step}' ({first_file}). "
            f"Explain if expected or a bug, and propose the minimal fix."
        )
        cli_hint = f"diffkitsune{db_flag} diff {session_id}{ignore_flag} --verbose"
    else:
        agent_prompt = (
            f"Inspect DiffKitsune session {session_id}"
            f"{' (db: ' + db_path + ')' if db_path else ''} "
            f"via MCP (show_session) or run: diffkitsune{db_flag} show {session_id}. "
            f"Verify all {event_count} recorded steps stayed consistent."
        )
        cli_hint = f"diffkitsune{db_flag} show {session_id}"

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


def _health_bar(score: int, width: int = 10, unicode_ok: bool = True) -> str:
    filled = round(score * width / 100)
    full = "\u2588" if unicode_ok else "#"
    empty = "\u2591" if unicode_ok else "-"
    return f"[{full * filled}{empty * (width - filled)}]"


def _wrap_text(text: str, width: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        if len(cur) + 1 + len(word) <= width:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _box(title: str, lines: list[str], inner_width: int, style: Any,
         border_color: str = "dim", title_color: str = "bold") -> list[str]:
    tl, tr, bl, br, h, v = (
        ("\u256d", "\u256e", "\u2570", "\u256f", "\u2500", "\u2502")
        if style.unicode
        else ("+", "+", "+", "+", "-", "|")
    )
    head = f" {title} "
    top_fill = max(0, inner_width + 2 - len(head) - 1)
    out = [
        style(f"{tl}{h}", border_color)
        + style(head, title_color)
        + style(f"{h * top_fill}{tr}", border_color)
    ]
    for line in lines:
        out.append(
            style(f"{v} ", border_color)
            + _pad(line, inner_width)
            + style(f" {v}", border_color)
        )
    out.append(style(f"{bl}{h * (inner_width + 2)}{br}", border_color))
    return out


def render_diff_report(
    result: dict[str, Any],
    session_name: str | None,
    event_count: int,
    expanded_groups: dict[tuple, list[dict[str, Any]]],
    style: Any,
    box_width: int = 86,
    db_path: str | None = None,
) -> list[str]:
    """Render the full boxed DiffKitsune report for terminal display."""
    inner = box_width - 4
    info = analyze_diff(result, session_name, event_count, expanded_groups, db_path=db_path)
    status = result["status"]
    score = info["score"]
    score_color = "green" if score >= 85 else ("yellow" if score >= 60 else "red")
    bar = _health_bar(score, 10, style.unicode)

    lines_out: list[str] = []

    # 1. Header & Run Health Box
    gaps = result.get("gaps", [])
    gap_text = f"{len(gaps)} gap" + ("" if len(gaps) == 1 else "s") if gaps else "no gaps"
    meta_parts = [f"{event_count} event" + ("" if event_count == 1 else "s")]
    if status == "changed":
        total = sum(len(changes) for changes in expanded_groups.values())
        step_noun = "step" if len(expanded_groups) == 1 else "steps"
        meta_parts.append(f"{len(expanded_groups)} {step_noun} changed")
        meta_parts.append(f"{total} change" + ("" if total == 1 else "s"))
    else:
        what = (f"nothing changed under {result['path_filter']}" if result.get("path_filter")
                else "every step has the same payload")
        meta_parts.append(f"no_changes: {what}")
    meta_parts.append(gap_text)
    if result.get("path_filter"):
        meta_parts.append(f"only {result['path_filter']}")
    if result.get("ignored"):
        meta_parts.append("ignoring " + ", ".join(result["ignored"]))
    if "seq_range" in result:
        low, high = result["seq_range"]
        meta_parts.append(f"seq {0 if low is None else low}-{'' if high is None else high}")

    ded_text = ("  (" + ", ".join(info["deductions"]) + ")") if info["deductions"] else "  (clean run)"
    header_lines = [
        f"{style(info['session_name'], 'bold')}  {style(info['session_id'], 'dim')}",
        style(f" {style.dot} ".join(meta_parts), "dim"),
        (
            f"Run health: {style(bar, score_color)} "
            f"{style(f'{score}%', score_color, 'bold')} "
            f"{style(info['grade'], score_color)}"
            f"{style(ded_text, 'dim')}"
        ),
    ]
    lines_out.extend(_box("DIFFKITSUNE REPORT", header_lines, inner, style, border_color="cyan",
                          title_color="bold"))

    # 2. First Mutation Box (only when changed)
    if status == "changed":
        expanded_first = expand_arrays(result)
        expanded_first.sort(key=lambda c: (FIRST_MUTATION_RANK[c["kind"]], c["path"]))
        fm = expanded_first[0]
        first_src = result["source_file"] or "(unknown file)"
        first_val_before = short_json(fm["before"], 28) if fm.get("before_present", True) else "(missing)"
        first_val_after = short_json(fm["after"], 36) if fm.get("after_present", True) else "(missing)"
        tag = " (type changed)" if fm["kind"] == TYPE_CHANGED else ""
        seqs = f"seq {result['from_seq']} {style.arrow} {result['to_seq']}"
        after_color = "magenta" if fm["kind"] == TYPE_CHANGED else "green"
        after_clip = _clip(first_val_after, max(12, inner - 34))
        first_lines = [
            (
                f"{style(seqs, 'dim')}  "
                f"{style(result['step'], 'bold')}  {style(first_src, 'dim')}"
            ),
            (
                f"{style('~' if fm['kind'] in (CHANGED, TYPE_CHANGED) else style.minus, 'yellow', 'bold')} "
                f"{style(fm['path'], 'cyan')}  "
                f"{style(first_val_before, 'dim')} {style(style.arrow, 'dim')} "
                f"{style(after_clip, after_color)}"
                f"{style(tag, 'dim')}"
            ),
        ]
        lines_out.append("")
        lines_out.extend(_box("First mutation", first_lines, inner, style, border_color="yellow",
                              title_color="yellow"))

    # 3. Things to Worry About & What to Fix Box
    worry_lines: list[str] = []
    if not info["concerns"]:
        check = "\u2713" if style.unicode else "OK"
        worry_lines.append(style(f"{check} Nothing alarming detected in this run.", "green", "bold"))
    else:
        for item in info["concerns"]:
            level = item["level"]
            if level == "high":
                badge = style("[HIGH]", "red", "bold")
            elif level == "warn":
                badge = style("[WARN]", "yellow", "bold")
            else:
                badge = style("[INFO]", "cyan", "bold")
            wrapped = _wrap_text(item["text"], inner - 8)
            worry_lines.append(f"{badge} {wrapped[0]}")
            for cont in wrapped[1:]:
                worry_lines.append(f"       {cont}")
    if info["fixes"]:
        worry_lines.append("")
        worry_lines.append(style("What to check / fix:", "bold"))
        for fix in info["fixes"][:4]:
            wrapped = _wrap_text(fix, inner - 4)
            worry_lines.append(f"  {style(style.mark, 'cyan')} {wrapped[0]}")
            for cont in wrapped[1:]:
                worry_lines.append(f"    {cont}")
    worry_border = "green" if not info["concerns"] else ("red" if score < 60 else "yellow")
    lines_out.append("")
    lines_out.extend(_box("THINGS TO WORRY ABOUT", worry_lines, inner, style,
                          border_color=worry_border, title_color="bold"))

    # 4. Step-by-Step Changes Box (only when changed)
    if status == "changed":
        path_width = min(22, max(len(c["path"]) for cs in expanded_groups.values() for c in cs))
        step_lines: list[str] = []
        for idx, ((from_seq, to_seq, step, source_file), changes) in enumerate(expanded_groups.items()):
            if idx:
                step_lines.append("")
            seqs = f"{from_seq} {style.arrow} {to_seq}"
            step_lines.append(
                f"{style(seqs, 'dim')}  {style(step, 'bold')}  {style(source_file, 'dim')}"
            )
            sorted_changes = sorted(changes, key=lambda c: (FIRST_MUTATION_RANK[c["kind"]], c["path"]))
            for change in sorted_changes:
                kind = change["kind"]
                p_str = style(_clip(change["path"], path_width).ljust(path_width), "cyan")
                val_budget = max(16, inner - path_width - 10)
                if kind == "added":
                    after_s = short_json(change["after"], val_budget)
                    step_lines.append(f"  {style('+', 'green', 'bold')} {p_str}  {style(after_s, 'green')}")
                elif kind == REMOVED:
                    before_s = short_json(change["before"], val_budget)
                    minus_sym = style(style.minus, "red", "bold")
                    step_lines.append(f"  {minus_sym} {p_str}  {style(before_s, 'red')}")
                else:
                    b_s = short_json(change["before"], max(8, val_budget // 3))
                    rem = max(10, val_budget - len(b_s) - 4)
                    a_s = short_json(change["after"], rem)
                    tag = " (type)" if kind == TYPE_CHANGED else ""
                    sym_c = "magenta" if kind == TYPE_CHANGED else "yellow"
                    val_c = "magenta" if kind == TYPE_CHANGED else "green"
                    step_lines.append(
                        f"  {style('~', sym_c, 'bold')} {p_str}  "
                        f"{style(b_s, 'dim')} {style(style.arrow, 'dim')} "
                        f"{style(a_s, val_c)}{style(tag, 'dim')}"
                    )
        if result.get("truncated"):
            step_lines.append("")
            step_lines.append(style(f"... truncated: {result['omitted']} more differences not shown", "dim"))
        lines_out.append("")
        lines_out.extend(_box("CHANGES BY STEP", step_lines, inner, style,
                              border_color="dim", title_color="bold"))

    # 5. Share with Coding Agent Box
    agent_lines: list[str] = [style("Paste into Claude / Cursor / Antigravity:", "dim")]
    for wline in _wrap_text(info["agent_prompt"], inner):
        agent_lines.append(style(wline, "cyan"))
    agent_lines.append("")
    raw_lines = _wrap_text(f"Full raw values: {info['cli_hint']}", inner)
    agent_lines.append(style("Full raw values:", "dim") + raw_lines[0].removeprefix("Full raw values:"))
    for cont in raw_lines[1:]:
        agent_lines.append("  " + cont)
    lines_out.append("")
    lines_out.extend(_box("SHARE WITH CODING AGENT", agent_lines, inner, style,
                          border_color="cyan", title_color="bold"))

    return lines_out
