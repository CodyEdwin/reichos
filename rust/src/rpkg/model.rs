//! Package metadata model and format helpers for rpkg.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;

pub const PKG_EXTENSIONS: &[&str] = &[".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz", ".pkg.tar.bz2", ".pkg.tar"];
pub const META_FILES: &[&str] = &[".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL", ".CHANGELOG"];

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct PkgMeta {
    pub name: String,
    pub version: String,
    pub desc: String,
    pub arch: String,
    pub filename: String,
    pub csize: u64,
    pub sha256: String,
    pub depends: Vec<String>,
    pub provides: Vec<String>,
    pub conflicts: Vec<String>,
    pub replaces: Vec<String>,
    pub groups: Vec<String>,
    pub license: Vec<String>,
    pub url: String,
    pub builddate: i64,
    pub packager: String,
    pub base: String,
    pub installed_size: u64,
    pub repo: String,
    pub reason: i64,
    pub files: Vec<String>,
    pub backup: BTreeMap<String, String>,
    pub install_date: i64,
    pub install_script: String,
    pub mirror: bool,
}

impl PkgMeta {
    pub fn explicit(&self) -> bool {
        self.reason == 0
    }
}

pub fn normalize_rel(path: &str) -> String {
    let mut p = path.trim();
    while let Some(rest) = p.strip_prefix("./") {
        p = rest;
    }
    p.trim_start_matches('/').to_string()
}

pub fn run_capture(cmd: &str, args: &[&str], stdin: Option<&str>) -> Result<(i32, String, String), String> {
    use std::io::Write;
    use std::process::Stdio;
    let mut c = Command::new(cmd);
    c.args(args).stdout(Stdio::piped()).stderr(Stdio::piped());
    if stdin.is_some() {
        c.stdin(Stdio::piped());
    } else {
        c.stdin(Stdio::null());
    }
    let mut child = c.spawn().map_err(|e| format!("failed to run {cmd}: {e}"))?;
    if let Some(data) = stdin {
        if let Some(mut si) = child.stdin.take() {
            let _ = si.write_all(data.as_bytes());
        }
    }
    let out = child.wait_with_output().map_err(|e| format!("failed to wait for {cmd}: {e}"))?;
    Ok((
        out.status.code().unwrap_or(-1),
        String::from_utf8_lossy(&out.stdout).to_string(),
        String::from_utf8_lossy(&out.stderr).to_string(),
    ))
}

pub fn sha256_file(path: &Path) -> Result<String, String> {
    let p = path.to_string_lossy();
    let (rc, out, err) = run_capture("sha256sum", &[&p], None)?;
    if rc != 0 {
        return Err(format!("sha256sum failed for {p}: {}", err.trim()));
    }
    out.split_whitespace().next().map(|s| s.to_string()).ok_or_else(|| "invalid sha256sum output".to_string())
}

pub fn md5_file(path: &Path) -> Result<String, String> {
    let p = path.to_string_lossy();
    let (rc, out, err) = run_capture("md5sum", &[&p], None)?;
    if rc != 0 {
        return Err(format!("md5sum failed for {p}: {}", err.trim()));
    }
    out.split_whitespace().next().map(|s| s.to_string()).ok_or_else(|| "invalid md5sum output".to_string())
}

/// Read a metadata member from a package archive (handles real packages and
/// test archives that prefix members with "./").
pub fn read_package_member(package: &Path, member: &str) -> Option<String> {
    let p = package.to_string_lossy().to_string();
    let mut names = vec![member.to_string()];
    if !member.starts_with("./") {
        names.push(format!("./{member}"));
    }
    for name in names {
        let mut attempts: Vec<(Vec<String>, &str)> = Vec::new();
        let a = vec!["-xOf".to_string(), p.clone(), name.clone()];
        attempts.push((a, "tar"));
        if p.ends_with(".zst") {
            let b = vec!["--zstd".to_string(), "-xOf".to_string(), p.clone(), name.clone()];
            attempts.push((b, "tar"));
        }
        for (args, cmd) in attempts {
            let argv: Vec<&str> = args.iter().map(|s| s.as_str()).collect();
            if let Ok((rc, out, _)) = run_capture(cmd, &argv, None) {
                if rc == 0 {
                    return Some(out);
                }
            }
        }
    }
    None
}

pub struct Pkginfo {
    pub name: String,
    pub version: String,
    pub desc: String,
    pub arch: String,
    pub url: String,
    pub builddate: i64,
    pub packager: String,
    pub base: String,
    pub installed_size: u64,
    pub depends: Vec<String>,
    pub provides: Vec<String>,
    pub conflicts: Vec<String>,
    pub replaces: Vec<String>,
    pub groups: Vec<String>,
    pub license: Vec<String>,
    pub backup: Vec<String>,
    pub optdepends: Vec<String>,
}

