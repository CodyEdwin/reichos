# reichos-installer

ReichOS 0.1 replaces Calamares with its own installer, `reichos-installer`.
It has no Python dependency: the backend and CLI are Rust
(`rust/src/installer/`) and the GTK 3 wizard is C (`c/installer_gui.c`,
installed as `reichos-installer-gui`). The wizard is launched by the shell
wrapper `reichos-installer-launch` (or `reichos-installer --gui`); the
non-interactive CLI is the same Rust binary.

## Running

```sh
# From the live desktop:
reichos-installer-launch        # or the "Install ReichOS" desktop/panel icon.

# Force GUI / CLI:
reichos-installer --gui
reichos-installer --cli --help
```

The launcher escalates with passwordless `sudo` on the live image, `pkexec`
on installed systems (with the polkit-gnome agent), or runs directly if root.
Always run the installer as root (direct CLI: `sudo reichos-installer ...`).

## GUI wizard

1. **Welcome** — overview and warning that the target disk/partitions are erased.
2. **Disk & Partitions** — detected boot mode (UEFI or BIOS), bootloader
   selector (**GRUB** for BIOS+UEFI, or **rEFInd** for UEFI), and a choice
   between:
   - **Guided: erase disk and install ReichOS** — pick a disk, tick the erase
     confirmation; ReichOS creates GPT + EFI/BIOS-boot + ext4 root.
   - **Manual partitioning (partition manager)** — choose a disk and manage
     partitions right in the wizard:
     - **New GPT partition table** (wipes the chosen disk after confirmation);
     - **Add partition…** — size in MiB (`0` = rest of disk) and role: EFI
       system partition (UEFI), root filesystem (`/`), home (`/home`), swap,
       BIOS boot partition (8 MiB, BIOS+GPT) or unused Linux partition;
     - **Edit role/format…** — change a partition's role and whether it is
       formatted during installation (existing partitions can be reused without
       formatting, e.g. a separate `/home`);
     - **Delete partition** — removes the selected partition after confirmation.
     The table shows device, size, filesystem, role and format flag. New
     partitions are created immediately with `sfdisk`; actual formatting and
     mounting happens during installation. Validation requires exactly one
     root partition, an EFI partition on UEFI systems, and a BIOS boot
     partition on BIOS/GPT systems. Existing EFI system partitions are
     auto-detected by partition type.
3. **User & System** — full name, username, password + confirmation, hostname,
   timezone (e.g. `Europe/Berlin`), locale (default `en_US.UTF-8`), keymap.
4. **Desktop & Login** — choose a desktop and a display manager.
5. **Summary** — review the plan (guided or manual partition list, bootloader,
   account, desktop/DM); warning that the selected disk/partitions are erased.
6. **Install** — progress bar and live log streamed from the Rust backend;
   finishes with success or an error message (log remains visible).

## CLI

```sh
sudo reichos-installer --cli --yes \
  --disk /dev/sda --username alice --password 'secret' \
  --fullname 'Alice' --hostname alice-pc --timezone Europe/Berlin \
  --desktop xfce --display-manager lightdm
```

Options: `--config FILE` (JSON of `InstallConfig` fields), `--disk`,
`--target-dir`/`--source`/`--source-dir` (testing), `--username`, `--fullname`,
`--password`/`--password-file`, `--root-password`, `--hostname`, `--timezone`,
`--locale`, `--keymap`, `--desktop`, `--display-manager`,
`--bootloader grub|refind`, `--manual-partition DEVICE:ROLE[:FORMAT]` (repeatable;
roles `efi`, `root`, `home`, `swap`, `biosboot`), `--extra-package` (repeatable),
`--efi`/`--bios`, `--offline`, `--skip-bootloader`, `--yes`, `--json`,
`--list-disks`, `--list-disks-json`, `--list-partitions-json DEV`,
`--part-wipe DEV`, `--part-add DEV SIZE_MIB ROLE`, `--part-delete DEV PARTN`,
`--list-desktops`, `--list-dms`, `--version`. Without `--yes` the CLI prints
the plan (including manual partitions) and exits 2 without touching anything.
Passwords are masked in the printed plan and in `/etc/reichos/installed.json`
(which never stores passwords). The `--list-*-json` and `--part-*` helpers are
what the C partition manager invokes.

