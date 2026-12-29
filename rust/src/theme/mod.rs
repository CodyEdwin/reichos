//! reich-theme / reich-theme-manager backend: Athena design manager for XFCE 4 (Rust).

use serde_json::{json, Value};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone, Copy)]
pub struct Design {
    pub id: &'static str,
    pub name: &'static str,
    pub package: &'static str,
    pub gtk_theme: &'static str,
    pub icon_theme: &'static str,
    pub cursor_theme: &'static str,
    pub background: &'static str,
    pub colorbase: &'static str,
    pub xfwm_theme: &'static str,
    pub summary: &'static str,
    pub accent: &'static str,
    pub preview: Option<&'static str>,
    pub codium_theme: &'static str,
    pub kitty_theme: &'static str,
    pub tmux_theme: &'static str,
}

pub static DESIGNS: &[Design] = &[
    Design { id: "cyborg", name: "Cyborg", package: "athena-cyborg-design", gtk_theme: "Gruvbox-Dark", icon_theme: "Material-Black-Mango-Suru", cursor_theme: "Fuchsia-Pop", background: "/usr/share/backgrounds/athena/cyborg-gruv.png", colorbase: "gruvbox", xfwm_theme: "Everblush-xfwm", summary: "Gruvbox cyberpunk palette with warm accents and Material Suru icons.", accent: "#fabd2f", preview: Some("cyborg.jpg"), codium_theme: "Gruvbox Material Dark", kitty_theme: "gruvbox_dark.conf", tmux_theme: "gold" },
    Design { id: "frost", name: "Frost", package: "athena-frost-design", gtk_theme: "Tokyonight-Dark", icon_theme: "FairyWren_Dark", cursor_theme: "oreo_blue_cursors", background: "/usr/share/backgrounds/athena/frost-daughter.png", colorbase: "cyan", xfwm_theme: "Everblush-xfwm", summary: "Icy cyan Tokyo Night look paired with FairyWren dark icons.", accent: "#7dcfff", preview: None, codium_theme: "Tokyo Night Storm", kitty_theme: "Tokyo_Night_Storm.conf", tmux_theme: "sky" },
    Design { id: "graphite", name: "Graphite", package: "athena-graphite-design", gtk_theme: "Graphite-Rimless-Dark", icon_theme: "Tela-circle-black-dark", cursor_theme: "Bibata-Modern-Ice", background: "/usr/share/backgrounds/athena/arch-ascii.png", colorbase: "blue", xfwm_theme: "Everblush-xfwm", summary: "Minimal rimless Graphite dark theme with Tela circle icons.", accent: "#a6adc8", preview: Some("graphite.jpg"), codium_theme: "Just Black", kitty_theme: "Atom.conf", tmux_theme: "snow" },
    Design { id: "hackthebox", name: "Hack The Box", package: "athena-htb-design", gtk_theme: "Matrix-Dark", icon_theme: "Matrix-Sweet", cursor_theme: "Afterglow-Dracula-Green", background: "/usr/share/backgrounds/athena/hackthebox.png", colorbase: "green", xfwm_theme: "Everblush-xfwm", summary: "Green-on-black Matrix theme with Hack The Box branding.", accent: "#9fef00", preview: Some("hackthebox.jpg"), codium_theme: "Hack The Box", kitty_theme: "Box.conf", tmux_theme: "forest" },
    Design { id: "redmoon", name: "Red Moon", package: "athena-redmoon-design", gtk_theme: "Nightfox-Dark", icon_theme: "Material-Black-Cherry-Suru", cursor_theme: "Bibata-Modern-DarkRed", background: "/usr/share/backgrounds/athena/redmoon.png", colorbase: "red", xfwm_theme: "Everblush-xfwm", summary: "Dark crimson Nightfox palette with cherry Suru icons.", accent: "#e05a6d", preview: Some("redmoon.jpg"), codium_theme: "red-blood", kitty_theme: "CrayonPonyFish.conf", tmux_theme: "redwine" },
    Design { id: "samurai", name: "Samurai", package: "athena-samurai-design", gtk_theme: "Tokyonight-Dark", icon_theme: "Tokyonight-Dark", cursor_theme: "oreo_blue_cursors", background: "/usr/share/backgrounds/athena/samurai-girl.png", colorbase: "cyan", xfwm_theme: "Everblush-xfwm", summary: "Cold blue Tokyo Night design with matching Tokyonight icons.", accent: "#7aa2f7", preview: Some("samurai.jpg"), codium_theme: "Tokyo Night Storm", kitty_theme: "Tokyo_Night_Storm.conf", tmux_theme: "sky" },
    Design { id: "sweet", name: "Sweet", package: "athena-sweetdark-design", gtk_theme: "Sweet-Dark-v40", icon_theme: "candy-icons", cursor_theme: "oreo_spark_purple_cursors", background: "/usr/share/backgrounds/athena/neon-circle.png", colorbase: "purple", xfwm_theme: "Everblush-xfwm", summary: "Neon purple Sweet Dark theme with candy icons. Needs two AUR icon packages on plain Arch.", accent: "#d57bff", preview: Some("sweet.jpg"), codium_theme: "Radical", kitty_theme: "AdventureTime.conf", tmux_theme: "violet" },
    Design { id: "temple", name: "Temple", package: "athena-temple-design", gtk_theme: "Tokyonight-Dark", icon_theme: "FairyWren_Dark", cursor_theme: "oreo_blue_cursors", background: "/usr/share/backgrounds/athena/temple.png", colorbase: "cyan", xfwm_theme: "Everblush-xfwm", summary: "Athena's default cyan Temple theme with FairyWren icons.", accent: "#56b6c2", preview: Some("temple.jpg"), codium_theme: "Tokyo Night Storm", kitty_theme: "Tokyo_Night_Storm.conf", tmux_theme: "sky" },
];