pub fn parse_pkginfo(text: &str) -> Result<Pkginfo, String> {
    let mut info = Pkginfo {
        name: String::new(), version: String::new(), desc: String::new(), arch: "any".to_string(),
        url: String::new(), builddate: 0, packager: String::new(), base: String::new(),
        installed_size: 0, depends: vec![], provides: vec![], conflicts: vec![], replaces: vec![],
        groups: vec![], license: vec![], backup: vec![], optdepends: vec![],
    };
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        let key = k.trim();
        let val = v.trim().to_string();
        match key {
            "pkgname" => info.name = val,
            "pkgver" => info.version = val,
            "pkgdesc" => info.desc = val,
            "url" => info.url = val,
            "builddate" => info.builddate = val.parse().unwrap_or(0),
            "packager" => info.packager = val,
            "size" => info.installed_size = val.parse().unwrap_or(0),
            "arch" => info.arch = val,
            "pkgbase" => info.base = val,
            "depend" => info.depends.push(val),
            "optdepend" => info.optdepends.push(val),
            "provides" => info.provides.push(val),
            "conflict" => info.conflicts.push(val),
            "replaces" => info.replaces.push(val),
            "group" => info.groups.push(val),
            "license" => info.license.push(val),
            "backup" => info.backup.push(val),
            _ => {}
        }
    }
    if info.name.is_empty() || info.version.is_empty() {
        return Err("invalid package: missing pkgname/pkgver in .PKGINFO".to_string());
    }
    if info.base.is_empty() {
        info.base = info.name.clone();
    }
    Ok(info)
}

pub fn read_package_meta(pkg: &Path, repo: &str) -> Result<PkgMeta, String> {
    if !pkg.is_file() {
        return Err(format!("package file not found: {}", pkg.display()));
    }
    let raw = read_package_member(pkg, ".PKGINFO")
        .ok_or_else(|| format!("not a valid package archive (no .PKGINFO): {}", pkg.display()))?;
    let info = parse_pkginfo(&raw)?;
    let script = read_package_member(pkg, ".INSTALL").unwrap_or_default();
    let meta_data = fs::metadata(pkg).map_err(|e| e.to_string())?;
    let mut backup = BTreeMap::new();
    for p in &info.backup {
        backup.insert(normalize_rel(p), String::new());
    }
    Ok(PkgMeta {
        name: info.name,
        version: info.version,
        desc: info.desc,
        arch: info.arch,
        filename: pkg.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default(),
        csize: meta_data.len(),
        sha256: sha256_file(pkg)?,
        depends: info.depends,
        provides: info.provides,
        conflicts: info.conflicts,
        replaces: info.replaces,
        groups: info.groups,
        license: info.license,
        url: info.url,
        builddate: info.builddate,
        packager: info.packager,
        base: info.base,
        installed_size: info.installed_size,
        repo: repo.to_string(),
        reason: 0,
        files: vec![],
        backup,
        install_date: 0,
        install_script: script,
        mirror: true,
    })
}

pub fn parse_blocks(text: &str) -> BTreeMap<String, Vec<String>> {
    let mut result: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut key: Option<String> = None;
    for line in text.lines() {
        let line = line.trim_end_matches('\r');
        if line.len() >= 2 && line.starts_with('%') && line.ends_with('%') {
            let k = line[1..line.len() - 1].trim().to_string();
            result.entry(k.clone()).or_default();
            key = Some(k);
        } else if line.trim().is_empty() {
            key = None;
        } else if let Some(k) = &key {
            result.entry(k.clone()).or_default().push(line.to_string());
        }
    }
    result
}

pub fn format_blocks(items: &[(&str, Vec<String>)]) -> String {
    let mut out = String::new();
    for (key, values) in items {
        out.push_str(&format!("%{key}%\n"));
        for v in values {
            out.push_str(v);
            out.push('\n');
        }
        out.push('\n');
    }
    out
}

fn one(b: &BTreeMap<String, Vec<String>>, key: &str, default: &str) -> String {
    b.get(key).and_then(|v| v.first()).cloned().unwrap_or_else(|| default.to_string())
}

fn integer(b: &BTreeMap<String, Vec<String>>, key: &str) -> i64 {
    one(b, key, "0").parse().unwrap_or(0)
}

