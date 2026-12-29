//! reichos-agent: privileged system-control daemon, reichosctl CLI and MCP bridge.

pub mod actions;
pub mod cli;
pub mod daemon;
pub mod mcp;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::env;
use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const DEFAULT_CONFIG_PATH: &str = "/etc/reichos/agent.json";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AgentConfig {
    pub socket: String,
    pub socket_group: String,
    pub socket_mode: String,
    pub mode: String,
    pub allowed_groups: Vec<String>,
    pub allowed_users: Vec<String>,
    pub audit_log: String,
    pub backup_dir: String,
    pub lock_file: String,
    pub rpkg: String,
    pub systemctl: String,
    pub sysctl: String,
    pub ip: String,
    pub journalctl: String,
    pub sysctl_persist_path: String,
    pub max_output_bytes: u64,
    pub default_timeout: f64,
    pub max_audit_param_chars: usize,
    pub denied_command_patterns: Vec<String>,
}

impl Default for AgentConfig {
    fn default() -> Self {
        AgentConfig {
            socket: "/run/reichos/agent.sock".into(),
            socket_group: "reichos-agent".into(),
            socket_mode: "0660".into(),
            mode: "full".into(),
            allowed_groups: vec!["wheel".into(), "reichos-agent".into()],
            allowed_users: vec![],
            audit_log: "/var/log/reichos/agent.log".into(),
            backup_dir: "/var/lib/reichos/backups".into(),
            lock_file: "/run/reichos/agent.lock".into(),
            rpkg: "/usr/bin/rpkg".into(),
            systemctl: "/usr/bin/systemctl".into(),
            sysctl: "/usr/sbin/sysctl".into(),
            ip: "/usr/bin/ip".into(),
            journalctl: "/usr/bin/journalctl".into(),
            sysctl_persist_path: "/etc/sysctl.d/99-reichos.conf".into(),
            max_output_bytes: 1024 * 1024,
            default_timeout: 120.0,
            max_audit_param_chars: 2000,
            denied_command_patterns: vec![
                r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(\s|$|\*)".into(),
                r"rm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/(\s|$|\*)".into(),
                r"\bmkfs(\.\w+)?\b".into(),
                r"\bdd\b[^\n]*\bof=/dev/".into(),
                r":\s*\(\s*\)\s*\{".into(),
                r"\bshred\b[^\n]*/dev/".into(),
                r">\s*/dev/(sd|nvme|vd|hd)[a-z]".into(),
                r"\bwipefs\b".into(),
            ],
        }
    }
}

impl AgentConfig {
    pub fn load(path: Option<&str>) -> Result<AgentConfig, String> {
        let p = path.map(|s| s.to_string())
            .or_else(|| env::var("REICHOS_AGENT_CONFIG").ok())
            .unwrap_or_else(|| DEFAULT_CONFIG_PATH.to_string());
        let mut cfg = AgentConfig::default();
        if std::path::Path::new(&p).is_file() {
            let text = fs::read_to_string(&p).map_err(|e| format!("cannot read agent config {p}: {e}"))?;
            let data: Value = serde_json::from_str(&text).map_err(|e| format!("cannot parse agent config {p}: {e}"))?;
            let obj = data.as_object().ok_or_else(|| format!("agent config {p} must be a JSON object"))?;
            let base = serde_json::to_value(&cfg).unwrap();
            let mut merged = base.as_object().cloned().unwrap_or_default();
            for (k, v) in obj {
                merged.insert(k.clone(), v.clone());
            }
            cfg = serde_json::from_value(Value::Object(merged)).map_err(|e| format!("invalid agent config {p}: {e}"))?;
        }
        if let Ok(v) = env::var("REICHOS_AGENT_SOCKET") {
            if !v.is_empty() { cfg.socket = v; }
        }
        if let Ok(v) = env::var("REICHOS_AGENT_AUDIT_LOG") {
            if !v.is_empty() { cfg.audit_log = v; }
        }
        if let Ok(v) = env::var("REICHOS_AGENT_BACKUP_DIR") {
            if !v.is_empty() { cfg.backup_dir = v; }
        }
        if cfg.mode != "full" && cfg.mode != "read-only" {
            return Err("agent config 'mode' must be 'full' or 'read-only'".into());
        }
        Ok(cfg)
    }

