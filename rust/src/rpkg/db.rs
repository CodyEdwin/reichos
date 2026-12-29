//! rpkg local package database with two-way pacman local DB mirroring.

use crate::rpkg::config::Config;
use crate::rpkg::model::{
    local_desc_to_meta, meta_to_local_desc, meta_to_pacman_files, parse_blocks,
    parse_pacman_files, PkgMeta,
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const ALPM_DB_VERSION: &str = "9";

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct DbFile {
    #[serde(default)]
    version: u32,
    #[serde(default)]
    updated: i64,
    #[serde(default)]
    packages: BTreeMap<String, PkgMeta>,
}

fn entry_package_name(entry: &Path) -> Option<String> {
    let desc = entry.join("desc");
    let text = fs::read_to_string(desc).ok()?;
    let blocks = parse_blocks(&text);
    blocks.get("NAME").and_then(|v| v.first()).cloned()
}

pub fn import_pacman_packages(cfg: &Config) -> BTreeMap<String, PkgMeta> {
    let mut packages: BTreeMap<String, PkgMeta> = BTreeMap::new();
    let Some(local_dir) = &cfg.pacman_local else { return packages };
    if !local_dir.is_dir() {
        return packages;
    }
    let mut entries: Vec<PathBuf> = match fs::read_dir(local_dir) {
        Ok(rd) => rd.filter_map(|e| e.ok().map(|e| e.path())).filter(|p| p.is_dir()).collect(),
        Err(_) => return packages,
    };
    entries.sort();
    for entry in entries {
        let desc = entry.join("desc");
        let Ok(text) = fs::read_to_string(&desc) else { continue };
        let mut meta = local_desc_to_meta(&text);
        if meta.name.is_empty() || meta.version.is_empty() {
            continue;
        }
        if let Ok(ft) = fs::read_to_string(entry.join("files")) {
            let (files, backup) = parse_pacman_files(&ft);
            meta.files = files;
            meta.backup = backup;
        }
        if let Ok(script) = fs::read_to_string(entry.join("install")) {
            meta.install_script = script;
        }
        if meta.repo.is_empty() {
            meta.repo = "pacman".to_string();
        }
        meta.mirror = true;
        let replace = match packages.get(&meta.name) {
            Some(old) => meta.install_date >= old.install_date,
            None => true,
        };
        if replace {
            packages.insert(meta.name.clone(), meta);
        }
    }
    packages
}

pub fn remove_pacman_entries(cfg: &Config, name: &str, keep_version: Option<&str>) {
    let Some(local_dir) = &cfg.pacman_local else { return };
    if !local_dir.is_dir() {
        return;
    }
    let Ok(rd) = fs::read_dir(local_dir) else { return };
    for entry in rd.flatten() {
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        if entry_package_name(&path).as_deref() != Some(name) {
            continue;
        }
        if let Some(kv) = keep_version {
            if entry.file_name().to_string_lossy() == format!("{name}-{kv}") {
                continue;
            }
        }
        let _ = fs::remove_dir_all(&path);
    }
}

pub fn write_pacman_entry(cfg: &Config, meta: &PkgMeta) -> Result<(), String> {
    let Some(local_dir) = &cfg.pacman_local else { return Ok(()) };
    fs::create_dir_all(local_dir).map_err(|e| e.to_string())?;
    let version_file = local_dir.join("ALPM_DB_VERSION");
    if !version_file.exists() {
        fs::write(&version_file, format!("{ALPM_DB_VERSION}\n")).map_err(|e| e.to_string())?;
    }
    remove_pacman_entries(cfg, &meta.name, Some(&meta.version));
    let final_dir = local_dir.join(format!("{}-{}", meta.name, meta.version));
    let _ = fs::remove_dir_all(&final_dir);
    let tmp = local_dir.join(format!(".{}.rpkg-tmp", meta.name));
    let _ = fs::remove_dir_all(&tmp);
    fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
    fs::write(tmp.join("desc"), meta_to_local_desc(meta)).map_err(|e| e.to_string())?;
    fs::write(tmp.join("files"), meta_to_pacman_files(meta)).map_err(|e| e.to_string())?;
    if !meta.install_script.is_empty() {
        fs::write(tmp.join("install"), &meta.install_script).map_err(|e| e.to_string())?;
    }
    fs::rename(&tmp, &final_dir).map_err(|e| e.to_string())?;
    Ok(())
}

pub struct LocalDB {
    pub cfg: Config,
    pub path: PathBuf,
    pub packages: BTreeMap<String, PkgMeta>,
    dirty: bool,
}

impl LocalDB {
    pub fn open(cfg: Config) -> Result<LocalDB, String> {
        let path = cfg.local_dir().join("db.json");
        let mut db = LocalDB { cfg, path, packages: BTreeMap::new(), dirty: false };
        db.load()?;
        db.reconcile_pacman();
        Ok(db)
    }

    fn load(&mut self) -> Result<(), String> {
        if self.path.is_file() {
            if let Ok(text) = fs::read_to_string(&self.path) {
                if let Ok(file) = serde_json::from_str::<DbFile>(&text) {
                    self.packages = file.packages;
                }
            }
        }
        Ok(())
    }

    pub fn save(&mut self) -> Result<(), String> {
        fs::create_dir_all(self.cfg.local_dir()).map_err(|e| e.to_string())?;
        let file = DbFile {
            version: 1,
            updated: SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0),
            packages: self.packages.clone(),
        };
        let text = serde_json::to_string_pretty(&file).map_err(|e| e.to_string())?;
        let tmp = self.path.with_extension("json.tmp");
        fs::write(&tmp, text).map_err(|e| e.to_string())?;
        fs::rename(&tmp, &self.path).map_err(|e| e.to_string())?;
        self.dirty = false;
        Ok(())
    }

    fn reconcile_pacman(&mut self) {
        let Some(local_dir) = &self.cfg.pacman_local else { return };
        if !local_dir.is_dir() {
            return;
        }
        let pacman_pkgs = import_pacman_packages(&self.cfg);
        for (name, pmeta) in &pacman_pkgs {
            match self.packages.get(name) {
                Some(cur) if cur.version == pmeta.version => {}
                _ => {
                    self.packages.insert(name.clone(), pmeta.clone());
                    self.dirty = true;
                }
            }
        }
        let names: Vec<String> = self.packages.keys().cloned().collect();
        for name in names {
            let mirror = self.packages.get(&name).map(|m| m.mirror).unwrap_or(false);
            if mirror && !pacman_pkgs.contains_key(&name) {
                self.packages.remove(&name);
                self.dirty = true;
            }
        }
        if self.dirty {
            let _ = self.save();
        }
    }

    pub fn add(&mut self, meta: PkgMeta) -> Result<(), String> {
        write_pacman_entry(&self.cfg, &meta)?;
        self.packages.insert(meta.name.clone(), meta);
        self.dirty = true;
        self.save()
    }

    pub fn remove(&mut self, name: &str) -> Result<(), String> {
        self.packages.remove(name);
        remove_pacman_entries(&self.cfg, name, None);
        self.dirty = true;
        self.save()
    }

    pub fn get(&self, name: &str) -> Option<&PkgMeta> {
        self.packages.get(name)
    }

    pub fn all(&self) -> Vec<PkgMeta> {
        self.packages.values().cloned().collect()
    }

    pub fn owner_of(&self, rel_path: &str) -> Option<PkgMeta> {
        let mut rel = rel_path.trim().to_string();
        while rel.starts_with("./") {
            rel = rel[2..].to_string();
        }
        let rel = rel.trim_start_matches('/').to_string();
        for meta in self.packages.values() {
            for entry in &meta.files {
                if entry.trim_end_matches('/') == rel {
                    return Some(meta.clone());
                }
            }
        }
        None
    }

    pub fn file_owners(&self) -> BTreeMap<String, PkgMeta> {
        let mut owners = BTreeMap::new();
        for meta in self.packages.values() {
            for entry in &meta.files {
                owners.insert(entry.clone(), meta.clone());
                owners.insert(entry.trim_end_matches('/').to_string(), meta.clone());
            }
        }
        owners
    }
}