pub fn meta_to_repo_desc(m: &PkgMeta) -> String {
    let mut items: Vec<(&str, Vec<String>)> = vec![
        ("FILENAME", vec![m.filename.clone()]),
        ("NAME", vec![m.name.clone()]),
        ("BASE", vec![if m.base.is_empty() { m.name.clone() } else { m.base.clone() }]),
        ("VERSION", vec![m.version.clone()]),
        ("DESC", vec![m.desc.clone()]),
        ("CSIZE", vec![m.csize.to_string()]),
        ("ISIZE", vec![m.installed_size.to_string()]),
        ("SHA256SUM", vec![m.sha256.clone()]),
        ("URL", if m.url.is_empty() { vec![] } else { vec![m.url.clone()] }),
        ("ARCH", vec![m.arch.clone()]),
        ("BUILDDATE", vec![m.builddate.to_string()]),
        ("PACKAGER", if m.packager.is_empty() { vec![] } else { vec![m.packager.clone()] }),
        ("LICENSE", m.license.clone()),
        ("GROUPS", m.groups.clone()),
        ("DEPENDS", m.depends.clone()),
        ("PROVIDES", m.provides.clone()),
        ("CONFLICTS", m.conflicts.clone()),
        ("REPLACES", m.replaces.clone()),
    ];
    // Empty blocks are omitted (except required ones above which are non-empty).
    items.retain(|(_, v)| !v.is_empty());
    format_blocks(&items)
}

pub fn repo_desc_to_meta(text: &str, repo: &str) -> PkgMeta {
    let b = parse_blocks(text);
    PkgMeta {
        name: one(&b, "NAME", ""),
        version: one(&b, "VERSION", ""),
        desc: one(&b, "DESC", ""),
        arch: one(&b, "ARCH", "any"),
        filename: one(&b, "FILENAME", ""),
        csize: integer(&b, "CSIZE").max(0) as u64,
        sha256: one(&b, "SHA256SUM", ""),
        depends: b.get("DEPENDS").cloned().unwrap_or_default(),
        provides: b.get("PROVIDES").cloned().unwrap_or_default(),
        conflicts: b.get("CONFLICTS").cloned().unwrap_or_default(),
        replaces: b.get("REPLACES").cloned().unwrap_or_default(),
        groups: b.get("GROUPS").cloned().unwrap_or_default(),
        license: b.get("LICENSE").cloned().unwrap_or_default(),
        url: one(&b, "URL", ""),
        builddate: integer(&b, "BUILDDATE"),
        packager: one(&b, "PACKAGER", ""),
        base: one(&b, "BASE", ""),
        installed_size: integer(&b, "ISIZE").max(0) as u64,
        repo: repo.to_string(),
        mirror: true,
        ..Default::default()
    }
}

pub fn meta_to_local_desc(m: &PkgMeta) -> String {
    let mut items: Vec<(&str, Vec<String>)> = vec![
        ("NAME", vec![m.name.clone()]),
        ("VERSION", vec![m.version.clone()]),
        ("BASE", vec![if m.base.is_empty() { m.name.clone() } else { m.base.clone() }]),
        ("DESC", vec![m.desc.clone()]),
        ("URL", if m.url.is_empty() { vec![] } else { vec![m.url.clone()] }),
        ("ARCH", vec![m.arch.clone()]),
        ("BUILDDATE", vec![m.builddate.to_string()]),
        ("INSTALLDATE", vec![m.install_date.to_string()]),
        ("PACKAGER", if m.packager.is_empty() { vec![] } else { vec![m.packager.clone()] }),
        ("SIZE", vec![m.installed_size.to_string()]),
        ("REASON", vec![m.reason.to_string()]),
        ("LICENSE", m.license.clone()),
        ("VALIDATION", vec!["none".to_string()]),
        ("REPLACES", m.replaces.clone()),
        ("DEPENDS", m.depends.clone()),
        ("PROVIDES", m.provides.clone()),
        ("CONFLICTS", m.conflicts.clone()),
    ];
    items.retain(|(_, v)| !v.is_empty());
    format_blocks(&items)
}

pub fn local_desc_to_meta(text: &str) -> PkgMeta {
    let b = parse_blocks(text);
    PkgMeta {
        name: one(&b, "NAME", ""),
        version: one(&b, "VERSION", ""),
        desc: one(&b, "DESC", ""),
        arch: one(&b, "ARCH", "any"),
        depends: b.get("DEPENDS").cloned().unwrap_or_default(),
        provides: b.get("PROVIDES").cloned().unwrap_or_default(),
        conflicts: b.get("CONFLICTS").cloned().unwrap_or_default(),
        replaces: b.get("REPLACES").cloned().unwrap_or_default(),
        license: b.get("LICENSE").cloned().unwrap_or_default(),
        url: one(&b, "URL", ""),
        builddate: integer(&b, "BUILDDATE"),
        install_date: integer(&b, "INSTALLDATE"),
        packager: one(&b, "PACKAGER", ""),
        base: one(&b, "BASE", ""),
        installed_size: integer(&b, "SIZE").max(0) as u64,
        reason: integer(&b, "REASON"),
        mirror: true,
        ..Default::default()
    }
}

