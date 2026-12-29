#!/usr/bin/env bash
# Enable the Athena OS pacman repository on an existing Arch Linux system.
# Follows https://athenaos.org/en/configuration/repositories/ (idempotent).
set -euo pipefail

if [[ ${EUID} -eq 0 ]]; then
    SUDO=""
else
    SUDO="sudo"
fi

KEY_ID="A3F78B994C2171D5"
MIRRORLIST_URL="https://raw.githubusercontent.com/Athena-OS/athena/main/src/os-specific/system/athena-mirrorlist/athena-mirrorlist"

if [[ ! -f /etc/pacman.d/athena-mirrorlist ]]; then
    echo "Installing /etc/pacman.d/athena-mirrorlist..."
    ${SUDO} curl -fsSL "${MIRRORLIST_URL}" -o /etc/pacman.d/athena-mirrorlist
    ${SUDO} chmod 644 /etc/pacman.d/athena-mirrorlist
else
    echo "/etc/pacman.d/athena-mirrorlist already exists."
fi

if ! ${SUDO} pacman-key --list-keys "${KEY_ID}" >/dev/null 2>&1; then
    echo "Importing Athena signing key ${KEY_ID}..."
    if ! ${SUDO} pacman-key --recv-keys "${KEY_ID}" --keyserver keys.openpgp.org; then
        ${SUDO} pacman-key --recv-keys "${KEY_ID}" --keyserver keyserver.ubuntu.com
    fi
else
    echo "Athena signing key ${KEY_ID} already present."
fi
${SUDO} pacman-key --lsign-key "${KEY_ID}"

if ! grep -q '^\[athena\]' /etc/pacman.conf; then
    backup="/etc/pacman.conf.bak-pre-athena-$(date +%Y%m%d-%H%M%S)"
    echo "Backing up /etc/pacman.conf to ${backup}"
    ${SUDO} cp -a /etc/pacman.conf "${backup}"
    ${SUDO} python3 - <<'PY'
from pathlib import Path

path = Path('/etc/pacman.conf')
text = path.read_text()
section = (
    '[athena]\n'
    'SigLevel = Optional TrustedOnly\n'
    'Include = /etc/pacman.d/athena-mirrorlist\n\n'
)
marker = '[core]\n'
if marker not in text:
    raise SystemExit('cannot find [core] in /etc/pacman.conf')
path.write_text(text.replace(marker, section + marker, 1))
print('Added [athena] repository before [core].')
PY
else
    echo "[athena] already present in /etc/pacman.conf."
fi

${SUDO} pacman -Syy
echo "Athena repository is ready. Try: pacman -Sl athena"