Manual partitions are supplied as JSON (or via `--manual-partition`):
`"manual_partitions": [{"device": "/dev/sda1", "role": "efi", "format": true},
{"device": "/dev/sda2", "role": "root", "format": true}]`. Manual mode formats
each entry whose `format` is true (vfat for `efi`, ext4 for `root`/`home`,
mkswap for `swap`; `biosboot` is left unformatted), mounts root, EFI at
`/boot/efi`, home at `/home`, activates swap, and installs the chosen
bootloader. A manual root partition must be formatted; UEFI manual mode needs
one `efi` partition; BIOS/GPT manual mode needs one `biosboot` partition.

### Bootloader options

| ID | Name | Modes | Notes |
| --- | --- | --- | --- |
| `grub` (default) | GRUB | BIOS + UEFI | BIOS: `grub-install --target=i386-pc` (GPT BIOS boot partition). UEFI: `grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=ReichOS` plus a `--removable --no-nvram` fallback. |
| `refind` | rEFInd | UEFI only | Installs the `refind` package, runs `refind-install --yes` (fallback `--usedefault <efi-part> --yes`), writes `/boot/refind_linux.conf` with the root UUID. Selecting it on BIOS is rejected. |

Both bootloaders use the kernel installed at `/boot/vmlinuz-linux` and the
initramfs generated by `mkinitcpio -P`.

### Desktop and display-manager options

| Desktop id | Name | Packages installed (network) |
| --- | --- | --- |
| `xfce` | XFCE 4 | none — included on the live image (Sweet theme, Reich Theme Manager) |
| `plasma` | KDE Plasma | `plasma-meta`, `dolphin`, `konsole`, `kate` |
| `gnome` | GNOME | `gnome` group, `gnome-tweaks` |
| `cinnamon` | Cinnamon | `cinnamon`, `gnome-terminal`, `nemo-fileroller`, `gnome-system-monitor` |
| `mate` | MATE | `mate` group, `mate-extra` group |
| `lxqt` | LXQt | `lxqt` group, `qterminal`, `oxygen-icons` |
| `budgie` | Budgie | `budgie` group, `gnome-terminal`, `nemo` |
| `i3` | i3 (tiling) | `i3-wm`, `i3status`, `i3lock`, `dmenu`, `xterm`, `feh`, `xfce4-terminal` |

| Display manager id | Name | Packages (network) | Service |
| --- | --- | --- | --- |
| `lightdm` | LightDM + GTK greeter | none (included) | `lightdm.service` |
| `sddm` | SDDM | `sddm` | `sddm.service` |
| `gdm` | GDM | `gdm` | `gdm.service` |
| `lxdm` | LXDM | `lxdm` | `lxdm.service` |
| `greetd` | greetd + tuigreet | `greetd`, `greetd-tuigreet` | `greetd.service` |

XFCE 4 + LightDM install fully **offline** (`--offline` enforces this). Any
other choice runs `pacman -Sy` and `pacman -S --needed --noconfirm ...` inside
the target chroot, so the live machine needs internet access. Existing XFCE
packages are kept alongside the chosen desktop; the display manager for the
chosen desktop is enabled and all others are disabled. LightDM is configured
with `user-session` pointing at the installed desktop's session file (e.g.
`gnome-xorg`, `plasma`, `cinnamon`, `i3`); greetd is configured to launch
`tuigreet --time --remember`; SDDM gets a small config drop-in.

## What the installer does

1. **Validate** configuration (reserved usernames such as `root`/`reich`,
   regex checks, valid desktop/DM/bootloader/offline rules, manual partition
   roles including exactly one root; rEFInd on BIOS is rejected).
2. **Partition**:
   - *Guided erase-disk* (GPT via `sfdisk`): UEFI = 512 MiB EFI System
     (`mkfs.vfat -F32`) + ext4 root; BIOS = 8 MiB BIOS boot partition (GRUB
     core image) + ext4 root. Existing signatures are wiped first.
   - *Manual partitioning* (partition manager / `manual_partitions`): use the
     specified existing block devices, formatting only those marked `format`
     (root must be formatted; EFI = vfat, root/home = ext4, swap = mkswap,
     biosboot left raw), mount root at the target root, EFI at `/boot/efi`,
     home at `/home`, and activate swap.
   Block devices are checked (loop devices are allowed for testing; RAM/sr
   devices are refused).