pub fn meta_to_pacman_files(m: &PkgMeta) -> String {
    let mut files: Vec<String> = m.files.clone();
    files.sort();
    files.dedup();
    let mut items: Vec<(&str, Vec<String>)> = vec![("FILES", files)];
    let backup_lines: Vec<String> = m.backup.iter()
        .filter(|(_, d)| !d.is_empty())
        .map(|(p, d)| format!("{p}\t{d}"))
        .collect();
    if !backup_lines.is_empty() {
        items.push(("BACKUP", backup_lines));
    }
    format_blocks(&items)
}

pub fn parse_pacman_files(text: &str) -> (Vec<String>, BTreeMap<String, String>) {
    let b = parse_blocks(text);
    let files = b.get("FILES").cloned().unwrap_or_default();
    let mut backup = BTreeMap::new();
    for line in b.get("BACKUP").cloned().unwrap_or_default() {
        if let Some((p, d)) = line.split_once('\t') {
            backup.insert(normalize_rel(p), d.trim().to_string());
        } else {
            backup.insert(normalize_rel(&line), String::new());
        }
    }
    (files, backup)
}

pub fn is_package_file(path: &str) -> bool {
    PKG_EXTENSIONS.iter().any(|e| path.ends_with(e))
}

pub fn extract_package(pkg: &Path, dest: &Path) -> Result<(), String> {
    fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    let p = pkg.to_string_lossy().to_string();
    let d = dest.to_string_lossy().to_string();
    let mut args: Vec<String> = vec!["-xf".into(), p, "-C".into(), d];
    for mf in META_FILES {
        args.push("--exclude".into());
        args.push((*mf).to_string());
        args.push("--exclude".into());
        args.push(format!("./{mf}"));
    }
    let argv: Vec<&str> = args.iter().map(|s| s.as_str()).collect();
    let (rc, _, err) = run_capture("tar", &argv, None)?;
    if rc != 0 {
        return Err(format!("failed to extract {}: {}", pkg.display(), err.trim()));
    }
    Ok(())
}

pub fn list_tree(root: &Path) -> Vec<String> {
    fn walk(base: &Path, dir: &Path, out: &mut Vec<String>) {
        let Ok(rd) = fs::read_dir(dir) else { return };
        let mut entries: Vec<PathBuf> = rd.filter_map(|e| e.ok().map(|e| e.path())).collect();
        entries.sort();
        for p in entries {
            let rel = p.strip_prefix(base).unwrap_or(&p).to_string_lossy().to_string();
            let md = match fs::symlink_metadata(&p) { Ok(m) => m, Err(_) => continue };
            if md.file_type().is_symlink() {
                out.push(rel);
            } else if md.is_dir() {
                out.push(format!("{rel}/"));
                walk(base, &p, out);
            } else {
                out.push(rel);
            }
        }
    }
    let mut out = Vec::new();
    walk(root, root, &mut out);
    out.sort();
    out
}

pub fn set_mode(path: &Path, mode: u32) {
    let _ = fs::set_permissions(path, fs::Permissions::from_mode(mode));
}

pub fn split_dep(dep: &str) -> (String, String, String) {
    let s = dep.trim();
    let bytes = s.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'>' || b == b'<' || b == b'=' {
            let op = if i + 1 < bytes.len() && bytes[i + 1] == b'=' {
                &s[i..i + 2]
            } else {
                &s[i..i + 1]
            };
            let name = s[..i].trim().to_string();
            let ver = s[i + op.len()..].trim().to_string();
            return (name, op.to_string(), ver);
        }
    }
    (s.to_string(), String::new(), String::new())
}

pub fn title_case_date(ts: i64) -> String {
    // Minimal date formatting without external crates (UTC-ish via libc localtime).
    if ts <= 0 {
        return "None".to_string();
    }
    unsafe {
        let t = ts as libc::time_t;
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut tm);
        let mut buf = [0i8; 64];
        let fmt = b"%a %d %b %Y %I:%M:%S %p %Z\0";
        libc::strftime(buf.as_mut_ptr(), buf.len(), fmt.as_ptr() as *const libc::c_char, &tm);
        let c = std::ffi::CStr::from_ptr(buf.as_ptr());
        c.to_string_lossy().to_string()
    }
}
