"""Authentication and authorization policy for reichos-agentd."""

from __future__ import annotations

import grp
import os
import pwd
import re
from dataclasses import dataclass
from pathlib import Path


class PolicyError(RuntimeError):
    def __init__(self, message: str, code: str = "denied"):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ActionMeta:
    name: str
    mutating: bool


class Policy:
    def __init__(self, config: dict):
        self.config = config
        self.mode = config.get("mode", "full")
        patterns = config.get("denied_command_patterns", [])
        self.denied_command_res = []
        for pat in patterns:
            try:
                self.denied_command_res.append(re.compile(pat))
            except re.error as exc:
                raise PolicyError(f"invalid denied command pattern {pat!r}: {exc}", "config")

    # -- peer authentication -------------------------------------------------
    def authenticate(self, uid: int) -> tuple[bool, str]:
        if uid == 0:
            return True, "root"
        try:
            pw = pwd.getpwuid(uid)
            username = pw.pw_name
            primary_gid = pw.pw_gid
        except KeyError:
            return False, f"unknown uid {uid}"
        allowed_users = {str(x) for x in self.config.get("allowed_users", [])}
        if str(uid) in allowed_users or username in allowed_users:
            return True, f"user {username}"
        for group in self.config.get("allowed_groups", []):
            try:
                entry = grp.getgrnam(group)
            except KeyError:
                continue
            if username in entry.gr_mem or primary_gid == entry.gr_gid:
                return True, f"group {group}"
        return False, f"user {username} (uid {uid}) is not in an allowed group"

    # -- action authorization ----------------------------------------------
    def check(self, action: str, params: dict, meta: ActionMeta | None = None) -> None:
        if self.mode == "read-only" and meta is not None and meta.mutating:
            raise PolicyError(
                f"action '{action}' is blocked: agent is in read-only mode", "read_only"
            )
        lock_file = Path(self.config.get("lock_file", "/run/reichos/agent.lock"))
        if meta is not None and meta.mutating and action != "agent.unlock" and lock_file.exists():
            raise PolicyError(
                "agent is locked; run 'reichosctl unlock' to allow changes", "locked"
            )

    def check_command(self, command: str) -> None:
        for rx in self.denied_command_res:
            if rx.search(command):
                raise PolicyError(
                    f"command rejected by policy (matches {rx.pattern!r})", "command_denied"
                )

    @property
    def locked(self) -> bool:
        return Path(self.config.get("lock_file", "/run/reichos/agent.lock")).exists()


def peer_credentials(conn) -> tuple[int, int, int]:
    """Return (pid, uid, gid) of the peer on a connected AF_UNIX socket."""
    import socket as _socket
    import struct

    raw = conn.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, gid = struct.unpack("3i", raw)
    return pid, uid, gid
