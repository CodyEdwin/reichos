//! Version comparison compatible with pacman's `vercmp` (port of libalpm).

pub fn rpmvercmp(a: &str, b: &str) -> i32 {
    if a == b {
        return 0;
    }
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    let (la, lb) = (ab.len(), bb.len());
    let (mut one, mut two, mut ptr1, mut ptr2) = (0usize, 0usize, 0usize, 0usize);
    while one < la && two < lb {
        while one < la && !ab[one].is_ascii_alphanumeric() {
            one += 1;
        }
        while two < lb && !bb[two].is_ascii_alphanumeric() {
            two += 1;
        }
        if !(one < la && two < lb) {
            break;
        }
        let sep1 = one - ptr1;
        let sep2 = two - ptr2;
        if sep1 != sep2 {
            return if sep1 < sep2 { -1 } else { 1 };
        }
        ptr1 = one;
        ptr2 = two;
        let isnum;
        if ab[ptr1].is_ascii_digit() {
            while ptr1 < la && ab[ptr1].is_ascii_digit() {
                ptr1 += 1;
            }
            while ptr2 < lb && bb[ptr2].is_ascii_digit() {
                ptr2 += 1;
            }
            isnum = true;
        } else {
            while ptr1 < la && ab[ptr1].is_ascii_alphabetic() {
                ptr1 += 1;
            }
            while ptr2 < lb && bb[ptr2].is_ascii_alphabetic() {
                ptr2 += 1;
            }
            isnum = false;
        }
        let mut seg1 = &a[one..ptr1];
        let mut seg2 = &b[two..ptr2];
        if seg2.is_empty() {
            return if isnum { 1 } else { -1 };
        }
        let (s1, s2);
        if isnum {
            s1 = seg1.trim_start_matches('0');
            s2 = seg2.trim_start_matches('0');
            if s1.len() != s2.len() {
                return if s1.len() > s2.len() { 1 } else { -1 };
            }
            seg1 = s1;
            seg2 = s2;
        }
        if seg1 != seg2 {
            return if seg1 > seg2 { 1 } else { -1 };
        }
        one = ptr1;
        two = ptr2;
    }
    if one >= la && two >= lb {
        return 0;
    }
    let one_alpha = one < la && ab[one].is_ascii_alphabetic();
    let two_alpha = two < lb && bb[two].is_ascii_alphabetic();
    if (one >= la && !two_alpha) || one_alpha {
        -1
    } else {
        1
    }
}

fn split_evr(value: &str) -> (String, String, Option<String>) {
    let bytes = value.as_bytes();
    let mut i = 0;
    while i < bytes.len() && bytes[i].is_ascii_digit() {
        i += 1;
    }
    let (epoch, rest) = if i < bytes.len() && bytes[i] == b':' {
        let e = if i == 0 { "0".to_string() } else { value[..i].to_string() };
        (e, &value[i + 1..])
    } else {
        ("0".to_string(), value)
    };
    if let Some(idx) = rest.rfind('-') {
        (epoch, rest[..idx].to_string(), Some(rest[idx + 1..].to_string()))
    } else {
        (epoch, rest.to_string(), None)
    }
}

pub fn vercmp(a: &str, b: &str) -> i32 {
    if a == b {
        return 0;
    }
    let (e1, v1, r1) = split_evr(a);
    let (e2, v2, r2) = split_evr(b);
    let mut ret = rpmvercmp(&e1, &e2);
    if ret == 0 {
        ret = rpmvercmp(&v1, &v2);
        if ret == 0 {
            if let (Some(a), Some(b)) = (r1, r2) {
                ret = rpmvercmp(&a, &b);
            }
        }
    }
    ret
}
