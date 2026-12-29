//! reichos-agentd: privileged system-control daemon for ReichOS.

use crate::agent::actions::{check_policy, execute_action};
use crate::agent::{authenticate, group_entries, known_action, AgentConfig, VERSION};
use serde_json::{json, Map, Value};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

fn now_epoch() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn now_iso() -> String {
    unsafe {
        let t = now_epoch() as libc::time_t;
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut tm);
        let fmt = b"%Y-%m-%dT%H:%M:%S%z\0";
        let mut buf = [0i8; 64];
        libc::strftime(buf.as_mut_ptr(), buf.len(), fmt.as_ptr() as *const libc::c_char, &tm);
        std::ffi::CStr::from_ptr(buf.as_ptr()).to_string_lossy().to_string()
    }
}

fn summarize_params(params: &Map<String, Value>, limit: usize) -> Value {
    let mut summary = Map::new();
    for (k, v) in params {
        let nv = match v {
            Value::String(s) if k == "content" => json!(format!("<{} chars>", s.chars().count())),
            Value::String(s) if s.chars().count() > 500 => json!(format!("{}...<truncated>", s.chars().take(500).collect::<String>())),
            other => other.clone(),
        };
        summary.insert(k.clone(), nv);
    }
    let encoded = serde_json::to_string(&summary).unwrap_or_default();
    if encoded.chars().count() > limit {
        return json!({"_truncated": encoded.chars().take(limit).collect::<String>()});
    }
    Value::Object(summary)
}

pub struct AgentDaemon {
    pub cfg: AgentConfig,
    pub socket_path: PathBuf,
}

impl AgentDaemon {
    pub fn new(cfg: AgentConfig) -> Self {
        let socket_path = PathBuf::from(&cfg.socket);
        AgentDaemon { cfg, socket_path }
    }

    fn audit(&self, peer: (i32, u32), req_id: &Value, action: &str, params: &Map<String, Value>, ok: bool, duration_ms: f64, error: Option<&str>) {
        let mut entry = Map::new();
        entry.insert("ts".into(), json!(now_iso()));
        entry.insert("epoch".into(), json!(now_epoch()));
        entry.insert("pid".into(), json!(std::process::id()));
        entry.insert("peer_pid".into(), json!(peer.0));
        entry.insert("peer_uid".into(), json!(peer.1));
        entry.insert("id".into(), req_id.clone());
        entry.insert("action".into(), json!(action));
        entry.insert("params".into(), summarize_params(params, self.cfg.max_audit_param_chars));
        entry.insert("ok".into(), json!(ok));
        entry.insert("duration_ms".into(), json!((duration_ms * 100.0).round() / 100.0));
        if let Some(e) = error {
            entry.insert("error".into(), json!(e));
        }
        let path = PathBuf::from(&self.cfg.audit_log);
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        match fs::OpenOptions::new().create(true).append(true).open(&path) {
            Ok(mut f) => {
                let line = serde_json::to_string(&Value::Object(entry)).unwrap_or_default();
                let _ = writeln!(f, "{line}");
            }
            Err(e) => eprintln!("reichos-agentd: cannot write audit log: {e}"),
        }
    }

    pub fn execute(&self, request: &Value, peer: (i32, u32)) -> Value {
        let started = Instant::now();
        let req_id = request.get("id").cloned().unwrap_or(Value::Null);
        let action_val = request.get("action").cloned().unwrap_or(Value::Null);
        let action = action_val.as_str().unwrap_or("").to_string();
        let empty = Map::new();
        let params = request.get("params").and_then(|v| v.as_object());

        let fail = |code: &str, message: &str, req_id: &Value| -> Value {
            json!({"id": req_id, "ok": false, "error": {"code": code, "message": message}})
        };

        if !request.is_object() {
            self.audit(peer, &req_id, "", &empty, false, started.elapsed().as_secs_f64() * 1000.0, Some("bad_request"));
            return fail("bad_request", "request must be a JSON object", &req_id);
        }
        if !known_action(&action) {
            let p = params.cloned().unwrap_or_default();
            self.audit(peer, &req_id, &action, &p, false, started.elapsed().as_secs_f64() * 1000.0, Some("unknown_action"));
            return fail("unknown_action", &format!("unknown action: {action}"), &req_id);
        }
        let Some(params_obj) = params else {
            self.audit(peer, &req_id, &action, &empty, false, started.elapsed().as_secs_f64() * 1000.0, Some("bad_request"));
            return fail("bad_request", "'params' must be an object", &req_id);
        };

        let (allowed, _reason) = authenticate(&self.cfg, peer.1);
        if !allowed {
            self.audit(peer, &req_id, &action, params_obj, false, started.elapsed().as_secs_f64() * 1000.0, Some("unauthenticated"));
            return fail("unauthenticated", &format!("peer uid {} is not allowed to use the ReichOS agent", peer.1), &req_id);
        }

        let result: Result<Value, (String, String)> = check_policy(&self.cfg, &action, params_obj)
            .map_err(|e| (e.code, e.message))
            .and_then(|_| execute_action(&self.cfg, &action, params_obj).map_err(|e| (e.code, e.message)));

        let duration = started.elapsed().as_secs_f64() * 1000.0;
        match result {
            Ok(val) => {
                self.audit(peer, &req_id, &action, params_obj, true, duration, None);
                json!({"id": req_id, "ok": true, "result": val})
            }
            Err((code, message)) => {
                self.audit(peer, &req_id, &action, params_obj, false, duration, Some(&code));
                self.respond_err(&req_id, &code, &message)
            }
        }
    }

