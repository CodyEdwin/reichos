# Building ReichOS

## Prerequisites

On an Arch Linux host with passwordless sudo (or run the sudo commands
yourself), KVM for VM tests:

```sh
sudo pacman -S --needed base-devel archiso qemu-system-x86 qemu-ui-gtk edk2-ovmf \
  git curl gtk3 json-c pkgconf rustup
```

Also required: `python3` **only for our build/verification helper scripts**
(`scripts/*.py`, `tests/*.py`, `scripts/release.sh`) — none of it is shipped in
the ISO or installed system. Rust (via rustup/cargo, offline crates
`serde`/`serde_json`/`libc` cached) and gcc build all system binaries.
`makepkg` must run as a regular user, never root. The AUR icon dependencies for
Sweet (`candy-icons-git`, `sweet-folders-icons-git`) are built automatically
by `scripts/build-aur-deps.sh` (from AUR) and stored in `build/pkgs`.
Network access to Arch mirrors, `hub.athenaos.org` and AUR/GitHub is needed the
first time. `qemu-ui-gtk` is only needed to open the QEMU window interactively;
headless tests work without it.

## Quick build

```sh
cd reichos
./scripts/test.sh              # builds Rust+C binaries, runs 37 tests (no root)
./scripts/build-system.sh      # builds all Rust + C system binaries -> build/bin
./scripts/build-packages.sh    # first-party packages -> build/pkgs (cargo + gcc)
./scripts/build-repo.sh        # copy built packages -> repo/x86_64 + reichos.db
./scripts/build-iso.sh         # stage overlay, seed split DBs, run mkarchiso
```

`build-iso.sh` fails if any expected package is missing and rebuilds the repo
via `scripts/build-packages.sh` when requested (`REBUILD_PACKAGES=1`).

`build-iso.sh`:

1. Builds packages/repo when missing (set `REBUILD_PACKAGES=1` to force).
2. Builds the two AUR icon packages if absent from the repo.
3. Stages the live-only overlay: copies `repo/x86_64` to
   `profile/airootfs/opt/reichos/repo/x86_64`, copies `etc/skel` to
   `profile/airootfs/home/reich`, syncs `/etc/os-release`, and downloads pacman
   sync databases (`core`, `extra`, `athena`) into
   `profile/airootfs/opt/reichos/pacman-sync`. `mkarchiso` deletes
   `/var/lib/pacman/sync` from the airootfs at the end of the build, so the
   `reichos-live-setup.service` oneshot copies the databases into place early
   in boot; the installer copies them into installed systems as well. This makes
   the live and installed package tools and the Reich Theme Manager work
   immediately. Cached databases live in `build/pacman-sync-cache`
   (`REFRESH_DB=1` refreshes).
4. Runs `sudo mkarchiso -v -w build/iso-work -o iso profile` with the log at
   `build/logs/mkarchiso.log`.
5. Writes `iso/reichos-0.1.1-x86_64.iso` and `iso/SHA256SUMS`.

Build-time configuration notes:

- `profile/pacman.conf` (used by mkarchiso) enables `[core]`, `[extra]`,
  `[athena]` and the local `[reichos]` file repository at
  `file:///home/reich/Projects/reichos/repo/$arch`. If the project lives
  elsewhere, update that path (or symlink it).
- `profile/airootfs/etc/pacman.conf` is the runtime `pacman.conf` with
  `[athena]` enabled and `SigLevel = Optional TrustAll`.
- The live overlay must not place files at paths owned by packages that
  `packages.x86_64` installs before/along with it (mkarchiso copies custom
  airootfs files before running pacstrap, so package-owned paths such as
  `/usr/lib/os-release`, `/etc/issue`, and package-shipped icons must be left
  to packages or the overlay, not both). `/etc/os-release` is intentionally
  provided only by the overlay (filesystem's `/usr/lib/os-release` and
  `/etc/issue` stay untouched).

## Building by hand

```sh
# individual package (Rust crates build offline; PATH must include ~/.cargo/bin)
export PATH="$HOME/.cargo/bin:$PATH"
cd packages/rpkg && PKGDEST=../../build/pkgs makepkg -f --nodeps

# repository
./scripts/build-repo.sh

# ISO
./scripts/build-iso.sh
```

The vendored theme manager source lives in
`packages/reich-theme-manager/upstream` (renamed copy of the repository at
`github.com/CodyEdwin/reich-theme-manager`, itself renamed from
`athena-theme-manager`). Refresh it with `git pull` there or re-copy and rebuild.

## Testing

```sh
./scripts/test.sh                       # 37 unit/integration tests (Rust/C binaries)
./scripts/test-network.sh               # real core/athena repo sync + search/info
./scripts/test-opencode.sh              # real OpenCode -> MCP tool call -> mcp list connected
python3 scripts/test-vm.py live         # boot ISO headless, serial checks + screenshot
python3 scripts/test-vm.py live --install-disk build/test-disk.raw
python3 scripts/test-vm.py installed --disk build/test-disk.raw
```

Both QEMU VM tests assert that the live/installed system contains **no Python**
(`python`/`python3` absent, no Python packages, no `/usr/lib/python*`).

`scripts/test-vm.py` uses KVM, QEMU's serial and monitor Unix sockets, and
writes `summary.json`, `serial.log` and screenshots into `build/vm-live/` or
`build/vm-installed/`. Interactive use: `scripts/run-vm.sh live` or
`scripts/run-vm.sh installed build/test-disk.raw`.

To test the E2E install manually:

```sh
truncate -s 20G build/test-disk.raw
python3 scripts/test-vm.py live --install-disk build/test-disk.raw
python3 scripts/test-vm.py installed --disk build/test-disk.raw
```

Installed-system test credentials in the VM script are `testuser` /
`reichos-test-pw` (configurable with `--install-user`, `--install-password`).

## Clean

```sh
make clean           # build/, work/, out/, iso/*.iso, helper caches
```

## Troubleshooting

- `mkarchiso failed`: inspect `build/logs/mkarchiso.log`; common causes are
  package file conflicts (see overlay rule above) or missing syslinux/grub
  config files.
- `Permission denied` removing `build/iso-work`: it is root-owned; the script
  uses `sudo rm -rf`.
- Slow network: the first build downloads OpenCode (~98 MiB) plus any packages
  not in `/var/cache/pacman/pkg`; the local `[reichos]` packages and cached
  Sweet dependencies do not need downloading.
