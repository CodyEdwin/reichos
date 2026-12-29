//! Package transactions (install, upgrade, remove) for rpkg.

use crate::rpkg::config::{substitute_server, Config};
use crate::rpkg::db::LocalDB;
use crate::rpkg::model::{
    extract_package, list_tree, md5_file, normalize_rel, parse_pkginfo, read_package_member,
    run_capture, sha256_file, split_dep, PkgMeta,
};
use crate::rpkg::repo::fetch_to_file;
use crate::rpkg::resolve::Plan;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub fn human_size(n: f64) -> String {
    let units = ["B", "KiB", "MiB", "GiB"];
    let mut v = n;
    for (i, u) in units.iter().enumerate() {
        if v.abs() < 1024.0 || i == units.len() - 1 {
            return if *u == "B" { format!("{} {u}", v as i64) } else { format!("{v:.2} {u}") };
        }
        v /= 1024.0;
    }
    format!("{v:.2} GiB")
}

fn now_epoch() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn log_line(cfg: &Config, line: &str) {
    if let Some(parent) = cfg.logfile.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let ts = crate::rpkg::model::title_case_date(now_epoch());
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(&cfg.logfile) {
        use std::io::Write;
        let _ = writeln!(f, "[{ts}] {line}");
    }
}

pub struct LockGuard {
    fd: libc::c_int,
    paclock: Option<PathBuf>,
}

impl Drop for LockGuard {
    fn drop(&mut self) {
        if let Some(p) = &self.paclock {
            let _ = fs::remove_file(p);
        }
        unsafe {
            libc::flock(self.fd, libc::LOCK_UN);
            libc::close(self.fd);
        }
    }
}

pub fn transaction_lock(cfg: &Config) -> Result<LockGuard, String> {
    fs::create_dir_all(&cfg.dbpath).map_err(|e| e.to_string())?;
    let lock_path = cfg.dbpath.join("rpkg.lock");
    let cpath = std::ffi::CString::new(lock_path.to_string_lossy().as_bytes()).map_err(|e| e.to_string())?;
    let fd = unsafe { libc::open(cpath.as_ptr(), libc::O_CREAT | libc::O_RDWR, 0o644) };
    if fd < 0 {
        return Err("unable to open rpkg lock file".to_string());
    }
    let rc = unsafe { libc::flock(fd, libc::LOCK_EX | libc::LOCK_NB) };
    if rc != 0 {
        unsafe { libc::close(fd); }
        return Err("unable to lock database: another rpkg is running".to_string());
    }
    let mut paclock = None;
    if let Some(local) = &cfg.pacman_local {
        if let Some(parent) = local.parent() {
            let lk = parent.join("db.lck");
            if lk.exists() {
                unsafe { libc::flock(fd, libc::LOCK_UN); libc::close(fd); }
                return Err("unable to lock database: pacman database is locked".to_string());
            }
            let _ = fs::create_dir_all(parent);
            let _ = fs::write(&lk, std::process::id().to_string());
            paclock = Some(lk);
        }
    }
    Ok(LockGuard { fd, paclock })
}

fn servers_for(cfg: &Config, repo_name: &str) -> Vec<String> {
    cfg.repos.iter().filter(|r| r.name == repo_name)
        .flat_map(|r| r.servers.iter().map(|s| substitute_server(s, &r.name, &cfg.arch)))
        .collect()
}

pub fn download_package(cfg: &Config, meta: &PkgMeta, local_file: Option<&Path>) -> Result<PathBuf, String> {
    if let Some(lf) = local_file {
        if !lf.is_file() {
            return Err(format!("package file not found: {}", lf.display()));
        }
        return Ok(lf.to_path_buf());
    }
    fs::create_dir_all(&cfg.cachedir).map_err(|e| e.to_string())?;
    let dest = cfg.cachedir.join(&meta.filename);
    if dest.is_file() {
        if meta.sha256.is_empty() || sha256_file(&dest).map(|h| h == meta.sha256).unwrap_or(false) {
            println!(" {}: using cached {}", meta.name, meta.filename);
            return Ok(dest);
        }
        let _ = fs::remove_file(&dest);
    }
    let servers = servers_for(cfg, &meta.repo);
    if servers.is_empty() {
        return Err(format!("no server configured for repository '{}'", meta.repo));
    }
    let mut last_error = String::new();
    println!(" downloading {}-{} ({})...", meta.name, meta.version, human_size(meta.csize as f64));
    for server in servers {
        let url = format!("{}/{}", server.trim_end_matches('/'), meta.filename);
        match fetch_to_file(&url, &dest) {
            Ok(()) => {
                if meta.sha256.is_empty() || sha256_file(&dest).map(|h| h == meta.sha256).unwrap_or(false) {
                    return Ok(dest);
                }
                last_error = "checksum mismatch".to_string();
                let _ = fs::remove_file(&dest);
            }
            Err(e) => {
                last_error = e;
                let _ = fs::remove_file(&dest);
            }
        }
    }
    Err(format!("failed to download {}: {last_error}", meta.filename))
}

