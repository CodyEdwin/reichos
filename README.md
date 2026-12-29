# ReichOS

**ReichOS** is an Arch-based, AI-native Linux distribution. It keeps the Arch
world familiar — `pacman` packages and repositories, the AUR, and upstream Arch
packages — while adding its own package manager, a first-class desktop, and
OpenCode wired directly into the operating system.

> Status: **0.1.0 "Genesis"** — first development release. See
> [docs/release-notes.md](docs/release-notes.md) and
> [docs/architecture.md](docs/architecture.md).

## What's inside

| Piece | Description |
| --- | --- |
| **rpkg** | Our own pacman-compatible package manager (`-Sy`, `-S`, `-Su`, `-R`, `-Q`, `-Ss`, `-Si`, `repo-add`). It uses Arch package format and repositories, verifies SHA-256, resolves dependencies, handles config backups (`.pacnew`/`.pacsave`) and install scriptlets, and mirrors its transactions into pacman's local database so pacman and rpkg stay in sync. |
| **ReichOS Live** | Bootable XFCE 4 live ISO with LightDM autologin, the Athena **Sweet** design preinstalled, and the **Reich Theme Manager** (fork of Athena Theme Manager) for switching between all eight Athena designs. |
| **ReichOS Installer** | Our own installer (`reichos-installer`): a GTK 3 wizard with a scriptable CLI, guided disk partitioning, squashfs deployment, user setup, GRUB for UEFI/BIOS, and a choice of desktop environment and display manager. |
| **OpenCode + ReichOS Bridge** | OpenCode is preinstalled and preconfigured with the `reichos` MCP server. A root daemon (`reichos-agentd`) gives OpenCode structured, audited control over packages, services, system files, `sysctl`, networking, users, and arbitrary root shell commands through `reichosctl`/`reichos-mcp`. |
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
bin/                 developer wrappers (rpkg, reichosctl, reichos-installer, ...)
src/rpkg/            rpkg package manager (Python, stdlib only + tar/zstd)
src/reichos_agent/   privileged system daemon, CLI and MCP bridge
src/reichos_installer/ installer backend, CLI and GTK wizard
packages/            PKGBUILDs + source trees for ReichOS packages
profile/             archiso profile (airootfs overlay, packages, boot config)
scripts/             package/repo/ISO/QEMU build and test scripts
docs/                documentation
assets/              branding sources
repo/x86_64/         generated local [reichos] repository
iso/                 generated ISO images
```

## License

Project code is MIT licensed (see [LICENSE](LICENSE)). Bundled themes and
third-party packages keep their own licenses; in particular Athena designs and
the Reich Theme Manager are GPL-3.0-or-later.
