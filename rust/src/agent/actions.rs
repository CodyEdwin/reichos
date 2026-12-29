//! System actions exposed by reichos-agentd.

use crate::agent::{
    command_denied, group_entries, is_mutating, passwd_entries, run_program_group,
    valid_pkg_name, valid_sysctl_key, valid_unit, validate_packages, AgentConfig, AgentError,
    CmdResult, VERSION,
};

use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::fs;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

fn now_epoch() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn bad(msg: impl Into<String>) -> AgentError {
    AgentError::new("bad_request", msg)
}

fn param_str<'a>(params: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    params.get(key).and_then(|v| v.as_str())
}

pub fn action_meta(action: &str) -> bool {
    is_mutating(action)
}

pub fn check_policy(cfg: &AgentConfig, action: &str, params: &Map<String, Value>) -> Result<(), AgentError> {
    if cfg.mode == "read-only" && is_mutating(action) {
        return Err(AgentError::new("read_only", format!("action '{action}' is blocked: agent is in read-only mode")));
    }
    if is_mutating(action) && action != "agent.unlock" && Path::new(&cfg.lock_file).exists() {
        return Err(AgentError::new("locked", "agent is locked; run 'reichosctl unlock' to allow changes"));
    }
    if action == "shell.run" {
        if let Some(cmd) = param_str(params, "command") {
            if let Some(pat) = command_denied(cmd, &cfg.denied_command_patterns) {
                return Err(AgentError::new("command_denied", format!("command rejected by policy (matches '{pat}')")));
            }
        }
    }
    Ok(())
}

fn json_err<T>(msg: impl Into<String>) -> Result<T, AgentError> {
    Err(bad(msg))
}

fn rpkg_command(cfg: &AgentConfig, args: &[String], timeout: Option<f64>) -> CmdResult {
    let mut cmd = vec![args.to_vec()];
    let _ = &mut cmd;
    let mut full: Vec<String> = args.to_vec();
    if !Path::new(&cfg.rpkg).exists() {
        if let Some(found) = crate::agent::which(&cfg.rpkg) {
            let _ = found;
        }
    }
    let _ = &mut full;
    // rpkg is invoked directly; if the configured path is missing we still try it so the error is clear.
    run_program_group(cfg, &cfg.rpkg, args, timeout, None, None)
}

fn action_pkg(cfg: &AgentConfig, params: &Map<String, Value>, action: &str) -> Result<Value, AgentError> {
    let (args, timeout): (Vec<String>, f64) = match action {
        "pkg.search" => {
            let q = param_str(params, "query").unwrap_or("");
            let q = if q.is_empty() { ".*" } else { q };
            (vec!["-Ss".into(), "--".into(), q.to_string()], 120.0)
        }
        "pkg.info" => {
            let name = param_str(params, "name").unwrap_or("");
            if !valid_pkg_name(name) {
                return Err(bad(format!("invalid package name: '{name}'")));
            }
            (vec!["-Si".into(), "--".into(), name.to_string()], 120.0)
        }
        "pkg.list" => (vec!["-Q".into()], 120.0),
        "pkg.sync" => (vec!["-Sy".into()], 900.0),
        "pkg.install" => {
            let pkgs = validate_packages(params.get("packages").unwrap_or(&Value::Null))?;
            let mut a = vec!["-S".into(), "--noconfirm".into()];
            a.extend(pkgs);
            (a, 3600.0)
        }
        "pkg.remove" => {
            let pkgs = validate_packages(params.get("packages").unwrap_or(&Value::Null))?;
            let mut flags = String::from("-R");
            if params.get("recursive").and_then(|v| v.as_bool()).unwrap_or(true) { flags.push('s'); }
            if params.get("nosave").and_then(|v| v.as_bool()).unwrap_or(false) { flags.push('n'); }
            if params.get("cascade").and_then(|v| v.as_bool()).unwrap_or(false) { flags.push('c'); }
            let mut a = vec![flags, "--noconfirm".into()];
            a.extend(pkgs);
            (a, 1800.0)
        }
        "pkg.upgrade" => {
            let sync = params.get("sync").and_then(|v| v.as_bool()).unwrap_or(true);
            (vec![if sync { "-Syu".into() } else { "-Su".into() }, "--noconfirm".into()], 3600.0)
        }
        _ => return Err(AgentError::new("unknown_action", format!("unknown action: {action}"))),
    };
    Ok(rpkg_command(cfg, &args, Some(timeout)).to_json())
}