fn normalize(s: &str) -> String {
    s.to_lowercase().chars().filter(|c| c.is_ascii_alphanumeric()).collect()
}

pub fn resolve_design(value: &str) -> Result<&'static Design, String> {
    if value.is_empty() {
        return Err("empty design name".into());
    }
    let n = normalize(value);
    for d in DESIGNS {
        let pkg_short = d.package.strip_suffix("-design").unwrap_or(d.package);
        let candidates = [d.id, d.name, d.package, pkg_short, d.gtk_theme];
        if candidates.iter().any(|c| normalize(c) == n) {
            return Ok(d);
        }
    }
    match n.as_str() {
        "htb" => Ok(&DESIGNS[3]),
        "sweetdark" | "sweetdarkv40" => Ok(&DESIGNS[6]),
        "red" => Ok(&DESIGNS[4]),
        _ => Err(format!("unknown design '{value}'; available: {}", DESIGNS.iter().map(|d| d.id).collect::<Vec<_>>().join(", "))),
    }
}

fn home_dir() -> PathBuf {
    PathBuf::from(env::var("HOME").unwrap_or_else(|_| "/root".into()))
}

fn config_home() -> PathBuf {
    env::var("XDG_CONFIG_HOME").ok().filter(|s| !s.is_empty()).map(PathBuf::from).unwrap_or_else(|| home_dir().join(".config"))
}

fn state_dir() -> PathBuf {
    config_home().join("reich-theme")
}

fn backup_dir() -> PathBuf {
    state_dir().join("backup")
}

fn run(args: &[&str]) -> (i32, String, String) {
    match Command::new(args[0]).args(&args[1..]).stdout(Stdio::piped()).stderr(Stdio::piped()).output() {
        Ok(o) => (o.status.code().unwrap_or(-1), String::from_utf8_lossy(&o.stdout).to_string(), String::from_utf8_lossy(&o.stderr).to_string()),
        Err(e) => (127, String::new(), e.to_string()),
    }
}

