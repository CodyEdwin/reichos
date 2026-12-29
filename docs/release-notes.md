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

_This section is filled from the final verification pass before release._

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
