"""reichos-agentd: privileged system-control daemon for ReichOS."""

from __future__ import annotations

import argparse
import grp
import json
import os
import signal
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

from . import __version__
from .actions import ACTIONS, ActionError, action_meta
from .config import load_config
from .policy import Policy, PolicyError, peer_credentials
from .protocol import AgentError, encode_message, read_message


def _summarize_params(params: dict, limit: int) -> dict:
    summary: dict = {}
    for key, value in params.items():
        if key == "content" and isinstance(value, str):
            summary[key] = f"<{len(value)} chars>"
        elif isinstance(value, str) and len(value) > 500:
            summary[key] = value[:500] + "...<truncated>"
        else:
            summary[key] = value
    encoded = json.dumps(summary, ensure_ascii=False, default=str)
    if len(encoded) > limit:
        return {"_truncated": encoded[:limit]}
    return summary


class AgentDaemon:
    def __init__(self, config: dict):
        self.cfg = config
        self.policy = Policy(config)
        self.socket_path = Path(config["socket"])
        self.audit_log = Path(config["audit_log"])
        self.max_param_chars = int(config.get("max_audit_param_chars", 2000))
        self._stop = threading.Event()
        self._server: socket.socket | None = None

    # -- audit --------------------------------------------------------------
    def audit(self, *, peer: tuple[int, int, int] | None, req_id, action: str,
              params: dict, ok: bool, duration_ms: float, error: str | None = None) -> None:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "epoch": time.time(),
            "pid": os.getpid(),
            "peer_pid": peer[0] if peer else None,
            "peer_uid": peer[1] if peer else None,
            "id": req_id,
            "action": action,
            "params": _summarize_params(params if isinstance(params, dict) else {}, self.max_param_chars),
            "ok": ok,
            "duration_ms": round(duration_ms, 2),
        }
        if error:
            entry["error"] = error
        try:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            print(f"reichos-agentd: cannot write audit log: {exc}", file=sys.stderr)

    # -- request handling ---------------------------------------------------
    def execute(self, request: dict, peer: tuple[int, int, int]) -> dict:
        req_id = request.get("id") if isinstance(request, dict) else None
        action = request.get("action") if isinstance(request, dict) else None
        params = request.get("params", {}) if isinstance(request, dict) else {}
        started = time.monotonic()
        error_obj: dict | None = None
        result = None
        action_name = action if isinstance(action, str) else str(action)

        def fail(code: str, message: str) -> dict:
            nonlocal error_obj
            error_obj = {"code": code, "message": message}
            return {"id": req_id, "ok": False, "error": error_obj}

        if not isinstance(request, dict):
            reply = fail("bad_request", "request must be a JSON object")
            self.audit(peer=peer, req_id=req_id, action=action_name, params={}, ok=False,
                       duration_ms=(time.monotonic() - started) * 1000, error="bad_request")
            return reply
        if not isinstance(action, str) or action not in ACTIONS:
            reply = fail("unknown_action", f"unknown action: {action_name}")
            self.audit(peer=peer, req_id=req_id, action=action_name, params=params, ok=False,
                       duration_ms=(time.monotonic() - started) * 1000, error="unknown_action")
            return reply
        if not isinstance(params, dict):
            reply = fail("bad_request", "'params' must be an object")
            self.audit(peer=peer, req_id=req_id, action=action_name, params={}, ok=False,
                       duration_ms=(time.monotonic() - started) * 1000, error="bad_request")
            return reply

        allowed, _reason = self.policy.authenticate(peer[1])
        if not allowed:
            reply = fail("unauthenticated", f"peer uid {peer[1]} is not allowed to use the ReichOS agent")
            self.audit(peer=peer, req_id=req_id, action=action_name, params=params, ok=False,
                       duration_ms=(time.monotonic() - started) * 1000, error="unauthenticated")
            return reply

        handler, _mutating = ACTIONS[action]
        try:
            self.policy.check(action, params, action_meta(action))
            if action == "shell.run":
                command = params.get("command")
                if not isinstance(command, str):
                    raise ActionError("'command' must be a string")
                self.policy.check_command(command)
            result = handler(self.cfg, params)
            ok = True
        except PolicyError as exc:
            ok = False
            error_obj = {"code": exc.code, "message": exc.message}
        except ActionError as exc:
            ok = False
            error_obj = {"code": "bad_request", "message": str(exc)}
        except FileNotFoundError as exc:
            ok = False
            error_obj = {"code": "not_found", "message": str(exc)}
        except PermissionError as exc:
            ok = False
            error_obj = {"code": "permission_denied", "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never take the daemon down
            ok = False
            error_obj = {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}
            print(f"reichos-agentd: internal error in {action}: {exc}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)

        duration = (time.monotonic() - started) * 1000
        self.audit(peer=peer, req_id=req_id, action=action_name, params=params, ok=ok,
                   duration_ms=duration, error=error_obj["code"] if error_obj else None)
        if ok:
            return {"id": req_id, "ok": True, "result": result}
        return {"id": req_id, "ok": False, "error": error_obj}

    def _handle_connection(self, conn: socket.socket, peer: tuple[int, int, int]) -> None:
        conn.settimeout(30)
        try:
            try:
                request = read_message(conn)
            except AgentError as exc:
                reply = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
            else:
                if request is None:
                    return
                reply = self.execute(request, peer)
            conn.sendall(encode_message(reply))
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    # -- server -------------------------------------------------------------
    def setup_socket(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            # Refuse to steal a live socket; remove stale ones.
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(1.0)
            try:
                probe.connect(str(self.socket_path))
            except OSError:
                self.socket_path.unlink(missing_ok=True)
            else:
                probe.close()
                raise RuntimeError(f"another agent is already listening on {self.socket_path}")
            finally:
                try:
                    probe.close()
                except OSError:
                    pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        mode = int(str(self.cfg.get("socket_mode", "0660")), 8)
        os.chmod(self.socket_path, mode)
        try:
            group = self.cfg.get("socket_group")
            if group:
                gid = grp.getgrnam(group).gr_gid
                os.chown(self.socket_path, -1, gid)
        except (KeyError, PermissionError, OSError):
            pass
        srv.listen(32)
        srv.settimeout(0.5)
        self._server = srv

    def serve_forever(self) -> None:
        self.setup_socket()
        print(
            f"reichos-agentd {__version__} listening on {self.socket_path} "
            f"(mode={self.cfg.get('mode')}, euid={os.geteuid()})",
            file=sys.stderr,
        )
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                raise
            try:
                raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                import struct

                peer = struct.unpack("3i", raw)
            except OSError:
                peer = (0, -1, -1)
            thread = threading.Thread(target=self._handle_connection, args=(conn, peer), daemon=True)
            thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reichos-agentd", description="ReichOS system control daemon")
    parser.add_argument("--config", default=None, help="path to agent.json (default /etc/reichos/agent.json)")
    parser.add_argument("--socket", default=None, help="override socket path")
    parser.add_argument("--foreground", action="store_true", help="run in the foreground (default)")
    parser.add_argument("--version", action="version", version=f"reichos-agentd {__version__}")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.socket:
        cfg["socket"] = args.socket
    daemon = AgentDaemon(cfg)

    def _stop(signum, _frame):
        daemon.shutdown()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        daemon.serve_forever()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        daemon.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
