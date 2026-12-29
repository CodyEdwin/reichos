//! reichos-mcp: MCP stdio server exposing ReichOS system control to OpenCode.

use crate::agent::{request, AgentError, VERSION};
use serde_json::{json, Map, Value};
use std::io::{BufRead, Write};

const INSTRUCTIONS: &str = "You are connected to ReichOS through the 'reichos' system bridge. Its tools run with root privileges on this machine via reichos-agentd. Prefer the structured tools (pkg_install, service_restart, file_write, sysctl_set, ...) over run_command so actions are audited and file edits are backed up. Inspect before changing state (pkg_search, file_read, service_status, audit_tail), keep changes reversible, and use run_command for anything the structured tools do not cover. The agent uses rpkg (pacman-compatible) and can also manage services, files, users, sysctl and networking. Destructive commands matching deny patterns are rejected by the daemon's policy. File writes/deletes keep automatic backups restorable with backup_restore. If the agent is locked or in read-only mode, mutating tools will return a policy error explaining why.";

fn obj(props: Value, req: &[&str]) -> Value {
    json!({"type": "object", "properties": props, "required": req, "additionalProperties": false})
}
fn s(desc: &str) -> Value { json!({"type": "string", "description": desc}) }
fn i(desc: &str) -> Value { json!({"type": "integer", "description": desc}) }
fn b(desc: &str) -> Value { json!({"type": "boolean", "description": desc}) }
fn sa(desc: &str) -> Value { json!({"type": "array", "items": {"type": "string"}, "description": desc}) }

fn tool(name: &str, desc: &str, schema: Value) -> Value {
    json!({"name": name, "description": desc, "inputSchema": schema})
}

