# ReichOS 0.1.0 "Genesis" release notes

Released: 2026-12-29 (local artifact release)

## Highlights

- **rpkg 0.1.0** — ReichOS's own pacman-compatible package manager with
  dependency resolution, virtual provides, version constraints, config
  `.pacnew`/`.pacsave` handling, install scriptlets, `repo-add`/`repo-remove`,
  and two-way mirroring with pacman's local database.
- **ReichOS live ISO** — bootable XFCE 4 desktop with LightDM autologin, the
  Athena **Sweet** design preinstalled, **Reich Theme Manager** (renamed fork
  of Athena Theme Manager) for all eight Athena designs, and the `[athena]`
  repository preconfigured for pacman and rpkg.
- **OpenCode system bridge** — `reichos-agentd` (root daemon with peer auth,
  policy modes, kill switch, audit log, automatic backups), `reichosctl` CLI,
  and `reichos-mcp` (31 MCP tools) preconfigured for OpenCode through
  `/etc/opencode/opencode.json`.
- **reichos-installer** — our own installer instead of Calamares: GTK 3 wizard
  + non-interactive CLI, guided GPT/UEFI/BIOS disk setup, ext4, squashfs
  deployment, GRUB installation, and a choice of desktop environment (XFCE 4,
  KDE Plasma, GNOME, Cinnamon, MATE, LXQt, Budgie, i3) and display manager
  (LightDM, SDDM, GDM, LXDM, greetd + tuigreet).
- **Upstream rename** — `CodyEdwin/athena-theme-manager` renamed on GitHub to
  `CodyEdwin/reich-theme-manager`; CLI/GUI/package branding updated to
  `reich-theme`, `reich-theme-manager`, `reich-theme-switcher`.

## Artifacts

| Artifact | Path |
| --- | --- |
| Live ISO | `iso/reichos-0.1.0-x86_64.iso` |
| ISO checksum | `iso/SHA256SUMS` |
| Local package repo | `repo/x86_64/reichos.db`, `repo/x86_64/*.pkg.tar.zst` |
| Built packages | `build/pkgs/*.pkg.tar.zst` |
| Release manifest | `out/release-manifest.json` |

## Verification (fresh results)

All checks below are reproduced by the scripts in `scripts/`. Final evidence
lives under `build/final/` and `build/logs/`.

### Unit and integration tests (no root)

`./scripts/test.sh` — **36 tests, OK**:

- `tests/test_rpkg.py` (7): version comparison parity with pacman, scriptlet
  execution, full install/upgrade/remove lifecycle with dependency and virtual
  provide resolution, `.pacnew`/`.pacsave`, cascade/autoremove/nosave, download
  only, local package files, replaces/needed, pacman DB mirroring (including a
  real `pacman --root <root> -Q` query), pacman-import and reconcile.
- `tests/test_agent.py` (12): daemon peer auth and rejection, audit log,
  shell deny patterns + timeout/process-group kill, file write/read/list/delete
  with backup and restore, sysctl validation, package tool wiring, lock switch,
  read-only mode, `reichosctl` CLI, MCP stdio initialize/tools/list/tools/call
  with 31 tools.
- `tests/test_installer.py` (17): catalog and package planning, session file
  detection, config validation/masking, backend install with a fake root
  (hostname/locale/timezone/keymap, Sweet session, live artifact and account
  cleanup including group member removal, pacman sync DB preservation, rpkg
  config rewrite, installed metadata), Plasma offline rejection, Cinnamon +
  SDDM, i3 + greetd, GNOME session preference, CLI listing/refusal/JSON/
  config-file/error paths, GUI import. Kernel/initramfs generation and GRUB
  are covered by the QEMU install/boot test below.

### Real repositories and OpenCode

- `./scripts/test-network.sh` — syncs real Arch `core` and Athena repositories
  with rpkg and checks `-Ss`/`-Si` for `bash`, `athena-sweetdark-design` and
  `athena-graphite-design`: **passed**.