fn xfconf_available() -> bool {
    run(&["xfconf-query", "-c", "xsettings", "-l"]).0 == 0
}

fn xfconf_get(channel: &str, prop: &str) -> Option<String> {
    let (rc, out, _) = run(&["xfconf-query", "-c", channel, "-p", prop]);
    if rc == 0 { Some(out.trim_end_matches('\n').to_string()) } else { None }
}

fn xfconf_set(channel: &str, prop: &str, ptype: &str, value: &str) -> bool {
    if xfconf_get(channel, prop).is_some() {
        run(&["xfconf-query", "-c", channel, "-p", prop, "-s", value]).0 == 0
    } else {
        run(&["xfconf-query", "-c", channel, "-p", prop, "-n", "-t", ptype, "-s", value]).0 == 0
    }
}

fn xml_path(name: &str) -> PathBuf {
    config_home().join("xfce4/xfconf/xfce-perchannel-xml").join(name)
}

fn read_theme_name_from_xml() -> (Option<String>, Option<String>, Option<String>, Option<String>) {
    let text = fs::read_to_string(xml_path("xsettings.xml")).unwrap_or_default();
    let get = |prop: &str| -> Option<String> {
        for line in text.lines() {
            if line.contains(&format!("name=\"{prop}\"")) {
                if let Some(idx) = line.find("value=\"") {
                    let rest = &line[idx + 7..];
                    if let Some(end) = rest.find('"') {
                        return Some(rest[..end].to_string());
                    }
                }
            }
        }
        None
    };
    let theme = get("ThemeName");
    let icon = get("IconThemeName");
    let cursor = get("CursorThemeName");
    let xfwm_text = fs::read_to_string(xml_path("xfwm4.xml")).unwrap_or_default();
    let mut xfwm_theme = None;
    for line in xfwm_text.lines() {
        if line.contains("name=\"theme\"") {
            if let Some(idx) = line.find("value=\"") {
                let rest = &line[idx + 7..];
                if let Some(end) = rest.find('"') {
                    xfwm_theme = Some(rest[..end].to_string());
                }
            }
        }
    }
    (theme, icon, cursor, xfwm_theme)
}

fn current_values() -> (Option<String>, Option<String>, Option<String>, Option<String>) {
    if xfconf_available() {
        let theme = xfconf_get("xsettings", "/Net/ThemeName");
        let icon = xfconf_get("xsettings", "/Net/IconThemeName");
        let cursor = xfconf_get("xsettings", "/Gtk/CursorThemeName");
        let xfwm = xfconf_get("xfwm4", "/general/theme");
        if theme.is_some() {
            return (theme, icon, cursor, xfwm);
        }
    }
    read_theme_name_from_xml()
}

fn active_design() -> Option<&'static Design> {
    let (theme, icon, _, _) = current_values();
    let theme = theme?;
    // Prefer a design whose GTK theme matches; narrow with icon theme when several match.
    let mut matches: Vec<&'static Design> = DESIGNS.iter().filter(|d| d.gtk_theme == theme).collect();
    if matches.len() > 1 {
        if let Some(ic) = &icon {
            if let Some(exact) = matches.iter().find(|d| d.icon_theme == ic) {
                return Some(*exact);
            }
        }
    }
    matches.first().copied()
}

fn repo_configured() -> bool {
    if !Path::new("/var/lib/pacman/sync/athena.db").exists() {
        return false;
    }
    let conf = fs::read_to_string("/etc/pacman.conf").unwrap_or_default();
    let mut enabled = false;
    for line in conf.lines() {
        let t = line.trim();
        if t.starts_with('[') && t.ends_with(']') {
            enabled = t == "[athena]";
        }
    }
    enabled
}

fn package_version(package: &str) -> Option<String> {
    let (rc, out, _) = run(&["pacman", "-Q", package]);
    if rc != 0 { return None; }
    out.split_whitespace().nth(1).map(|s| s.to_string()).or(Some(String::new()))
}