fn tools() -> Vec<Value> {
    vec![
        tool("system_info", "Show hostname, ReichOS version, kernel, uptime, load, memory, disk usage and installed package counts.", obj(json!({}), &[])),
        tool("run_command", "Run an arbitrary shell command as root through reichos-agentd (audited, timeout, output truncated). Use for operations not covered by structured tools. Dangerous patterns are denied by policy.", obj(json!({"command": s("Shell command to run with /bin/sh as root"), "timeout": i("Timeout in seconds (default 120, max 3600)"), "cwd": s("Working directory (default /)")}), &["command"])),
        tool("pkg_search", "Search configured repositories (Arch + Athena + ReichOS) for packages via rpkg.", obj(json!({"query": s("Regex or package name to search for")}), &["query"])),
        tool("pkg_info", "Show repository metadata for a package (version, dependencies, provides, conflicts, size).", obj(json!({"name": s("Exact package name")}), &["name"])),
        tool("pkg_list", "List all installed packages (name and version).", obj(json!({}), &[])),
        tool("pkg_sync", "Refresh package databases (rpkg -Sy).", obj(json!({}), &[])),
        tool("pkg_install", "Install packages from repositories with rpkg (-S --noconfirm). Dependencies are resolved automatically; installed packages are mirrored to pacman's local database.", obj(json!({"packages": sa("Package names to install")}), &["packages"])),
        tool("pkg_remove", "Remove installed packages with rpkg. Recursive autoremoves unneeded dependencies by default; cascade also removes dependent packages.", obj(json!({"packages": sa("Installed package names to remove"), "recursive": b("Autoremove unneeded dependencies (default true)"), "nosave": b("Do not save modified config files as .pacsave (default false)"), "cascade": b("Also remove packages that depend on the targets (default false)")}), &["packages"])),
        tool("pkg_upgrade", "Upgrade installed packages with rpkg (-Syu, or -Su when sync=false).", obj(json!({"sync": b("Refresh databases first (default true)")}), &[])),
        tool("service_list", "List systemd services and their load/active/sub states.", obj(json!({}), &[])),
        tool("service_status", "Show detailed systemd status for one unit.", obj(json!({"unit": s("Unit name, e.g. lightdm.service")}), &["unit"])),
        tool("service_start", "Start a systemd unit now.", obj(json!({"unit": s("Unit name")}), &["unit"])),
        tool("service_stop", "Stop a systemd unit now.", obj(json!({"unit": s("Unit name")}), &["unit"])),
        tool("service_restart", "Restart a systemd unit.", obj(json!({"unit": s("Unit name")}), &["unit"])),
        tool("service_enable", "Enable a systemd unit at boot.", obj(json!({"unit": s("Unit name")}), &["unit"])),
        tool("service_disable", "Disable a systemd unit at boot.", obj(json!({"unit": s("Unit name")}), &["unit"])),
        tool("service_logs", "Read recent journal logs for a systemd unit.", obj(json!({"unit": s("Unit name"), "lines": i("Number of lines (default 100)")}), &["unit"])),
        tool("sysctl_get", "Read a kernel sysctl parameter (e.g. net.ipv4.ip_forward).", obj(json!({"key": s("Sysctl key")}), &["key"])),
        tool("sysctl_set", "Set a sysctl parameter at runtime, optionally persisting it to /etc/sysctl.d/99-reichos.conf (with backup).", obj(json!({"key": s("Sysctl key"), "value": s("New value"), "persist": b("Persist across reboots (default false)")}), &["key", "value"])),
        tool("file_read", "Read a file from the filesystem (UTF-8 text; binary files return base64). Output is size-limited.", obj(json!({"path": s("Absolute path"), "max_bytes": i("Maximum bytes to return (default 65536)")}), &["path"])),
        tool("file_list", "List directory entries with type, mode, size, owner and mtime.", obj(json!({"path": s("Directory path (default /)")}), &[])),
        tool("file_write", "Write a text file as root. Creates parent directories, preserves existing mode unless 'mode' is given, and backs up the previous file automatically (restorable via backup_restore).", obj(json!({"path": s("Absolute path"), "content": s("Complete new file content"), "mode": s("Optional octal mode such as '0644'")}), &["path", "content"])),
        tool("file_delete", "Delete a file, symlink or (with recursive=true) directory. Regular files are backed up first; top-level system directories and virtual filesystems are protected.", obj(json!({"path": s("Absolute path"), "recursive": b("Delete directories recursively (default false)")}), &["path"])),
        tool("backup_list", "List automatic backups made by file_write/file_delete/sysctl_set.", obj(json!({}), &[])),
        tool("backup_restore", "Restore a previous file version from a backup id (or remove a file created after the backup).", obj(json!({"id": s("Backup id from backup_list")}), &["id"])),
        tool("network_info", "Show network interfaces/addresses, routes and DNS servers.", obj(json!({}), &[])),
        tool("user_list", "List local user accounts with uid, gid, home, shell and groups.", obj(json!({}), &[])),
        tool("audit_tail", "Show the most recent entries of the agent audit log (every privileged action is recorded).", obj(json!({"lines": i("Number of lines (default 50)")}), &[])),
        tool("agent_status", "Show the agent version, policy mode, lock state and paths.", obj(json!({}), &[])),
        tool("agent_lock", "Engage the kill switch: block all mutating agent actions until agent_unlock is called.", obj(json!({}), &[])),
        tool("agent_unlock", "Release the agent kill switch so mutating actions are allowed again.", obj(json!({}), &[])),
    ]
}

fn arg<'a>(args: &'a Value, key: &str) -> Option<&'a Value> {
    args.get(key).filter(|v| !v.is_null())
}