pub fn run_scriptlet(cfg: &Config, script: &str, func: &str, args: &[&str], no_scripts: bool, label: &str) -> bool {
    if no_scripts || script.is_empty() {
        return true;
    }
    let quoted: Vec<String> = args.iter().map(|a| format!("'{}'", a.replace('\'', "'\\''"))).collect();
    let body = format!(
        "{}\nif command -v {} >/dev/null 2>&1; then {} {}; fi\n",
        script.trim_end(), func, func, quoted.join(" ")
    );
    let tmp = std::env::temp_dir().join(format!("rpkg-script-{}.sh", std::process::id()));
    if fs::write(&tmp, &body).is_err() {
        return false;
    }
    let result: Option<(i32, String, String)> = if cfg.root == Path::new("/") {
        run_capture("/bin/sh", &[&tmp.to_string_lossy()], None).ok()
    } else {
        let euid = unsafe { libc::geteuid() };
        if euid != 0 {
            eprintln!("warning: skipping {func} scriptlet for {label} (not root)");
            let _ = fs::remove_file(&tmp);
            return false;
        }
        let target = cfg.root.join("tmp").join(format!("rpkg-script-{}.sh", std::process::id()));
        if fs::create_dir_all(cfg.root.join("tmp")).is_err() || fs::copy(&tmp, &target).is_err() {
            let _ = fs::remove_file(&tmp);
            return false;
        }
        let r = run_capture("chroot", &[&cfg.root.to_string_lossy(), "/bin/sh", &format!("/tmp/{}", target.file_name().unwrap_or_default().to_string_lossy())], None).ok();
        let _ = fs::remove_file(&target);
        r
    };
    let _ = fs::remove_file(&tmp);
    match result {
        Some((rc, out, err)) => {
            if !out.is_empty() {
                println!("{}", out.trim_end());
            }
            if rc != 0 {
                if !err.is_empty() {
                    eprintln!("{}", err.trim_end());
                }
                eprintln!("warning: {func} scriptlet failed for {label} (exit {rc})");
                false
            } else if rc == 127 {
                false
            } else {
                true
            }
        }
        None => false,
    }
}

fn md5_or_none(path: &Path) -> Option<String> {
    let md = fs::symlink_metadata(path).ok()?;
    if md.file_type().is_symlink() || !md.is_file() {
        return None;
    }
    md5_file(path).ok()
}

fn copy_tree(src: &Path, dest: &Path) -> Result<(), String> {
    let from = format!("{}/.", src.display());
    let to = dest.to_string_lossy().to_string();
    fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    let (rc, _, err) = run_capture("cp", &["-a", &from, &to], None)?;
    if rc != 0 {
        return Err(format!("cp failed: {}", err.trim()));
    }
    Ok(())
}