fn service_control(cfg: &AgentConfig, params: &Map<String, Value>, op: Option<&str>, action: &str) -> Result<Value, AgentError> {
    if let Some("list") = op {
        return Ok(run_program_group(cfg, &cfg.systemctl, &["list-units".into(), "--type=service".into(), "--all".into(), "--no-pager".into(), "--no-legend".into(), "--plain".into()], Some(120.0), None, None).to_json());
    }
    if action == "service.logs" {
        let unit = param_str(params, "unit").unwrap_or("");
        if !valid_unit(unit) { return Err(bad(format!("invalid systemd unit name: '{unit}'"))); }
        let lines = params.get("lines").and_then(|v| v.as_i64()).unwrap_or(100);
        if lines <= 0 || lines > 5000 { return Err(bad("'lines' must be an integer between 1 and 5000")); }
        return Ok(run_program_group(cfg, &cfg.journalctl, &["-u".into(), unit.into(), "-n".into(), lines.to_string(), "--no-pager".into()], Some(60.0), None, None).to_json());
    }
    let unit = param_str(params, "unit").unwrap_or("");
    if !valid_unit(unit) { return Err(bad(format!("invalid systemd unit name: '{unit}'"))); }
    let timeout = if op == Some("status") { 120.0 } else { 180.0 };
    let args: Vec<String> = match op {
        Some("status") | None if action == "service.status" => vec!["status".into(), "--no-pager".into(), "--".into(), unit.into()],
        Some(o) => vec![o.into(), "--".into(), unit.into()],
        None => return Err(bad("unknown service action")),
    };
    Ok(run_program_group(cfg, &cfg.systemctl, &args, Some(timeout), None, None).to_json())
}

fn action_sysctl(cfg: &AgentConfig, params: &Map<String, Value>, set: bool) -> Result<Value, AgentError> {
    let key = param_str(params, "key").unwrap_or("");
    if !valid_sysctl_key(key) { return Err(bad(format!("invalid sysctl key: '{key}'"))); }
    if !set {
        let mut res = run_program_group(cfg, &cfg.sysctl, &["-n".into(), key.into()], Some(30.0), None, None).to_json();
        if res.get("exit_code").and_then(|v| v.as_i64()) == Some(0) {
            let value = res.get("stdout").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
            res.as_object_mut().unwrap().insert("value".into(), Value::String(value));
        }
        return Ok(res);
    }
    let value_v = params.get("value").cloned().unwrap_or(Value::Null);
    let value = match &value_v {
        Value::String(s) => s.clone(),
        Value::Number(n) if n.is_i64() || n.is_u64() => n.to_string(),
        _ => return Err(bad("'value' must be a string or integer")),
    };
    if value.contains('\n') || value.contains('\0') { return Err(bad("invalid value")); }
    let rt = run_program_group(cfg, &cfg.sysctl, &["-w".into(), format!("{key}={value}")], Some(30.0), None, None);
    if rt.exit_code != 0 {
        return Ok(rt.to_json());
    }
    let mut result = json!({"runtime": rt.to_json(), "persisted": false});
    if params.get("persist").and_then(|v| v.as_bool()).unwrap_or(false) {
        let path = PathBuf::from(&cfg.sysctl_persist_path);
        let existing = fs::read_to_string(&path).unwrap_or_default();
        let mut kept: Vec<String> = existing.lines().filter(|l| {
            let t = l.trim();
            !t.starts_with(&format!("{key} ")) && !t.starts_with(&format!("{key}=")) && !t.starts_with(&format!("{key}\t"))
        }).map(|s| s.to_string()).collect();
        kept.push(format!("{key} = {value}"));
        let write = write_file(cfg, &cfg.sysctl_persist_path, &(kept.join("\n") + "\n"), Some(0o644), true)?;
        result["persisted"] = json!(true);
        result["persist_path"] = json!(cfg.sysctl_persist_path);
        result["backup_id"] = write.get("backup_id").cloned().unwrap_or(Value::Null);
    }
    Ok(result)
}

fn backup_root(cfg: &AgentConfig) -> PathBuf {
    PathBuf::from(&cfg.backup_dir)
}

