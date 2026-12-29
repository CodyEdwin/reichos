"""JSON-lines protocol over a Unix domain socket for reichos-agentd."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any

MAX_MESSAGE_BYTES = 16 * 1024 * 1024


class AgentError(RuntimeError):
    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code
        self.message = message


def default_socket(config: dict | None = None) -> str:
    if config and config.get("socket"):
        return str(config["socket"])
    return os.environ.get("REICHOS_AGENT_SOCKET", "/run/reichos/agent.sock")


def encode_message(obj: dict) -> bytes:
    return (json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def read_message(sock: socket.socket) -> dict | None:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        newline = chunk.find(b"\n")
        if newline != -1:
            chunks.append(chunk[:newline])
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_MESSAGE_BYTES:
            raise AgentError("request too large", "request_too_large")
    data = b"".join(chunks)
    if not data.strip():
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AgentError(f"invalid JSON request: {exc}", "bad_request") from exc


def request(
    action: str,
    params: dict | None = None,
    *,
    socket_path: str | None = None,
    timeout: float = 3700.0,
    req_id: str | None = None,
) -> Any:
    """Send one request to reichos-agentd; raises AgentError on failure."""
    path = socket_path or default_socket()
    if not Path(path).exists():
        raise AgentError(
            f"agent socket not found at {path}; is reichos-agentd running?", "unavailable"
        )
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
        payload: dict = {"action": action, "params": params or {}}
        if req_id:
            payload["id"] = req_id
        sock.sendall(encode_message(payload))
        reply = read_message(sock)
    except OSError as exc:
        raise AgentError(f"cannot talk to reichos-agentd: {exc}", "unavailable") from exc
    finally:
        sock.close()
    if reply is None:
        raise AgentError("empty response from reichos-agentd", "unavailable")
    if not reply.get("ok"):
        err = reply.get("error") or {}
        raise AgentError(str(err.get("message", "request failed")), str(err.get("code", "error")))
    return reply.get("result")
