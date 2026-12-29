#!/usr/bin/env bash
# shellcheck disable=SC2034
# ReichOS archiso profile definition (0.1.1 "Genesis")

iso_name="reichos"
iso_label="REICHOS_$(date --date="@${SOURCE_DATE_EPOCH:-$(date +%s)}" +%Y%m)"
iso_publisher="ReichOS <https://github.com/CodyEdwin/reichos>"
iso_application="ReichOS 0.1 \"Genesis\" Live Desktop"
iso_version="$(<"$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../VERSION")"
install_dir="arch"
bootmodes=('bios.syslinux' 'uefi.systemd-boot')
pacman_conf="pacman.conf"
airootfs_image_type="squashfs"
airootfs_image_tool_options=('-comp' 'zstd' '-b' '256K' '-Xcompression-level' '12')
bootstrap_tarball_compression=('zstd' '-c' '-T0' '--auto-threads=logical' '-3')
file_permissions=(
  ["/etc/shadow"]="0:0:400"
  ["/etc/gshadow"]="0:0:400"
  ["/etc/sudoers.d/10-reichos-live"]="0:0:440"
  ["/etc/sudoers.d/10-reichos"]="0:0:440"
  ["/etc/lightdm/lightdm.conf.d/50-reichos-live.conf"]="0:0:644"
  ["/root"]="0:0:750"
  # Trailing slash makes mkarchiso apply ownership/mode recursively.
  ["/home/reich/"]="1000:1000:700"
  ["/etc/skel/Desktop/"]="0:0:755"
  ["/usr/bin/reichos-opencode"]="0:0:755"
  ["/usr/bin/reichos-theme-default"]="0:0:755"
  ["/usr/bin/reichos-assistant-autostart"]="0:0:755"
  ["/usr/bin/reichos-live-setup"]="0:0:755"
)
