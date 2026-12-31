#!/usr/bin/env bash
# DiffKitsune acceptance run: the "Manual Acceptance Scenario" in docs/CONTRACTS.md.
#
# Usage:  scripts/acceptance.sh [REPO_DIR]
#   REPO_DIR defaults to the repository this script lives in.
#
# Everything happens in a temporary folder on a free local port: the real
# ~/.diffkitsune database and a server on the default port are never touched.
set -u
T0=$(date +%s)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/dk-acceptance.XXXXXX")
DB="$WORK/acceptance.db"
export DIFFKITSUNE_DB="$DB"
PASS=0; FAIL=0; SERVER_PID=""
ok()   { echo "  PASS  $1"; PASS=$((PASS+1)); }
bad()  { echo "  FAIL  $1  -- $2"; FAIL=$((FAIL+1)); }
check() { if [ "$2" = "1" ]; then ok "$1"; else bad "$1" "${3:-}"; fi; }
cleanup() { [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null; wait 2>/dev/null; rm -rf "$WORK"; }
trap cleanup EXIT

REPO=$(cd "${1:-$(dirname "$0")/..}" && pwd)
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')

echo "== Setup in $WORK (repo $REPO, port $PORT)"
python3 -m venv "$WORK/venv" && "$WORK/venv/bin/pip" install -q "$REPO" 2>&1 | grep -v notice
DK="$WORK/venv/bin/diffkitsune"; PY="$WORK/venv/bin/python"
[ -x "$DK" ] || { echo "install failed"; exit 1; }
cd "$REPO"

start_server() {
  "$DK" up --port $PORT > "$WORK/server.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$PORT/health" && return 0; sleep 0.1; done
  return 1
}
stop_server() { kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""; }
rows() { "$PY" -c "import sqlite3;print(sqlite3.connect('$DB').execute('SELECT COUNT(*) FROM events').fetchone()[0])"; }

start_server || { echo "server did not start"; exit 1; }
# Checks 1 to 17 go through a server on our port; check 18 uses none.
SESSION=$("$PY" - <<EOF
import sys
sys.path.insert(0, "$REPO/examples/checkout")
import gateway
from diffkitsune import Trace
print(gateway.main(Trace("checkout", url="http://127.0.0.1:$PORT")))
EOF
)
T1=$(date +%s)
echo "== Session: $SESSION"
echo
echo "== Checks"

# 1 exactly three events
check "1. Session has exactly three stored events" "$([ "$(rows)" = 3 ] && echo 1)" "rows=$(rows)"

# 2 seq order
ORDER=$("$PY" -c "
from diffkitsune.storage import read_session_events as r
print([e['seq'] for e in r('$DB','$SESSION')])")
check "2. Events read back in seq order [0, 1, 2]" "$([ "$ORDER" = "[0, 1, 2]" ] && echo 1)" "$ORDER"

# 3 secret not in SQLite (db + wal), server log
stop_server   # also lets SQLite finish writing
LEAK=$(cat "$DB" "$DB-wal" "$WORK/server.log" 2>/dev/null | grep -a -c "fake-example-secret")
check "3. Fake secret is not in the database, WAL or server log" "$([ "$LEAK" = 0 ] && echo 1)" "hits=$LEAK"

# 4 CLI first mutation (default view)
DIFFOUT=$(NO_COLOR=1 "$DK" diff "$SESSION")
echo "$DIFFOUT" | sed 's/^/        /'
FIRST=$(echo "$DIFFOUT" | grep 'First mutation')
check "4. CLI names File C (billing) as the first mutation step" \
  "$(echo "$FIRST" | grep -q 'billing_failed' && echo "$FIRST" | grep -q 'billing.py' && echo 1)" "$FIRST"

# 5 paths (default view symbols and the full --verbose listing)
VERBOSE=$(NO_COLOR=1 "$DK" diff --verbose "$SESSION")
ALL=$(echo "$VERBOSE" | sed -n '/All differences/,$p')
P5=0
echo "$ALL" | grep -q 'added .*/user/discount' && echo "$ALL" | grep -q 'removed .*/user/plan' \
  && echo "$ALL" | grep -q 'type_changed .*/user/role' \
  && echo "$DIFFOUT" | grep -q '+ /user/discount' && echo "$DIFFOUT" | grep -qE -- '(−|-) /user/plan' \
  && echo "$DIFFOUT" | grep -q '~ /user/role' && P5=1
check "5. Added (/user/discount), removed (/user/plan) and changed (/user/role) paths are correct" "$([ $P5 = 1 ] && echo 1)"

# 6 MCP matches CLI
MCP=$("$PY" - <<EOF
import json, sys, anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    params = StdioServerParameters(command="$DK", args=["--db", "$DB", "mcp"])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as c:
            await c.initialize()
            tools = sorted(t.name for t in (await c.list_tools()).tools)
            reply = await c.call_tool("diff_session", {"session_id": "$SESSION"})
            print(json.dumps({"tools": tools, "result": json.loads(reply.content[0].text)}))
anyio.run(main)
EOF
)
P6=$("$PY" - <<EOF
import json, subprocess
mcp = json.loads('''$MCP''')
res = mcp["result"]
cli = subprocess.run(["$DK","diff","--verbose","$SESSION"],capture_output=True,text=True,env={"NO_COLOR":"1","DIFFKITSUNE_DB":"$DB","PATH":""}).stdout
ok = (mcp["tools"] == ["compare_sessions","diff_session","list_sessions","show_session"]
      and f"step:    {res['step']}" in cli and res["step"] == "billing_failed"
      and res["source_file"].endswith("billing.py") and f"path:    {res['path']}" in cli
      and f"seq:     {res['from_seq']} -> {res['to_seq']}" in cli)
print(1 if ok else 0)
EOF
)
check "6. diff_session (MCP) returns the same first mutation as the CLI; exactly four read-only tools" "$([ "$P6" = 1 ] && echo 1)"

# 7 identical event again -> no new row
start_server
EVENT='{"session_id":"sess_manual","session_name":"manual","seq":0,"step":"a","source_file":"a.py","payload":{"user":{"role":"admin"}}}'
post() { curl -s -o "$WORK/body" -w '%{http_code}' -X POST "http://127.0.0.1:$PORT/api/telemetry" -H 'Content-Type: application/json' "$@"; }
C1=$(post -d "$EVENT"); R1=$(rows)
C2=$(post -d "$EVENT"); R2=$(rows)
check "7. Sending an identical event again creates no new row (201 then 200, rows unchanged)" "$([ "$C1" = 201 ] && [ "$C2" = 200 ] && [ "$R1" = "$R2" ] && echo 1)" "$C1/$C2 rows $R1/$R2"

# 8 conflict -> 409
C3=$(post -d '{"session_id":"sess_manual","session_name":"manual","seq":0,"step":"a","source_file":"a.py","payload":{"user":{"role":null}}}')
check "8. Same seq with different content returns 409" "$([ "$C3" = 409 ] && [ "$(rows)" = "$R1" ] && echo 1)" "code=$C3"

# 9 restart keeps data
stop_server; start_server
AFTER=$("$DK" diff "$SESSION" | grep -c 'billing_failed')
check "9. Data is still there after restarting DiffKitsune" "$([ "$AFTER" -ge 1 ] && echo 1)"

# 10 capture while stopped
stop_server
S=$(date +%s.%N)
OUT=$("$PY" - <<EOF
import time
from diffkitsune import Trace
t = Trace("down", url="http://127.0.0.1:$PORT")
s = time.monotonic()
r = [t.capture(f"s{i}", {"a": i}) for i in range(5)]
print(r[0]["status"], round(time.monotonic() - s, 3))
EOF
)
STATUS=${OUT%% *}; SECS=${OUT##* }
check "10. Capturing while stopped returns 'unavailable' without crashing (5 captures took ${SECS}s)" \
  "$([ "$STATUS" = unavailable ] && awk "BEGIN{exit !($SECS < 1.0)}" && echo 1)" "$OUT"

# 11 oversized
start_server
"$PY" -c "
import json
print(json.dumps({'session_id':'big','session_name':'big','seq':0,'step':'s','payload':{'blob':'x'*300000}}))" > "$WORK/big.json"
RB=$(rows)
C4=$(post --data-binary @"$WORK/big.json")
check "11. An oversized (300 KB) request is rejected with 413 and not stored" "$([ "$C4" = 413 ] && [ "$(rows)" = "$RB" ] && echo 1)" "code=$C4"
stop_server

# 12 MCP cannot modify the database
H1=$(sha256sum "$DB" | cut -d' ' -f1); W1=$(cat "$DB-wal" 2>/dev/null | sha256sum | cut -d' ' -f1)
MCP12=$("$PY" - <<EOF
import os, anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    params = StdioServerParameters(command="$DK", args=["--db", "$DB", "mcp"])
    # The server logs a warning for each unknown tool called below; keep it out of the report.
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (r, w):
        async with ClientSession(r, w) as c:
            await c.initialize()
            names = [t.name for t in (await c.list_tools()).tools]
            assert sorted(names) == ["compare_sessions", "diff_session", "list_sessions", "show_session"]
            await c.call_tool("list_sessions", {"limit": 100})
            await c.call_tool("diff_session", {"session_id": "$SESSION"})
            for bad in ("insert_event", "run_sql", "execute", "shell"):
                try:
                    reply = await c.call_tool(bad, {})
                except Exception:
                    continue  # refused outright: fine
                assert reply.isError, bad
    print("ok")
anyio.run(main)
EOF
)
H2=$(sha256sum "$DB" | cut -d' ' -f1); W2=$(cat "$DB-wal" 2>/dev/null | sha256sum | cut -d' ' -f1)
RO=$("$PY" -c "
import sqlite3
from pathlib import Path
c = sqlite3.connect(Path('$DB').resolve().as_uri() + '?mode=ro', uri=True)
try:
    c.execute('DELETE FROM events'); print('writable')
except sqlite3.OperationalError as e:
    print('readonly')")
check "12. MCP tools leave the DB and WAL bytes unchanged; only the four read tools exist; read-only mode refuses writes" \
  "$([ "$MCP12" = ok ] && [ "$H1" = "$H2" ] && [ "$W1" = "$W2" ] && [ "$RO" = readonly ] && echo 1)" \
  "tools ${MCP12:-failed} db $H1/$H2 wal $W1/$W2 $RO"

# 13 five minutes
ELAPSED=$((T1 - T0))
check "13. Install to finding the mutation took ${ELAPSED}s (limit 300s)" "$([ "$ELAPSED" -lt 300 ] && echo 1)"

# 14 secret-shaped values never reach any output
start_server
SECRETS=$("$PY" - <<EOF
import base64, json
from diffkitsune import Trace
b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
jwt = b({"alg": "HS256"}) + "." + b({"sub": "acceptance"}) + ".c2lnbmF0dXJlLXNpZ25hdHVyZQ"
aws = "AK" + "IA" + "ACCEPTANCE234567"
t = Trace("secrets", url="http://127.0.0.1:$PORT")
t.capture("start", {"note": "plain", "n": 1})
t.capture("login", {"note": "session " + jwt, "n": 2, "keys": [aws]})
print(t.session_id, jwt, aws)
EOF
)
read -r SSESSION JWT AWS <<< "$SECRETS"
stop_server
CLIOUT=$(NO_COLOR=1 "$DK" diff --verbose "$SSESSION" 2>&1)
MCPOUT=$("$PY" - <<EOF
import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    params = StdioServerParameters(command="$DK", args=["--db", "$DB", "mcp"])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as c:
            await c.initialize()
            print((await c.call_tool("diff_session", {"session_id": "$SSESSION"})).content[0].text)
anyio.run(main)
EOF
)
HITS=0
for secret in "$JWT" "$AWS"; do
  for source in "$DB" "$DB-wal" "$WORK/server.log"; do
    [ -f "$source" ] && grep -aqF "$secret" "$source" && HITS=$((HITS+1))
  done
  echo "$CLIOUT$MCPOUT" | grep -qF "$secret" && HITS=$((HITS+1))
done
check "14. A JWT and an AWS key never reach the database, WAL, log, CLI or MCP output" \
  "$([ -n "$JWT" ] && [ "$HITS" = 0 ] && echo "$CLIOUT" | grep -q 'REDACTED' && echo 1)" "hits=$HITS"

# 15 HTML view agrees with the CLI and holds no secret
PAGE="$WORK/view.html"
"$DK" view "$SESSION" --out "$PAGE" > /dev/null
FIRSTVIEW=$(sed -n '/class="first"/,/<\/section>/p' "$PAGE")
check "15. The HTML view names billing as the first mutation and contains no secret or script" \
  "$(echo "$FIRSTVIEW" | grep -q 'data-step="billing_failed"' && echo "$FIRSTVIEW" | grep -q 'billing.py' \
     && ! grep -qF 'fake-example-secret' "$PAGE" && ! grep -qiF '<script' "$PAGE" \
     && ! grep -qF "$JWT" "$PAGE" && echo 1)" "$FIRSTVIEW"

# 16 a built wheel installs cleanly and finds the mutation
T2=$(date +%s)
"$PY" -m pip wheel -q --no-deps -w "$WORK/dist" "$REPO" 2>&1 | grep -v notice
WHEEL=$(ls "$WORK"/dist/diffkitsune-*.whl 2>/dev/null | head -1)
python3 -m venv "$WORK/wheelenv" && "$WORK/wheelenv/bin/pip" install -q "$WHEEL" 2>&1 | grep -v notice
WDK="$WORK/wheelenv/bin/diffkitsune"; WPY="$WORK/wheelenv/bin/python"; WDB="$WORK/wheel.db"
"$WDK" --db "$WDB" up --port $PORT > "$WORK/wheel-server.log" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$PORT/health" && break; sleep 0.1; done
WSESSION=$(cd "$WORK" && "$WPY" - <<EOF
import sys
sys.path.insert(0, "$REPO/examples/checkout")
import gateway
from diffkitsune import Trace
print(gateway.main(Trace("checkout", url="http://127.0.0.1:$PORT")))
EOF
)
stop_server
WOUT=$(NO_COLOR=1 "$WDK" --db "$WDB" diff "$WSESSION" 2>&1 | grep 'First mutation')
WVER=$("$WDK" --version)
ELAPSED16=$(( $(date +%s) - T2 ))
check "16. A built wheel installs in a clean venv and finds the mutation (${ELAPSED16}s, $WVER)" \
  "$([ -n "$WHEEL" ] && echo "$WOUT" | grep -q 'billing_failed' && [ "$ELAPSED16" -lt 300 ] && echo 1)" "$WHEEL $WOUT"

# 17 an exported session imports elsewhere and still names the same first mutation
EXPORT="$WORK/export.json"; IDB="$WORK/imported.db"
"$DK" export "$SESSION" --out "$EXPORT" > /dev/null
"$DK" export "$SSESSION" --out "$WORK/secrets.json" > /dev/null
"$DK" --db "$IDB" import "$EXPORT" > /dev/null
IFIRST=$(NO_COLOR=1 "$DK" --db "$IDB" diff "$SESSION" | grep 'First mutation')
EHITS=$(cat "$EXPORT" "$WORK/secrets.json" | grep -aFc -e 'fake-example-secret' -e "$JWT" -e "$AWS")
check "17. An exported session imports into a fresh database with the same first mutation and no secret" \
  "$([ "$IFIRST" = "$FIRST" ] && [ "$EHITS" = 0 ] && echo 1)" "$IFIRST / hits=$EHITS"

# 18 no server at all: the example as a user runs it
NDB="$WORK/direct/diffkitsune.db"
NSESSION=$(DIFFKITSUNE_DB="$NDB" "$PY" "$REPO/examples/checkout/gateway.py" 2> "$WORK/direct.err" | grep -o 'sess_[0-9a-f]*' | head -1)
NFIRST=$(NO_COLOR=1 "$DK" --db "$NDB" diff "$NSESSION" | grep 'First mutation')
LINE=$(grep -n 'capture("billing_failed"' "$REPO/examples/checkout/billing.py" | cut -d: -f1)
NLEAK=$(cat "$WORK"/direct/* | grep -a -c "fake-example-secret")
check "18. With no server, the example is saved, billing.py:$LINE is named and no secret is stored" \
  "$([ ! -s "$WORK/direct.err" ] && [ -n "$LINE" ] && echo "$NFIRST" | grep -q "billing.py:$LINE" && [ "$NLEAK" = 0 ] && echo 1)" \
  "$NFIRST / hits=$NLEAK $(cat "$WORK/direct.err")"

echo
echo "== Result: $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
