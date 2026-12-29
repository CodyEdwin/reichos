//! Configuration handling for rpkg (pacman.conf-style INI).

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};

pub const DEFAULT_CONFIG: &str = "/etc/rpkg/rpkg.conf";

#[derive(Debug, Clone)]
pub struct RepoConfig {
    pub name: String,
    pub servers: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct Config {
    pub config_path: PathBuf,
    pub root: PathBuf,
    pub dbpath: PathBuf,
    pub cachedir: PathBuf,
    pub logfile: PathBuf,
    pub pacman_local: Option<PathBuf>,
    pub arch: String,
    pub repos: Vec<RepoConfig>,
    pub options: HashMap<String, String>,
}

impl Config {
    pub fn sync_dir(&self) -> PathBuf {
        self.dbpath.join("sync")
    }
    pub fn local_dir(&self) -> PathBuf {
        self.dbpath.join("local")
    }
}

fn read_lines(path: &Path) -> Result<Vec<String>, String> {
    let data = fs::read_to_string(path).map_err(|e| format!("cannot read config {}: {e}", path.display()))?;
    Ok(data.lines().map(|s| s.to_string()).collect())
}

fn parse_servers(path: &Path, lines: &[String], seen: &mut Vec<PathBuf>) -> Vec<String> {
    let mut servers = Vec::new();
    for raw in lines {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') || !line.contains('=') {
            continue;
        }
        let (k, v) = line.split_once('=').unwrap();
        let key = k.trim().to_ascii_lowercase();
        let value = v.trim();
        if value.is_empty() {
            continue;
        }
        if key == "server" {
            servers.push(value.to_string());
        } else if key == "include" {
            let inc = PathBuf::from(value);
            let candidates = if inc.is_absolute() {
                vec![inc.clone()]
            } else {
                vec![path.parent().unwrap_or(Path::new(".")).join(&inc), inc.clone()]
            };
            for cand in candidates {
                if cand.is_file() && !seen.contains(&cand) {
                    seen.push(cand.clone());
                    if let Ok(ls) = read_lines(&cand) {
                        servers.extend(parse_servers(&cand, &ls, seen));
                    }
                    break;
                }
            }
        }
    }
    servers
}

pub fn substitute_server(server: &str, repo: &str, arch: &str) -> String {
    server.replace("$repo", repo).replace("$arch", arch)
}

fn host_arch() -> String {
    env::consts::ARCH.to_string()
}

pub fn load_config(config_path: Option<&str>, root_override: Option<&str>) -> Result<Config, String> {
    let cpath = config_path
        .map(|s| s.to_string())
        .or_else(|| env::var("RPKG_CONFIG").ok())
        .unwrap_or_else(|| DEFAULT_CONFIG.to_string());
    let path = PathBuf::from(&cpath);
    let lines = read_lines(&path)?;
    let mut options: HashMap<String, String> = HashMap::new();
    let mut repos: Vec<RepoConfig> = Vec::new();
    let mut in_options = false;
    let mut current: Option<usize> = None;

    for raw in &lines {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            let name = line[1..line.len() - 1].trim().to_string();
            if name == "options" {
                in_options = true;
                current = None;
            } else {
                in_options = false;
                repos.push(RepoConfig { name, servers: vec![] });
                current = Some(repos.len() - 1);
            }
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        let key = k.trim().to_ascii_lowercase();
        let value = v.trim().to_string();
        if in_options {
            options.insert(key, value);
        } else if let Some(idx) = current {
            if key == "server" && !value.is_empty() {
                repos[idx].servers.push(value);
            } else if key == "include" && !value.is_empty() {
                let inc = PathBuf::from(&value);
                let mut candidates: Vec<PathBuf> = Vec::new();
                if let Some(ro) = root_override {
                    let root = PathBuf::from(ro);
                    if root != Path::new("/") && inc.is_absolute() {
                        let rel = inc.strip_prefix("/").unwrap_or(&inc);
                        candidates.push(root.join(rel));
                    }
                }
                if inc.is_absolute() {
                    candidates.push(inc.clone());
                } else {
                    candidates.push(path.parent().unwrap_or(Path::new(".")).join(&inc));
                    candidates.push(inc.clone());
                }
                for cand in candidates {
                    if cand.is_file() {
                        if let Ok(ls) = read_lines(&cand) {
                            let mut seen = vec![cand.clone()];
                            let servers = parse_servers(&cand, &ls, &mut seen);
                            repos[idx].servers.extend(servers);
                        }
                        break;
                    }
                }
            }
        }
    }

    let root_raw = root_override
        .map(|s| s.to_string())
        .or_else(|| options.get("rootdir").cloned())
        .unwrap_or_else(|| "/".to_string());
    let root_abs = if root_raw.starts_with('/') {
        PathBuf::from(&root_raw)
    } else {
        env::current_dir().unwrap_or_else(|_| PathBuf::from("/")).join(&root_raw)
    };
    let root = fs::canonicalize(&root_abs).unwrap_or(root_abs);

    let opt_path = |name: &str, default: &str| -> PathBuf {
        let value = options.get(name).cloned().unwrap_or_else(|| default.to_string());
        let p = if value.starts_with('/') { PathBuf::from(&value) } else { PathBuf::from("/").join(&value) };
        if root != Path::new("/") {
            let rel = p.strip_prefix("/").unwrap_or(&p);
            root.join(rel)
        } else {
            p
        }
    };

    let mut arch = String::new();
    if let Ok(v) = env::var("RPKG_ARCH") {
        arch = v;
    }
    if arch.is_empty() {
        arch = options.get("architecture").cloned().unwrap_or_else(host_arch);
    }
    if arch.is_empty() || arch == "auto" {
        arch = host_arch();
    }

    let pacman_raw = options.get("pacmandb").cloned().unwrap_or_else(|| "/var/lib/pacman/local".to_string());
    let pl = pacman_raw.to_ascii_lowercase();
    let pacman_local = if matches!(pl.as_str(), "" | "none" | "no" | "off" | "false" | "disabled") {
        None
    } else {
        let p = if pacman_raw.starts_with('/') { PathBuf::from(&pacman_raw) } else { PathBuf::from("/").join(&pacman_raw) };
        if root != Path::new("/") && !pacman_raw.starts_with(&root.to_string_lossy().to_string()) {
            Some(root.join(p.strip_prefix("/").unwrap_or(&p)))
        } else {
            Some(p)
        }
    };

    let dbpath = opt_path("dbpath", "/var/lib/rpkg");
    let cachedir = opt_path("cachedir", "/var/cache/rpkg/pkg");
    let logfile = opt_path("logfile", "/var/log/rpkg.log");
    Ok(Config {
        config_path: path,
        root,
        dbpath,
        cachedir,
        logfile,
        pacman_local,
        arch,
        repos,
        options,
    })
}
