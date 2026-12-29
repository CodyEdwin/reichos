//! reichos-installer: backend library and CLI (Rust implementation).

pub mod backend;
pub mod cli;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::Path;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone)]
pub struct DesktopOption {
    pub id: &'static str,
    pub name: &'static str,
    pub description: &'static str,
    pub packages: &'static [&'static str],
    pub session_candidates: &'static [&'static str],
    pub default_dm: &'static str,
    pub included: bool,
}

#[derive(Debug, Clone)]
pub struct DmOption {
    pub id: &'static str,
    pub name: &'static str,
    pub description: &'static str,
    pub packages: &'static [&'static str],
    pub service: &'static str,
    pub included: bool,
}

pub static DESKTOPS: &[DesktopOption] = &[
    DesktopOption { id: "xfce", name: "XFCE 4", description: "Lightweight GTK desktop included on the live image, with the Athena Sweet theme and Reich Theme Manager preinstalled.", packages: &[], session_candidates: &["xfce"], default_dm: "lightdm", included: true },
    DesktopOption { id: "plasma", name: "KDE Plasma", description: "Modern Qt/KDE desktop (plasma-meta + Dolphin, Konsole, Kate). Download required.", packages: &["plasma-meta", "dolphin", "konsole", "kate"], session_candidates: &["plasma", "plasmax11", "plasma-x11"], default_dm: "sddm", included: false },
    DesktopOption { id: "gnome", name: "GNOME", description: "GNOME desktop (gnome group). Download required.", packages: &["gnome", "gnome-tweaks"], session_candidates: &["gnome-xorg", "gnome"], default_dm: "gdm", included: false },
    DesktopOption { id: "cinnamon", name: "Cinnamon", description: "Traditional Cinnamon desktop with Nemo and GNOME Terminal. Download required.", packages: &["cinnamon", "gnome-terminal", "nemo-fileroller", "gnome-system-monitor"], session_candidates: &["cinnamon"], default_dm: "lightdm", included: false },
    DesktopOption { id: "mate", name: "MATE", description: "Classic GNOME 2 lineage desktop (mate + mate-extra groups). Download required.", packages: &["mate", "mate-extra"], session_candidates: &["mate"], default_dm: "lightdm", included: false },
    DesktopOption { id: "lxqt", name: "LXQt", description: "Lightweight Qt desktop (lxqt group + QTerminal). Download required.", packages: &["lxqt", "qterminal", "oxygen-icons"], session_candidates: &["lxqt"], default_dm: "sddm", included: false },
    DesktopOption { id: "budgie", name: "Budgie", description: "Modern desktop built on GNOME technologies. Download required.", packages: &["budgie", "gnome-terminal", "nemo"], session_candidates: &["budgie-desktop", "budgie"], default_dm: "lightdm", included: false },
    DesktopOption { id: "i3", name: "i3 (tiling)", description: "Minimal tiling window manager with i3status, dmenu and XTerm. Download required, keyboard driven.", packages: &["i3-wm", "i3status", "i3lock", "dmenu", "xterm", "feh", "xfce4-terminal"], session_candidates: &["i3"], default_dm: "lightdm", included: false },
];

pub static DISPLAY_MANAGERS: &[DmOption] = &[
    DmOption { id: "lightdm", name: "LightDM", description: "Included on the live image with the GTK greeter. Lightweight and works with every desktop.", packages: &[], service: "lightdm.service", included: true },
    DmOption { id: "sddm", name: "SDDM", description: "Qt-based display manager with Wayland and X11 session support. Download required.", packages: &["sddm"], service: "sddm.service", included: false },
    DmOption { id: "gdm", name: "GDM", description: "GNOME display manager (best with GNOME, works with other sessions). Download required.", packages: &["gdm"], service: "gdm.service", included: false },
    DmOption { id: "lxdm", name: "LXDM", description: "Very small GTK display manager. Download required.", packages: &["lxdm"], service: "lxdm.service", included: false },
    DmOption { id: "greetd", name: "greetd + tuigreet", description: "Minimal console/TUI login manager; configure sessions with tuigreet. Download required.", packages: &["greetd", "greetd-tuigreet"], service: "greetd.service", included: false },
];