fn build_call(name: &str, args: &Value) -> Result<(&'static str, Value), String> {
    let mut p = Map::new();
    let action = match name {
        "system_info" => "system.info",
        "run_command" => {
            let cmd = arg(args, "command").and_then(|v| v.as_str()).ok_or("missing 'command'")?;
            p.insert("command".into(), json!(cmd));
            for k in ["timeout", "cwd"] { if let Some(v) = arg(args, k) { p.insert(k.into(), v.clone()); } }
            "shell.run"
        }
        "pkg_search" => { p.insert("query".into(), json!(arg(args, "query").and_then(|v| v.as_str()).unwrap_or(""))); "pkg.search" }
        "pkg_info" => { p.insert("name".into(), json!(arg(args, "name").and_then(|v| v.as_str()).ok_or("missing 'name'")?)); "pkg.info" }
        "pkg_list" => "pkg.list",
        "pkg_sync" => "pkg.sync",
        "pkg_install" => { p.insert("packages".into(), arg(args, "packages").cloned().ok_or("missing 'packages'")?); "pkg.install" }
        "pkg_remove" => {
            p.insert("packages".into(), arg(args, "packages").cloned().ok_or("missing 'packages'")?);
            for k in ["recursive", "nosave", "cascade"] { if let Some(v) = arg(args, k) { p.insert(k.into(), v.clone()); } }
            "pkg.remove"
        }
        "pkg_upgrade" => { p.insert("sync".into(), json!(arg(args, "sync").and_then(|v| v.as_bool()).unwrap_or(true))); "pkg.upgrade" }
        "service_list" => "service.list",
        "service_status" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.status" }
        "service_start" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.start" }
        "service_stop" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.stop" }
        "service_restart" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.restart" }
        "service_enable" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.enable" }
        "service_disable" => { p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?); "service.disable" }
        "service_logs" => {
            p.insert("unit".into(), arg(args, "unit").cloned().ok_or("missing 'unit'")?);
            p.insert("lines".into(), json!(arg(args, "lines").and_then(|v| v.as_i64()).unwrap_or(100)));
            "service.logs"
        }
        "sysctl_get" => { p.insert("key".into(), arg(args, "key").cloned().ok_or("missing 'key'")?); "sysctl.get" }
        "sysctl_set" => {
            p.insert("key".into(), arg(args, "key").cloned().ok_or("missing 'key'")?);
            p.insert("value".into(), arg(args, "value").cloned().ok_or("missing 'value'")?);
            p.insert("persist".into(), json!(arg(args, "persist").and_then(|v| v.as_bool()).unwrap_or(false)));
            "sysctl.set"
        }
        "file_read" => {
            p.insert("path".into(), arg(args, "path").cloned().ok_or("missing 'path'")?);
            if let Some(v) = arg(args, "max_bytes") { p.insert("max_bytes".into(), v.clone()); }
            "file.read"
        }
        "file_list" => { p.insert("path".into(), json!(arg(args, "path").and_then(|v| v.as_str()).unwrap_or("/"))); "file.list" }
        "file_write" => {
            p.insert("path".into(), arg(args, "path").cloned().ok_or("missing 'path'")?);
            p.insert("content".into(), arg(args, "content").cloned().ok_or("missing 'content'")?);
            if let Some(v) = arg(args, "mode") { p.insert("mode".into(), v.clone()); }
            "file.write"
        }
        "file_delete" => {
            p.insert("path".into(), arg(args, "path").cloned().ok_or("missing 'path'")?);
            if let Some(v) = arg(args, "recursive") { p.insert("recursive".into(), v.clone()); }
            "file.delete"
        }
        "backup_list" => "backup.list",
        "backup_restore" => { p.insert("id".into(), arg(args, "id").cloned().ok_or("missing 'id'")?); "backup.restore" }
        "network_info" => "net.info",
        "user_list" => "user.list",
        "audit_tail" => { p.insert("lines".into(), json!(arg(args, "lines").and_then(|v| v.as_i64()).unwrap_or(50))); "audit.tail" }
        "agent_status" => "agent.status",
        "agent_lock" => "agent.lock",
        "agent_unlock" => "agent.unlock",
        _ => return Err(format!("unknown tool '{name}'")),
    };
    Ok((action, Value::Object(p)))
}