fn random_hex(nbytes: usize) -> String {
    let mut out = String::new();
    let seed = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0) ^ ((std::process::id() as u128) << 32);
    let mut x = seed as u64;
    for _ in 0..nbytes {
        x ^= x << 13; x ^= x >> 7; x ^= x << 17;
        out.push_str(&format!("{:02x}", (x & 0xff) as u8));
    }
    out
}

fn backup_id_now() -> String {
    unsafe {
        let t = now_epoch() as libc::time_t;
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut tm);
        let fmt = b"%Y%m%d-%H%M%S\0";
        let mut buf = [0i8; 32];
        libc::strftime(buf.as_mut_ptr(), buf.len(), fmt.as_ptr() as *const libc::c_char, &tm);
        let stamp = std::ffi::CStr::from_ptr(buf.as_ptr()).to_string_lossy().to_string();
        format!("{stamp}-{}", random_hex(3))
    }
}

fn make_backup(cfg: &AgentConfig, path: &Path, action: &str, existed: bool, kind: &str) -> Result<String, AgentError> {
    let root = backup_root(cfg);
    fs::create_dir_all(&root).map_err(|e| bad(format!("cannot create backup dir: {e}")))?;
    let id = backup_id_now();
    let bdir = root.join(&id);
    fs::create_dir_all(bdir.join("data")).map_err(|e| bad(e.to_string()))?;
    let mut manifest = Map::new();
    manifest.insert("id".into(), json!(id));
    manifest.insert("created".into(), json!(now_epoch()));
    manifest.insert("action".into(), json!(action));
    manifest.insert("path".into(), json!(path.to_string_lossy()));
    manifest.insert("existed".into(), json!(existed));
    manifest.insert("kind".into(), json!(kind));
    if existed && kind == "file" {
        let rel = path.to_string_lossy().trim_start_matches('/').to_string();
        let dest = bdir.join("data").join(rel);
        if let Some(parent) = dest.parent() { fs::create_dir_all(parent).map_err(|e| bad(e.to_string()))?; }
        fs::copy(path, &dest).map_err(|e| bad(format!("backup copy failed: {e}")))?;
        if let Ok(md) = fs::metadata(path) { let _ = fs::set_permissions(&dest, fs::Permissions::from_mode(md.permissions().mode())); }
    } else if existed && kind == "symlink" {
        if let Ok(target) = fs::read_link(path) {
            manifest.insert("link_target".into(), json!(target.to_string_lossy()));
        }
    }
    fs::write(bdir.join("manifest.json"), serde_json::to_string_pretty(&manifest).unwrap_or_default()).map_err(|e| bad(e.to_string()))?;
    Ok(id)
}

pub fn write_file(cfg: &AgentConfig, path_s: &str, content: &str, mode: Option<u32>, backup: bool) -> Result<Value, AgentError> {
    if !path_s.starts_with('/') {
        return Err(bad("'path' must be an absolute path"));
    }
    let norm = normalize_path(path_s);
    let pstr = norm.to_string_lossy().to_string();
    if pstr == "/proc" || pstr.starts_with("/proc/") || pstr == "/sys" || pstr.starts_with("/sys/") || pstr == "/dev" || pstr.starts_with("/dev/") {
        return Err(bad(format!("refusing to write virtual filesystem path: {pstr}")));
    }
    if pstr == cfg.socket {
        return Err(bad("refusing to overwrite the agent socket"));
    }
    let path = PathBuf::from(&pstr);
    if path.is_dir() {
        return Err(bad(format!("{pstr} is a directory")));
    }
    let meta = fs::symlink_metadata(&path).ok();
    let existed = meta.is_some();
    let is_symlink = meta.as_ref().map(|m| m.file_type().is_symlink()).unwrap_or(false);
    let kind = if is_symlink { "symlink" } else { "file" };
    let mut backup_id: Option<String> = None;
    if existed && kind == "file" && backup {
        backup_id = Some(make_backup(cfg, &path, "file.write", true, "file")?);
    }
    let parent = path.parent().unwrap_or(Path::new("/"));
    fs::create_dir_all(parent).map_err(|e| bad(format!("cannot create directory {}: {e}", parent.display())))?;
    let final_mode = match mode {
        Some(m) => m,
        None => {
            if existed && kind == "file" {
                meta.as_ref().map(|m| m.permissions().mode() & 0o7777).unwrap_or(0o644)
            } else { 0o644 }
        }
    };
    let tmp = parent.join(format!(".reichos-tmp-{}-{}", std::process::id(), random_hex(3)));
    fs::write(&tmp, content.as_bytes()).map_err(|e| bad(format!("cannot write file: {e}")))?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(final_mode));
    let res = fs::rename(&tmp, &path);
    if let Err(e) = res {
        let _ = fs::remove_file(&tmp);
        return Err(bad(format!("cannot replace {pstr}: {e}")));
    }
    Ok(json!({"path": pstr, "bytes_written": content.as_bytes().len(), "created": !existed, "backup_id": backup_id}))
}

