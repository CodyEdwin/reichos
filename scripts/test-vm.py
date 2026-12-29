#!/usr/bin/env python3
"""Automated QEMU tests for ReichOS live and installed systems (headless, serial driven)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def ppm_to_png(src: Path, dst: Path) -> bool:
    """Convert a binary P6 PPM screenshot to PNG using only the stdlib."""
    data = src.read_bytes()
    if not data.startswith(b"P6"):
        return False
    # Parse header tokens, skipping comments.
    tokens: list[bytes] = []
    i = 2
    while len(tokens) < 3:
        while i < len(data) and data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while i < len(data) and data[i:i + 1] != b"\n":
                i += 1
            continue
        j = i
        while j < len(data) and not data[j:j + 1].isspace():
            j += 1
        tokens.append(data[i:j])
        i = j
    i += 1  # single whitespace byte after maxval
    w, h, maxv = int(tokens[0]), int(tokens[1]), int(tokens[2])
    pixels = data[i:]
    if maxv != 255 or len(pixels) < w * h * 3:
        return False
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw.extend(pixels[y * stride:(y + 1) * stride])

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    png += chunk(b"IEND", b"")
    dst.write_bytes(png)
    return True


class VM:
    def __init__(self, args: argparse.Namespace, outdir: Path, mode: str):
        self.args = args
        self.outdir = outdir
        self.mode = mode
        self.serial_sock = outdir / "serial.sock"
        self.monitor_sock = outdir / "monitor.sock"
        self.serial_log = outdir / "serial.log"
        self.serial: socket.socket | None = None
        self.monitor: socket.socket | None = None
        self.serial_buf = b""
        self.counter = 0
        self.proc: subprocess.Popen | None = None

    def start(self):
        self.outdir.mkdir(parents=True, exist_ok=True)
        for p in (self.serial_sock, self.monitor_sock):
            p.unlink(missing_ok=True)
        qemu = [
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "2",
            "-m", str(self.args.memory), "-display", "none", "-vga", "std",
            "-no-reboot", "-device", "virtio-net-pci,netdev=n0",
            "-netdev", f"user,id=n0",
            "-chardev", f"socket,id=ser,path={self.serial_sock},server=on,wait=off",
            "-serial", "chardev:ser",
            "-monitor", f"unix:{self.monitor_sock},server=on,wait=off",
        ]
        uefi = getattr(self.args, "uefi", False) or bool(getattr(self.args, "uefi_vars", None))
        if uefi:
            qemu[1:1] = ["-machine", "q35"]
            ovmf_code = "/usr/share/edk2/x64/OVMF_CODE.4m.fd"
            ovmf_vars_src = "/usr/share/edk2/x64/OVMF_VARS.4m.fd"
            vars_arg = getattr(self.args, "uefi_vars", None)
            if vars_arg:
                vars_path = Path(vars_arg)
            else:
                vars_path = self.outdir / "OVMF_VARS.fd"
                if not vars_path.exists():
                    shutil.copy2(ovmf_vars_src, vars_path)
            qemu += [
                "-drive", f"if=pflash,format=raw,readonly=on,file={ovmf_code}",
                "-drive", f"if=pflash,format=raw,file={vars_path}",
            ]
        if self.mode == "live":
            qemu += ["-boot", "d", "-cdrom", str(self.args.iso)]
            if self.args.install_disk:
                qemu += ["-drive", f"file={self.args.install_disk},format=raw,if=virtio,cache=unsafe"]
        else:
            qemu += ["-boot", "c", "-drive", f"file={self.args.disk},format=raw,if=virtio,cache=unsafe"]
        self.qemu_cmd = qemu
        (self.outdir / "qemu-command.txt").write_text(" ".join(qemu) + "\n")
        deadline = time.time() + 15
        self.proc = subprocess.Popen(qemu, stdout=open(self.outdir / "qemu.out", "wb"), stderr=subprocess.STDOUT)
        while time.time() < deadline:
            if self.serial_sock.exists() and self.monitor_sock.exists():
                break
            if self.proc.poll() is not None:
                raise RuntimeError(f"QEMU exited early ({self.proc.returncode}): {(self.outdir / 'qemu.out').read_text(errors='replace')[-2000:]}")
            time.sleep(0.1)
        else:
            raise RuntimeError("timed out waiting for QEMU sockets")
        self.serial = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.serial.connect(str(self.serial_sock))
        self.serial.setblocking(False)
        self.monitor = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.monitor.settimeout(5)
        self.monitor.connect(str(self.monitor_sock))
        self._monitor_drain()

    def _monitor_drain(self):
        try:
            self.monitor.settimeout(0.2)
            while self.monitor.recv(4096):
                pass
        except OSError:
            pass
        finally:
            self.monitor.settimeout(10)

    def drain(self) -> bytes:
        got = b""
        try:
            while True:
                chunk = self.serial.recv(65536)
                if not chunk:
                    break
                got += chunk
        except BlockingIOError:
            pass
        except OSError:
            pass
        if got:
            self.serial_buf += got
            with open(self.serial_log, "ab") as fh:
                fh.write(got)
        return got

    def wait_output(self, pattern: bytes | str | re.Pattern, timeout: float, start_at: int = 0) -> bool:
        if isinstance(pattern, str):
            pattern = re.compile(pattern.encode())
        elif isinstance(pattern, bytes):
            pattern = re.compile(pattern)
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.drain()
            if pattern.search(self.serial_buf[start_at:]):
                return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.2)
        return False

    def send(self, text: str):
        self.serial.sendall(text.encode())

    def run_cmd(self, cmd: str, timeout: float = 120.0) -> dict:
        self.counter += 1
        n = self.counter
        start_marker = f"__START_{n}__"
        full = f"echo {start_marker}; ( {cmd} ); echo __DONE_{n}__=$?"
        self.send(full + "\r")
        begin = len(self.serial_buf)
        deadline = time.time() + timeout
        match = None
        while time.time() < deadline:
            self.drain()
            chunk = self.serial_buf[begin:]
            # Shell integration OSC sequences can be interleaved around our
            # markers, so match anywhere. The echoed command contains the
            # literal '$?' rather than digits, so only real results match.
            matches = list(re.finditer(rf"__DONE_{n}__=(\d+)".encode(), chunk))
            if matches:
                match = matches[-1]
                break
            if self.proc.poll() is not None:
                break
            time.sleep(0.2)
        if match is None:
            raise RuntimeError(f"command timed out after {timeout}s: {cmd[:120]}\n--- tail ---\n{self.serial_buf[begin:].decode(errors='replace')[-3000:]}")
        starts = list(re.finditer(rf"__START_{n}__\r?\n".encode(), chunk))
        output = chunk[starts[-1].end():match.start()] if starts else chunk[:match.start()]
        text = output.decode("utf-8", "replace").replace("\r\n", "\n").strip("\n")
        return {"rc": int(match.group(1)), "output": text}

    def screenshot(self, name: str = "screen") -> Path | None:
        ppm = self.outdir / f"{name}.ppm"
        png = self.outdir / f"{name}.png"
        ppm.unlink(missing_ok=True)
        self.monitor.sendall(f"screendump {ppm}\r\n".encode())
        time.sleep(0.5)
        try:
            self.monitor.settimeout(2)
            self.monitor.recv(65536)
        except OSError:
            pass
        # QEMU creates the PPM before finishing the write; wait for a stable size.
        deadline = time.time() + 20
        last_size = -1
        stable = 0
        while time.time() < deadline:
            if ppm.exists():
                size = ppm.stat().st_size
                if size > 0 and size == last_size:
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                    last_size = size
            time.sleep(0.25)
        if not ppm.exists():
            return None
        if ppm_to_png(ppm, png):
            return png
        return ppm

    def shutdown_guest(self, password: str | None = None, timeout: float = 45) -> bool:
        if password:
            cmd = f"sync; echo {password} | sudo -S poweroff"
        else:
            cmd = "sync; sudo -n poweroff"
        try:
            self.send(cmd + "\r")
        except OSError:
            pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.drain()
            if self.proc.poll() is not None:
                return True
            time.sleep(0.3)
        self.proc.kill()
        return False

    def close(self):
        for s in (self.serial, self.monitor):
            try:
                s.close()
            except Exception:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


def write_summary(outdir: Path, data: dict) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    existing = {}
    summary = outdir / "summary.json"
    if summary.is_file():
        try:
            existing = json.loads(summary.read_text())
        except ValueError:
            existing = {}
    existing.update(data)
    summary.write_text(json.dumps(existing, indent=2) + "\n")


def live_checks(vm: VM, report: dict) -> None:
    def check(name: str, cmd: str, timeout: float = 60.0, must: list[str] | None = None, forbid: list[str] | None = None):
        res = vm.run_cmd(cmd, timeout=timeout)
        entry = {"rc": res["rc"], "output": res["output"][-4000:]}
        problems = []
        if res["rc"] != 0:
            problems.append(f"nonzero rc {res['rc']}")
        for s in must or []:
            if s not in res["output"]:
                problems.append(f"missing {s!r}")
        for s in forbid or []:
            if s in res["output"]:
                problems.append(f"unexpected {s!r}")
        entry["ok"] = not problems
        if problems:
            entry["problems"] = problems
        report["checks"][name] = entry
        print(("PASS " if entry["ok"] else "FAIL ") + name + ("" if entry["ok"] else f": {problems}"), flush=True)
        return res

    check("os-release", "head -4 /etc/os-release", must=["NAME=\"ReichOS\"", "ID=reichos"])
    check("user", "whoami; cat /etc/hostname; id -nG", must=["reich", "reichos-live", "wheel", "reichos-agent"])
    check("services", "systemctl is-active lightdm reichos-agentd NetworkManager", must=["active"])
    check("xfce-processes", "pgrep -a xfce4-session; pgrep -a xfwm4; pgrep -a xfdesktop; pgrep -a xfce4-panel", must=["xfce4-session", "xfwm4", "xfdesktop", "xfce4-panel"])
    check("theme-files", "grep -h -E 'ThemeName|IconThemeName|CursorThemeName' ~/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml; grep -h '/general/theme\\|name=\"theme\"' ~/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml | head -2", must=["Sweet-Dark-v40", "candy-icons", "oreo_spark_purple_cursors", "Everblush-xfwm"])
    env_cmd = (
        "eval \"$(tr '\\0' '\\n' < /proc/$(pgrep -u reich -x xfwm4 | head -1)/environ | "
        "grep -E '^(DISPLAY|XAUTHORITY|DBUS_SESSION_BUS_ADDRESS)=')\"; "
        "export DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS 2>/dev/null; "
    )
    check("xfconf-live", env_cmd + "xfconf-query -c xsettings -p /Net/ThemeName; xfconf-query -c xfwm4 -p /general/theme; xfconf-query -c xfce4-desktop -lv | grep -m1 last-image", must=["Sweet-Dark-v40", "Everblush-xfwm", "neon-circle.png"])
    check("sweet-assets", "test -f /usr/share/backgrounds/athena/neon-circle.png && test -d /usr/share/themes/Sweet-Dark-v40 && test -d /usr/share/icons/candy-icons && echo assets-ok", must=["assets-ok"])
    check("theme-manager", env_cmd + "test -f /var/lib/pacman/sync/athena.db && echo athena-db-ok; reich-theme status; reich-theme list | grep -E 'sweet|temple'", must=["athena-db-ok", "Active Athena design: Sweet", "Sweet-Dark-v40", "sweet", "active"])
    check("packages", "pacman -Q athena-sweetdark-design reich-theme-manager reichos-installer reichos-agent rpkg opencode reichos-opencode-config | cut -d' ' -f1 | sort", must=["athena-sweetdark-design", "opencode", "reich-theme-manager", "reichos-installer", "reichos-agent", "rpkg", "reichos-opencode-config"])
    check("no-python-live", "if command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1; then echo python-present; exit 1; fi; pacman -Q python python-gobject 2>/dev/null && exit 1; ls -d /usr/lib/python* >/dev/null 2>&1 && exit 1; test -x /usr/bin/rpkg && test -x /usr/bin/reichos-agentd && test -x /usr/bin/reich-theme && test -x /usr/bin/reichos-installer && test -x /usr/bin/reichos-installer-gui && test -x /usr/bin/reich-theme-manager && echo no-python-ok", must=["no-python-ok"])
    check("open-theme-manager", "command -v reich-theme; command -v reich-theme-manager; ls /usr/share/applications/reich-theme-manager.desktop /usr/share/applications/reichos-installer.desktop /usr/share/applications/reichos-opencode.desktop", must=["/usr/bin/reich-theme", "/usr/bin/reich-theme-manager", "reich-theme-manager.desktop", "reichos-installer.desktop", "reichos-opencode.desktop"])
    check("rpkg-import", "reichosctl pkg list | grep --color=never -E '^(opencode|reichos-installer|athena-sweetdark-design|rpkg) '", must=["opencode 2.6.7", "reichos-installer 0.1.1", "athena-sweetdark-design", "rpkg 0.1.1"])
    check("agent-bridge", "reichosctl ping; reichosctl sh -- 'echo bridge-ok'; reichosctl --json info | head -3", must=["bridge-ok", "\"pong\""])
    check("opencode-install", "opencode --version; test -f /etc/opencode/opencode.json && grep -q reichos-mcp /etc/opencode/opencode.json && echo config-ok; test -f /etc/reichos/AGENTS.md && echo agents-ok", timeout=60, must=["config-ok", "agents-ok", "2.6.7"])
    check("opencode-autostart", "sleep 5; pgrep -a opencode | head -3", timeout=30, must=["opencode"])
    png = vm.screenshot("live-desktop")
    report["screenshot"] = str(png) if png else None
    print(f"screenshot: {png}", flush=True)
    if not report.get("installer_ran"):
        # Smoke-test the GTK installer window in the live XFCE session.
        res = vm.run_cmd(
            env_cmd + "pkill -x opencode 2>/dev/null; pkill -x xfce4-terminal 2>/dev/null; sleep 1; "
            "nohup /usr/bin/reichos-installer --gui >/tmp/reichos-installer-gui.log 2>&1 & sleep 6; "
            "if pgrep -f 'reichos-installer-gui' >/tmp/reichos-installer-gui.pid "
            "&& ! grep -q Traceback /tmp/reichos-installer-gui.log; then "
            "cat /tmp/reichos-installer-gui.pid; echo gui-running; "
            "else cat /tmp/reichos-installer-gui.log; exit 1; fi",
            timeout=40,
        )
        gui_ok = res["rc"] == 0 and "gui-running" in res["output"]
        report["checks"]["installer-gui"] = {"ok": gui_ok, "rc": res["rc"], "output": res["output"][-2500:]}
        print(("PASS " if gui_ok else "FAIL ") + "installer-gui", flush=True)
        if gui_ok:
            png_gui = vm.screenshot("live-installer-gui")
            report["screenshot_installer"] = str(png_gui) if png_gui else None
            print(f"screenshot: {png_gui}", flush=True)
        vm.run_cmd("pkill -f 'reichos-installer-gui' || true; sleep 1", timeout=20)
        # Smoke-test the Reich Theme Manager GTK window and backend in the live session.
        res = vm.run_cmd(
            env_cmd + "nohup /usr/bin/reich-theme-manager >/tmp/reichos-theme-gui.log 2>&1 & sleep 5; "
            "if pgrep -f '/usr/bin/reich-theme-manager' >/tmp/reichos-theme-gui.pid "
            "&& ! grep -q Traceback /tmp/reichos-theme-gui.log; then "
            "cat /tmp/reichos-theme-gui.pid; echo theme-gui-running; "
            "else cat /tmp/reichos-theme-gui.log; exit 1; fi",
            timeout=40,
        )
        theme_ok = res["rc"] == 0 and "theme-gui-running" in res["output"]
        report["checks"]["theme-manager-gui"] = {"ok": theme_ok, "rc": res["rc"], "output": res["output"][-2500:]}
        print(("PASS " if theme_ok else "FAIL ") + "theme-manager-gui", flush=True)
        if theme_ok:
            png_theme = vm.screenshot("live-theme-manager")
            report["screenshot_theme"] = str(png_theme) if png_theme else None
            print(f"screenshot: {png_theme}", flush=True)
        vm.run_cmd("pkill -f '/usr/bin/reich-theme-manager' || true; sleep 1", timeout=20)


def run_live(args) -> int:
    outdir = Path(args.outdir)
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True)
    vm = VM(args, outdir, "live")
    report = {"mode": "live", "iso": str(args.iso), "checks": {}}
    rc = 0
    try:
        vm.start()
        print("boot: waiting for live shell...", flush=True)
        if not vm.wait_output(rb"\[reich@[^\]]+\][#$] ", args.timeout):
            tail = vm.serial_buf.decode("utf-8", "replace")[-4000:]
            raise RuntimeError(f"live shell did not appear in {args.timeout}s\n--- serial tail ---\n{tail}")
        print("boot: live shell ready", flush=True)
        time.sleep(2)
        if args.install_disk:
            if args.manual_install:
                print("install: creating GPT + BIOS boot + root partitions with partition helpers...", flush=True)
                for pcmd in (
                    "sudo reichos-installer --cli --part-wipe /dev/vda",
                    "sudo reichos-installer --cli --part-add /dev/vda 8 biosboot",
                    "sudo reichos-installer --cli --part-add /dev/vda 0 root",
                ):
                    r = vm.run_cmd(pcmd, timeout=60)
                    print(f"  {pcmd}: rc={r['rc']} {r['output'][-200:]}", flush=True)
                    report["checks"][f"helper:{pcmd.split()[-3]}"] = {"ok": r["rc"] == 0, "output": r["output"][-500:]}
                cmd = (
                    "sudo reichos-installer --cli "
                    f"--disk /dev/vda --manual-partition /dev/vda1:biosboot:false --manual-partition /dev/vda2:root:true "
                    f"--username {args.install_user} --password {args.install_password} "
                    f"--fullname 'ReichOS Test User' --hostname reichos-test --desktop xfce "
                    f"--display-manager lightdm --offline --yes --json"
                )
            else:
                extra = ""
                if getattr(args, "uefi", False):
                    extra += " --efi"
                if getattr(args, "bootloader", "grub") != "grub":
                    extra += f" --bootloader {args.bootloader}"
                cmd = (
                    "sudo reichos-installer --cli "
                    f"--disk /dev/vda --username {args.install_user} --password {args.install_password} "
                    f"--fullname 'ReichOS Test User' --hostname reichos-test --desktop xfce "
                    f"--display-manager lightdm --offline --yes{extra} --json"
                )
            print("install: running installer in live VM (this can take several minutes)...", flush=True)
            res = vm.run_cmd(cmd, timeout=args.install_timeout)
            (outdir / "installer-output.txt").write_text(res["output"])
            report["installer_rc"] = res["rc"]
            tail = res["output"][-6000:]
            (outdir / "installer-tail.txt").write_text(tail)
            ok = res["rc"] == 0 and '"ok": true' in res["output"]
            report["checks"]["installer"] = {"ok": ok, "rc": res["rc"], "output": tail[-3000:]}
            report["installer_ran"] = True
            print(("PASS " if ok else "FAIL ") + "installer", flush=True)
            if not ok:
                print(tail, flush=True)
                rc = 1
            else:
                vm.run_cmd("sudo sync", timeout=60)
        if args.screenshot_only:
            pass
        else:
            live_checks(vm, report)
        write_summary(outdir, report)
        failed = [k for k, v in report["checks"].items() if not v.get("ok")]
        if failed:
            rc = 1
        vm.shutdown_guest(None)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", flush=True)
        report["error"] = str(exc)
        write_summary(outdir, report)
        rc = 1
    finally:
        vm.close()
    return rc


def run_installed(args) -> int:
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    vm = VM(args, outdir, "installed")
    report = {"mode": "installed", "disk": str(args.disk), "checks": {}}
    rc = 0
    try:
        vm.start()
        print("boot: waiting for serial login prompt...", flush=True)
        if not vm.wait_output(rb"login: ", args.timeout):
            tail = vm.serial_buf.decode("utf-8", "replace")[-4000:]
            raise RuntimeError(f"login prompt did not appear in {args.timeout}s\n--- serial tail ---\n{tail}")
        vm.send(args.user + "\r")
        if not vm.wait_output(rb"Password: ", 20, start_at=len(vm.serial_buf) - 200):
            raise RuntimeError("password prompt did not appear")
        vm.send(args.password + "\r")
        if not vm.wait_output(rb"\$ ", 30, start_at=len(vm.serial_buf) - 200):
            raise RuntimeError("login failed (no shell prompt)")
        print("boot: logged in via serial", flush=True)
        pw = args.password

        def check(name: str, cmd: str, timeout: float = 60.0, must: list[str] | None = None):
            res = vm.run_cmd(cmd, timeout=timeout)
            problems = []
            if res["rc"] != 0:
                problems.append(f"nonzero rc {res['rc']}")
            for s in must or []:
                if s not in res["output"]:
                    problems.append(f"missing {s!r}")
            ok = not problems
            report["checks"][name] = {"ok": ok, "rc": res["rc"], "output": res["output"][-3000:], "problems": problems}
            print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {problems}"), flush=True)
            return res

        check("installed-os-release", "cat /etc/os-release | head -4", must=["ReichOS", "ID=reichos"])
        check("installed-user", "whoami; cat /etc/hostname; id -nG", must=[args.user, "reichos-test", "wheel", "reichos-agent"])
        check("no-live-artifacts", "test ! -e /etc/reichos/live && test ! -e /etc/sudoers.d/10-reichos-live && test ! -e /home/reich && echo cleaned; cat /etc/reichos/installed.json", must=["cleaned", "ReichOS", "xfce", "lightdm"])
        check("installed-services", "systemctl is-active lightdm reichos-agentd NetworkManager; systemctl is-enabled lightdm reichos-agentd", must=["active", "enabled"])
        if getattr(args, "bootloader", "grub") == "refind":
            check("installed-bootloader", f"echo {pw} | sudo -S sh -c 'test -f /boot/refind_linux.conf && grep -q root=UUID= /boot/refind_linux.conf && echo refind-ok; ls /boot/efi/EFI/refind/refind_x64.efi /boot/efi/EFI/BOOT/BOOTX64.EFI 2>/dev/null | head -3; cat /etc/fstab'", must=["refind-ok", "ext4", "UUID="])
            check("installed-bootloader-record", "cat /etc/reichos/installed.json", must=["\"bootloader\": \"refind\"", "\"efi\": true"])
        else:
            check("installed-grub", f"echo {pw} | sudo -S sh -c 'test -f /boot/grub/grub.cfg && grep -q ReichOS /boot/grub/grub.cfg && echo grub-ok; cat /etc/fstab'", must=["grub-ok", "ext4", "UUID="])
        check("installed-kernel", "test -f /boot/vmlinuz-linux && test -f /boot/initramfs-linux.img && test ! -e /etc/mkinitcpio.conf.d/archiso.conf && echo kernel-ok; ls -l /boot | head -8", must=["kernel-ok", "vmlinuz-linux", "initramfs-linux.img"])
        check("installed-packages", "pacman -Q reichos-installer rpkg reichos-agent opencode reich-theme-manager athena-sweetdark-design reichos-release | cut -d' ' -f1 | sort", must=["rpkg", "opencode", "reich-theme-manager", "athena-sweetdark-design", "reichos-installer", "reichos-agent", "reichos-release"])
        check("installed-no-python", "if command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1; then echo python-present; exit 1; fi; pacman -Q python python-gobject 2>/dev/null && exit 1; ls -d /usr/lib/python* >/dev/null 2>&1 && exit 1; echo no-python-ok", must=["no-python-ok"])
        check("installed-rpkg", "reichosctl pkg list | grep --color=never -E '^(opencode|reich-theme-manager|rpkg) '; test -f /etc/rpkg/rpkg.conf && ! grep -q 'file:///opt/reichos' /etc/rpkg/rpkg.conf && echo rpkg-conf-ok", must=["opencode 2.6.7", "rpkg 0.1.1", "rpkg-conf-ok"])
        check("installed-agent", "reichosctl ping; test -S /run/reichos/agent.sock && echo socket-ok", must=["socket-ok"])
        check("installed-theme", "grep -h -E 'ThemeName|IconThemeName' ~/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml; test -d /usr/share/themes/Sweet-Dark-v40 && test -f /var/lib/pacman/sync/athena.db && echo theme-ok", must=["Sweet-Dark-v40", "candy-icons", "theme-ok"])
        # LightDM greeter is running before autologin test.
        check("greeter-running", "pgrep -a lightdm; pgrep -a lightdm-gtk-greeter; pgrep -a Xorg | head -2", must=["lightdm-gtk-greeter"])
        # Configure temporary autologin to verify the installed desktop session.
        cmd = (
            f"echo {pw} | sudo -S sh -c 'groupadd -f autologin; usermod -aG autologin {args.user}; "
            f"printf \"[Seat:*]\\nautologin-user={args.user}\\nautologin-user-timeout=0\\nautologin-session=xfce\\n\" "
            "> /etc/lightdm/lightdm.conf.d/99-test-autologin.conf' && "
            f"echo {pw} | sudo -S systemctl restart lightdm"
        )
        vm.run_cmd(cmd, timeout=90)
        time.sleep(12)
        vm.wait_output(rb".", 2, start_at=len(vm.serial_buf))
        png = vm.screenshot("installed-desktop")
        report["screenshot"] = str(png) if png else None
        print(f"screenshot: {png}", flush=True)
        check("installed-desktop", "sleep 2; pgrep -a xfce4-session; pgrep -a xfwm4; pgrep -a xfdesktop; pgrep -a xfce4-panel", must=["xfce4-session", "xfwm4", "xfdesktop", "xfce4-panel"])
        failed = [k for k, v in report["checks"].items() if not v.get("ok")]
        if failed:
            rc = 1
        write_summary(outdir, report)
        vm.shutdown_guest(args.password)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", flush=True)
        report["error"] = str(exc)
        write_summary(outdir, report)
        rc = 1
    finally:
        vm.close()
    return rc


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated QEMU tests for ReichOS")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_live = sub.add_parser("live")
    p_live.add_argument("--iso", type=Path, default=sorted((ROOT / "iso").glob("reichos-*.iso"))[-1])
    p_live.add_argument("--outdir", default=str(ROOT / "build" / "vm-live"))
    p_live.add_argument("--timeout", type=float, default=240)
    p_live.add_argument("--install-disk", default=None, help="attach this raw disk and run the CLI installer on /dev/vda")
    p_live.add_argument("--install-user", default="testuser")
    p_live.add_argument("--install-password", default="reichos-test-pw")
    p_live.add_argument("--install-timeout", type=float, default=900)
    p_live.add_argument("--manual-install", action="store_true", help="use the partition helpers + manual_partitions instead of guided erase-disk")
    p_live.add_argument("--uefi", action="store_true", help="boot the live VM with OVMF (UEFI) instead of SeaBIOS")
    p_live.add_argument("--bootloader", default="grub", choices=["grub", "refind"])
    p_live.add_argument("--screenshot-only", action="store_true")
    p_live.add_argument("--memory", default="4096")

    p_inst = sub.add_parser("installed")
    p_inst.add_argument("--disk", type=Path, required=True)
    p_inst.add_argument("--outdir", default=str(ROOT / "build" / "vm-installed"))
    p_inst.add_argument("--user", default="testuser")
    p_inst.add_argument("--password", default="reichos-test-pw")
    p_inst.add_argument("--timeout", type=float, default=240)
    p_inst.add_argument("--memory", default="4096")
    p_inst.add_argument("--uefi-vars", default=None, help="OVMF vars file from the live UEFI install run")
    p_inst.add_argument("--bootloader", default="grub", choices=["grub", "refind"])

    args = parser.parse_args()
    if args.mode == "live":
        return run_live(args)
    return run_installed(args)


if __name__ == "__main__":
    sys.exit(main())