fn repo_version(package: &str) -> Option<String> {
    let (rc, out, _) = run(&["pacman", "-Si", package]);
    if rc != 0 { return None; }
    for line in out.lines() {
        if let Some((k, v)) = line.split_once(':') {
            if k.trim() == "Version" {
                return Some(v.trim().to_string());
            }
        }
    }
    None
}

fn cmd_status() -> Result<(), String> {
    let (theme, icon, cursor, xfwm) = current_values();
    let active = active_design();
    println!("Athena repository configured: {}", if repo_configured() { "yes" } else { "no" });
    println!("Desktop session: XFCE4");
    match active {
        Some(d) => {
            println!("Active Athena design: {}", d.name);
            println!("  GTK theme:    {}", theme.as_deref().unwrap_or(d.gtk_theme));
            println!("  Icon theme:   {}", icon.as_deref().unwrap_or(d.icon_theme));
            println!("  Cursor theme: {}", cursor.as_deref().unwrap_or(d.cursor_theme));
            println!("  xfwm4 theme:  {}", xfwm.as_deref().unwrap_or(d.xfwm_theme));
        }
        None => {
            println!("Active Athena design: None (custom or unknown theme)");
            println!("  GTK theme:    {}", theme.as_deref().unwrap_or("unknown"));
            println!("  Icon theme:   {}", icon.as_deref().unwrap_or("unknown"));
            println!("  Cursor theme: {}", cursor.as_deref().unwrap_or("unknown"));
            println!("  xfwm4 theme:  {}", xfwm.as_deref().unwrap_or("unknown"));
        }
    }
    println!("Backup available for restore: {}", if backup_dir().join("state.json").is_file() { "yes" } else { "no" });
    Ok(())
}

fn cmd_list(as_json: bool) -> Result<(), String> {
    let active = active_design().map(|d| d.id);
    let configured = repo_configured();
    let mut rows = Vec::new();
    for d in DESIGNS {
        let installed = package_version(d.package);
        let is_active = active == Some(d.id);
        let (status, version) = match &installed {
            Some(v) if is_active => ("active".to_string(), Some(v.clone())),
            Some(v) => (format!("installed ({v})"), Some(v.clone())),
            None if configured => match repo_version(d.package) {
                Some(v) => (format!("available ({v})"), Some(v)),
                None => ("unavailable".to_string(), None),
            },
            None => ("unavailable (Athena repo not enabled)".to_string(), None),
        };
        rows.push(json!({
            "id": d.id, "name": d.name, "package": d.package, "installed": installed.is_some(),
            "active": is_active, "available": configured && repo_version(d.package).is_some(),
            "version": version, "status": status, "summary": d.summary, "accent": d.accent,
            "preview": d.preview, "background": d.background,
        }));
    }
    if as_json {
        println!("{}", serde_json::to_string_pretty(&rows).unwrap_or_default());
        return Ok(());
    }
    println!("{:<11} {:<13} {:<24} {}", "ID", "NAME", "PACKAGE", "STATUS");
    for r in &rows {
        let id = r["id"].as_str().unwrap_or("");
        let name = r["name"].as_str().unwrap_or("");
        let pkg = r["package"].as_str().unwrap_or("");
        let status = r["status"].as_str().unwrap_or("");
        println!("{:<11} {:<13} {:<24} {}", id, name, pkg, status);
    }
    Ok(())
}