pub fn find_desktop(id: &str) -> Option<&'static DesktopOption> {
    DESKTOPS.iter().find(|d| d.id == id)
}
pub fn find_dm(id: &str) -> Option<&'static DmOption> {
    DISPLAY_MANAGERS.iter().find(|d| d.id == id)
}

pub fn plan_desktop_packages(desktop_id: &str, dm_id: &str, extra: &[String]) -> Result<Vec<String>, String> {
    let desktop = find_desktop(desktop_id).ok_or_else(|| format!("unknown desktop: {desktop_id}"))?;
    let dm = find_dm(dm_id).ok_or_else(|| format!("unknown display manager: {dm_id}"))?;
    let mut result: Vec<String> = Vec::new();
    let mut seen: Vec<String> = Vec::new();
    for pkg in desktop.packages.iter().chain(dm.packages.iter()).map(|s| s.to_string()).chain(extra.iter().cloned()) {
        if !pkg.is_empty() && !seen.contains(&pkg) {
            seen.push(pkg.clone());
            result.push(pkg);
        }
    }
    Ok(result)
}

pub fn find_session_file(root: &Path, desktop_id: &str) -> Option<String> {
    let desktop = find_desktop(desktop_id)?;
    let dirs = [root.join("usr/share/xsessions"), root.join("usr/share/wayland-sessions"), root.join("usr/local/share/xsessions")];
    for cand in desktop.session_candidates {
        for d in &dirs {
            if d.join(format!("{cand}.desktop")).is_file() {
                return Some((*cand).to_string());
            }
        }
    }
    for d in &dirs {
        if let Ok(rd) = std::fs::read_dir(d) {
            let mut names: Vec<String> = rd.flatten().filter_map(|e| {
                let n = e.file_name().to_string_lossy().to_string();
                n.strip_suffix(".desktop").map(|s| s.to_string())
            }).collect();
            names.sort();
            for stem in names {
                if stem == desktop_id || stem.starts_with(&format!("{desktop_id}-")) {
                    return Some(stem);
                }
            }
        }
    }
    None
}

pub fn render_lightdm_session(root: &Path, desktop_id: &str) -> String {
    let session = find_session_file(root, desktop_id)
        .or_else(|| find_desktop(desktop_id).and_then(|d| d.session_candidates.first().map(|s| s.to_string())))
        .unwrap_or_else(|| desktop_id.to_string());
    format!("[Seat:*]\nuser-session={session}\n")
}

