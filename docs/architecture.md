# ReichOS architecture

ReichOS 0.1 "Genesis" is an Arch-based, AI-native Linux distribution. It reuses
the Arch package format, Arch repositories and `pacman`, while adding its own
package manager, desktop defaults, installer and system bridge for OpenCode.

```
┌──────────────────────────────────────────────────────────────────────┐
│                        User / OpenCode TUI                          │
│   desktop launchers · panel · serial/console · install media        │
└───────────────┬───────────────────────────────┬──────────────────────┘
                │ structured MCP calls          │ interactive use
                ▼                               ▼
       reichos-mcp (stdio MCP)          reichosctl / terminal / XFCE
                │ JSON-lines over Unix socket
                ▼
       reichos-agentd (root, /run/reichos/agent.sock)
         peer auth · policy (full/read-only, lock) · audit · backups
          │            │             │             │
          ▼            ▼             ▼             ▼
        rpkg       systemctl      files/sysctl   /bin/sh as root
          │
          ▼
   /var/lib/rpkg (rpkg state)  ⇄  /var/lib/pacman/local (pacman state)
          │
          ▼
   [reichos] local repo · [core]/[extra] Arch repos · [athena] Athena repo
```

## Components

### rpkg — own package manager, pacman compatible

`rpkg` is a Python implementation of a pacman-style package manager using the
same on-disk package format (`.pkg.tar.zst`, `.PKGINFO`, `.INSTALL`) and
repository database format (`repo.db` / `repo.db.tar.gz` with `desc` entries).
It supports synchronising databases, resolving dependencies and virtual
provides, installing, upgrading, removing (with `-Rs`, `-Rn`, `-Rc`), config
file backup semantics (`.pacnew`, `.pacsave`), install scriptlets, queries and
`repo-add` / `repo-remove`.

rpkg maintains `/var/lib/rpkg/local/db.json` and mirrors every transaction into
pacman's `/var/lib/pacman/local/<name>-<version>/{desc,files}`. On each start
it imports packages installed by pacman and removes packages that pacman
removed. This lets pacman-based software such as the Athena repository and the
Reich Theme Manager coexist with rpkg without divergent views of installed
packages.

See [package-manager.md](package-manager.md).

### OpenCode system bridge

- `reichos-agentd` runs as root under systemd, listening on
  `/run/reichos/agent.sock` (0660, group `reichos-agent`). Peers are
  authenticated with `SO_PEERCRED`; root and members of `wheel` or
  `reichos-agent` are accepted (configurable).
- `reichosctl` is the human CLI for the same socket.
- `reichos-mcp` is a stdio MCP server exposing 31 tools to OpenCode. OpenCode
  loads it from `/etc/opencode/opencode.json` for every user.

See [opencode.md](opencode.md) for the tool list and security model.

### Desktop

XFCE 4 with LightDM autologin on the live image. The Athena **Sweet** design is
preinstalled: GTK `Sweet-Dark-v40`, icons `candy-icons`, cursors
`oreo_spark_purple_cursors`, xfwm4 `Everblush-xfwm`, wallpaper
`/usr/share/backgrounds/athena/neon-circle.png`. The **Reich Theme Manager**
(fork of the user's Athena Theme Manager, renamed and shipped as
`reich-theme-manager`) switches between all eight Athena designs from the
`[athena]` repository. The `[athena]` repository is configured in both pacman
and rpkg.

### Installer

`reichos-installer` replaces Calamares for 0.1. It is our own installer with a
Python backend, a GTK 3 wizard (`--gui`) and a non-interactive CLI. It performs
guided erase-disk partitioning (GPT; UEFI ESP or BIOS boot partition + ext4),
unpacks the live squashfs, creates the user, configures locale/timezone/keymap,
optionally installs another desktop environment and display manager, installs
GRUB for UEFI/BIOS, writes `/etc/fstab` and scrubs live-only artifacts.

See [installer.md](installer.md).

### Build system

| Path | Purpose |
| --- | --- |
| `src/rpkg/` | package manager modules |
| `src/reichos_agent/` | daemon, CLI, MCP server |
| `src/reichos_installer/` | backend, CLI and GUI |
| `packages/*/PKGBUILD` | first-party packages (built with makepkg) |
| `packages/reich-theme-manager/upstream/` | vendored renamed theme manager source |
| `profile/` | archiso profile + airootfs overlay |
| `scripts/build-packages.sh` | builds packages into `build/pkgs` |
| `scripts/build-aur-deps.sh` | builds Sweet icon AUR dependencies |
| `scripts/build-repo.sh` | copies packages to `repo/x86_64` + `rpkg repo-add` |
| `scripts/build-iso.sh` | stages live overlay, seeds pacman sync DBs, runs mkarchiso |
| `scripts/test-vm.py` | headless QEMU live/installed boot + installer tests |
| `scripts/test.sh` | unit/integration tests (no root) |
| `scripts/test-network.sh` | real Arch + Athena repository checks |

### Packages shipped in `[reichos]`

- `reichos-release` — branding assets, `/etc/motd`, Athena mirrorlist, release metadata
- `rpkg` — package manager
- `reichos-agent` — daemon, CLI, MCP server, systemd unit, sysusers/tmpfiles
- `reichos-opencode-config` — `/etc/opencode/opencode.json` + `/etc/reichos/AGENTS.md`
- `reichos-installer` — installer backend/GUI/CLI + desktop entry
- `reich-theme-manager` — renamed Athena Theme Manager fork
- `candy-icons-git`, `sweet-folders-icons-git` — AUR icon packages needed by Sweet (built locally and included in the local repo)

The live overlay (`profile/airootfs`) supplies `/etc/os-release` (ReichOS
identity), Sweet XFCE configuration in `/etc/skel` and `/home/reich`, live
sysusers user `reich`, live-only passwordless sudo, LightDM autologin,
serial-console autologin, the OpenCode autostart hook, the
`reichos-live-setup.service` oneshot that restores the pre-seeded pacman sync
databases, and helper scripts (`reichos-opencode`, `reichos-theme-default`,
`reichos-assistant-autostart`, `reichos-live-setup`).

### Release artifacts

- `iso/reichos-0.1.0-x86_64.iso` + `iso/SHA256SUMS`
- `repo/x86_64/reichos.db` and packages
- `build/pkgs/*.pkg.tar.zst`