fn set_ini_key(path: &Path, section: &str, key: &str, value: &str) -> Result<(), String> {
    let mut lines: Vec<String> = fs::read_to_string(path).map(|s| s.lines().map(|l| l.to_string()).collect()).unwrap_or_default();
    if lines.is_empty() {
        lines.push(format!("[{section}]"));
    }
    let mut in_section = false;
    let mut found_section = false;
    let mut replaced = false;
    let mut out: Vec<String> = Vec::new();
    for line in lines {
        let t = line.trim();
        if t.starts_with('[') && t.ends_with(']') {
            if in_section && !replaced {
                out.push(format!("{key} = {value}"));
                replaced = true;
            }
            in_section = t == format!("[{section}]");
            if in_section { found_section = true; }
            out.push(line);
            continue;
        }
        if in_section {
            if let Some((k, _)) = t.split_once('=') {
                if k.trim() == key {
                    out.push(format!("{key} = {value}"));
                    replaced = true;
                    continue;
                }
            }
        }
        out.push(line);
    }
    if in_section && !replaced {
        out.push(format!("{key} = {value}"));
        replaced = true;
    }
    if !found_section {
        out.push(format!("[{section}]"));
        out.push(format!("{key} = {value}"));
    }
    if let Some(parent) = path.parent() { fs::create_dir_all(parent).map_err(|e| e.to_string())?; }
    fs::write(path, out.join("\n") + "\n").map_err(|e| e.to_string())
}

fn xml_set_simple(file: &Path, prop: &str, value: &str, ptype: &str) -> Result<(), String> {
    let mut text = fs::read_to_string(file).unwrap_or_default();
    if text.is_empty() {
        if let Some(parent) = file.parent() { let _ = fs::create_dir_all(parent); }
        text = format!("<?xml version=\"1.1\" encoding=\"UTF-8\"?>\n\n<channel name=\"{}\" version=\"1.0\">\n</channel>\n", file.file_stem().map(|s| s.to_string_lossy().replace(".xml", "")).unwrap_or_default());
    }
    let mut lines: Vec<String> = text.lines().map(|l| l.to_string()).collect();
    let mut replaced = false;
    for line in lines.iter_mut() {
        if line.contains(&format!("name=\"{prop}\"")) && line.contains("value=\"") {
            let indent: String = line.chars().take_while(|c| *c == ' ').collect();
            *line = format!("{indent}<property name=\"{prop}\" type=\"{ptype}\" value=\"{value}\"/>");
            replaced = true;
        }
    }
    if !replaced {
        if let Some(pos) = lines.iter().position(|l| l.contains("</channel>")) {
            lines.insert(pos, format!("  <property name=\"{prop}\" type=\"{ptype}\" value=\"{value}\"/>"));
        }
    }
    fs::write(file, lines.join("\n") + "\n").map_err(|e| e.to_string())
}

fn snapshot_file(rel: &str) -> Result<(), String> {
    let src = config_home().join(rel);
    if !src.is_file() { return Ok(()); }
    let dst = backup_dir().join(rel);
    if let Some(p) = dst.parent() { fs::create_dir_all(p).map_err(|e| e.to_string())?; }
    fs::copy(&src, &dst).map_err(|e| e.to_string())?;
    Ok(())
}

fn create_backup() -> Result<(), String> {
    let state = backup_dir().join("state.json");
    if state.is_file() {
        return Ok(()); // keep the first (pre-Athena) snapshot
    }
    fs::create_dir_all(backup_dir()).map_err(|e| e.to_string())?;
    for rel in [
        "xfce4/xfconf/xfce-perchannel-xml/xsettings.xml",
        "xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml",
        "xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml",
        "gtk-3.0/settings.ini",
        "gtk-4.0/settings.ini",
    ] {
        snapshot_file(rel)?;
    }
    let (theme, icon, cursor, xfwm) = current_values();
    let mut desktop_props = serde_json::Map::new();
    if xfconf_available() {
        let (_, out, _) = run(&["xfconf-query", "-c", "xfce4-desktop", "-l"]);
        for prop in out.lines() {
            if prop.ends_with("/last-image") || prop.ends_with("/image-style") {
                if let Some(v) = xfconf_get("xfce4-desktop", prop) {
                    desktop_props.insert(prop.to_string(), json!(v));
                }
            }
        }
    }
    let state_json = json!({
        "created": chrono_now(),
        "xfconf": {
            "theme": theme, "icon": icon, "cursor": cursor, "xfwm": xfwm, "desktop": desktop_props,
        }
    });
    fs::write(&state, serde_json::to_string_pretty(&state_json).unwrap_or_default()).map_err(|e| e.to_string())?;
    Ok(())
}