fn normalize_path(p: &str) -> PathBuf {
    let mut out: Vec<&str> = Vec::new();
    for part in p.split('/') {
        match part {
            "" | "." => {}
            ".." => { out.pop(); }
            x => out.push(x),
        }
    }
    PathBuf::from(format!("/{}", out.join("/")))
}

fn dir_kind(md: &fs::Metadata) -> &'static str {
    if md.file_type().is_symlink() { "symlink" } else if md.is_dir() { "dir" } else { "file" }
}

fn action_file(cfg: &AgentConfig, params: &Map<String, Value>, action: &str) -> Result<Value, AgentError> {
    match action {
        "file.read" => {
            let path_s = param_str(params, "path").unwrap_or("");
            if !path_s.starts_with('/') { return Err(bad("'path' must be an absolute path")); }
            let max_bytes = params.get("max_bytes").and_then(|v| v.as_i64()).unwrap_or(65536);
            if max_bytes <= 0 || max_bytes as u64 > cfg.max_output_bytes { return Err(bad("'max_bytes' out of range")); }
            let path = normalize_path(path_s);
            if !path.exists() { return Err(bad(format!("path does not exist: {path_s}"))); }
            if path.is_dir() { return Err(bad(format!("{path_s} is a directory"))); }
            let data = fs::read(&path).map_err(|e| bad(format!("cannot read {path_s}: {e}")))?;
            let size = data.len();
            let truncated = size > max_bytes as usize;
            let slice = if truncated { &data[..max_bytes as usize] } else { &data[..] };
            let binary = slice.contains(&0);
            let mut out = Map::new();
            out.insert("path".into(), json!(path.to_string_lossy()));
            out.insert("size".into(), json!(size));
            out.insert("truncated".into(), json!(truncated));
            out.insert("is_binary".into(), json!(binary));
            if binary {
                out.insert("base64".into(), json!(base64_encode::encode(slice)));
            } else {
                out.insert("content".into(), json!(String::from_utf8_lossy(slice)));
            }
            Ok(Value::Object(out))
        }
        "file.list" => {
            let path_s = param_str(params, "path").unwrap_or("/");
            if !path_s.starts_with('/') { return Err(bad("'path' must be an absolute path")); }
            let path = normalize_path(path_s);
            if !path.exists() { return Err(bad(format!("path does not exist: {path_s}"))); }
            if !path.is_dir() { return Err(bad(format!("{path_s} is not a directory"))); }
            let mut entries: Vec<(String, Value)> = Vec::new();
            if let Ok(rd) = fs::read_dir(&path) {
                for e in rd.flatten() {
                    let ep = e.path();
                    let Ok(md) = fs::symlink_metadata(&ep) else { continue };
                    let kind = dir_kind(&md);
                    let name = e.file_name().to_string_lossy().to_string();
                    let mut item = Map::new();
                    item.insert("name".into(), json!(name));
                    item.insert("path".into(), json!(ep.to_string_lossy()));
                    item.insert("type".into(), json!(kind));
                    item.insert("size".into(), json!(md.len()));
                    item.insert("mode".into(), json!(format!("0o{:o}", md.permissions().mode() & 0o7777)));
                    item.insert("uid".into(), json!(md.uid()));
                    item.insert("gid".into(), json!(md.gid()));
                    item.insert("mtime".into(), json!(md.mtime()));
                    if kind == "symlink" {
                        if let Ok(t) = fs::read_link(&ep) {
                            item.insert("target".into(), json!(t.to_string_lossy()));
                        }
                    }
                    entries.push((name, Value::Object(item)));
                }
            }
            entries.sort_by(|a, b| a.0.cmp(&b.0));
            let count = entries.len().min(1000);
            let arr: Vec<Value> = entries.into_iter().take(1000).map(|(_, v)| v).collect();
            Ok(json!({"path": path.to_string_lossy(), "count": count, "entries": arr}))
        }
        "file.write" => {
            let path = param_str(params, "path").unwrap_or("");
            let content = param_str(params, "content").ok_or_else(|| bad("'content' must be a string"))?;
            let mode = match params.get("mode") {
                None | Some(Value::Null) => None,
                Some(Value::String(s)) => Some(u32::from_str_radix(s.trim_start_matches("0o"), 8).map_err(|_| bad("'mode' must be an integer or octal string"))?),
                Some(Value::Number(n)) => Some(n.as_u64().ok_or_else(|| bad("'mode' must be an integer or octal string"))? as u32),
                _ => return Err(bad("'mode' must be an integer or octal string")),
            };
            if let Some(m) = mode {
                if m > 0o7777 { return Err(bad("'mode' out of range")); }
            }
            let backup = params.get("backup").and_then(|v| v.as_bool()).unwrap_or(true);
            write_file(cfg, path, content, mode, backup)
        }
        "file.delete" => {
            let path_s = param_str(params, "path").unwrap_or("");
            if !path_s.starts_with('/') { return Err(bad("'path' must be an absolute path")); }
            let norm = normalize_path(path_s);
            let pstr = norm.to_string_lossy().to_string();
            let protected = ["/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var"];
            if protected.contains(&pstr.as_str()) {
                return Err(bad(format!("refusing to delete protected path: {pstr}")));
            }
            if pstr == "/proc" || pstr.starts_with("/proc/") || pstr == "/sys" || pstr.starts_with("/sys/") || pstr == "/dev" || pstr.starts_with("/dev/") {
                return Err(bad(format!("refusing to delete virtual filesystem path: {pstr}")));
            }
            if !norm.exists() && fs::symlink_metadata(&norm).is_err() {
                return Err(bad(format!("path does not exist: {pstr}")));
            }
            let recursive = params.get("recursive").and_then(|v| v.as_bool()).unwrap_or(false);
            let md = fs::symlink_metadata(&norm).map_err(|e| bad(e.to_string()))?;
            if md.is_dir() && !md.file_type().is_symlink() {
                if !recursive { return Err(bad(format!("{pstr} is a directory; pass recursive=true to delete it"))); }
                fs::remove_dir_all(&norm).map_err(|e| bad(format!("cannot delete {pstr}: {e}")))?;
                return Ok(json!({"deleted": pstr, "directory": true, "backup_id": Value::Null}));
            }
            let backup = params.get("backup").and_then(|v| v.as_bool()).unwrap_or(true);
            let kind = if md.file_type().is_symlink() { "symlink" } else { "file" };
            let backup_id = if backup { Some(make_backup(cfg, &norm, "file.delete", true, kind)?) } else { None };
            fs::remove_file(&norm).map_err(|e| bad(format!("cannot delete {pstr}: {e}")))?;
            Ok(json!({"deleted": pstr, "directory": false, "backup_id": backup_id}))
        }
        _ => Err(AgentError::new("unknown_action", format!("unknown action: {action}"))),
    }
}

