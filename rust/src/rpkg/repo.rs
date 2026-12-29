//! Repository synchronisation, parsing and repo-add/repo-remove for rpkg.

use crate::rpkg::config::{substitute_server, Config, RepoConfig};
use crate::rpkg::model::{
    meta_to_repo_desc, read_package_meta, repo_desc_to_meta, run_capture, PkgMeta,
};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

fn unique_tmp(prefix: &str) -> PathBuf {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    std::env::temp_dir().join(format!("{prefix}-{}-{nanos}", std::process::id()))
}

pub fn fetch_to_file(url: &str, dest: &Path) -> Result<(), String> {
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let tmp = dest.with_file_name(format!(".rpkg-dl-{}", dest.file_name().unwrap_or_default().to_string_lossy()));
    let tmp_s = tmp.to_string_lossy().to_string();
    let dest_s = dest.to_string_lossy().to_string();
    let res: Result<(), String> = if url.starts_with("http://") || url.starts_with("https://") {
        let (rc, _, err) = run_capture(
            "curl",
            &["-fsSL", "--retry", "3", "--connect-timeout", "20", "--max-time", "240", "-A", "rpkg/0.1 (ReichOS)", "-o", &tmp_s, url],
            None,
        )?;
        if rc == 0 { Ok(()) } else { Err(format!("download failed ({rc}): {}", err.trim())) }
    } else {
        let local = url.strip_prefix("file://").unwrap_or(url);
        fs::copy(local, &tmp).map(|_| ()).map_err(|e| format!("cannot copy {local}: {e}"))
    };
    if let Err(e) = res {
        let _ = fs::remove_file(&tmp);
        return Err(e);
    }
    fs::rename(&tmp, &dest_s).map_err(|e| { let _ = fs::remove_file(&tmp); format!("cannot write {dest_s}: {e}") })
}

pub fn parse_db_file(path: &Path, repo: &str) -> Result<Vec<PkgMeta>, String> {
    if !path.is_file() {
        return Err(format!("cannot read repository database {}: file not found", path.display()));
    }
    let tmp = unique_tmp("rpkg-db");
    fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
    let p = path.to_string_lossy().to_string();
    let t = tmp.to_string_lossy().to_string();
    let (rc, _, err) = run_capture("tar", &["-xzf", &p, "-C", &t], None)?;
    if rc != 0 {
        let _ = fs::remove_dir_all(&tmp);
        return Err(format!("cannot read repository database {}: {}", path.display(), err.trim()));
    }
    let mut pkgs: BTreeMap<String, PkgMeta> = BTreeMap::new();
    if let Ok(rd) = fs::read_dir(&tmp) {
        for entry in rd.flatten() {
            let desc = entry.path().join("desc");
            if desc.is_file() {
                if let Ok(text) = fs::read_to_string(&desc) {
                    let meta = repo_desc_to_meta(&text, repo);
                    if !meta.name.is_empty() {
                        pkgs.insert(meta.name.clone(), meta);
                    }
                }
            }
        }
    }
    let _ = fs::remove_dir_all(&tmp);
    Ok(pkgs.into_values().collect())
}

pub fn sync_repo(cfg: &Config, repo: &RepoConfig, quiet: bool) -> Result<usize, String> {
    if repo.servers.is_empty() {
        return Err(format!("repository '{}' has no Server configured", repo.name));
    }
    let sync = cfg.sync_dir();
    fs::create_dir_all(&sync).map_err(|e| e.to_string())?;
    let dest = sync.join(format!("{}.db", repo.name));
    let mut last_error = String::new();
    for server in &repo.servers {
        let base = substitute_server(server, &repo.name, &cfg.arch);
        let base = base.trim_end_matches('/');
        for candidate in [format!("{base}/{}.db", repo.name), format!("{base}/{}.db.tar.gz", repo.name)] {
            match fetch_to_file(&candidate, &dest).and_then(|_| parse_db_file(&dest, &repo.name)) {
                Ok(pkgs) => {
                    if !quiet {
                        println!(" {} {}", repo.name, pkgs.len());
                    }
                    return Ok(pkgs.len());
                }
                Err(e) => last_error = e,
            }
        }
    }
    Err(format!("failed to synchronize repository '{}': {last_error}", repo.name))
}