    pub fn socket_mode_bits(&self) -> u32 {
        u32::from_str_radix(self.socket_mode.trim_start_matches('0'), 8).unwrap_or(0o660)
    }
}

#[derive(Debug, Clone)]
pub struct AgentError {
    pub code: String,
    pub message: String,
}

impl AgentError {
    pub fn new(code: &str, message: impl Into<String>) -> Self {
        AgentError { code: code.to_string(), message: message.into() }
    }
}

impl std::fmt::Display for AgentError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.message)
    }
}

pub fn default_socket() -> String {
    env::var("REICHOS_AGENT_SOCKET").ok().filter(|s| !s.is_empty()).unwrap_or_else(|| "/run/reichos/agent.sock".into())
}

/// Send one JSON-lines request to reichos-agentd.
pub fn request_at(socket_path: &str, action: &str, params: Value) -> Result<Value, AgentError> {
    let mut stream = UnixStream::connect(socket_path)
        .map_err(|e| AgentError::new("unavailable", format!("cannot talk to reichos-agentd at {socket_path}: {e}")))?;
    let payload = json!({"action": action, "params": params});
    let mut data = serde_json::to_vec(&payload).map_err(|e| AgentError::new("bad_request", e.to_string()))?;
    data.push(b'\n');
    stream.write_all(&data).map_err(|e| AgentError::new("unavailable", format!("cannot send request: {e}")))?;
    let mut buf: Vec<u8> = Vec::new();
    let mut chunk = [0u8; 8192];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&chunk[..n]);
                if chunk[..n].contains(&b'\n') { break; }
            }
            Err(e) => return Err(AgentError::new("unavailable", format!("cannot read response: {e}"))),
        }
    }
    let text = String::from_utf8_lossy(&buf);
    let line = text.lines().next().unwrap_or("").trim();
    if line.is_empty() {
        return Err(AgentError::new("unavailable", "empty response from reichos-agentd"));
    }
    let reply: Value = serde_json::from_str(line).map_err(|e| AgentError::new("unavailable", format!("invalid response: {e}")))?;
    if reply.get("ok").and_then(|v| v.as_bool()) == Some(true) {
        Ok(reply.get("result").cloned().unwrap_or(Value::Null))
    } else {
        let err = reply.get("error").cloned().unwrap_or(Value::Null);
        let code = err.get("code").and_then(|v| v.as_str()).unwrap_or("error").to_string();
        let message = err.get("message").and_then(|v| v.as_str()).unwrap_or("request failed").to_string();
        Err(AgentError { code, message })
    }
}

pub fn request(action: &str, params: Value) -> Result<Value, AgentError> {
    request_at(&default_socket(), action, params)
}

/// Action mutability table.
pub fn is_mutating(action: &str) -> bool {
    matches!(action,
        "agent.lock" | "agent.unlock" | "shell.run" | "pkg.sync" | "pkg.install"
        | "pkg.remove" | "pkg.upgrade" | "service.start" | "service.stop"
        | "service.restart" | "service.enable" | "service.disable" | "sysctl.set"
        | "file.write" | "file.delete" | "backup.restore")
}

pub fn known_action(action: &str) -> bool {
    matches!(action,
        "ping" | "agent.status" | "agent.lock" | "agent.unlock" | "system.info" | "shell.run"
        | "pkg.search" | "pkg.info" | "pkg.list" | "pkg.sync" | "pkg.install" | "pkg.remove"
        | "pkg.upgrade" | "service.list" | "service.status" | "service.start" | "service.stop"
        | "service.restart" | "service.enable" | "service.disable" | "service.logs"
        | "sysctl.get" | "sysctl.set" | "file.read" | "file.list" | "file.write" | "file.delete"
        | "backup.list" | "backup.restore" | "net.info" | "user.list" | "audit.tail")
}

// -------------------------- authentication helpers --------------------------

