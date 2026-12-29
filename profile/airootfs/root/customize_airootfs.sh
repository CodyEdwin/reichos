#!/bin/sh
# ReichOS: enforce a Python-free runtime image.
# Some Arch packages ship optional Python bindings into /usr/lib/python3.x/site-packages
# even when Python itself is not installed. Remove every Python library/binary/bytecode
# path from the live rootfs (the installed system inherits the cleaned rootfs).
set -e
for d in /usr/lib/python* /usr/local/lib/python* /usr/share/python*; do
    [ -e "$d" ] && rm -rf "$d"
done
rm -f /usr/bin/python* /usr/local/bin/python*
find /usr -xdev \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true
exit 0