fn action_backup(cfg: &AgentConfig, params: &Map<String, Value>, action: &str) -> Result<Value, AgentError> {
    let root = backup_root(cfg);
    if action == "backup.list" {
        let mut items: Vec<(i64, String, Value)> = Vec::new();
        if let Ok(rd) = fs::read_dir(&root) {
            for e in rd.flatten() {
                let child = e.path();
                let manifest = child.join("manifest.json");
                if !child.is_dir() || !manifest.is_file() { continue; }
                let Ok(text) = fs::read_to_string(&manifest) else { continue };
                let Ok(mut v) = serde_json::from_str::<Value>(&text) else { continue };
                if let Some(obj) = v.as_object_mut() {
                    obj.insert("data_path".into(), json!(child.join("data").to_string_lossy()));
                }
                let created = v.get("created").and_then(|x| x.as_i64()).unwrap_or(0);
                let id = v.get("id").and_then(|x| x.as_str()).unwrap_or("").to_string();
                items.push((created, id, v));
            }
        }
        items.sort_by(|a, b| (b.0, &b.1).cmp(&(a.0, &a.1)));
        let count = items.len().min(100);
        let arr: Vec<Value> = items.into_iter().take(100).map(|(_, _, v)| v).collect();
        return Ok(json!({"backup_dir": root.to_string_lossy(), "count": count, "backups": arr}));
    }
    // backup.restore
    let id = param_str(params, "id").unwrap_or("");
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-') {
        return Err(bad("invalid backup id"));
    }
    let bdir = root.join(id);
    let manifest_path = bdir.join("manifest.json");
    if !manifest_path.is_file() { return Err(bad(format!("backup not found: {id}"))); }
    let manifest: Value = serde_json::from_str(&fs::read_to_string(&manifest_path).unwrap_or_default()).map_err(|e| bad(e.to_string()))?;
    let target = PathBuf::from(manifest.get("path").and_then(|v| v.as_str()).unwrap_or(""));
    let kind = manifest.get("kind").and_then(|v| v.as_str()).unwrap_or("file");
    if kind == "dir" { return Err(bad("directory backups are not supported for restore")); }
    let existed = manifest.get("existed").and_then(|v| v.as_bool()).unwrap_or(false);
    if !existed {
        if target.is_dir() && !target.is_symlink() { return Err(bad("target is now a directory; refusing to remove")); }
        let _ = fs::remove_file(&target);
        return Ok(json!({"restored": target.to_string_lossy(), "id": id, "removed": true}));
    }
    if kind == "symlink" {
        let _ = fs::remove_file(&target);
        if let Some(parent) = target.parent() { let _ = fs::create_dir_all(parent); }
        let link_target = manifest.get("link_target").and_then(|v| v.as_str()).unwrap_or("");
        std::os::unix::fs::symlink(link_target, &target).map_err(|e| bad(e.to_string()))?;
        return Ok(json!({"restored": target.to_string_lossy(), "id": id, "symlink": true}));
    }
    let rel = target.to_string_lossy().trim_start_matches('/').to_string();
    let src = bdir.join("data").join(rel);
    if !src.is_file() { return Err(bad(format!("backup data missing for {id}"))); }
    if let Some(parent) = target.parent() { fs::create_dir_all(parent).map_err(|e| bad(e.to_string()))?; }
    let tmp = target.with_file_name(format!("{}.restore-{}", target.file_name().unwrap_or_default().to_string_lossy(), random_hex(3)));
    fs::copy(&src, &tmp).map_err(|e| bad(e.to_string()))?;
    if let Ok(md) = fs::metadata(&src) { let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(md.permissions().mode())); }
    fs::rename(&tmp, &target).map_err(|e| bad(e.to_string()))?;
    Ok(json!({"restored": target.to_string_lossy(), "id": id}))
}