3. **Unpack** `airootfs.sfs` with `unsquashfs -f -no-xattrs` (or copy a
   directory in test mode) into the mounted root.
4. **Scrub live artifacts**: remove `/home/reich`, the live account from
   `/etc/passwd|group|shadow|gshadow|subuid|subgid` and member lists, live
   sudoers, LightDM autologin drop-in, serial autologin drop-in, live sysusers
   file, `/etc/reichos/live` marker, the archiso mkinitcpio drop-in
   (`/etc/mkinitcpio.conf.d/archiso.conf`), and the live setup unit/script.
5. **Configure**: hostname/hosts, timezone symlink + `/etc/timezone`, locale
   (`locale.gen`, `locale-gen`, `locale.conf`), `vconsole.conf`, `hwclock`.
6. **Install desktop/DM** if needed (see table), write session/display manager
   configuration and a polkit-gnome autostart entry.
7. **Create user**: `useradd -m -G wheel,reichos-agent,audio,video,storage,optical,network,rfkill`,
   password via `chpasswd`, root locked unless `--root-password` given, writes
   `/etc/sudoers.d/10-reichos` (mode 0440, `%wheel ALL=(ALL:ALL) ALL`).
8. **Enable services**: disable all DMs, enable chosen DM + `NetworkManager` +
   `reichos-agentd` + `serial-getty@ttyS0.service` (headless serial login),
   default `graphical.target`.
9. **Kernel and initramfs**: copy `/usr/lib/modules/<release>/vmlinuz` to
   `/boot/vmlinuz-linux` and run `mkinitcpio -P` in the chroot (the live
   airootfs has no kernel in `/boot` and its initramfs is archiso-specific).
10. **Bootloader** (chosen with `--bootloader` / GUI selector):
    - **GRUB**: UEFI install (`--efi-directory=/boot/efi --bootloader-id=ReichOS`)
      plus a `--removable --no-nvram` fallback copy; BIOS
      `grub-install --target=i386-pc`; `grub-mkconfig -o /boot/grub/grub.cfg`;
      sets `GRUB_DISTRIBUTOR="ReichOS"`.
    - **rEFInd** (UEFI only): writes `/boot/refind_linux.conf` with the root
      UUID, runs `refind-install --yes` in the chroot, with a
      `refind-install --usedefault <efi-part> --yes` fallback.
11. **fstab** via `genfstab -U` when available, else manual UUID lines.
12. **Finalize**: new `/etc/machine-id` + D-Bus id, copy the pre-seeded pacman
    sync databases from `/opt/reichos/pacman-sync` to `/var/lib/pacman/sync`
    (so the Reich Theme Manager works immediately), remove `/opt/reichos`, rpkg
    live DB/sync/cache (so rpkg re-imports the pacman DB on first use), live
    audit log/backups, strip the `[reichos]` local repo from
    `/etc/rpkg/rpkg.conf` (Arch + Athena repos remain), write
    `/etc/reichos/installed.json`, unmount and clean up.

## Testing

`tests/test_installer.py` (15 tests) is a black-box suite against the compiled
Rust CLI and C binaries: listing commands, partition-helper errors, full
offline XFCE+LightDM install into a fake target (`--dry-chroot`) checking
hostname/locale/timezone/keymap, LightDM session, live artifact and account
cleanup (including group member lists), `[dry-chroot]` command log, sudoers
mode/content, rpkg config rewrite, pacman sync DB preservation, machine-id and
`installed.json`; Plasma offline rejection; Cinnamon + SDDM; i3 + greetd;
GNOME session-file preference; GRUB/rEFInd config and rEFInd-on-BIOS rejection;
validation errors; manual-partition validation and `--manual-partition` spec
parsing; CLI refusal without `--yes`, JSON output, config files, unknown config
fields, offline error path; and that both GTK 3 front-ends are native ELF
binaries (no Python).

End-to-end verification (see `docs/release-notes.md`) installs from the live
ISO to a virtual disk via the CLI inside QEMU, then boots the installed disk
with GRUB, logs in via the serial console, checks the system and enables
autologin to screenshot the installed XFCE desktop.