fn chrono_now() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn apply_design(design: &Design) -> Result<(), String> {
    if package_version(design.package).is_none() {
        return Err(format!("{} is not installed. Run: reich-theme install {}", design.package, design.id));
    }
    create_backup()?;
    let have_xfconf = xfconf_available();
    if have_xfconf {
        xfconf_set("xsettings", "/Net/ThemeName", "string", design.gtk_theme);
        xfconf_set("xsettings", "/Net/IconThemeName", "string", design.icon_theme);
        xfconf_set("xsettings", "/Gtk/CursorThemeName", "string", design.cursor_theme);
        xfconf_set("xfwm4", "/general/theme", "string", design.xfwm_theme);
        let (_, out, _) = run(&["xfconf-query", "-c", "xfce4-desktop", "-l"]);
        let mut set_any = false;
        for prop in out.lines() {
            if prop.ends_with("/last-image") {
                xfconf_set("xfce4-desktop", prop, "string", design.background);
                let style_prop = format!("{}/image-style", prop.trim_end_matches("/last-image"));
                xfconf_set("xfce4-desktop", &style_prop, "int", "5");
                set_any = true;
            }
        }
        if !set_any {
            for mon in ["monitor0", "monitorVirtual-1", "monitorVGA-1", "monitorQXL-0"] {
                let p = format!("/backdrop/screen0/{mon}/workspace0/last-image");
                xfconf_set("xfce4-desktop", &p, "string", design.background);
            }
        }
    } else {
        let xsettings = xml_path("xsettings.xml");
        xml_set_simple(&xsettings, "ThemeName", design.gtk_theme, "string")?;
        xml_set_simple(&xsettings, "IconThemeName", design.icon_theme, "string")?;
        xml_set_simple(&xsettings, "CursorThemeName", design.cursor_theme, "string")?;
        xml_set_simple(&xml_path("xfwm4.xml"), "theme", design.xfwm_theme, "string")?;
        let desktop = xml_path("xfce4-desktop.xml");
        if let Ok(text) = fs::read_to_string(&desktop) {
            let mut lines: Vec<String> = Vec::new();
            for line in text.lines() {
                let mut l = line.to_string();
                if l.contains("name=\"last-image\"") && l.contains("value=\"") {
                    let indent: String = l.chars().take_while(|c| *c == ' ').collect();
                    l = format!("{indent}<property name=\"last-image\" type=\"string\" value=\"{}\"/>", design.background);
                }
                lines.push(l);
            }
            let _ = fs::write(&desktop, lines.join("\n") + "\n");
        }
    }
    // GTK settings files (used by apps and read by some GTK versions).
    let gtk3 = config_home().join("gtk-3.0/settings.ini");
    set_ini_key(&gtk3, "Settings", "gtk-theme-name", design.gtk_theme)?;
    set_ini_key(&gtk3, "Settings", "gtk-icon-theme-name", design.icon_theme)?;
    set_ini_key(&gtk3, "Settings", "gtk-cursor-theme-name", design.cursor_theme)?;
    set_ini_key(&gtk3, "Settings", "gtk-application-prefer-dark-theme", "1")?;
    let gtk4 = config_home().join("gtk-4.0/settings.ini");
    set_ini_key(&gtk4, "Settings", "gtk-theme-name", design.gtk_theme)?;
    set_ini_key(&gtk4, "Settings", "gtk-icon-theme-name", design.icon_theme)?;
    set_ini_key(&gtk4, "Settings", "gtk-cursor-theme-name", design.cursor_theme)?;
    set_ini_key(&gtk4, "Settings", "gtk-application-prefer-dark-theme", "1")?;
    Ok(())
}

