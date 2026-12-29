#!/usr/bin/env bash
# Real OpenCode integration test: start reichos-agentd, boot an OpenCode
# server with a temporary config, have OpenCode call reichos_system_info, and
# confirm `opencode mcp list` reports the reichos server connected.
# Needs the `opencode` binary and a usable model provider (network).
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
T="$(mktemp -d "${TMPDIR:-/tmp}/reichos-opencode-test.XXXXXX")"
DPID=""
SPID=""
cleanup() {
  [ -n "$SPID" ] && kill "$SPID" 2>/dev/null || true
  [ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
  rm -rf "$T"
}
trap cleanup EXIT

OPENCODE_BIN="${OPENCODE_BIN:-$(command -v opencode || true)}"
if [ -z "$OPENCODE_BIN" ]; then
  echo "error: opencode binary not found" >&2
  exit 77
fi
PORT="$(python3 - <<'PY'
import socket
s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()
PY
)"

mkdir -p "$T"/{config/opencode,data,cache,state,root,proj}
cat > "$T/agent.json" <<EOF
{
  "socket": "$T/agent.sock",
  "socket_group": "",
  "mode": "full",
  "allowed_groups": [],
  "allowed_users": ["$(id -un)"],
  "audit_log": "$T/audit.log",
  "backup_dir": "$T/backups",
  "lock_file": "$T/agent.lock",
  "rpkg": "$ROOT/bin/rpkg",
  "sysctl_persist_path": "$T/sysctl.conf"
}
EOF
printf '[options]\nRootDir = %s\nPacmanDB = none\n' "$T/root" > "$T/rpkg.conf"
cat > "$T/config/opencode/opencode.json" <<EOF
{
  "\$schema": "https://opencode.ai/config.json",
  "instructions": ["$ROOT/packages/reichos-opencode-config/AGENTS.md"],
  "mcp": {
    "servers": {
      "reichos": {
        "type": "local",
        "command": ["$ROOT/bin/reichos-mcp"],
        "protocol": "legacy",
        "codemode": false,
        "timeout": {"startup": 20000, "execution": 3700000}
      }
    }
  },
  "permissions": [
    {"action": "reichos_*", "resource": "*", "effect": "allow"}
  ]
}
EOF

export HOME="$T" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" \
  XDG_CACHE_HOME="$T/cache" XDG_STATE_HOME="$T/state" \
  REICHOS_AGENT_SOCKET="$T/agent.sock" RPKG_CONFIG="$T/rpkg.conf"

RPKG_CONFIG="$T/rpkg.conf" REICHOS_AGENT_SOCKET="$T/agent.sock" \
  "$ROOT/bin/reichos-agentd" --config "$T/agent.json" > "$T/daemon.log" 2>&1 &
DPID=$!
for _ in $(seq 1 100); do [ -S "$T/agent.sock" ] && break; sleep 0.1; done
[ -S "$T/agent.sock" ] || { echo "error: daemon socket did not appear" >&2; exit 1; }

cd "$T/proj"
"$OPENCODE_BIN" serve --hostname 127.0.0.1 --port "$PORT" > "$T/serve.log" 2>&1 &
SPID=$!
for _ in $(seq 1 100); do grep -q "server password" "$T/serve.log" 2>/dev/null && break; sleep 0.1; done
PW="$(grep -o 'server password .*' "$T/serve.log" | head -1 | awk '{print $3}')"
[ -n "$PW" ] || { echo "error: opencode server did not start" >&2; cat "$T/serve.log" >&2; exit 1; }
export OPENCODE_PASSWORD="$PW"
SERVER="http://127.0.0.1:$PORT"

echo "== opencode run (invoking reichos_system_info)"
OUT="$("$OPENCODE_BIN" run --server "$SERVER" "Use the reichos_system_info tool and reply with only the hostname and agent_version." 2>&1)"
echo "$OUT"
VER="$(cat "$ROOT/VERSION")"
echo "$OUT" | grep -q "$VER" || { echo "error: model did not report agent_version $VER from the MCP tool" >&2; exit 1; }

echo "== opencode mcp list"
LIST="$("$OPENCODE_BIN" mcp list --server "$SERVER" 2>&1)"
echo "$LIST"
echo "$LIST" | grep -q "reichos" || { echo "error: reichos MCP server not listed" >&2; exit 1; }
echo "$LIST" | grep -qi "connected" || { echo "error: reichos MCP server not connected" >&2; exit 1; }

echo "== audit trail"
grep -Eq '"action": ?"system\.info"' "$T/audit.log" || { echo "error: system.info not found in audit log" >&2; exit 1; }
tail -2 "$T/audit.log"
echo "OpenCode MCP integration test passed"
