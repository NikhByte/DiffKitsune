"""Self-contained, read-only HTML page of one session's diff.

The page has no scripts and loads nothing: styles are inline and a Content
Security Policy forbids everything else. Every stored value is escaped.
"""

import html
import json
from typing import Any

from diffkitsune.diff import ADDED, CHANGED, FIRST_MUTATION_RANK, REMOVED, TYPE_CHANGED

CSP = "default-src 'none'; style-src 'unsafe-inline'"

STYLE = """
:root{color-scheme:light dark;--bg:#fbfbfa;--ink:#1d1d1b;--dim:#6b6b66;--line:#e3e2dc;
--card:#ffffff;--add:#1a7f37;--del:#c2281f;--chg:#9a6700;--typ:#8250df;--path:#0b6b8a}
@media(prefers-color-scheme:dark){:root{--bg:#141413;--ink:#ecebe6;--dim:#9b9a93;--line:#2e2d2a;
--card:#1c1c1a;--add:#4ac26b;--del:#ff7b72;--chg:#e3b341;--typ:#c297ff;--path:#5cc4e6}}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 18px 48px}
h1{font-size:26px;line-height:1.15;margin:0 0 4px;overflow-wrap:anywhere}
.id,.meta,.file,.seq,.note{color:var(--dim)}
.id{font:13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;overflow-wrap:anywhere}
.meta{margin:10px 0 22px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:14px 16px;margin:0 0 14px}
.first{border-color:var(--chg);border-width:2px}
.first h2{color:var(--chg)}
h2{font-size:15px;margin:0 0 8px;display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
h2 .step{font-weight:700}
.seq,.file{font-weight:400;font-size:13px}
ul{list-style:none;margin:0;padding:0}
li{display:grid;grid-template-columns:1.4em minmax(8em,max-content) minmax(0,1fr);gap:4px 10px;
padding:4px 0;border-top:1px dashed var(--line);
font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
li:first-child{border-top:0}
.sym{font-weight:700}
.path{color:var(--path);overflow-wrap:anywhere}
.val{overflow-wrap:anywhere;white-space:pre-wrap}
.added .sym,.added .after{color:var(--add)}
.removed .sym,.removed .before{color:var(--del)}
.changed .sym{color:var(--chg)}
.type_changed .sym,.type_changed .after{color:var(--typ)}
.changed .after{color:var(--add)}
.before{color:var(--dim)}
.arrow{color:var(--dim);padding:0 6px}
.tag{color:var(--dim)}
details{margin-top:10px}
summary{cursor:pointer;color:var(--dim);font-size:13px}
pre{margin:8px 0 0;padding:10px;border-radius:6px;background:var(--bg);border:1px solid var(--line);
overflow-x:auto;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.gap{color:var(--chg)}
footer{color:var(--dim);font-size:12px;margin-top:24px}
"""

SYMBOL = {ADDED: "+", REMOVED: "−", CHANGED: "~", TYPE_CHANGED: "~"}


def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _change(change: dict[str, Any]) -> str:
    kind = change["kind"]
    if kind == ADDED:
        value = f'<span class="after">{_e(_json(change["after"]))}</span>'
    elif kind == REMOVED:
        value = f'<span class="before">{_e(_json(change["before"]))}</span>'
    else:
        value = (f'<span class="before">{_e(_json(change["before"]))}</span>'
                 f'<span class="arrow">→</span>'
                 f'<span class="after">{_e(_json(change["after"]))}</span>')
        if kind == TYPE_CHANGED:
            value += ' <span class="tag">(type changed)</span>'
    return (f'<li class="{kind}"><span class="sym">{SYMBOL[kind]}</span>'
            f'<span class="path">{_e(change["path"])}</span><span class="val">{value}</span></li>')


def _heading(label: str, from_seq: int, to_seq: int, step: str, source_file: str | None) -> str:
    prefix = f"{label} " if label else ""
    return (f'<h2>{prefix}<span class="seq">seq {from_seq} → {to_seq}</span>'
            f'<span class="step">{_e(step)}</span>'
            f'<span class="file">{_e(source_file or "(unknown file)")}</span></h2>')


def render(result: dict[str, Any], events: list[dict[str, Any]]) -> str:
    """Build the page for a diff result and the session's stored events."""
    # Imported here so the CLI module stays the only place that imports this one.
    from diffkitsune.cli import _changes, _expand

    session_id = result["session_id"]
    session_name = events[0]["session_name"] if events else "(unnamed)"
    payloads = {event["seq"]: event["payload"] for event in events}
    status = result["status"]
    gaps = result.get("gaps", [])
    parts: list[str] = []

    if status == "insufficient_data":
        meta = "insufficient_data: a diff needs at least two stored events"
    elif status == "no_changes":
        what = (f"nothing changed under {result['path_filter']}" if "path_filter" in result
                else "every step has the same payload")
        meta = (f"{_count(len(events), 'event')} · no_changes: {what} · "
                f"{_count(len(gaps), 'gap') if gaps else 'no gaps'}")
    else:
        groups = _changes(result["differences"])
        total = sum(len(changes) for changes in groups.values())
        meta = (f"{_count(len(events), 'event')} · {_count(len(groups), 'step')} changed "
                f"· {_count(total, 'change')} · "
                f"{_count(len(gaps), 'gap') if gaps else 'no gaps'}")
        if "path_filter" in result:
            meta += f" · only {result['path_filter']}"
        first = _expand(result)
        first.sort(key=lambda change: (FIRST_MUTATION_RANK[change["kind"]], change["path"]))
        parts.append(
            f'<section class="first" data-seq="{result["from_seq"]}-{result["to_seq"]}" '
            f'data-step="{_e(result["step"])}" data-path="{_e(result["path"])}">'
            + _heading("▶ First mutation", result["from_seq"], result["to_seq"],
                       result["step"], result["source_file"])
            + f"<ul>{_change(first[0])}</ul></section>"
        )
        for (from_seq, to_seq, step, source_file), changes in groups.items():
            payload = json.dumps(payloads.get(to_seq), ensure_ascii=False, sort_keys=True, indent=2)
            parts.append(
                '<section class="step-changes">'
                + _heading("", from_seq, to_seq, step, source_file)
                + "<ul>" + "".join(_change(change) for change in changes) + "</ul>"
                + f"<details><summary>Full payload at seq {to_seq}</summary>"
                + f"<pre>{_e(payload)}</pre></details></section>"
            )
        if result["truncated"]:
            omitted = result["omitted"]
            parts.append(f'<p class="note">... truncated: {omitted} more '
                         f'difference{"" if omitted == 1 else "s"} not shown</p>')
    for gap in gaps:
        parts.append(f'<p class="gap">gap: no events between seq {gap["after_seq"]} '
                     f'and {gap["before_seq"]}</p>')

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_e(session_name)} · DiffKitsune</title>\n"
        f"<style>{STYLE}</style>\n</head>\n<body>\n<main>\n"
        f"<h1>{_e(session_name)}</h1>\n"
        f'<div class="id">{_e(session_id)}</div>\n'
        f'<p class="meta">{_e(meta)}</p>\n'
        + "\n".join(parts)
        + "\n<footer>Written by diffkitsune view. Values were redacted before storage.</footer>\n"
        "</main>\n</body>\n</html>\n"
    )
