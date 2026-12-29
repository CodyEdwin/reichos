//! reichosctl: command line client for reichos-agentd.

use crate::agent::{default_socket, request_at, AgentError, VERSION};
use serde_json::{json, Value};

fn exit_usage(msg: &str) -> i32 {
    eprintln!("error: {msg}");
    1
}

fn print_result(result: &Value, as_json: bool) -> i32 {
    if as_json {
        println!("{}", serde_json::to_string_pretty(result).unwrap_or_else(|_| "null".into()));
        return 0;
    }
    if let Some(obj) = result.as_object() {
        if let (Some(ec), Some(stdout)) = (obj.get("exit_code"), obj.get("stdout")) {
            let ec = ec.as_i64().unwrap_or(0);
            let out = stdout.as_str().unwrap_or("");
            if !out.is_empty() {
                if out.ends_with('\n') { print!("{out}"); } else { println!("{out}"); }
            }
            let err = obj.get("stderr").and_then(|v| v.as_str()).unwrap_or("");
            if !err.is_empty() {
                if err.ends_with('\n') { eprint!("{err}"); } else { eprintln!("{err}"); }
            }
            if obj.get("timed_out").and_then(|v| v.as_bool()).unwrap_or(false) {
                eprintln!("error: command timed out");
                return 124;
            }
            return ec.clamp(0, 255) as i32;
        }
        if obj.contains_key("value") {
            let v = obj.get("value").unwrap();
            if let Some(s) = v.as_str() { println!("{s}"); } else { println!("{v}"); }
            return 0;
        }
        if obj.contains_key("content") && obj.contains_key("size") && obj.contains_key("path") {
            print!("{}", obj.get("content").and_then(|v| v.as_str()).unwrap_or(""));
            return 0;
        }
        if let (Some(lines), Some(_path)) = (obj.get("lines").and_then(|v| v.as_array()), obj.get("path")) {
            for item in lines {
                if item.get("raw").is_some() {
                    println!("{}", item.get("raw").and_then(|v| v.as_str()).unwrap_or(""));
                } else {
                    println!("{}", serde_json::to_string(item).unwrap_or_default());
                }
            }
            return 0;
        }
        if let Some(backups) = obj.get("backups").and_then(|v| v.as_array()) {
            for b in backups {
                println!("{}  {:<12}  {}", b.get("id").and_then(|v| v.as_str()).unwrap_or(""),
                    b.get("action").and_then(|v| v.as_str()).unwrap_or(""),
                    b.get("path").and_then(|v| v.as_str()).unwrap_or(""));
            }
            return 0;
        }
        if let Some(users) = obj.get("users").and_then(|v| v.as_array()) {
            for u in users {
                println!("{:<20} uid={:<6} gid={:<6} {:<20} {}", u.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                    u.get("uid").and_then(|v| v.as_u64()).unwrap_or(0),
                    u.get("gid").and_then(|v| v.as_u64()).unwrap_or(0),
                    u.get("home").and_then(|v| v.as_str()).unwrap_or(""),
                    u.get("shell").and_then(|v| v.as_str()).unwrap_or(""));
            }
            return 0;
        }
        if let (Some(entries), Some(_count)) = (obj.get("entries").and_then(|v| v.as_array()), obj.get("count")) {
            for e in entries {
                let typ = e.get("type").and_then(|v| v.as_str()).unwrap_or("");
                let suffix = if typ == "symlink" {
                    format!(" -> {}", e.get("target").and_then(|v| v.as_str()).unwrap_or(""))
                } else { String::new() };
                println!("{:<7} {:>6} {:>10} {}{}", typ,
                    e.get("mode").and_then(|v| v.as_str()).unwrap_or(""),
                    e.get("size").and_then(|v| v.as_u64()).unwrap_or(0),
                    e.get("name").and_then(|v| v.as_str()).unwrap_or(""), suffix);
            }
            return 0;
        }
    }
    println!("{}", serde_json::to_string_pretty(result).unwrap_or_else(|_| "null".into()));
    0
}

fn need_value(args: &[String], i: &mut usize, flag: &str) -> Result<String, String> {
    *i += 1;
    if *i >= args.len() { return Err(format!("missing value for {flag}")); }
    Ok(args[*i].clone())
}

