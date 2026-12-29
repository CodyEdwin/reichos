# Reich Theme Manager for XFCE4

A focused port of [Athena OS](https://github.com/Athena-OS)'s **Design / Theme**
manager to a stock Arch Linux **XFCE4** desktop.

It lets you browse Athena's eight designs, install their packages (and
dependencies) from the Athena pacman repository, and apply the complete look to
XFCE4: GTK theme, icon theme, cursor, xfwm4 window decoration, wallpaper,
colorbase menu icons, GTK3/GTK4 settings, plus optional kitty/tmux/VSCodium
themes when those configs already exist.

The original Athena `theme-switcher` is a single bash script that assumes a
full Athena OS install (Everblush-xfwm, pre-seeded XFCE profile, dnf/rpm-ostree
in the upstream Tweak Tool, etc.). This port keeps its design mapping and makes
it work on a normal Arch + XFCE4 machine, adding a backup/restore safety net
and a graphical manager.

## Features

- **Athena repository support** — `scripts/setup-athena-repo.sh` enables the
  official `[athena]` pacman repository (mirrorlist, signing key, `pacman.conf`
  entry) so you can also install other Athena software with `pacman`.
- **Theme manager GUI** (`reich-theme-manager`) — previews, status per design
  (installed / available / active), one-click **Install & Apply**, and
  **Restore Previous XFCE Theme**.
- **CLI** (`reich-theme`) — scriptable equivalents plus
  `reich-theme-switcher`, a drop-in replacement for Athena's `theme-switcher`
  (`reich-theme-switcher <design>` / `-a`).
- **Automatic AUR fallback** — most designs resolve directly from `athena` +
  official repos. The Sweet design needs two AUR icon packages
  (`candy-icons-git`, `sweet-folders-icons-git`); the manager builds and
  installs them with `makepkg` (or `paru`/`yay` when available).
- **Safe apply / restore** — the first apply snapshots your existing XFCE4
  settings and any touched GTK/kitty/tmux/VSCodium files. Restore puts them all
  back and cleans up managed menu icons.
- **Proper XFCE4 port fixes** — creates `~/.config/gtk-3.0/settings.ini` when
  absent (upstream only edits it if it exists), leaves your fonts alone
  (upstream accidentally blanks `gtk-font-name`), creates wallpaper properties
  on a fresh XFCE profile, and backs up/replaces `~/.config/gtk-4.0` and
  `~/.config/assets` instead of deleting user files without a snapshot.
- **Bundled `Everblush-xfwm`** xfwm4 theme (from `athena-xfce-base`) so window
  decorations apply without installing Athena's whole XFCE config package.

## Designs

| ID | Name | Athena package | GTK theme | Icons | Cursor |
| --- | --- | --- | --- | --- | --- |
| `cyborg` | Cyborg | `athena-cyborg-design` | Gruvbox-Dark | Material-Black-Mango-Suru | Fuchsia-Pop |
| `frost` | Frost | `athena-frost-design` | Tokyonight-Dark | FairyWren_Dark | oreo_blue_cursors |
| `graphite` | Graphite | `athena-graphite-design` | Graphite-Rimless-Dark | Tela-circle-black-dark | Bibata-Modern-Ice |
| `hackthebox` | Hack The Box | `athena-htb-design` | Matrix-Dark | Matrix-Sweet | Afterglow-Dracula-Green |
| `redmoon` | Red Moon | `athena-redmoon-design` | Nightfox-Dark | Material-Black-Cherry-Suru | Bibata-Modern-DarkRed |
| `samurai` | Samurai | `athena-samurai-design` | Tokyonight-Dark | Tokyonight-Dark | oreo_blue_cursors |
| `sweet` | Sweet | `athena-sweetdark-design` | Sweet-Dark-v40 | candy-icons (AUR) | oreo_spark_purple_cursors |
| `temple` | Temple | `athena-temple-design` | Tokyonight-Dark | FairyWren_Dark | oreo_blue_cursors |

Design packages are installed side by side (unlike Athena's Tweak Tool, which
uninstalls the previous design package) so switching later is instant.

## Requirements

- Arch Linux with an XFCE4 session (`xfconf-query`, `xfdesktop`, `xfwm4`,
  `xfsettingsd`).
- `python-gobject`, `gtk3` (for the GUI), `pacman`, `curl`, `git`.
- `base-devel` if you install the Sweet design on a machine without `paru` or
  `yay` (needed to build its AUR icon packages).
- Root escalation is non-interactive when `sudo -n` works, otherwise `pkexec`
  (with a polkit agent), otherwise plain `sudo` in a terminal.

## Enable the Athena repository

```sh
./scripts/setup-athena-repo.sh
```

This is idempotent and does the same steps as Athena's documentation:

1. Downloads `/etc/pacman.d/athena-mirrorlist`.
2. Imports and locally signs key `A3F78B994C2171D5`.
3. Backs up `/etc/pacman.conf`, then inserts before `[core]`:

   ```ini
   [athena]
   SigLevel = Optional TrustedOnly
   Include = /etc/pacman.d/athena-mirrorlist
   ```

4. Runs `pacman -Syy`.

Verify with `pacman -Sl athena | grep design`.

## Install

```sh
sudo make install          # /usr/local (recommended)
# or
make user-install          # ~/.local only
```

`make install` puts:

- `reich-theme`, `reich-theme-manager`, `reich-theme-switcher` in
  `/usr/local/bin`
- the Python package in `/usr/local/lib/reich-theme-manager`
- previews in `/usr/local/share/reich-theme-manager/previews`
- `Everblush-xfwm` in `/usr/local/share/themes`
- an XFCE Settings entry in
  `/usr/local/share/applications/reich-theme-manager.desktop`

## Usage

### GUI

```sh
reich-theme-manager
```

Or open **Settings → Appearance → Reich Theme Manager** in XFCE (the desktop
entry is categorised for the XFCE settings manager and application menu).
Select a design on the left, then **Install & Apply** (or **Apply Theme** if
already installed). Installation output appears in the expandable log at the
bottom.

### CLI

```sh
reich-theme list                 # all designs + repo/install status
reich-theme status               # current XFCE theme + backup availability
reich-theme install temple       # install only from the Athena repo
reich-theme apply temple         # apply an installed design
reich-theme use temple           # install if needed, then apply
reich-theme temple               # shorthand for `use temple`
reich-theme apply --auto         # like Athena's `theme-switcher -a`
reich-theme restore              # restore pre-Athena XFCE settings
reich-theme gui                  # launch the GUI

# Athena theme-switcher compatibility:
reich-theme-switcher temple
reich-theme-switcher -a
```

Design names are forgiving: `"Hack The Box"`, `hack-the-box`, `htb`,
`athena-htb-design`, and `red moon` all resolve.

## What apply changes (and restore reverts)

| Area | Changes |
| --- | --- |
| `xsettings` xfconf | `/Net/ThemeName`, `/Net/IconThemeName`, `/Gtk/CursorThemeName` |
| `xfwm4` xfconf | `/general/theme` → `Everblush-xfwm` |
| `xfce4-desktop` xfconf | `last-image` + `image-style` (zoomed) for existing backdrops, or created for all monitors/workspaces on a fresh profile; `xfdesktop --reload` is requested |
| Config files | `~/.config/gtk-3.0/settings.ini` keys; `~/.config/gtk-4.0` theme symlinks; `~/.config/assets` symlink |
| Menu icons | Athena colorbase SVG app/category icons copied to `~/.local/share/icons/hicolor/scalable/` (and `~/.config/kando/icon-themes/reich-theme/` when Kando is configured) |
| Optional apps | Only if already configured: kitty `current-theme.conf`, `~/.tmux.conf` `@tmux_power_theme`, `~/.config/VSCodium/User/settings.json` `workbench.colorTheme` |
| Saved state | `~/.config/reich-theme/state.json`; first-apply snapshot in `~/.config/reich-theme/backup/` |

Fonts and panel layout are deliberately left untouched. `restore` restores the
first snapshot, removes icons/files created by the theme manager, and deletes
the backup and state files.

## Development

```sh
make test      # unit tests + py_compile + bash -n
make clean
```

Layout:

```
bin/                         launchers (repo-relative or installed)
lib/reich_theme_manager/
  catalog.py                 design metadata + aliases
  packages.py                pacman queries, install, AUR fallback
  xfce.py                    xfconf/GTK/wallpaper apply, backup & restore
  cli.py                     argparse CLI + theme-switcher compatibility
  gui.py                     GTK3 GUI
share/previews/              resized previews (from athena-tweak-tool)
share/themes/Everblush-xfwm  xfwm4 theme (from athena-xfce-base)
scripts/setup-athena-repo.sh repository setup
tests/                       unit tests
```

## Credits and licensing

- Design definitions, package names, images and `Everblush-xfwm` originate
  from the [Athena OS project](https://github.com/Athena-OS/athena) and its
  [athena-tweak-tool](https://github.com/Athena-OS/athena-tweak-tool) /
  `athena-xfce-base` packages. Design packages themselves remain in the Athena
  pacman repository and are installed from there by this tool.
- This port's code is licensed under GPL-3.0-or-later (see `LICENSE`), matching
  the upstream tweak tool's license.

## Limitations

- Targets XFCE4 only for now (not reichdesk or other desktop environments).
- Requires network access to the Athena repo and (for Sweet) the AUR.
- Does not uninstall design packages or shared dependencies from the CLI/GUI;
  use `pacman -Rns <package>` if you want to remove them.
