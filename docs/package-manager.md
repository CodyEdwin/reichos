# rpkg — the ReichOS package manager

`rpkg` is ReichOS's own package manager. It is modelled on pacman, uses Arch
packages (`.pkg.tar.zst`) and Arch repository databases, and interoperates with
pacman's local database so both tools can be used on the same system.

## Commands

```sh
rpkg -Sy                         # refresh package databases
rpkg -Ss <regex>                 # search repositories
rpkg -Si <package>               # repository package info
rpkg -S <package...>             # install packages (resolves dependencies)
rpkg -Su                         # upgrade installed packages
rpkg -Syu                        # refresh databases, then upgrade
rpkg -Sw <package...>            # download only (to /var/cache/rpkg/pkg)
rpkg -U ./foo.pkg.tar.zst        # install a local package file
rpkg -R <package...>             # remove packages
rpkg -Rs <package...>            # remove + autoremove unneeded dependencies
rpkg -Rn <package...>            # do not save modified configs as .pacsave
rpkg -Rc <package...>            # cascade-remove dependent packages
rpkg -Rns / -Rcns                # combine flags as with pacman
rpkg -Q                          # list installed packages
rpkg -Qe / -Qd                   # explicitly installed / dependencies only
rpkg -Qi <package...>            # installed package info
rpkg -Ql <package...>            # files owned by a package
rpkg -Qo <path>                  # which package owns a file
rpkg -Qs <regex>                 # search installed packages
rpkg repo-add <db> <pkg...>      # add/update packages in a repository database
rpkg repo-remove <db> <name...>  # remove packages from a repository database
```

Global options: `--root <dir>` (operate on an alternate root), `--config
<file>`, `--noconfirm`, `--needed`, `--no-scripts`, `-h/--help`, `-V/--version`.

## Configuration

`/etc/rpkg/rpkg.conf` uses a pacman-style format:

```ini
[options]
DBPath = /var/lib/rpkg
CacheDir = /var/cache/rpkg/pkg
LogFile = /var/log/rpkg.log
PacmanDB = /var/lib/pacman/local   # set to "none" to disable mirroring
Architecture = auto

[reichos]
Server = file:///opt/reichos/repo/$arch   # live local repo (removed by installer)

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

[athena]
SigLevel = Optional TrustedOnly
Include = /etc/pacman.d/athena-mirrorlist
```

`$repo` and `$arch` in `Server` are substituted. `Include` files contain
additional `Server =` lines. Local repositories can use `file://` or a plain
path. Repository databases are read from `<server>/<repo>.db` (with fallback to
`<repo>.db.tar.gz`); packages are downloaded from `<server>/<filename>`.

## Package database

- State: `DBPath/local/db.json` (JSON, atomic writes).
- Sync databases: `DBPath/sync/<repo>.db` (pacman-format `.db.tar.gz`).
- Package cache: `CacheDir/<filename>`.
- Transaction log: `LogFile` (default `/var/log/rpkg.log`).
- Lock: `DBPath/rpkg.lock` (`flock`) plus a pacman `db.lck` guard while
  transactions run when mirroring is enabled.

Each installed package records: metadata (`desc`, depends, provides, etc.),
owned file entries (directories end with `/`), backup file MD5 hashes, install
reason (`explicit` vs dependency), install date and install scriptlet.

## Resolution and transactions

1. **Sync**: downloads each configured repo database atomically.
2. **Resolve**: builds an install plan with virtual-provides support
   (`provides = libfoo=1.0`), version constraints (`>=`, `=`, `<=`, `>`, `<`)
   using a port of libalpm's `vercmp`, dependency-first topological ordering,
   conflict checks, and `replaces` handling for conflicting installed packages.
3. **Download**: verifies SHA-256 (when present) and caches packages.
4. **Install/upgrade**:
   - extracts to a staging directory; excludes package metadata files
   - rejects files owned by another installed package
   - handles backup config files: untouched configs are replaced; locally
     modified or newly conflicting configs are preserved and the new version is
     installed as `<path>.pacnew`
   - runs `.INSTALL` scriptlets (`pre_install`, `post_install`, `pre_upgrade`,
     `post_upgrade`; removals run `pre_remove`/`post_remove`) via `chroot` when
     installing into an alternate root, or `/bin/sh` on the running system
   - copies files with `cp -a` (preserves ownership/modes as root)
   - removes files obsolete after an upgrade (saving modified configs as
     `.pacsave`)
5. **Remove**: checks reverse dependencies (or cascades with `-c`), optionally
   autoremoves unneeded dependency packages (`-s`), deletes owned files not
   owned by another package, turns modified backups into `.pacsave` unless
   `-n`, removes empty directories, runs removal scriptlets.
6. **Mirror**: on every install/upgrade/remove, rpkg writes or deletes the
   matching `/var/lib/pacman/local/<name>-<version>/{desc,files,install}` entry
   (and creates `ALPM_DB_VERSION` if missing). On startup, rpkg imports
   packages present in pacman's local DB and drops rpkg entries that pacman
   removed. Backup hashes are stored as MD5, matching pacman's `%BACKUP%`
   format.

## Tested behaviour

`tests/test_rpkg.py` covers:

- `vercmp` parity with pacman (`vercmp` binary cases)
- full lifecycle: `-Sy`, `-Ss`, `-Si`, `-S` with dependency resolution and
  virtual provides, `-Q*`, pacman mirror plus real `pacman --root <root> -Q`
  query, conflict rejection, `-Syu` with new dependency and config `.pacnew`
  handling, removal blocking on reverse deps, `-Rcns` cascade + autoremove +
  no-save, `-Rs`, `.pacsave` handling, `-Sw`, `-U`, `--needed`, `replaces`
- pacman local DB import and reconciliation when pacman removes a package
- scriptlet execution on the real root

`scripts/test-network.sh` syncs real `core` and `athena` repositories and
checks search/info against them.

## Limitations (0.1)

- Package/DB signatures are not verified by rpkg (`SHA-256` from the sync DB is
  verified for packages). Use pacman for signature-checked transactions if
  needed.
- Optional dependencies, install hooks (`*.hook`), and `optdepends` are
  recorded but not acted upon.
- Only the `x86_64` architecture is tested for downloads; `repo-add` works for
  `any`/`x86_64` packages.
- Downgrades are not performed automatically.