fn restore_backup() -> Result<(), String> {
    let state_path = backup_dir().join("state.json");
    if !state_path.is_file() {
        return Err("No Reich theme backup was found.".into());
    }
    for rel in [
        "xfce4/xfconf/xfce-perchannel-xml/xsettings.xml",
        "xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml",
        "xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml",
        "gtk-3.0/settings.ini",
        "gtk-4.0/settings.ini",
    ] {
        let src = backup_dir().join(rel);
        if src.is_file() {
            let dst = config_home().join(rel);
            if let Some(p) = dst.parent() { let _ = fs::create_dir_all(p); }
            fs::copy(&src, &dst).map_err(|e| e.to_string())?;
        }
    }
    // Restore live xfconf values when a session is running.
    if xfconf_available() {
        if let Ok(v) = serde_json::from_str::<Value>(&fs::read_to_string(&state_path).unwrap_or_default()) {
            let x = v.get("xfconf").cloned().unwrap_or(Value::Null);
            if let Some(t) = x.get("theme").and_then(|v| v.as_str()) { xfconf_set("xsettings", "/Net/ThemeName", "string", t); }
            if let Some(t) = x.get("icon").and_then(|v| v.as_str()) { xfconf_set("xsettings", "/Net/IconThemeName", "string", t); }
            if let Some(t) = x.get("cursor").and_then(|v| v.as_str()) { xfconf_set("xsettings", "/Gtk/CursorThemeName", "string", t); }
            if let Some(t) = x.get("xfwm").and_then(|v| v.as_str()) { xfconf_set("xfwm4", "/general/theme", "string", t); }
            if let Some(obj) = x.get("desktop").and_then(|v| v.as_object()) {
                for (k, v) in obj {
                    if v.is_string() {
                        let ty = if k.ends_with("image-style") { "int" } else { "string" };
                        xfconf_set("xfce4-desktop", k, ty, v.as_str().unwrap_or(""));
                    }
                }
            }
        }
    }
    let _ = fs::remove_dir_all(backup_dir());
    Ok(())
}

fn install_design(design: &Design) -> Result<(), String> {
    if package_version(design.package).is_some() {
        println!("{} is already installed.", design.package);
        return Ok(());
    }
    if !repo_configured() {
        return Err(format!("{} was not found in the Athena repository. Enable the repo first (/etc/pacman.conf [athena] and pacman -Sy).", design.package));
    }
    let euid = unsafe { libc::geteuid() };
    let mut prefix: Vec<String> = Vec::new();
    if euid != 0 {
        let sudo_n = run(&["sudo", "-n", "true"]).0 == 0;
        if sudo_n {
            prefix = vec!["sudo".into(), "-n".into()];
        } else if (env::var("DISPLAY").map(|v| !v.is_empty()).unwrap_or(false) || env::var("WAYLAND_DISPLAY").map(|v| !v.is_empty()).unwrap_or(false)) && run(&["which", "pkexec"]).0 == 0 {
            prefix = vec!["pkexec".into()];
        } else {
            prefix = vec!["sudo".into()];
        }
    }
    let mut cmd: Vec<String> = prefix;
    cmd.extend(["pacman".into(), "-S".into(), "--needed".into(), "--noconfirm".into(), design.package.into()]);
    println!("$ {}", cmd.join(" "));
    let status = Command::new(&cmd[0]).args(&cmd[1..]).status().map_err(|e| format!("cannot run {}: {e}", cmd[0]))?;
    if !status.success() {
        return Err(format!("pacman failed to install {} (exit {:?})", design.package, status.code()));
    }
    if package_version(design.package).is_none() {
        return Err(format!("{} is still not installed after pacman", design.package));
    }
    println!("Installed {}.", design.package);
    Ok(())
}