pub fn install_package(
    cfg: &Config,
    local: &mut LocalDB,
    meta: &PkgMeta,
    pkg_file: &Path,
    explicit: bool,
    old_meta: Option<&PkgMeta>,
    no_scripts: bool,
    source_repo: &str,
) -> Result<(), String> {
    let pkginfo_text = read_package_member(pkg_file, ".PKGINFO").unwrap_or_default();
    let info = parse_pkginfo(&pkginfo_text)?;
    let backup_paths: Vec<String> = info.backup.iter().map(|p| normalize_rel(p)).collect();
    let script = if meta.install_script.is_empty() {
        read_package_member(pkg_file, ".INSTALL").unwrap_or_default()
    } else {
        meta.install_script.clone()
    };
    let installed_size = if info.installed_size > 0 { info.installed_size } else { meta.installed_size };

    let stage = std::env::temp_dir().join(format!("rpkg-stage-{}-{}", std::process::id(), now_epoch()));
    let _ = fs::remove_dir_all(&stage);
    fs::create_dir_all(&stage).map_err(|e| e.to_string())?;
    let result = (|| -> Result<(), String> {
        extract_package(pkg_file, &stage)?;
        let pkg_files = list_tree(&stage);

        let files_by_owner = local.file_owners();
        for entry in &pkg_files {
            if entry.ends_with('/') {
                continue;
            }
            if let Some(owner) = files_by_owner.get(entry) {
                if owner.name != meta.name {
                    return Err(format!("{entry}: exists in filesystem (owned by {})", owner.name));
                }
            }
        }

        let mut backup_hashes: BTreeMap<String, String> = BTreeMap::new();
        for rel in &backup_paths {
            let staged = stage.join(rel);
            if !staged.exists() && fs::symlink_metadata(&staged).is_err() {
                continue;
            }
            let target = cfg.root.join(rel);
            let new_hash = md5_or_none(&staged).unwrap_or_default();
            let old_hash = old_meta.and_then(|o| o.backup.get(rel)).cloned();
            if !new_hash.is_empty() {
                backup_hashes.insert(rel.clone(), new_hash.clone());
            }
            if target.exists() || fs::symlink_metadata(&target).is_ok() {
                if !new_hash.is_empty() && md5_or_none(&target).as_deref() == Some(new_hash.as_str()) {
                    let _ = fs::remove_file(&staged);
                } else if old_meta.is_some() && old_hash.as_deref().map(|h| !h.is_empty() && md5_or_none(&target).as_deref() == Some(h)).unwrap_or(false) {
                    // untouched configuration -> overwrite with the new version
                } else if staged.is_dir() {
                    continue;
                } else {
                    let pacnew = staged.with_file_name(format!("{}.pacnew", staged.file_name().unwrap_or_default().to_string_lossy()));
                    let _ = fs::remove_file(&pacnew);
                    fs::rename(&staged, &pacnew).map_err(|e| e.to_string())?;
                    println!("warning: {rel} installed as {rel}.pacnew");
                }
            }
        }

        let new_ver = meta.version.as_str();
        match old_meta {
            None => { run_scriptlet(cfg, &script, "pre_install", &[new_ver], no_scripts, &meta.name); }
            Some(old) => { run_scriptlet(cfg, &script, "pre_upgrade", &[new_ver, old.version.as_str()], no_scripts, &meta.name); }
        }

        fs::create_dir_all(&cfg.root).map_err(|e| e.to_string())?;
        copy_tree(&stage, &cfg.root)?;

        if let Some(old) = old_meta {
            let new_set: HashSet<String> = pkg_files.iter().map(|e| e.trim_end_matches('/').to_string()).collect();
            let mut old_files: Vec<String> = old.files.iter()
                .filter(|e| !e.ends_with('/') && !new_set.contains(e.trim_end_matches('/')))
                .map(|e| normalize_rel(e)).collect();
            old_files.sort_by_key(|s| std::cmp::Reverse(s.len()));
            old_files.dedup();
            for rel in old_files {
                let owned_by_other = local.packages.values().any(|other| {
                    other.name != meta.name && other.name != old.name && other.files.iter().any(|e| e.trim_end_matches('/') == rel)
                });
                if owned_by_other {
                    continue;
                }
                let target = cfg.root.join(&rel);
                if let Some(h) = old.backup.get(&rel) {
                    if target.is_file() {
                        if md5_or_none(&target).as_deref() != Some(h.as_str()) {
                            let pacsave = target.with_file_name(format!("{}.pacsave", target.file_name().unwrap_or_default().to_string_lossy()));
                            let _ = fs::rename(&target, &pacsave);
                            println!("warning: {rel} saved as {rel}.pacsave");
                            continue;
                        }
                    }
                }
                if let Ok(md) = fs::symlink_metadata(&target) {
                    if md.is_dir() && !md.file_type().is_symlink() {
                        continue;
                    }
                    let _ = fs::remove_file(&target);
                }
            }
        }

        let mut installed = meta.clone();
        installed.files = pkg_files;
        installed.backup = backup_hashes;
        installed.install_date = now_epoch();
        installed.reason = if explicit { 0 } else { 1 };
        installed.install_script = script.clone();
        installed.installed_size = installed_size;
        installed.repo = if source_repo.is_empty() { meta.repo.clone() } else { source_repo.to_string() };
        installed.mirror = true;
        local.add(installed)?;

        match old_meta {
            None => { run_scriptlet(cfg, &script, "post_install", &[new_ver], no_scripts, &meta.name); }
            Some(old) => { run_scriptlet(cfg, &script, "post_upgrade", &[new_ver, old.version.as_str()], no_scripts, &meta.name); }
        }
        println!(":: {} {} {}", if old_meta.is_none() { "installed" } else { "upgraded" }, meta.name, meta.version);
        log_line(cfg, &format!("[{}] {} {}", if old_meta.is_none() { "S" } else { "U" }, meta.name, meta.version));
        Ok(())
    })();
    let _ = fs::remove_dir_all(&stage);
    result
}

