//! Shared helpers for ReichOS binaries.

/// Restore default SIGPIPE handling so `cmd | head` exits quietly instead of panicking.
pub fn init() {
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
    }
}

pub fn now_epoch() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

pub fn now_iso() -> String {
    unsafe {
        let t = now_epoch() as libc::time_t;
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut tm);
        let mut buf = [0i8; 64];
        let fmt = b"%Y-%m-%dT%H:%M:%S%z\0";
        libc::strftime(buf.as_mut_ptr(), buf.len(), fmt.as_ptr() as *const libc::c_char, &tm);
        std::ffi::CStr::from_ptr(buf.as_ptr()).to_string_lossy().to_string()
    }
}
