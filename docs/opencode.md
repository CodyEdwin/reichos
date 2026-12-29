# OpenCode integration and security model

ReichOS ships OpenCode (`/usr/bin/opencode`, Arch `extra/opencode`) and wires it
to the operating system through a privileged bridge so the assistant can
inspect and control the machine.

## Pieces

| Component | Path | Role |
| --- | --- | --- |
| System config | `/etc/opencode/opencode.json` | MCP server definition + permissions, loaded for every user |
| Agent instructions | `/etc/reichos/AGENTS.md` | Loaded via `instructions`; tool usage and safety guidance |
| MCP server | `/usr/bin/reichos-mcp` | stdio MCP server (legacy JSON-RPC lines), 31 tools |
| Daemon | `/usr/bin/reichos-agentd` (`reichos-agentd.service`) | Root process owning `/run/reichos/agent.sock` (0660, group `reichos-agent`) |
| CLI | `/usr/bin/reichosctl` | Human CLI using the same socket |
| Config | `/etc/reichos/agent.json` | Mode, allowed groups/users, audit/backup paths, denied command patterns |
| Audit log | `/var/log/reichos/agent.log` | JSON lines for every request (ok or denied) |
| Backups | `/var/lib/reichos/backups/<id>/` | Automatic backups of files changed through the bridge |

OpenCode config (`opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "instructions": ["/etc/reichos/AGENTS.md"],
  "mcp": {
    "servers": {
      "reichos": {
        "type": "local",
        "command": ["/usr/bin/reichos-mcp"],
        "protocol": "legacy",
        "codemode": false
      }
    }
  },
  "permissions": [
    { "action": "reichos_*", "resource": "*", "effect": "allow" },
    { "action": "shell", "resource": "sudo *", "effect": "deny" }
  ]
}
```

`sudo` is denied in OpenCode's ordinary shell tool so privileged operations go
through the structured, audited bridge (tools named `reichos_<tool>`). The
bridge tools run **as root** in the daemon.

## First run

OpenCode starts on the live desktop automatically in a terminal, but it does
not ship with any model provider credentials. In the OpenCode TUI connect a
provider with `/connect` (or run `opencode auth login`); the status line shows
`1 MCP` when the `reichos` bridge is attached. Once a model is selected, ask it
to call a bridge tool, for example: "Use reichos_system_info and summarize this
machine", or "Use reichos_pkg_search to find the temple design".

## Tools

**Inspect:** `system_info`, `network_info`, `user_list`, `file_read`, `file_list`,
`backup_list`, `audit_tail`, `agent_status`

**Packages (rpkg):** `pkg_search`, `pkg_info`, `pkg_list`, `pkg_sync`,
`pkg_install`, `pkg_remove`, `pkg_upgrade`

**Services (systemd):** `service_list`, `service_status`, `service_start`,
`service_stop`, `service_restart`, `service_enable`, `service_disable`,
`service_logs`

**Files:** `file_write` (text, atomic replace, auto-backup, optional mode),
`file_delete` (file/symlink or recursive directory; top-level system
directories and virtual filesystems protected), `backup_restore`

**Kernel:** `sysctl_get`, `sysctl_set` (runtime + optional persist to
`/etc/sysctl.d/99-reichos.conf` with backup)

**Arbitrary root shell:** `run_command` (`/bin/sh -c`, cwd, timeout up to
3600 s, output capped at 1 MiB per stream, process group killed on timeout,
denied-pattern policy applied)

**Kill switch:** `agent_lock` / `agent_unlock`

## Authentication and policy

1. The Unix socket is mode `0660`, group `reichos-agent`. The systemd unit
   creates `/run/reichos`; the daemon chowns the socket to the configured group.
2. Each connection is authenticated with `SO_PEERCRED`: root is always allowed;
   otherwise the username must be listed in `allowed_users` or belong (primary
   or supplementary group) to one of `allowed_groups` (default `wheel`,
   `reichos-agent`).
3. `mode` in `/etc/reichos/agent.json`:
   - `"full"` (default): all allowed actions permitted.
   - `"read-only"`: every mutating action is rejected with `read_only`.
4. Lock file (`/run/reichos/agent.lock`): while present, mutating actions are
   rejected with `locked`; only `agent.unlock` and read-only tools work. Toggle
   with `reichosctl lock` / `reichosctl unlock`.
5. Command deny patterns (regex, configurable in `denied_command_patterns`)
   reject classic destructive commands (`rm -rf /`, `mkfs`, `dd ... of=/dev/`,
   fork bombs, `shred`/redirection against block devices, `wipefs`). These are a
   guard rail, **not** a sandbox.
6. `file_write` / `file_delete` / `sysctl_set --persist` back up the previous
   file first; `backup_restore` restores it (or removes a file that did not
   exist before). `file_delete` refuses `/`, top-level directories, `/proc`,
   `/sys`, `/dev`.
7. Every request (success or denial) is appended as JSON to
   `/var/log/reichos/agent.log` with timestamp, peer PID/UID, request ID,
   action, summarized params (file content is summarized as a length), status
   and duration. `audit_tail` / `reichosctl audit` expose it.

## Security posture (read this)

"Full control" means the model can do anything root can do on this machine
through the bridge, including installing packages, editing any file, restarting
services and running arbitrary shell commands. A prompt-injected or mistaken
model can therefore damage the system. Mitigations in 0.1:

- structured tools with validation, backups, audit log and a lock switch
- OpenCode's own `sudo` shell access denied (use the audited bridge instead)
- `mode: "read-only"` for everyday work
- default policy requires membership in `wheel` or `reichos-agent`

Recommended for real installs: set `"mode": "read-only"` when not doing system
administration, lock the agent when away (`reichosctl lock`), keep backups of
important data, never store API keys with broader privileges than necessary,
and review `reichosctl audit` / `backup_list` after sessions. There is no
approval prompt per action in 0.1: full mode is non-interactive by design.
Future versions should add per-action approval and tighter sandboxing.

## Verification

- `tests/test_agent.py`: daemon auth, policy (read-only, lock/unlock),
  command deny patterns, timeout/kill, file write/read/list/delete and backup
  restore, sysctl validation, package bridge wiring, audit logging,
  `reichosctl` CLI, and the MCP stdio protocol (initialize, tools/list,
  tools/call, errors) — 12 tests.
- Real OpenCode check: with a running daemon and temp `XDG_CONFIG_HOME`,
  `opencode run --standalone "Use reichos_system_info..."` called the tool
  (audit log recorded `system.info`), and `opencode mcp list` then reported
  `✓ reichos connected`; the server log recorded
  `mcp connected server=reichos tools=31`.