pub fn remove_package(cfg: &Config, local: &mut LocalDB, meta: &PkgMeta, nosave: bool, no_scripts: bool) -> Result<(), String> {
    let script = &meta.install_script;
    run_scriptlet(cfg, script, "pre_remove", &[meta.version.as_str()], no_scripts, &meta.name);
    let mut other_owned: HashSet<String> = HashSet::new();
    for other in local.packages.values() {
        if other.name == meta.name {
            continue;
        }
        for e in &other.files {
            other_owned.insert(e.trim_end_matches('/').to_string());
        }
    }
    let mut files: Vec<String> = meta.files.iter().filter(|e| !e.ends_with('/')).map(|e| normalize_rel(e)).collect();
    files.sort_by_key(|s| std::cmp::Reverse(s.len()));
    files.dedup();
    for rel in files {
        if other_owned.contains(&rel) {
            continue;
        }
        let target = cfg.root.join(&rel);
        if fs::symlink_metadata(&target).is_err() {
            continue;
        }
        let is_reg = fs::symlink_metadata(&target).map(|m| m.is_file() && !m.file_type().is_symlink()).unwrap_or(false);
        if let Some(h) = meta.backup.get(&rel) {
            if is_reg && !h.is_empty() && md5_or_none(&target).as_deref() != Some(h.as_str()) && !nosave {
                let pacsave = target.with_file_name(format!("{}.pacsave", target.file_name().unwrap_or_default().to_string_lossy()));
                let _ = fs::rename(&target, &pacsave);
                println!("warning: {rel} saved as {rel}.pacsave");
                continue;
            }
        }
        if let Ok(md) = fs::symlink_metadata(&target) {
            if md.is_dir() && !md.file_type().is_symlink() {
                continue;
            }
            let _ = fs::remove_file(&target);
        }
    }
    let mut dirs: Vec<String> = meta.files.iter().filter(|e| e.ends_with('/')).map(|e| normalize_rel(e)).collect();
    dirs.sort_by_key(|s| std::cmp::Reverse(s.len()));
    dirs.dedup();
    for rel in dirs {
        if other_owned.contains(&rel) {
            continue;
        }
        let _ = fs::remove_dir(cfg.root.join(&rel));
    }
    local.remove(&meta.name)?;
    run_scriptlet(cfg, script, "post_remove", &[meta.version.as_str()], no_scripts, &meta.name);
    println!(":: removed {} {}", meta.name, meta.version);
    log_line(cfg, &format!("[R] {} {}", meta.name, meta.version));
    Ok(())
}

pub fn execute_install_plan(
    cfg: &Config,
    local: &mut LocalDB,
    plan: &Plan,
    no_scripts: bool,
    download_only: bool,
) -> Result<(), String> {
    if plan.items.is_empty() && plan.replaced_removals.is_empty() {
        println!(" there is nothing to do");
        return Ok(());
    }
    let total_size: u64 = plan.items.values().map(|m| m.csize).sum();
    println!("\nPackages ({})", plan.items.len());
    for meta in plan.ordered() {
        let flags = if plan.upgrades.contains(&meta.name) {
            match local.get(&meta.name) {
                Some(old) => format!("  [upgrade: {} -> {}]", old.version, meta.version),
                None => "  [upgrade]".to_string(),
            }
        } else { String::new() };
        println!("    {} {}{}", meta.name, meta.version, flags);
    }

    let mut downloaded: HashMap<String, PathBuf> = HashMap::new();
    for (name, meta) in &plan.items {
        let lf = plan.local_files.get(name).map(|p| p.as_path());
        downloaded.insert(name.clone(), download_package(cfg, meta, lf)?);
    }
    if download_only {
        println!("\nDownloaded {} package(s) to {}", downloaded.len(), cfg.cachedir.display());
        return Ok(());
    }
    println!("\nTotal download size: {}", human_size(total_size as f64));

    for old in &plan.replaced_removals {
        if let Some(current) = local.get(&old.name).cloned() {
            remove_package(cfg, local, &current, false, no_scripts)?;
        }
    }

    for meta in plan.ordered() {
        let current = local.get(&meta.name).cloned();
        let old_meta = if plan.upgrades.contains(&meta.name) { current.clone() } else { None };
        let explicit = plan.explicit.get(&meta.name).copied()
            .unwrap_or_else(|| current.as_ref().map(|c| c.explicit()).unwrap_or(true));
        let pkg_file = downloaded.get(&meta.name).cloned().ok_or_else(|| format!("missing downloaded package {}", meta.name))?;
        install_package(cfg, local, &meta, &pkg_file, explicit, old_meta.as_ref(), no_scripts, &meta.repo)?;
    }
    Ok(())
}

// Keep split_dep referenced so unused import warnings do not mask future use.
#[allow(dead_code)]
fn _dep_parts(s: &str) -> (String, String, String) { split_dep(s) }
