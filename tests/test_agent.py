"""Tests for reichos-agentd, reichosctl and reichos-mcp."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class AgentError(RuntimeError):
    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code
        self.message = message


def request(action: str, params: dict | None = None, *, socket_path: str | None = None, timeout: float = 10.0):
    import socket as _socket
    path = socket_path or os.environ.get("REICHOS_AGENT_SOCKET", "/run/reichos/agent.sock")
    if not Path(path).exists():
        raise AgentError(f"agent socket not found at {path}; is reichos-agentd running?", "unavailable")
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
        s.sendall((json.dumps({"action": action, "params": params or {}}) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    except OSError as exc:
        raise AgentError(f"cannot talk to reichos-agentd: {exc}", "unavailable") from exc
    finally:
        s.close()
    if not data.strip():
        raise AgentError("empty response from reichos-agentd", "unavailable")
    reply = json.loads(data.decode())
    if not reply.get("ok"):
        err = reply.get("error") or {}
        raise AgentError(str(err.get("message", "request failed")), str(err.get("code", "error")))
    return reply.get("result")


class AgentTestBase(unittest.TestCase):
    daemon_overrides: dict = {}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="reichos-agent-test-"))
        self.sock = self.tmp / "agent.sock"
        self.audit = self.tmp / "audit.log"
        self.backups = self.tmp / "backups"
        self.lock_file = self.tmp / "agent.lock"
        self.rpkg_root = self.tmp / "rpkg-root"
        self.rpkg_root.mkdir()
        self.rpkg_conf = self.tmp / "rpkg.conf"
        self.rpkg_conf.write_text(
            "[options]\n"
            f"RootDir = {self.rpkg_root}\n"
            "PacmanDB = none\n"
            "DBPath = /var/lib/rpkg\n"
            "CacheDir = /var/cache/rpkg/pkg\n"
            "LogFile = /var/log/rpkg.log\n"
            "Architecture = x86_64\n",
            encoding="utf-8",
        )
        username = os.environ.get("USER") or Path.home().name
        self.cfg = {
            "socket": str(self.sock),
            "socket_group": "",
            "mode": "full",
            "allowed_groups": [],
            "allowed_users": [username],
            "audit_log": str(self.audit),
            "backup_dir": str(self.backups),
            "lock_file": str(self.lock_file),
            "rpkg": str(ROOT / "bin" / "rpkg"),
            "sysctl_persist_path": str(self.tmp / "99-reichos.conf"),
        }
        self.cfg.update(self.daemon_overrides)
        self.cfg_path = self.tmp / "agent.json"
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.env = os.environ.copy()
        self.env["RPKG_CONFIG"] = str(self.rpkg_conf)
        self.env["REICHOS_AGENT_SOCKET"] = str(self.sock)
        self.proc = self._start_daemon()

    def _start_daemon(self):
        proc = subprocess.Popen(
            [str(ROOT / "bin" / "reichos-agentd"), "--config", str(self.cfg_path)],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.sock.exists():
                try:
                    request("ping", socket_path=str(self.sock), timeout=2)
                    return proc
                except AgentError as exc:
                    # A daemon that answers (even with a policy denial, e.g.
                    # the auth-denied test) is up and running.
                    if exc.code != "unavailable":
                        return proc
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise AssertionError(f"daemon exited early: {out}\n{err}")
            time.sleep(0.05)
        proc.kill()
        out, err = proc.communicate()
        raise AssertionError(f"daemon did not start: {out}\n{err}")

    def tearDown(self) -> None:
        if getattr(self, "proc", None) is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, action: str, params: dict | None = None):
        return request(action, params or {}, socket_path=str(self.sock))

    def assertAgentError(self, action: str, params: dict, *, code: str | None = None, contains: str | None = None):
        with self.assertRaises(AgentError) as ctx:
            self.call(action, params)
        if code is not None:
            self.assertEqual(ctx.exception.code, code, str(ctx.exception))
        if contains is not None:
            self.assertIn(contains, str(ctx.exception))
        return ctx.exception


class AgentCoreTests(AgentTestBase):
    def test_ping_info_and_audit(self):
        self.assertTrue(self.call("ping")["pong"])
        info = self.call("system.info")
        self.assertIn("hostname", info)
        self.assertIn("kernel", info)
        self.assertGreater(info["uptime_seconds"], 0)
        self.assertTrue(self.audit.is_file())
        entries = [json.loads(line) for line in self.audit.read_text().splitlines()]
        actions = [e["action"] for e in entries]
        self.assertIn("ping", actions)
        self.assertIn("system.info", actions)
        self.assertEqual(entries[-1]["peer_uid"], os.geteuid())
        self.assertTrue(all(e["ok"] for e in entries))

    def test_shell_run_success_failure_denied_timeout(self):
        r = self.call("shell.run", {"command": "echo hi; echo err >&2"})
        self.assertEqual(r["exit_code"], 0)
        self.assertEqual(r["stdout"], "hi\n")
        self.assertEqual(r["stderr"], "err\n")
        r = self.call("shell.run", {"command": "exit 7"})
        self.assertEqual(r["exit_code"], 7)
        self.assertAgentError("shell.run", {"command": "rm -rf /"}, code="command_denied")
        self.assertAgentError("shell.run", {"command": "dd if=/dev/zero of=/dev/sda"}, code="command_denied")
        self.assertAgentError("shell.run", {"command": "true", "timeout": -1}, code="bad_request")
        started = time.monotonic()
        r = self.call("shell.run", {"command": "sleep 10", "timeout": 0.7})
        elapsed = time.monotonic() - started
        self.assertTrue(r["timed_out"])
        self.assertEqual(r["exit_code"], -9)
        self.assertLess(elapsed, 5)

        # Audit log records denied attempts.
        entries = [json.loads(line) for line in self.audit.read_text().splitlines()]
        denied = [e for e in entries if e["action"] == "shell.run" and not e["ok"]]
        self.assertTrue(any(e.get("error") == "command_denied" for e in denied))

    def test_file_write_read_backup_restore_delete(self):
        target = self.tmp / "sub" / "config.txt"
        r = self.call("file.write", {"path": str(target), "content": "v1\n"})
        self.assertTrue(r["created"])
        self.assertIsNone(r["backup_id"])
        self.assertEqual(target.read_text(), "v1\n")
        r = self.call("file.read", {"path": str(target)})
        self.assertEqual(r["content"], "v1\n")
        r = self.call("file.write", {"path": str(target), "content": "v2\n"})
        self.assertFalse(r["created"])
        backup_id = r["backup_id"]
        self.assertIsNotNone(backup_id)
        self.assertEqual(target.read_text(), "v2\n")
        backups = self.call("backup.list")
        self.assertTrue(any(b["id"] == backup_id and b["path"] == str(target) for b in backups["backups"]))
        self.call("backup.restore", {"id": backup_id})
        self.assertEqual(target.read_text(), "v1\n")
        listing = self.call("file.list", {"path": str(self.tmp)})
        self.assertTrue(any(e["name"] == "sub" and e["type"] == "dir" for e in listing["entries"]))

        deleted = self.call("file.delete", {"path": str(target)})
        self.assertFalse(target.exists())
        self.assertIsNotNone(deleted["backup_id"])
        self.call("backup.restore", {"id": deleted["backup_id"]})
        self.assertEqual(target.read_text(), "v1\n")

        d = self.tmp / "dir"
        (d / "nested").mkdir(parents=True)
        (d / "nested" / "a.txt").write_text("a")
        self.assertAgentError("file.delete", {"path": str(d)}, code="bad_request")
        self.call("file.delete", {"path": str(d), "recursive": True})
        self.assertFalse(d.exists())
        self.assertAgentError("file.delete", {"path": "/"}, code="bad_request")
        self.assertAgentError("file.write", {"path": "/proc/version", "content": "x"}, code="bad_request")
        self.assertAgentError("file.read", {"path": str(self.tmp / "missing")}, contains="does not exist")

    def test_sysctl_get_and_validation(self):
        r = self.call("sysctl.get", {"key": "kernel.ostype"})
        self.assertEqual(r["value"], "Linux")
        self.assertAgentError("sysctl.get", {"key": "kernel ostype"}, code="bad_request")
        self.assertAgentError("sysctl.set", {"key": "kernel.ostype", "value": "a\nb"}, code="bad_request")
        self.assertAgentError("sysctl.set", {"key": "bad key", "value": "1"}, code="bad_request")

    def test_services_validation_and_logs_invalid(self):
        self.assertAgentError("service.status", {"unit": "--all"}, code="bad_request")
        self.assertAgentError("service.start", {"unit": "a b"}, code="bad_request")
        self.assertAgentError("service.logs", {"unit": "x.service", "lines": 0}, code="bad_request")

    def test_packages_through_bridge(self):
        r = self.call("pkg.list")
        self.assertEqual(r["exit_code"], 0)
        self.assertEqual(r["stdout"].strip(), "")
        self.assertAgentError("pkg.install", {"packages": ["--noconfirm"]}, code="bad_request")
        self.assertAgentError("pkg.install", {"packages": []}, code="bad_request")
        r = self.call("pkg.search", {"query": "foo"})
        self.assertNotEqual(r["exit_code"], 0)  # no repos configured in this temp root

    def test_unknown_action_and_bad_params(self):
        self.assertAgentError("no.such.action", {}, code="unknown_action")
        # Direct raw request with params not an object.
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(self.sock))
        s.sendall(b'{"action":"ping","params":[]}\n')
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        s.close()
        reply = json.loads(data)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["code"], "bad_request")


class AgentLockTests(AgentTestBase):
    def test_lock_blocks_mutation_but_allows_unlock(self):
        target = self.tmp / "x.txt"
        self.call("agent.lock")
        self.assertAgentError("file.write", {"path": str(target), "content": "no"}, code="locked")
        self.assertAgentError("shell.run", {"command": "echo hi"}, code="locked")
        self.assertEqual(self.call("ping")["pong"], True)
        self.call("agent.unlock")
        self.call("file.write", {"path": str(target), "content": "yes"})
        self.assertEqual(target.read_text(), "yes")


class AgentReadOnlyTests(AgentTestBase):
    daemon_overrides = {"mode": "read-only"}

    def test_read_only_mode_denies_mutating(self):
        target = self.tmp / "x.txt"
        self.assertTrue(self.call("system.info")["hostname"])
        self.assertAgentError("file.write", {"path": str(target), "content": "no"}, code="read_only")
        self.assertAgentError("shell.run", {"command": "echo hi"}, code="read_only")
        self.assertAgentError("pkg.install", {"packages": ["foo"]}, code="read_only")
        self.assertFalse(target.exists())


class AgentAuthDeniedTests(AgentTestBase):
    daemon_overrides = {"allowed_users": [], "allowed_groups": []}

    def test_unauthorized_peer_is_rejected(self):
        if os.geteuid() == 0:
            self.skipTest("root is always authorized")
        self.assertAgentError("ping", {}, code="unauthenticated")
        entries = [json.loads(line) for line in self.audit.read_text().splitlines()]
        self.assertEqual(entries[-1]["error"], "unauthenticated")


class AgentCliAndMcpTests(AgentTestBase):
    def run_cli(self, *args: str, expect: int | None = 0):
        proc = subprocess.run(
            [str(ROOT / "bin" / "reichosctl"), "--socket", str(self.sock), *args],
            capture_output=True, text=True, env=self.env,
        )
        if expect is not None:
            self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def test_reichosctl(self):
        proc = self.run_cli("--json", "ping")
        self.assertTrue(json.loads(proc.stdout)["pong"])
        proc = self.run_cli("sh", "--", "echo hello")
        self.assertEqual(proc.stdout, "hello\n")
        self.run_cli("sh", "--", "exit 3", expect=3)
        target = self.tmp / "cli.txt"
        self.run_cli("file", "write", target.as_posix(), "-c", "cli-content")
        proc = self.run_cli("file", "read", target.as_posix())
        self.assertEqual(proc.stdout, "cli-content")
        proc = self.run_cli("--json", "status")
        self.assertEqual(json.loads(proc.stdout)["mode"], "full")
        self.run_cli("lock")
        proc = self.run_cli("file", "write", target.as_posix(), "-c", "blocked", expect=1)
        self.assertIn("locked", proc.stderr)
        self.run_cli("unlock")

    def test_mcp_stdio_protocol(self):
        target = self.tmp / "mcp.txt"
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "system_info", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "file_write", "arguments": {"path": str(target), "content": "from-mcp"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "file_read", "arguments": {"path": str(target)}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "run_command", "arguments": {"command": "exit 9"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "no_such_tool", "arguments": {}}},
        ]
        payload = "".join(json.dumps(m) + "\n" for m in messages)
        proc = subprocess.run(
            [str(ROOT / "bin" / "reichos-mcp")],
            input=payload, capture_output=True, text=True, env=self.env, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = {r["id"]: r for r in (json.loads(l) for l in proc.stdout.splitlines() if l.strip())}
        self.assertEqual(set(replies), {1, 2, 3, 4, 5, 6, 7})
        init = replies[1]["result"]
        self.assertEqual(init["serverInfo"]["name"], "reichos")
        self.assertEqual(init["protocolVersion"], "2025-11-25")
        self.assertIn("instructions", init)
        tools = replies[2]["result"]["tools"]
        names = {t["name"] for t in tools}
        for expected in ("system_info", "run_command", "pkg_install", "service_restart",
                         "file_write", "sysctl_set", "backup_restore", "audit_tail"):
            self.assertIn(expected, names)
        self.assertGreaterEqual(len(tools), 28)
        self.assertIn("hostname", replies[3]["result"]["content"][0]["text"])
        self.assertFalse(replies[3]["result"].get("isError", False))
        self.assertIn("bytes_written", replies[4]["result"]["content"][0]["text"])
        self.assertEqual(replies[5]["result"]["content"][0]["text"], "from-mcp")
        self.assertTrue(replies[6]["result"]["isError"])
        self.assertIn("exit code: 9", replies[6]["result"]["content"][0]["text"])
        self.assertTrue(replies[7]["result"]["isError"])
        self.assertIn("unknown tool", replies[7]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