pub fn human_size(n: u64) -> String {
    let units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let mut v = n as f64;
    for (i, u) in units.iter().enumerate() {
        if v < 1024.0 || i == units.len() - 1 {
            return if *u == "B" { format!("{v:.0} {u}") } else { format!("{v:.1} {u}") };
        }
        v /= 1024.0;
    }
    format!("{v:.1} TiB")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ManualPartition {
    pub device: String,
    pub role: String,
    pub format: bool,
    pub mountpoint: String,
}

impl Default for ManualPartition {
    fn default() -> Self {
        ManualPartition { device: String::new(), role: String::new(), format: true, mountpoint: String::new() }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct InstallConfig {
    pub disk: String,
    pub username: String,
    pub password: String,
    pub fullname: String,
    pub hostname: String,
    pub timezone: String,
    pub locale: String,
    pub keymap: String,
    pub desktop: String,
    pub display_manager: String,
    pub bootloader: String,
    pub efi: Option<bool>,
    pub filesystem: String,
    pub root_password: Option<String>,
    pub extra_packages: Vec<String>,
    pub source: Option<String>,
    pub source_dir: Option<String>,
    pub target_dir: Option<String>,
    pub offline: bool,
    pub skip_bootloader: bool,
    pub manual_partitions: Vec<ManualPartition>,
}

impl Default for InstallConfig {
    fn default() -> Self {
        InstallConfig {
            disk: String::new(), username: String::new(), password: String::new(), fullname: String::new(),
            hostname: "reichos".into(), timezone: "UTC".into(), locale: "en_US.UTF-8".into(), keymap: "us".into(),
            desktop: "xfce".into(), display_manager: "lightdm".into(), bootloader: "grub".into(), efi: None,
            filesystem: "ext4".into(), root_password: None, extra_packages: vec![], source: None, source_dir: None,
            target_dir: None, offline: false, skip_bootloader: false, manual_partitions: vec![],
        }
    }
}

impl InstallConfig {
    pub fn validate(&self) -> Vec<String> {
        let mut errors = Vec::new();
        if find_desktop(&self.desktop).is_none() {
            let ids: Vec<&str> = DESKTOPS.iter().map(|d| d.id).collect();
            errors.push(format!("unknown desktop '{}' (choose from {})", self.desktop, ids.join(", ")));
        }
        if find_dm(&self.display_manager).is_none() {
            let ids: Vec<&str> = DISPLAY_MANAGERS.iter().map(|d| d.id).collect();
            errors.push(format!("unknown display manager '{}' (choose from {})", self.display_manager, ids.join(", ")));
        }
        if self.bootloader != "grub" && self.bootloader != "refind" {
            errors.push(format!("unknown bootloader '{}' (choose from grub, refind)", self.bootloader));
        }
        if self.bootloader == "refind" && self.efi == Some(false) {
            errors.push("rEFInd requires UEFI boot mode (cannot be installed on BIOS)".into());
        }
        let manual = !self.manual_partitions.is_empty();
        if self.target_dir.is_none() && self.disk.is_empty() && !manual {
            errors.push("a target disk is required (or target_dir for testing)".into());
        }
        if manual {
            let roots = self.manual_partitions.iter().filter(|p| p.role == "root").count();
            if roots != 1 {
                errors.push("manual partitioning requires exactly one partition with role 'root'".into());
            }
            for p in &self.manual_partitions {
                if !matches!(p.role.as_str(), "root" | "efi" | "home" | "swap" | "biosboot") {
                    errors.push(format!("manual partition {} has unknown role '{}'", p.device, p.role));
                }
                if p.device.is_empty() || !p.device.starts_with('/') {
                    errors.push(format!("manual partition device must be an absolute path: '{}'", p.device));
                }
            }
        }
        if self.username.is_empty() {
            errors.push("username is required".into());
        } else if !valid_username(&self.username) {
            errors.push("username must match ^[a-z_][a-z0-9_-]{0,31}$".into());
        } else if is_reserved_user(&self.username) {
            errors.push(format!("username '{}' is reserved", self.username));
        }
        if self.password.is_empty() {
            errors.push("password is required".into());
        }
        if !valid_hostname(&self.hostname) {
            errors.push(format!("invalid hostname '{}'", self.hostname));
        }
        if !valid_locale(&self.locale) {
            errors.push(format!("invalid locale '{}'", self.locale));
        }
        if !valid_timezone(&self.timezone) {
            errors.push(format!("invalid timezone '{}'", self.timezone));
        }
        if !valid_keymap(&self.keymap) {
            errors.push(format!("invalid keymap '{}'", self.keymap));
        }
        if self.filesystem != "ext4" {
            errors.push("only the ext4 root filesystem is supported in 0.1".into());
        }
        for pkg in &self.extra_packages {
            if !valid_pkg_name(pkg) {
                errors.push(format!("invalid extra package name '{pkg}'"));
            }
        }
        errors
    }

    pub fn from_json_file(path: &str) -> Result<InstallConfig, String> {
        let text = std::fs::read_to_string(path).map_err(|e| format!("cannot read config {path}: {e}"))?;
        let val: Value = serde_json::from_str(&text).map_err(|e| format!("invalid JSON config {path}: {e}"))?;
        if !val.is_object() {
            return Err("installer config must be a JSON object".into());
        }
        let known: Vec<&str> = vec!["disk", "username", "password", "fullname", "hostname", "timezone", "locale", "keymap", "desktop", "display_manager", "bootloader", "efi", "filesystem", "root_password", "extra_packages", "source", "source_dir", "target_dir", "offline", "skip_bootloader", "manual_partitions"];
        let mut unknown: Vec<String> = val.as_object().unwrap().keys().filter(|k| !known.contains(&k.as_str())).cloned().collect();
        if !unknown.is_empty() {
            unknown.sort();
            return Err(format!("unknown config fields: {}", unknown.join(", ")));
        }
        serde_json::from_value(val).map_err(|e| format!("invalid install config: {e}"))
    }

    pub fn public_dict(&self) -> Value {
        let v = serde_json::to_value(self).unwrap_or(Value::Null);
        let mut obj = v.as_object().cloned().unwrap_or_default();
        obj.insert("password".into(), json!(if self.password.is_empty() { "" } else { "***" }));
        obj.insert("root_password".into(), if self.root_password.is_some() { json!("***") } else { Value::Null });
        Value::Object(obj)
    }
}

pub fn valid_pkg_name(s: &str) -> bool {
    let mut chars = s.chars();
    let Some(first) = chars.next() else { return false };
    if !(first.is_ascii_alphanumeric() || first == '@' || first == '_') { return false; }
    chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '@' | '.' | '_' | '+' | ':' | '-'))
}

fn valid_username(s: &str) -> bool {
    // ^[a-z_][a-z0-9_-]{0,31}$
    let chars: Vec<char> = s.chars().collect();
    if chars.is_empty() || chars.len() > 32 { return false; }
    let f = chars[0];
    if !(f.is_ascii_lowercase() || f == '_') { return false; }
    chars[1..].iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == '_' || *c == '-')
}