pub fn main() -> i32 {
    crate::common::init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut socket: Option<String> = None;
    let mut as_json = false;
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--socket" => match need_value(&args, &mut i, "--socket") { Ok(v) => socket = Some(v), Err(e) => return exit_usage(&e) },
            "--json" => as_json = true,
            "--version" => { println!("reichosctl {VERSION}"); return 0; }
            "--help" | "-h" => { println!("usage: reichosctl [--socket PATH] [--json] <command> [args]\ncommands: ping status info lock unlock sh pkg service sysctl file net user backup audit"); return 0; }
            a if a.starts_with("--socket=") => socket = Some(a["--socket=".len()..].to_string()),
            _ => break,
        }
        i += 1;
    }
    if i >= args.len() {
        return exit_usage("no command specified");
    }
    let cmd = args[i].clone();
    let rest = &args[i + 1..];
    let built: Result<(&str, Value), String> = build_request(&cmd, rest);
    let (action, params) = match built {
        Ok(v) => v,
        Err(e) => return exit_usage(&e),
    };
    let sock = socket.unwrap_or_else(default_socket);
    match request_at(&sock, action, params) {
        Ok(result) => print_result(&result, as_json),
        Err(AgentError { message, .. }) => { eprintln!("error: {message}"); 1 }
    }
}

fn positional_and_flags(args: &[String]) -> (Vec<String>, Vec<String>) {
    let mut pos = Vec::new();
    let mut flags = Vec::new();
    let mut after_dd = false;
    for a in args {
        if !after_dd && a == "--" { after_dd = true; continue; }
        if !after_dd && a.starts_with('-') && a.len() > 1 { flags.push(a.clone()); } else { pos.push(a.clone()); }
    }
    (pos, flags)
}