pub fn sync_all(cfg: &Config, quiet: bool) -> (usize, Vec<String>) {
    if !quiet {
        println!(":: Synchronizing package databases...");
    }
    let mut failures = 0usize;
    let mut messages = Vec::new();
    for repo in &cfg.repos {
        if let Err(e) = sync_repo(cfg, repo, quiet) {
            failures += 1;
            let msg = format!("error: {e}");
            messages.push(msg.clone());
            if !quiet {
                eprintln!("{msg}");
            }
        }
    }
    (failures, messages)
}

pub fn load_sync_dbs(cfg: &Config) -> Vec<(String, Vec<PkgMeta>)> {
    let mut out = Vec::new();
    for repo in &cfg.repos {
        let path = cfg.sync_dir().join(format!("{}.db", repo.name));
        if !path.is_file() {
            continue;
        }
        match parse_db_file(&path, &repo.name) {
            Ok(pkgs) => out.push((repo.name.clone(), pkgs)),
            Err(e) => eprintln!("warning: {e}"),
        }
    }
    out
}

fn db_base(path: &Path) -> PathBuf {
    let s = path.to_string_lossy().to_string();
    if let Some(stem) = s.strip_suffix(".db.tar.gz") {
        PathBuf::from(stem)
    } else if s.ends_with(".db") {
        path.to_path_buf()
    } else {
        PathBuf::from(format!("{s}.db"))
    }
}

fn load_existing_db(base: &Path) -> BTreeMap<String, PkgMeta> {
    let mut existing = BTreeMap::new();
    for candidate in [base.to_path_buf(), PathBuf::from(format!("{}.tar.gz", base.display()))] {
        if candidate.is_file() {
            if let Ok(pkgs) = parse_db_file(&candidate, "") {
                for m in pkgs {
                    existing.insert(m.name.clone(), m);
                }
            }
            break;
        }
    }
    existing
}

fn write_db(existing: &BTreeMap<String, PkgMeta>, base: &Path) -> Result<(), String> {
    let tmp = unique_tmp("rpkg-repoadd");
    fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
    let mut entries: Vec<String> = Vec::new();
    for meta in existing.values() {
        let dir = tmp.join(format!("{}-{}", meta.name, meta.version));
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        fs::write(dir.join("desc"), meta_to_repo_desc(meta)).map_err(|e| e.to_string())?;
        entries.push(format!("{}-{}", meta.name, meta.version));
    }
    let tgz = tmp.join("db.tar.gz");
    let tgz_s = tgz.to_string_lossy().to_string();
    let tmp_s = tmp.to_string_lossy().to_string();
    let mut args: Vec<&str> = vec!["-czf", &tgz_s, "-C", &tmp_s];
    for e in &entries {
        args.push(e);
    }
    let (rc, _, err) = run_capture("tar", &args, None)?;
    if rc != 0 {
        let _ = fs::remove_dir_all(&tmp);
        return Err(format!("failed to write repository database: {}", err.trim()));
    }
    let data = fs::read(&tgz).map_err(|e| e.to_string())?;
    let _ = fs::remove_dir_all(&tmp);
    if let Some(parent) = base.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    for target in [base.to_path_buf(), PathBuf::from(format!("{}.tar.gz", base.display()))] {
        let tmp_target = target.with_file_name(format!("{}.tmp", target.file_name().unwrap_or_default().to_string_lossy()));
        fs::write(&tmp_target, &data).map_err(|e| e.to_string())?;
        fs::rename(&tmp_target, &target).map_err(|e| e.to_string())?;
    }
    Ok(())
}

pub fn repo_add(db_path: &Path, pkg_files: &[String]) -> Result<usize, String> {
    let base = db_base(db_path);
    let mut existing = load_existing_db(&base);
    let mut added = 0usize;
    for pkg in pkg_files {
        let meta = read_package_meta(Path::new(pkg), "")?;
        if let Some(old) = existing.get(&meta.name) {
            println!(":: Replacing {} {} with {} {}", old.name, old.version, meta.name, meta.version);
        } else {
            println!(":: Adding {} {}", meta.name, meta.version);
        }
        existing.insert(meta.name.clone(), meta);
        added += 1;
    }
    write_db(&existing, &base)?;
    Ok(added)
}

pub fn repo_remove(db_path: &Path, names: &[String]) -> Result<usize, String> {
    let base = db_base(db_path);
    let mut existing = load_existing_db(&base);
    let mut removed = 0usize;
    for name in names {
        if existing.remove(name).is_some() {
            println!(":: Removing {name}");
            removed += 1;
        }
    }
    write_db(&existing, &base)?;
    Ok(removed)
}