    fn respond_err(&self, req_id: &Value, code: &str, message: &str) -> Value {
        json!({"id": req_id, "ok": false, "error": {"code": code, "message": message}})
    }

    fn handle_connection(&self, stream: UnixStream) {
        let peer = {
            use std::os::unix::io::AsRawFd;
            let fd = stream.as_raw_fd();
            let mut cred: libc::ucred = unsafe { std::mem::zeroed() };
            let mut len = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
            let rc = unsafe {
                libc::getsockopt(
                    fd,
                    libc::SOL_SOCKET,
                    libc::SO_PEERCRED,
                    &mut cred as *mut _ as *mut libc::c_void,
                    &mut len,
                )
            };
            if rc == 0 { (cred.pid, cred.uid) } else { (0, u32::MAX) }
        };
        let mut writer = match stream.try_clone() { Ok(w) => w, Err(_) => return };
        let mut reader = BufReader::new(stream);
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let reply = match serde_json::from_str::<Value>(line.trim()) {
            Ok(req) => self.execute(&req, peer),
            Err(e) => json!({"id": null, "ok": false, "error": {"code": "bad_request", "message": format!("invalid JSON request: {e}")}}),
        };
        if let Ok(s) = serde_json::to_string(&reply) {
            let _ = writer.write_all(s.as_bytes());
            let _ = writer.write_all(b"\n");
        }
    }

    pub fn setup_socket(&self) -> Result<(), String> {
        if let Some(parent) = self.socket_path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        if self.socket_path.exists() {
            match UnixStream::connect(&self.socket_path) {
                Ok(_) => return Err(format!("another agent is already listening on {}", self.socket_path.display())),
                Err(_) => { let _ = fs::remove_file(&self.socket_path); }
            }
        }
        let listener = UnixListener::bind(&self.socket_path).map_err(|e| format!("cannot bind {}: {e}", self.socket_path.display()))?;
        let mode = u32::from_str_radix(self.cfg.socket_mode.trim(), 8).unwrap_or(0o660);
        let _ = fs::set_permissions(&self.socket_path, fs::Permissions::from_mode(mode));
        if !self.cfg.socket_group.is_empty() {
            if let Some(g) = group_entries().iter().find(|g| g.name == self.cfg.socket_group) {
                let spec = format!("root:{}", g.gid);
                let _ = std::process::Command::new("chown").arg(&spec).arg(&self.socket_path).status();
            }
        }
        eprintln!("reichos-agentd {VERSION} listening on {} (mode={}, euid={})", self.socket_path.display(), self.cfg.mode, unsafe { libc::geteuid() });
        let daemon = Arc::new(AgentDaemon { cfg: self.cfg.clone(), socket_path: self.socket_path.clone() });
        for incoming in listener.incoming() {
            match incoming {
                Ok(stream) => {
                    let d = daemon.clone();
                    std::thread::spawn(move || { d.handle_connection(stream); });
                }
                Err(_) => continue,
            }
        }
        Ok(())
    }
}

pub fn main() -> i32 {
    crate::common::init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut config_path: Option<String> = None;
    let mut socket_override: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--config" => { i += 1; if i < args.len() { config_path = Some(args[i].clone()); } }
            "--socket" => { i += 1; if i < args.len() { socket_override = Some(args[i].clone()); } }
            "--foreground" => {}
            "--version" => { println!("reichos-agentd {VERSION}"); return 0; }
            "--help" | "-h" => { println!("usage: reichos-agentd [--config FILE] [--socket PATH] [--foreground]"); return 0; }
            other => { eprintln!("error: unknown argument {other}"); return 2; }
        }
        i += 1;
    }
    let mut cfg = match AgentConfig::load(config_path.as_deref()) {
        Ok(c) => c,
        Err(e) => { eprintln!("error: {e}"); return 1; }
    };
    if let Some(s) = socket_override { cfg.socket = s; }
    let daemon = AgentDaemon::new(cfg);
    if let Err(e) = daemon.setup_socket() {
        eprintln!("error: {e}");
        return 1;
    }
    0
}