pub struct PasswdEntry {
    pub name: String,
    pub uid: u32,
    pub gid: u32,
    pub home: String,
    pub shell: String,
}

pub fn passwd_entries() -> Vec<PasswdEntry> {
    let mut out = Vec::new();
    if let Ok(text) = fs::read_to_string("/etc/passwd") {
        for line in text.lines() {
            let p: Vec<&str> = line.split(':').collect();
            if p.len() >= 7 {
                out.push(PasswdEntry {
                    name: p[0].to_string(),
                    uid: p[2].parse().unwrap_or(65534),
                    gid: p[3].parse().unwrap_or(65534),
                    home: p[5].to_string(),
                    shell: p[6].to_string(),
                });
            }
        }
    }
    out
}

pub struct GroupEntry {
    pub name: String,
    pub gid: u32,
    pub members: Vec<String>,
}

pub fn group_entries() -> Vec<GroupEntry> {
    let mut out = Vec::new();
    if let Ok(text) = fs::read_to_string("/etc/group") {
        for line in text.lines() {
            let p: Vec<&str> = line.split(':').collect();
            if p.len() >= 4 {
                let members = p[3].split(',').filter(|s| !s.is_empty()).map(|s| s.to_string()).collect();
                out.push(GroupEntry { name: p[0].to_string(), gid: p[2].parse().unwrap_or(0), members });
            }
        }
    }
    out
}

pub fn authenticate(cfg: &AgentConfig, uid: u32) -> (bool, String) {
    if uid == 0 {
        return (true, "root".into());
    }
    let entries = passwd_entries();
    let Some(pw) = entries.iter().find(|p| p.uid == uid) else {
        return (false, format!("unknown uid {uid}"));
    };
    if cfg.allowed_users.iter().any(|u| u == &pw.name || u == &uid.to_string()) {
        return (true, format!("user {}", pw.name));
    }
    let groups = group_entries();
    for g in &cfg.allowed_groups {
        if let Some(entry) = groups.iter().find(|e| &e.name == g) {
            if entry.members.iter().any(|m| m == &pw.name) || entry.gid == pw.gid {
                return (true, format!("group {g}"));
            }
        }
    }
    (false, format!("user {} (uid {uid}) is not in an allowed group", pw.name))
}

// ------------------------------ command runner ------------------------------

pub struct CmdResult {
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
    pub timed_out: bool,
    pub truncated: bool,
}

impl CmdResult {
    pub fn to_json(&self) -> Value {
        json!({
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timed_out": self.timed_out,
            "truncated": self.truncated,
        })
    }
}

fn truncate_bytes(data: &[u8], limit: usize) -> (String, bool) {
    let truncated = data.len() > limit;
    let slice = if truncated { &data[..limit] } else { data };
    let mut out = String::from_utf8_lossy(slice).to_string();
    if truncated {
        out.push_str(&format!("\n...[truncated at {limit} bytes]"));
    }
    (out, truncated)
}