fn action_net_info(cfg: &AgentConfig) -> Value {
    let mut interfaces = Value::Array(vec![]);
    let mut routes = Value::Array(vec![]);
    let addr = run_program_group(cfg, &cfg.ip, &["-j".into(), "addr".into(), "show".into()], Some(15.0), None, None);
    if addr.exit_code == 0 {
        if let Ok(v) = serde_json::from_str::<Value>(&addr.stdout) { interfaces = v; }
    }
    let route = run_program_group(cfg, &cfg.ip, &["-j".into(), "route".into(), "show".into()], Some(15.0), None, None);
    if route.exit_code == 0 {
        if let Ok(v) = serde_json::from_str::<Value>(&route.stdout) { routes = v; }
    }
    let mut dns = Vec::new();
    if let Ok(text) = fs::read_to_string("/etc/resolv.conf") {
        for line in text.lines() {
            let p: Vec<&str> = line.split_whitespace().collect();
            if p.len() >= 2 && p[0] == "nameserver" {
                dns.push(p[1].to_string());
            }
        }
    }
    let hostname = fs::read_to_string("/etc/hostname").map(|s| s.trim().to_string()).unwrap_or_else(|_| "localhost".into());
    json!({"hostname": hostname, "interfaces": interfaces, "routes": routes, "dns": dns})
}

fn action_user_list() -> Value {
    let groups = group_entries();
    let mut users = Vec::new();
    for pw in passwd_entries() {
        let mut ugroups: Vec<String> = Vec::new();
        for g in &groups {
            if g.gid == pw.gid || g.members.iter().any(|m| m == &pw.name) {
                ugroups.push(g.name.clone());
            }
        }
        users.push(json!({"name": pw.name, "uid": pw.uid, "gid": pw.gid, "home": pw.home, "shell": pw.shell, "groups": ugroups}));
    }
    json!({"count": users.len(), "users": users})
}