fn is_reserved_user(name: &str) -> bool {
    const RESERVED: &[&str] = &["root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data", "backup", "list", "irc", "gnats", "nobody", "systemd-network", "systemd-resolve", "systemd-timesync", "systemd-coredump", "dbus", "avahi", "colord", "polkitd", "rtkit", "usbmux", "sddm", "lightdm", "gdm", "geoclue", "flatpak", "tss", "uuidd", "greetd", "nm-openconnect", "nvidia-persistenced", "tor", "git", "http", "postgres", "redis", "reich"];
    RESERVED.contains(&name)
}

fn valid_hostname(s: &str) -> bool {
    // ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$
    let chars: Vec<char> = s.chars().collect();
    if chars.is_empty() || chars.len() > 63 { return false; }
    if !chars[0].is_ascii_alphanumeric() || !chars[chars.len() - 1].is_ascii_alphanumeric() { return false; }
    chars.iter().all(|c| c.is_ascii_alphanumeric() || *c == '-')
}

fn valid_locale(s: &str) -> bool {
    // ^[A-Za-z]{2,3}(_[A-Za-z]{2})?(\.[A-Za-z0-9-]+)?(@[A-Za-z0-9]+)?$
    let mut rest = s;
    let mut lang_len = 0;
    for c in rest.chars() {
        if c.is_ascii_alphabetic() && lang_len < 4 { lang_len += 1; } else { break; }
    }
    if !(2..=3).contains(&lang_len) { return false; }
    rest = &rest[lang_len..];
    if let Some(r) = rest.strip_prefix('_') {
        let bytes: Vec<char> = r.chars().collect();
        if bytes.len() < 2 || !bytes[0].is_ascii_alphabetic() || !bytes[1].is_ascii_alphabetic() { return false; }
        rest = &r[2..];
    }
    if let Some(r) = rest.strip_prefix('.') {
        let n = r.chars().take_while(|c| c.is_ascii_alphanumeric() || *c == '-').count();
        if n == 0 { return false; }
        rest = &r[n..];
    }
    if let Some(r) = rest.strip_prefix('@') {
        let n = r.chars().take_while(|c| c.is_ascii_alphanumeric()).count();
        if n == 0 { return false; }
        rest = &r[n..];
    }
    rest.is_empty()
}

fn valid_timezone(s: &str) -> bool {
    if s.is_empty() || s.contains("..") || s.starts_with('/') || s.ends_with('/') { return false; }
    s.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '+' | '-' | '/'))
}

fn valid_keymap(s: &str) -> bool {
    !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-'))
}
