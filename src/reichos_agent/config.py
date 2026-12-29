"""Configuration for reichos-agentd / reichosctl / reichos-mcp."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DEFAULT_CONFIG_PATH = "/etc/reichos/agent.json"

DEFAULTS: dict = {
    "socket": "/run/reichos/agent.sock",
    "socket_group": "reichos-agent",
    "socket_mode": "0660",
    "mode": "full",  # "full" or "read-only"
    "allowed_groups": ["wheel", "reichos-agent"],
    "allowed_users": [],
    "audit_log": "/var/log/reichos/agent.log",
    "backup_dir": "/var/lib/reichos/backups",
    "lock_file": "/run/reichos/agent.lock",
    "rpkg": "/usr/bin/rpkg",
    "systemctl": "/usr/bin/systemctl",
    "sysctl": "/usr/sbin/sysctl",
    "ip": "/usr/bin/ip",
    "journalctl": "/usr/bin/journalctl",
    "sysctl_persist_path": "/etc/sysctl.d/99-reichos.conf",
    "max_output_bytes": 1024 * 1024,
    "default_timeout": 120,
    "max_audit_param_chars": 2000,
    "denied_command_patterns": [
        r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(\s|$|\*)",
        r"rm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/(\s|$|\*)",
        r"\bmkfs(\.\w+)?\b",
        r"\bdd\b[^\n]*\bof=/dev/",
        r":\s*\(\s*\)\s*\{",
        r"\bshred\b[^\n]*/dev/",
        r">\s*/dev/(sd|nvme|vd|hd)[a-z]",
        r"\bwipefs\b",
    ],
}


def load_config(path: str | Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    cfg_path = Path(path or os.environ.get("REICHOS_AGENT_CONFIG", DEFAULT_CONFIG_PATH))
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"cannot read agent config {cfg_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"agent config {cfg_path} must be a JSON object")
        for key, value in data.items():
            if key in ("denied_command_patterns", "allowed_groups", "allowed_users") and not isinstance(value, list):
                raise RuntimeError(f"agent config '{key}' must be a list")
            cfg[key] = value
    if cfg.get("mode") not in ("full", "read-only"):
        raise RuntimeError("agent config 'mode' must be 'full' or 'read-only'")
    # Environment overrides useful for tests and per-user sockets.
    for env_key, key in (
        ("REICHOS_AGENT_SOCKET", "socket"),
        ("REICHOS_AGENT_AUDIT_LOG", "audit_log"),
        ("REICHOS_AGENT_BACKUP_DIR", "backup_dir"),
    ):
        if os.environ.get(env_key):
            cfg[key] = os.environ[env_key]
    return cfg