pub fn run_program(cfg: &AgentConfig, program: &str, args: &[String], timeout: Option<f64>, cwd: Option<&str>, env_extra: Option<&HashMap<String, String>>) -> CmdResult {
    let limit = cfg.max_output_bytes as usize;
    let timeout_secs = timeout.unwrap_or(cfg.default_timeout).clamp(0.5, 3600.0);
    let workdir = match cwd {
        Some(d) if std::path::Path::new(d).is_dir() => d.to_string(),
        _ => "/".to_string(),
    };
    let mut cmd = std::process::Command::new(program);
    cmd.args(args);
    cmd.current_dir(&workdir);
    cmd.stdin(std::process::Stdio::null());
    cmd.stdout(std::process::Stdio::piped());
    cmd.stderr(std::process::Stdio::piped());
    if let Some(extra) = env_extra {
        for (k, v) in extra {
            cmd.env(k, v);
        }
    }
    if !program.contains('/') && which(program).is_none() {
        return CmdResult { exit_code: 127, stdout: String::new(), stderr: format!("command not found: {program}"), timed_out: false, truncated: false };
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return CmdResult { exit_code: 127, stdout: String::new(), stderr: format!("cannot execute {program}: {e}"), timed_out: false, truncated: false },
    };
    let pid = child.id() as i32;
    // Poll with timeout; on expiry kill the process group (we set a new process group via setpgid in pre_exec would need unsafe; libc cached).
    let start = std::time::Instant::now();
    let mut timed_out = false;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if start.elapsed().as_secs_f64() > timeout_secs {
                    timed_out = true;
                    unsafe { libc::kill(-pid, libc::SIGKILL); libc::kill(pid, libc::SIGKILL); }
                    let _ = child.wait();
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            Err(_) => break,
        }
    }
    let output = child.wait_with_output();
    let (out_b, err_b, code) = match output {
        Ok(o) => (o.stdout, o.stderr, o.status.code().unwrap_or(-1)),
        Err(_) => (Vec::new(), Vec::new(), -1),
    };
    let (stdout, t1) = truncate_bytes(&out_b, limit);
    let (mut stderr, t2) = truncate_bytes(&err_b, limit);
    let mut exit_code = code;
    if timed_out {
        exit_code = -9;
        if !stderr.is_empty() && !stderr.ends_with('\n') { stderr.push('\n'); }
        stderr.push_str(&format!("command timed out after {timeout_secs}s"));
    }
    CmdResult { exit_code, stdout, stderr, timed_out, truncated: t1 || t2 }
}

pub fn which(name: &str) -> Option<PathBuf> {
    if name.contains('/') {
        let p = PathBuf::from(name);
        return if p.exists() { Some(p) } else { None };
    }
    let path = env::var("PATH").unwrap_or_else(|_| "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin".into());
    for dir in path.split(':') {
        let p = PathBuf::from(dir).join(name);
        if p.is_file() {
            return Some(p);
        }
    }
    None
}

/// Spawn a program with a new process group so the timeout kill reaches children too.
pub fn run_program_group(cfg: &AgentConfig, program: &str, args: &[String], timeout: Option<f64>, cwd: Option<&str>, env_extra: Option<&HashMap<String, String>>) -> CmdResult {
    use std::os::unix::process::CommandExt;
    let limit = cfg.max_output_bytes as usize;
    let timeout_secs = timeout.unwrap_or(cfg.default_timeout).clamp(0.5, 3600.0);
    let workdir = match cwd {
        Some(d) if std::path::Path::new(d).is_dir() => d.to_string(),
        _ => "/".to_string(),
    };
    if !program.contains('/') && which(program).is_none() {
        return CmdResult { exit_code: 127, stdout: String::new(), stderr: format!("command not found: {program}"), timed_out: false, truncated: false };
    }
    let mut cmd = std::process::Command::new(program);
    cmd.args(args);
    cmd.current_dir(&workdir);
    cmd.stdin(std::process::Stdio::null());
    cmd.stdout(std::process::Stdio::piped());
    cmd.stderr(std::process::Stdio::piped());
    if let Some(extra) = env_extra {
        for (k, v) in extra {
            cmd.env(k, v);
        }
    }
    unsafe {
        cmd.pre_exec(|| {
            libc::setpgid(0, 0);
            Ok(())
        });
    }
    let child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return CmdResult { exit_code: 127, stdout: String::new(), stderr: format!("cannot execute {program}: {e}"), timed_out: false, truncated: false },
    };
    let pid = child.id() as i32;
    let start = std::time::Instant::now();
    let mut timed_out = false;
    // Wait with polling on try_wait requires mutable child; we have child moved; use wait via Arc? simpler use a thread.
    let mut child = child;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if start.elapsed().as_secs_f64() > timeout_secs {
                    timed_out = true;
                    unsafe { libc::kill(-pid, libc::SIGKILL); }
                    let _ = child.wait();
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            Err(_) => break,
        }
    }
    let (out_b, err_b, code) = match child.wait_with_output() {
        Ok(o) => (o.stdout, o.stderr, o.status.code().unwrap_or(-1)),
        Err(_) => (Vec::new(), Vec::new(), -1),
    };
    let (stdout, t1) = truncate_bytes(&out_b, limit);
    let (mut stderr, t2) = truncate_bytes(&err_b, limit);
    let mut exit_code = code;
    if timed_out {
        exit_code = -9;
        if !stderr.is_empty() && !stderr.ends_with('\n') { stderr.push('\n'); }
        stderr.push_str(&format!("command timed out after {timeout_secs}s"));
    }
    CmdResult { exit_code, stdout, stderr, timed_out, truncated: t1 || t2 }
}

