#!/usr/bin/env bash
# Boot a ReichOS artifact in QEMU/KVM.
#   scripts/run-vm.sh live                 boot the newest live ISO (graphical window)
#   scripts/run-vm.sh installed <disk.img> boot an installed disk image
set -euo pipefail
cd "$(dirname "$0")/.."
MODE="${1:-live}"
shift || true
COMMON=(-enable-kvm -cpu host -smp 2 -m 3072 -vga virtio -device virtio-net-pci,netdev=n0 -netdev user,id=n0)
case "$MODE" in
  live)
    ISO="${1:-$(ls -t iso/reichos-*.iso | head -1)}"
    echo "Booting live ISO: $ISO" >&2
    exec qemu-system-x86_64 "${COMMON[@]}" -boot d -cdrom "$ISO"
    ;;
  installed)
    DISK="${1:?usage: run-vm.sh installed <disk-image>}"
    echo "Booting installed disk: $DISK" >&2
    exec qemu-system-x86_64 "${COMMON[@]}" -boot c -drive "file=$DISK,format=raw,if=virtio"
    ;;
  *)
    echo "usage: $0 [live [iso] | installed <disk>]" >&2
    exit 2
    ;;
esac