- `./scripts/test-opencode.sh` — starts `reichos-agentd` with a temporary
  config, boots `opencode serve`, has OpenCode invoke `reichos_system_info`
  (answer: `hostname: arch`, `agent_version: 0.1.0`), checks
  `opencode mcp list` → `✓ reichos connected`, and checks the daemon audit log
  recorded `system.info`: **passed**.

### QEMU: live ISO

`python3 scripts/test-vm.py live --outdir build/final/vm-live` (BIOS/SeaBIOS,
KVM, 1280×800 headless VGA, serial + monitor sockets):

- boots to the serial shell as `reich` (autologin) and to the XFCE 4 desktop via
  LightDM autologin;
- all checks pass: os-release, user/groups (`wheel`, `reichos-agent`),
  `lightdm`/`reichos-agentd`/`NetworkManager` active, XFCE processes
  (`xfce4-session`, `xfwm4`, `xfdesktop`, `xfce4-panel`), Sweet theme in
  `xsettings`/`xfwm4` and live via `xfconf-query`, Sweet assets, Reich Theme
  Manager status (`Active Athena design: Sweet`, Athena repo configured, seven
  other designs available), installed packages, rpkg import via pacman DB,
  agent bridge (`ping`, root command, info), OpenCode 2.6.7 with config and
  agents file, OpenCode autostart terminal, and the GTK installer window;
- screenshots: `build/final/vm-live/live-desktop.png`,
  `build/final/vm-live/live-installer-gui.png`.

### QEMU: end-to-end install and installed boot

1. `python3 scripts/test-vm.py live --outdir build/final/live-install
   --install-disk build/final/test-disk.raw` boots the live ISO with a blank
   20 GiB virtio disk, runs
   `sudo reichos-installer --cli --offline --yes --json ...` in the live VM
   (GPT + BIOS boot + ext4, unsquashfs, system config, user, service enables,
   kernel copy + `mkinitcpio -P`, GRUB install, fstab, finalize) and reports
   `"ok": true`; all live checks still pass afterwards. Screenshot:
   `build/final/live-install/live-desktop.png`.
2. `python3 scripts/test-vm.py installed --disk build/final/test-disk.raw
   --outdir build/final/installed` boots the installed disk with GRUB + kernel
   + initramfs, logs in as `testuser` on the serial console, and passes all
   installed checks: ReichOS os-release, username/hostname/groups, live
   artifacts removed and `installed.json` present, `lightdm` /
   `reichos-agentd` / `NetworkManager` active and enabled, GRUB config with
   ReichOS entry and generated fstab, `/boot/vmlinuz-linux` +
   `/boot/initramfs-linux.img` with archiso mkinitcpio drop-in removed,
   installed packages, rpkg via the bridge with the local live repo stripped,
   agent bridge, Sweet theme assets and athena sync DB, LightDM greeter
   running; then restarts LightDM with the test user in `autologin` to verify
   the installed XFCE desktop. Screenshot:
   `build/final/installed/installed-desktop.png`.

### Artifact checksum

- ISO: `iso/reichos-0.1.0-x86_64.iso`
  SHA-256 `3d129a83544bea00e4eecf6a7277fcc60ccaadbdf1024b0698d39b5fe7fc7765`
- `cd iso && sha256sum -c SHA256SUMS` — OK
- `./scripts/release.sh` — writes `out/release-manifest.json`.

## Known limitations

- Package signatures are not verified by rpkg; pacman is configured with
  `SigLevel = Optional TrustAll` in 0.1 for unsigned local/Athena repo
  simplicity. rpkg verifies SHA-256 values from repository databases.
- Full OpenCode control means root-equivalent power for the agent; see
  `docs/opencode.md` for the security model. There is no per-action approval
  prompt in 0.1; use read-only mode or the lock switch when appropriate.
- Installer: guided erase-disk only (no dual-boot shrinking, LVM, RAID, LUKS);
  ext4 only; one disk; installed systems use password-required `sudo` for
  humans (the OpenCode bridge itself is root).
- Non-XFCE desktops and display managers are downloaded during installation
  (internet required); only XFCE 4 + LightDM installs offline.
- The `[reichos]` repository is local to the live image (and build outputs);
  no remote mirror is hosted.