fn action_audit_tail(cfg: &AgentConfig, params: &Map<String, Value>) -> Result<Value, AgentError> {
    let lines = params.get("lines").and_then(|v| v.as_i64()).unwrap_or(50);
    if lines <= 0 || lines > 1000 { return Err(bad("'lines' must be an integer between 1 and 1000")); }
    let path = PathBuf::from(&cfg.audit_log);
    let mut out: Vec<Value> = Vec::new();
    if let Ok(text) = fs::read_to_string(&path) {
        let all: Vec<&str> = text.lines().collect();
        let start = all.len().saturating_sub(lines as usize);
        for line in &all[start..] {
            match serde_json::from_str::<Value>(line) {
                Ok(v) => out.push(v),
                Err(_) => out.push(json!({"raw": line})),
            }
        }
    }
    Ok(json!({"path": path.to_string_lossy(), "lines": out}))
}

fn action_system_info(cfg: &AgentConfig) -> Value {
    let mut os_release = Map::new();
    if let Ok(text) = fs::read_to_string("/etc/os-release") {
        for line in text.lines() {
            if let Some((k, v)) = line.split_once('=') {
                os_release.insert(k.to_string(), json!(v.trim().trim_matches('"')));
            }
        }
    }
    let mut meminfo = Map::new();
    if let Ok(text) = fs::read_to_string("/proc/meminfo") {
        for line in text.lines() {
            let p: Vec<&str> = line.split_whitespace().collect();
            if p.len() >= 2 && p[0].ends_with(':') {
                if let Ok(kb) = p[1].parse::<u64>() {
                    meminfo.insert(p[0][..p[0].len() - 1].to_string(), json!(kb * 1024));
                }
            }
        }
    }
    let uptime: f64 = fs::read_to_string("/proc/uptime").ok().and_then(|s| s.split_whitespace().next().and_then(|x| x.parse().ok())).unwrap_or(0.0);
    let mut disk = Map::new();
    unsafe {
        let mut st: libc::statvfs = std::mem::zeroed();
        let cpath = std::ffi::CString::new("/").unwrap();
        if libc::statvfs(cpath.as_ptr(), &mut st) == 0 {
            disk.insert("total_bytes".into(), json!(st.f_frsize as u64 * st.f_blocks as u64));
            disk.insert("free_bytes".into(), json!(st.f_frsize as u64 * st.f_bavail as u64));
        }
    }
    let mut pacman_count = 0u64;
    if let Ok(rd) = fs::read_dir("/var/lib/pacman/local") {
        for e in rd.flatten() {
            if e.path().join("desc").is_file() { pacman_count += 1; }
        }
    }
    let mut rpkg_count = 0u64;
    if let Ok(text) = fs::read_to_string("/var/lib/rpkg/local/db.json") {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            rpkg_count = v.get("packages").and_then(|p| p.as_object()).map(|o| o.len() as u64).unwrap_or(0);
        }
    }
    let hostname = fs::read_to_string("/etc/hostname").ok().map(|s| s.trim().to_string()).unwrap_or_else(|| "localhost".into());
    let cu = unsafe { std::fs::read_to_string("/proc/sys/kernel/osrelease").map(|s| s.trim().to_string()).unwrap_or_default() };
    let mut un: libc::utsname = unsafe { std::mem::zeroed() };
    unsafe { libc::uname(&mut un); }
    let cstr = |arr: &[libc::c_char]| unsafe { std::ffi::CStr::from_ptr(arr.as_ptr()) }.to_string_lossy().to_string();
    let kernel = json!({"release": cu, "version": cstr(&un.version), "machine": cstr(&un.machine)});
    let load = unsafe {
        let mut av = [0f64; 3];
        libc::getloadavg(av.as_mut_ptr(), 3);
        vec![av[0], av[1], av[2]]
    };
    json!({
        "hostname": hostname,
        "os_release": os_release,
        "kernel": kernel,
        "uptime_seconds": uptime,
        "loadavg": load,
        "cpu_count": std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1),
        "memory": meminfo,
        "disk_root": disk,
        "packages": {"pacman_installed": pacman_count, "rpkg_installed": rpkg_count},
        "agent_version": VERSION,
    })
}

