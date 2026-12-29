# reichos-installer

ReichOS 0.1 replaces Calamares with its own installer, `reichos-installer`:
a Python backend (`reichos_installer`), a GTK 3 wizard and a scriptable
non-interactive CLI.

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

1. **Welcome** — overview and warning that the target disk is erased.
2. **Disk** — pick a disk, shows size/model/bus and detected boot mode
   (UEFI or BIOS), requires ticking the erase confirmation.
3. **User & System** — full name, username, password + confirmation, hostname,
   timezone (e.g. `Europe/Berlin`), locale (default `en_US.UTF-8`), keymap.
4. **Desktop & Login** — choose a desktop and a display manager.
5. **Summary** — review the plan; warning that the disk will be erased.
6. **Install** — progress bar and live log; finishes with success or an error
   message (log remains visible).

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
`--extra-package` (repeatable), `--efi`/`--bios`, `--offline`,
`--skip-bootloader`, `--yes`, `--json`, `--list-disks`, `--list-desktops`,
`--list-dms`, `--version`. Without `--yes` the CLI prints the plan and exits 2
without touching anything. Passwords are masked in the printed plan and in
`/etc/reichos/installed.json` (which never stores passwords).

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
   regex checks, valid desktop/DM/offline rules).
2. **Partition** (Erase-disk guided, GPT via `sfdisk`):
   - UEFI: partition 1 = 512 MiB EFI System (`mkfs.vfat -F32`), partition 2 =
     ext4 root spanning the rest.
   - BIOS: partition 1 = 8 MiB BIOS boot partition (GRUB core image), partition
     2 = ext4 root.
   Wipes existing signatures first. Requires a real block device (loop devices
   are allowed for testing; RAM/sr devices are refused).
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
10. **GRUB**: UEFI install (`--efi-directory=/boot/efi --bootloader-id=ReichOS`)
    plus a `--removable --no-nvram` fallback copy; BIOS `grub-install --target=i386-pc`;
    `grub-mkconfig -o /boot/grub/grub.cfg`; sets `GRUB_DISTRIBUTOR="ReichOS"`.
11. **fstab** via `genfstab -U` when available, else manual UUID lines.
12. **Finalize**: new `/etc/machine-id` + D-Bus id, copy the pre-seeded pacman
    sync databases from `/opt/reichos/pacman-sync` to `/var/lib/pacman/sync`
    (so the Reich Theme Manager works immediately), remove `/opt/reichos`, rpkg
    live DB/sync/cache (so rpkg re-imports the pacman DB on first use), live
    audit log/backups, strip the `[reichos]` local repo from
    `/etc/rpkg/rpkg.conf` (Arch + Athena repos remain), write
    `/etc/reichos/installed.json`, unmount and clean up.

## Testing

`tests/test_installer.py` (17 tests) covers catalog/package planning, session
file detection, config validation and masking, backend install with a fake
source tree (`dry_chroot`): hostname/locale/timezone/keymap, Sweet session
files, live artifact and account cleanup, sudoers, service commands, rpkg
config rewrite, installed metadata, alternate desktop/DM combinations
(plasma offline rejection, cinnamon + SDDM, i3 + greetd, GNOME session
preference), CLI listing/refusal without `--yes`, JSON install, config-file
install, error paths, and GUI module import.

End-to-end verification (see `docs/release-notes.md`) installs from the live
ISO to a virtual disk via the CLI inside QEMU, then boots the installed disk
with GRUB, logs in via the serial console, checks the system and enables
autologin to screenshot the installed XFCE desktop.
