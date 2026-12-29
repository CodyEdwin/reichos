"""Version comparison compatible with pacman's ``vercmp`` (libalpm port)."""

from __future__ import annotations


def _rpmvercmp(a: str, b: str) -> int:
    """Port of libalpm's rpmvercmp (pacman lib/libalpm/version.c)."""
    if a == b:
        return 0
    one = two = 0
    ptr1 = ptr2 = 0
    la, lb = len(a), len(b)
    while one < la and two < lb:
        while one < la and not a[one].isalnum():
            one += 1
        while two < lb and not b[two].isalnum():
            two += 1
        if not (one < la and two < lb):
            break
        sep1 = one - ptr1
        sep2 = two - ptr2
        if sep1 != sep2:
            return -1 if sep1 < sep2 else 1
        ptr1, ptr2 = one, two
        if a[ptr1].isdigit():
            while ptr1 < la and a[ptr1].isdigit():
                ptr1 += 1
            while ptr2 < lb and b[ptr2].isdigit():
                ptr2 += 1
            isnum = True
        else:
            while ptr1 < la and a[ptr1].isalpha():
                ptr1 += 1
            while ptr2 < lb and b[ptr2].isalpha():
                ptr2 += 1
            isnum = False
        seg1 = a[one:ptr1]
        seg2 = b[two:ptr2]
        if not seg2:
            return 1 if isnum else -1
        if isnum:
            seg1 = seg1.lstrip("0")
            seg2 = seg2.lstrip("0")
            if len(seg1) != len(seg2):
                return 1 if len(seg1) > len(seg2) else -1
        if seg1 != seg2:
            return 1 if seg1 > seg2 else -1
        one, two = ptr1, ptr2
    if one >= la and two >= lb:
        return 0
    if (one >= la and not (two < lb and b[two].isalpha())) or (
        one < la and a[one].isalpha()
    ):
        return -1
    return 1


def _split_evr(value: str) -> tuple[str, str, str | None]:
    i = 0
    while i < len(value) and value[i].isdigit():
        i += 1
    if i < len(value) and value[i] == ":":
        epoch = value[:i] or "0"
        rest = value[i + 1:]
    else:
        epoch = "0"
        rest = value
    idx = rest.rfind("-")
    if idx != -1:
        return epoch, rest[:idx], rest[idx + 1:]
    return epoch, rest, None


def vercmp(a: str, b: str) -> int:
    """Return -1, 0 or 1 comparing two Arch versions ([epoch:]pkgver[-pkgrel])."""
    if a == b:
        return 0
    e1, v1, r1 = _split_evr(a)
    e2, v2, r2 = _split_evr(b)
    ret = _rpmvercmp(e1, e2)
    if ret == 0:
        ret = _rpmvercmp(v1, v2)
        if ret == 0 and r1 is not None and r2 is not None:
            ret = _rpmvercmp(r1, r2)
    return ret