pub fn execute_action(cfg: &AgentConfig, action: &str, params: &Map<String, Value>) -> Result<Value, AgentError> {
    match action {
        "ping" => Ok(json!({"pong": true, "version": VERSION, "pid": std::process::id()})),
        "agent.status" => Ok(json!({
            "version": VERSION, "mode": cfg.mode, "locked": Path::new(&cfg.lock_file).exists(),
            "socket": cfg.socket, "audit_log": cfg.audit_log, "backup_dir": cfg.backup_dir,
            "euid": unsafe { libc::geteuid() },
        })),
        "agent.lock" => {
            let lock = PathBuf::from(&cfg.lock_file);
            if let Some(p) = lock.parent() { fs::create_dir_all(p).map_err(|e| bad(e.to_string()))?; }
            fs::write(&lock, now_epoch().to_string()).map_err(|e| bad(e.to_string()))?;
            Ok(json!({"locked": true, "lock_file": lock.to_string_lossy()}))
        }
        "agent.unlock" => {
            let lock = PathBuf::from(&cfg.lock_file);
            let _ = fs::remove_file(&lock);
            Ok(json!({"locked": false, "lock_file": lock.to_string_lossy()}))
        }
        "system.info" => Ok(action_system_info(cfg)),
        "shell.run" => {
            let command = param_str(params, "command").filter(|s| !s.trim().is_empty()).ok_or_else(|| bad("'command' must be a non-empty string"))?;
            let timeout = match params.get("timeout") {
                None | Some(Value::Null) => cfg.default_timeout,
                Some(v) => v.as_f64().filter(|t| *t > 0.0).ok_or_else(|| bad("'timeout' must be a positive number"))?,
            };
            let cwd = match params.get("cwd") {
                None | Some(Value::Null) => Some("/".to_string()),
                Some(Value::String(s)) => Some(s.clone()),
                _ => return Err(bad("'cwd' must be a string")),
            };
            let mut env_extra: Option<HashMap<String, String>> = None;
            match params.get("env") {
                None | Some(Value::Null) => {}
                Some(Value::Object(o)) => {
                    let mut m = HashMap::new();
                    for (k, v) in o {
                        match v {
                            Value::String(s) => { m.insert(k.clone(), s.clone()); }
                            Value::Number(n) => { m.insert(k.clone(), n.to_string()); }
                            Value::Bool(b) => { m.insert(k.clone(), b.to_string()); }
                            _ => {}
                        }
                    }
                    env_extra = Some(m);
                }
                _ => return Err(bad("'env' must be an object")),
            }
            let res = run_program_group(cfg, "/bin/sh", &["-c".into(), command.to_string()], Some(timeout), cwd.as_deref(), env_extra.as_ref());
            Ok(res.to_json())
        }
        a if a.starts_with("pkg.") => action_pkg(cfg, params, a),
        "service.list" => service_control(cfg, params, Some("list"), action),
        "service.status" => service_control(cfg, params, Some("status"), action),
        "service.start" => service_control(cfg, params, Some("start"), action),
        "service.stop" => service_control(cfg, params, Some("stop"), action),
        "service.restart" => service_control(cfg, params, Some("restart"), action),
        "service.enable" => service_control(cfg, params, Some("enable"), action),
        "service.disable" => service_control(cfg, params, Some("disable"), action),
        "service.logs" => service_control(cfg, params, None, action),
        "sysctl.get" => action_sysctl(cfg, params, false),
        "sysctl.set" => action_sysctl(cfg, params, true),
        "file.read" | "file.list" | "file.write" | "file.delete" => action_file(cfg, params, action),
        "backup.list" | "backup.restore" => action_backup(cfg, params, action),
        "net.info" => Ok(action_net_info(cfg)),
        "user.list" => Ok(action_user_list()),
        "audit.tail" => action_audit_tail(cfg, params),
        _ => Err(AgentError::new("unknown_action", format!("unknown action: {action}"))),
    }
}

// Minimal base64 encoder (standard alphabet with padding).
mod base64_encode {
    pub fn encode(data: &[u8]) -> String {
        const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        let mut out = String::new();
        for chunk in data.chunks(3) {
            let b0 = chunk[0] as u32;
            let b1 = *chunk.get(1).unwrap_or(&0) as u32;
            let b2 = *chunk.get(2).unwrap_or(&0) as u32;
            let n = (b0 << 16) | (b1 << 8) | b2;
            out.push(T[((n >> 18) & 63) as usize] as char);
            out.push(T[((n >> 12) & 63) as usize] as char);
            out.push(if chunk.len() > 1 { T[((n >> 6) & 63) as usize] as char } else { '=' });
            out.push(if chunk.len() > 2 { T[(n & 63) as usize] as char } else { '=' });
        }
        out
    }
}
