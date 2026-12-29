# ReichOS

**ReichOS** is an Arch-based, AI-native Linux distribution. It keeps the Arch
world familiar — `pacman` packages and repositories, the AUR, and upstream Arch
packages — while adding its own package manager, a first-class desktop, and
OpenCode wired directly into the operating system.

> Status: **0.1.1 "Genesis"** — development release. See
> [docs/release-notes.md](docs/release-notes.md) and
> [docs/architecture.md](docs/architecture.md).
>
> **No Python runtime:** every system component (`rpkg`, the agent bridge,
> the installer and the theme manager) is written in **Rust** (CLIs/daemons)
> and **C** (GTK 3 front-ends). Only our build/verification helper scripts in
> `scripts/` and `tests/` use Python. The live ISO and installed system contain
> no Python interpreter or Python packages.

## What's inside

| Piece | Description |
| --- | --- |
| **rpkg** | Our own pacman-compatible package manager, written in Rust (`-Sy`, `-S`, `-Su`, `-Sw`, `-U`, `-R/-Rs/-Rn/-Rc`, `-Q*`, `-Ss`, `-Si`, `repo-add`, `repo-remove`). It uses Arch package format and repositories, verifies SHA-256, resolves dependencies, handles config backups (`.pacnew`/`.pacsave`) and install scriptlets, and mirrors its transactions into pacman's local database so pacman and rpkg stay in sync. |
| **ReichOS Live** | Bootable XFCE 4 live ISO with LightDM autologin, the Athena **Sweet** design preinstalled, and the **Reich Theme Manager** (Rust backend + GTK 3 C GUI) for switching between all eight Athena designs. |
| **ReichOS Installer** | Our own installer (`reichos-installer`, Rust backend/CLI + C GTK 3 wizard): guided erase-disk **or a built-in manual partition manager** (create GPT, add/delete partitions, assign EFI/root/home/swap/BIOS-boot roles, format toggles), squashfs deployment, user setup, **bootloader choice of GRUB or rEFInd (UEFI)**, and a choice of desktop environment and display manager. |
| **OpenCode + ReichOS Bridge** | OpenCode is preinstalled and preconfigured with the `reichos` MCP server. A Rust root daemon (`reichos-agentd`) gives OpenCode structured, audited control over packages, services, system files, `sysctl`, networking, users, and arbitrary root shell commands through `reichosctl`/`reichos-mcp`. |
| **[Athena](https://github.com/Athena-OS) themes** | The `[athena]` pacman repository is enabled so the theme manager can install and apply all eight designs. Sweet is included offline on the live image. |

## Documentation

- [Architecture](docs/architecture.md)
- [rpkg package manager](docs/package-manager.md)
- [OpenCode integration and security model](docs/opencode.md)
- [Installer](docs/installer.md)
- [Building ReichOS](docs/building.md)
- [Release notes](docs/release-notes.md)

## Quick start

```sh
make check          # fast unit/integration tests (no root required)
make packages       # build all ReichOS packages into the local repo
make iso            # build the live ISO with archiso
make vm-live        # boot the ISO in QEMU (KVM)
```

Building the full ISO requires `archiso` and network access to Arch and Athena
mirrors; see [docs/building.md](docs/building.md). Release artifacts are
written to `iso/` and `repo/x86_64/`.

## Repository layout

```
bin/                 developer wrappers and small shell launchers
rust/                Rust workspace: rpkg, agentd/ctl/mcp, installer backend, theme CLI
c/                   C GTK 3 front-ends: installer_gui.c, theme_gui.c
packages/            PKGBUILDs + data for ReichOS packages
profile/             archiso profile (airootfs overlay, packages, boot config)
scripts/             package/repo/ISO/QEMU build and test helper scripts (may use Python)
tests/               Python test harness driving the compiled system binaries
docs/                documentation
assets/              branding sources
repo/x86_64/         generated local [reichos] repository
iso/                 generated ISO images
```

## License

Project code is MIT licensed (see [LICENSE](LICENSE)). Bundled themes and
third-party packages keep their own licenses; in particular Athena designs and
the Reich Theme Manager are GPL-3.0-or-later.