pub fn validate_packages(v: &Value) -> Result<Vec<String>, AgentError> {
    let arr = v.as_array().filter(|a| !a.is_empty()).ok_or_else(|| AgentError::new("bad_request", "'packages' must be a non-empty list of package names"))?;
    let mut out = Vec::new();
    for item in arr {
        let s = item.as_str().ok_or_else(|| AgentError::new("bad_request", format!("invalid package name: {item}")))?;
        if !valid_pkg_name(s) {
            return Err(AgentError::new("bad_request", format!("invalid package name: '{s}'")));
        }
        out.push(s.to_string());
    }
    Ok(out)
}

pub fn valid_pkg_name(s: &str) -> bool {
    let mut chars = s.chars();
    let Some(first) = chars.next() else { return false };
    if !(first.is_ascii_alphanumeric() || first == '@' || first == '_') {
        return false;
    }
    chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '@' | '.' | '_' | '+' | ':' | '-'))
}

pub fn valid_unit(s: &str) -> bool {
    if s.is_empty() || s.len() > 256 {
        return false;
    }
    let mut chars = s.chars();
    let first = chars.next().unwrap();
    if !(first.is_ascii_alphanumeric() || matches!(first, '@' | '.' | '_' | ':')) {
        return false;
    }
    chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '@' | '.' | '_' | ':' | '\\' | '-'))
}

pub fn valid_sysctl_key(s: &str) -> bool {
    // ^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_-]+)+$
    let mut parts = s.split('.');
    let Some(first) = parts.next() else { return false };
    let mut fc = first.chars();
    match fc.next() {
        Some(c) if c.is_ascii_alphabetic() => {}
        _ => return false,
    }
    if !fc.all(|c| c.is_ascii_alphanumeric() || c == '_') { return false; }
    let mut count = 0;
    for p in parts {
        count += 1;
        if p.is_empty() || !p.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-') { return false; }
    }
    count > 0
}

/// Simplified deny-pattern evaluation (mirrors the default policy patterns without a regex crate).
pub fn command_denied(command: &str, patterns: &[String]) -> Option<String> {
    let lower = command.to_ascii_lowercase();
    let tokens: Vec<&str> = lower.split_whitespace().collect();
    for pat in patterns {
        let p = pat.to_ascii_lowercase();
        let hit = if p.contains("mkfs") {
            tokens.iter().any(|t| t.starts_with("mkfs"))
        } else if p.contains("wipefs") {
            tokens.iter().any(|t| *t == "wipefs" || t.ends_with("/wipefs"))
        } else if p.contains("dd") && p.contains("of=/dev") {
            tokens.iter().any(|t| *t == "dd" || t.ends_with("/dd")) && lower.contains("of=/dev/")
        } else if p.contains("shred") {
            tokens.iter().any(|t| *t == "shred" || t.ends_with("/shred")) && lower.contains("/dev/")
        } else if p.contains("():") || p.contains("()") {
            let compact: String = lower.chars().filter(|c| !c.is_whitespace()).collect();
            compact.contains(":(){")
        } else if p.contains(">") && p.contains("/dev/") {
            lower.contains('>') && (lower.contains("/dev/sd") || lower.contains("/dev/nvme") || lower.contains("/dev/vd") || lower.contains("/dev/hd"))
        } else if p.contains("rm") && p.contains("/") {
            lower.contains("rm -rf /") || lower.contains("rm -fr /") || lower.contains("rm -rf /*") || lower.contains("rm -fr /*")
        } else {
            // Literal fallback (strip regex escapes)
            let lit = p.replace("\\", "");
            !lit.is_empty() && lower.contains(&lit)
        };
        if hit {
            return Some(pat.clone());
        }
    }
    None
}