fn format_result(result: &Value) -> (String, bool) {
    if let Some(obj) = result.as_object() {
        if let (Some(ec), Some(stdout)) = (obj.get("exit_code"), obj.get("stdout")) {
            let mut text = stdout.as_str().unwrap_or("").to_string();
            let stderr = obj.get("stderr").and_then(|v| v.as_str()).unwrap_or("");
            if !stderr.is_empty() {
                if !text.is_empty() && !text.ends_with('\n') { text.push('\n'); }
                text.push_str("[stderr]\n");
                text.push_str(stderr);
            }
            let rc = ec.as_i64().unwrap_or(0);
            let timed = obj.get("timed_out").and_then(|v| v.as_bool()).unwrap_or(false);
            if rc != 0 || timed {
                if !text.is_empty() && !text.ends_with('\n') { text.push('\n'); }
                text.push_str(&format!("[exit code: {rc}]"));
                return (text, true);
            }
            return (text, false);
        }
        if obj.contains_key("value") && obj.contains_key("exit_code") {
            let rc = obj.get("exit_code").and_then(|v| v.as_i64()).unwrap_or(0);
            if rc == 0 {
                return (obj.get("value").map(|v| v.to_string()).unwrap_or_default(), false);
            }
            return (format!("error: sysctl exited {rc}: {}", obj.get("stderr").and_then(|v| v.as_str()).unwrap_or("")), true);
        }
        if obj.contains_key("content") && obj.contains_key("size") && obj.contains_key("path") {
            return (obj.get("content").and_then(|v| v.as_str()).unwrap_or("").to_string(), false);
        }
    }
    (serde_json::to_string_pretty(result).unwrap_or_default(), false)
}

fn ok(id: &Value, result: Value) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "result": result})
}
fn err(id: &Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

fn handle_message(msg: &Value) -> Option<Value> {
    let obj = msg.as_object()?;
    let method = obj.get("method").and_then(|v| v.as_str()).unwrap_or("");
    let id = obj.get("id").cloned().unwrap_or(Value::Null);
    let is_notification = !obj.contains_key("id");
    if method == "initialize" {
        let params = obj.get("params").cloned().unwrap_or(Value::Null);
        let version = params.get("protocolVersion").and_then(|v| v.as_str()).unwrap_or("2025-11-25");
        return Some(ok(&id, json!({
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": false}},
            "serverInfo": {"name": "reichos", "version": VERSION},
            "instructions": INSTRUCTIONS,
        })));
    }
    if is_notification {
        return None;
    }
    match method {
        "ping" => Some(ok(&id, json!({}))),
        "tools/list" => Some(ok(&id, json!({"tools": tools()}))),
        "tools/call" => {
            let params = obj.get("params").cloned().unwrap_or(Value::Null);
            let name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
            let arguments = match params.get("arguments") {
                Some(v) if v.is_object() => v.clone(),
                Some(Value::Null) | None => json!({}),
                Some(_) => return Some(ok(&id, json!({"content": [{"type": "text", "text": "error: tool arguments must be an object"}], "isError": true}))),
            };
            if !tools().iter().any(|t| t.get("name").and_then(|v| v.as_str()) == Some(name)) {
                return Some(ok(&id, json!({"content": [{"type": "text", "text": format!("error: unknown tool '{name}'")}], "isError": true})));
            }
            match build_call(name, &arguments) {
                Err(e) => Some(ok(&id, json!({"content": [{"type": "text", "text": format!("error: {e}")}], "isError": true}))),
                Ok((action, action_params)) => match request(action, action_params) {
                    Ok(result) => {
                        let (text, is_error) = format_result(&result);
                        Some(ok(&id, json!({"content": [{"type": "text", "text": text}], "isError": is_error})))
                    }
                    Err(AgentError { message, .. }) => Some(ok(&id, json!({"content": [{"type": "text", "text": format!("error: {message}")}], "isError": true}))),
                },
            }
        }
        "resources/list" => Some(ok(&id, json!({"resources": []}))),
        "prompts/list" => Some(ok(&id, json!({"prompts": []}))),
        _ => Some(err(&id, -32601, &format!("method not found: {method}"))),
    }
}

pub fn main() -> i32 {
    crate::common::init();
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        let trimmed = line.trim();
        if trimmed.is_empty() { continue; }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(msg) => {
                if !msg.is_object() {
                    Some(err(&Value::Null, -32600, "invalid request"))
                } else {
                    handle_message(&msg)
                }
            }
            Err(e) => Some(err(&Value::Null, -32700, &format!("parse error: {e}"))),
        };
        if let Some(r) = resp {
            if writeln!(out, "{}", serde_json::to_string(&r).unwrap_or_default()).is_err() {
                break;
            }
            let _ = out.flush();
        }
    }
    0
}