fn build_request(cmd: &str, rest: &[String]) -> Result<(&'static str, Value), String> {
    match cmd {
        "ping" => Ok(("ping", json!({}))),
        "status" => Ok(("agent.status", json!({}))),
        "lock" => Ok(("agent.lock", json!({}))),
        "unlock" => Ok(("agent.unlock", json!({}))),
        "info" => Ok(("system.info", json!({}))),
        "net" => Ok(("net.info", json!({}))),
        "user" => Ok(("user.list", json!({}))),
        "sh" => {
            let mut parts: Vec<String> = rest.to_vec();
            if parts.first().map(|s| s == "--").unwrap_or(false) { parts.remove(0); }
            let command = parts.join(" ").trim().to_string();
            if command.is_empty() { return Err("no command given (usage: reichosctl sh -- <command>)".into()); }
            Ok(("shell.run", json!({"command": command})))
        }
        "pkg" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            let r = &rest[rest.len().min(1)..];
            match sub {
                "search" => Ok(("pkg.search", json!({"query": r.join(" ")}))),
                "info" => {
                    let name = r.first().ok_or("pkg info requires a package name")?;
                    Ok(("pkg.info", json!({"name": name})))
                }
                "list" => Ok(("pkg.list", json!({}))),
                "sync" => Ok(("pkg.sync", json!({}))),
                "install" => {
                    if r.is_empty() { return Err("pkg install requires at least one package".into()); }
                    Ok(("pkg.install", json!({"packages": r})))
                }
                "remove" => {
                    let mut pkgs = Vec::new();
                    let mut recursive = true;
                    let mut nosave = false;
                    let mut cascade = false;
                    for a in r {
                        match a.as_str() {
                            "--keep-deps" => recursive = false,
                            "--nosave" => nosave = true,
                            "--cascade" => cascade = true,
                            other => pkgs.push(other.to_string()),
                        }
                    }
                    if pkgs.is_empty() { return Err("pkg remove requires at least one package".into()); }
                    Ok(("pkg.remove", json!({"packages": pkgs, "recursive": recursive, "nosave": nosave, "cascade": cascade})))
                }
                "upgrade" => {
                    let sync = !r.iter().any(|a| a == "--no-sync");
                    Ok(("pkg.upgrade", json!({"sync": sync})))
                }
                _ => Err(format!("unknown pkg subcommand {sub}")),
            }
        }
        "service" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            let r = &rest[rest.len().min(1)..];
            match sub {
                "list" => Ok(("service.list", json!({}))),
                "status" | "start" | "stop" | "restart" | "enable" | "disable" => {
                    let unit = r.first().ok_or("service command requires a unit")?;
                    Ok((match sub {
                        "status" => "service.status", "start" => "service.start", "stop" => "service.stop",
                        "restart" => "service.restart", "enable" => "service.enable", _ => "service.disable",
                    }, json!({"unit": unit})))
                }
                "logs" => {
                    let unit = r.first().ok_or("service logs requires a unit")?;
                    let mut lines = 100i64;
                    let mut k = 1;
                    while k < r.len() {
                        if r[k] == "-n" || r[k] == "--lines" {
                            k += 1;
                            if k < r.len() { lines = r[k].parse().unwrap_or(100); }
                        } else if let Some(v) = r[k].strip_prefix("--lines=") {
                            lines = v.parse().unwrap_or(100);
                        }
                        k += 1;
                    }
                    Ok(("service.logs", json!({"unit": unit, "lines": lines})))
                }
                _ => Err(format!("unknown service subcommand {sub}")),
            }
        }
        "sysctl" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            let r = &rest[rest.len().min(1)..];
            match sub {
                "get" => {
                    let key = r.first().ok_or("sysctl get requires a key")?;
                    Ok(("sysctl.get", json!({"key": key})))
                }
                "set" => {
                    if r.len() < 2 { return Err("sysctl set requires key and value".into()); }
                    let persist = r.iter().any(|a| a == "--persist");
                    Ok(("sysctl.set", json!({"key": r[0], "value": r[1], "persist": persist})))
                }
                _ => Err(format!("unknown sysctl subcommand {sub}")),
            }
        }
        "file" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            let r = &rest[rest.len().min(1)..];
            match sub {
                "read" => {
                    let mut path = String::new();
                    let mut max_bytes = 65536i64;
                    let mut k = 0;
                    while k < r.len() {
                        if r[k] == "--max-bytes" {
                            k += 1;
                            if k < r.len() { max_bytes = r[k].parse().unwrap_or(65536); }
                        } else if path.is_empty() { path = r[k].clone(); }
                        k += 1;
                    }
                    if path.is_empty() { return Err("file read requires a path".into()); }
                    Ok(("file.read", json!({"path": path, "max_bytes": max_bytes})))
                }
                "write" => {
                    let path = r.first().cloned().ok_or("file write requires a path")?;
                    let mut content: Option<String> = None;
                    let mut from_file: Option<String> = None;
                    let mut mode: Option<String> = None;
                    let mut backup = true;
                    let mut k = 1;
                    while k < r.len() {
                        match r[k].as_str() {
                            "-c" | "--content" => { k += 1; if k < r.len() { content = Some(r[k].clone()); } }
                            "--from-file" => { k += 1; if k < r.len() { from_file = Some(r[k].clone()); } }
                            "--mode" => { k += 1; if k < r.len() { mode = Some(r[k].clone()); } }
                            "--no-backup" => backup = false,
                            other => {
                                if let Some(v) = other.strip_prefix("--content=") { content = Some(v.to_string()); }
                                else if let Some(v) = other.strip_prefix("--mode=") { mode = Some(v.to_string()); }
                                else if let Some(v) = other.strip_prefix("--from-file=") { from_file = Some(v.to_string()); }
                            }
                        }
                        k += 1;
                    }
                    if content.is_none() && from_file.is_none() { return Err("file write requires -c CONTENT or --from-file FILE".into()); }
                    if let Some(f) = from_file {
                        content = Some(std::fs::read_to_string(&f).map_err(|e| format!("cannot read {f}: {e}"))?);
                    }
                    let mut p = serde_json::Map::new();
                    p.insert("path".into(), json!(path));
                    p.insert("content".into(), json!(content.unwrap_or_default()));
                    p.insert("backup".into(), json!(backup));
                    if let Some(m) = mode { p.insert("mode".into(), json!(m)); }
                    Ok(("file.write", Value::Object(p)))
                }
                "list" => {
                    let path = r.first().cloned().unwrap_or_else(|| "/".into());
                    Ok(("file.list", json!({"path": path})))
                }
                "delete" => {
                    let path = r.first().cloned().ok_or("file delete requires a path")?;
                    let recursive = r.iter().any(|a| a == "--recursive" || a == "-r");
                    let backup = !r.iter().any(|a| a == "--no-backup");
                    Ok(("file.delete", json!({"path": path, "recursive": recursive, "backup": backup})))
                }
                _ => Err(format!("unknown file subcommand {sub}")),
            }
        }
        "backup" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            match sub {
                "list" => Ok(("backup.list", json!({}))),
                "restore" => {
                    let id = rest.get(1).ok_or("backup restore requires an id")?;
                    Ok(("backup.restore", json!({"id": id})))
                }
                _ => Err(format!("unknown backup subcommand {sub}")),
            }
        }
        "audit" => {
            let mut lines = 50i64;
            let mut k = 0;
            while k < rest.len() {
                if rest[k] == "-n" || rest[k] == "--lines" {
                    k += 1;
                    if k < rest.len() { lines = rest[k].parse().unwrap_or(50); }
                } else if let Some(v) = rest[k].strip_prefix("--lines=") {
                    lines = v.parse().unwrap_or(50);
                }
                k += 1;
            }
            Ok(("audit.tail", json!({"lines": lines})))
        }
        _ => Err(format!("unsupported command {cmd}")),
    }
}

#[allow(dead_code)]
fn _keep(_: (Vec<String>, Vec<String>)) {}