fn find_gui() -> Option<PathBuf> {
    if let Ok(p) = env::var("REICHOS_THEME_MANAGER_GUI") {
        let pb = PathBuf::from(p);
        if pb.is_file() { return Some(pb); }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            let p = dir.join("reich-theme-manager");
            if p.is_file() { return Some(p); }
        }
    }
    if let Ok(path) = env::var("PATH") {
        for d in path.split(':') {
            let p = Path::new(d).join("reich-theme-manager");
            if p.is_file() { return Some(p); }
        }
    }
    None
}

fn run_gui() -> i32 {
    match find_gui() {
        Some(g) => match Command::new(&g).status() {
            Ok(s) => s.code().unwrap_or(0),
            Err(e) => { eprintln!("error: cannot launch Reich Theme Manager GUI: {e}"); 1 }
        },
        None => { eprintln!("error: reich-theme-manager GUI binary not found"); 1 }
    }
}

pub fn main() -> i32 {
    crate::common::init();
    main_args(std::env::args().skip(1).collect())
}

pub fn main_args(args: Vec<String>) -> i32 {
    if args.is_empty() {
        return run_gui();
    }
    let cmd = args[0].as_str();
    let rest: Vec<String> = args[1..].to_vec();
    let res: Result<(), String> = match cmd {
        "-h" | "--help" | "help" => { print!("{HELP}"); Ok(()) }
        "-V" | "--version" | "version" => { println!("reich-theme {VERSION}"); Ok(()) }
        "gui" => return run_gui(),
        "status" => cmd_status(),
        "list" => cmd_list(rest.iter().any(|a| a == "--json")),
        "apply" => {
            let auto = rest.iter().any(|a| a == "--auto");
            if auto {
                let active = active_design();
                let pick = active.or_else(|| DESIGNS.iter().find(|d| package_version(d.package).is_some()));
                match pick {
                    Some(d) => apply_design(d).map(|_| println!("Applied {} ({}).", d.name, d.gtk_theme)),
                    None => Err("no Athena design package is installed".into()),
                }
            } else if let Some(target) = rest.first() {
                resolve_design(target).and_then(|d| apply_design(d).map(|_| println!("Applied {} ({}).", d.name, d.gtk_theme)))
            } else {
                Err("specify a design, e.g. 'reich-theme apply temple', or use --auto".into())
            }
        }
        "use" => match rest.first() {
            Some(target) => resolve_design(target).and_then(|d| {
                if package_version(d.package).is_none() { install_design(d)?; }
                apply_design(d).map(|_| println!("Applied {} ({}).", d.name, d.gtk_theme))
            }),
            None => Err("usage: reich-theme use <design>".into()),
        },
        "install" => match rest.first() {
            Some(target) => resolve_design(target).and_then(install_design),
            None => Err("usage: reich-theme install <design>".into()),
        },
        "restore" => restore_backup().map(|_| println!("Restored previous XFCE settings.")),
        other if !other.starts_with('-') => resolve_design(other).and_then(|d| {
            if package_version(d.package).is_none() { install_design(d)?; }
            apply_design(d).map(|_| println!("Applied {} ({}).", d.name, d.gtk_theme))
        }),
        other => Err(format!("unknown command {other}")),
    };
    match res {
        Ok(()) => 0,
        Err(e) => { eprintln!("error: {e}"); 1 }
    }
}

const HELP: &str = "usage: reich-theme <command> [args]\n\ncommands:\n  list [--json]        list Athena designs and their status\n  status               show the current XFCE theme and backup state\n  install <design>     install a design package from the Athena repo\n  apply <design>       apply an installed design (or --auto)\n  use <design>         install if needed, then apply\n  restore              restore the backup made before the first apply\n  gui                  launch the graphical Reich Theme Manager\n  <design>             shorthand for 'use <design>'\n  version              print version\n";

#[allow(dead_code)]
fn _unused() {
    let _ = Command::new("true").stdin(Stdio::null());
}
