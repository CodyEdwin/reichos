//! Command line front-end and partition helper commands for reichos-installer.

use crate::installer::backend::{install, partition_path};
use crate::installer::{
    find_desktop, find_dm, human_size, InstallConfig, ManualPartition, DESKTOPS,
    DISPLAY_MANAGERS, VERSION,
};
use serde_json::{json, Value};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const HELP: &str = "usage: reichos-installer [options]\n\nInstall ReichOS to a disk. Run without arguments on a live desktop to open the GUI.\n\nOptions:\n  --gui / --cli            Force GUI or non-interactive CLI\n  --config FILE            JSON install configuration\n  --disk DEV               Target disk to erase and install to\n  --target-dir DIR         Install into an existing directory (testing)\n  --source FILE            airootfs.sfs path (default: auto-detect live image)\n  --source-dir DIR         Copy root filesystem from a directory (testing)\n  --username NAME          Name of the first user\n  --fullname NAME          Full name for the first user\n  --password PW            Password for the first user (or --password-file)\n  --root-password PW       Root password (default: root stays locked)\n  --hostname NAME          Hostname (default: reichos)\n  --timezone TZ            Timezone (default: UTC)\n  --locale LOCALE          Locale (default: en_US.UTF-8)\n  --keymap KEYMAP          Console keymap (default: us)\n  --desktop ID             xfce|plasma|gnome|cinnamon|mate|lxqt|budgie|i3\n  --display-manager ID     lightdm|sddm|gdm|lxdm|greetd\n  --bootloader ID          grub|refind (default: grub; refind requires UEFI)\n  --manual-partition SPEC  device:role[:format] (role efi|root|home|swap; repeatable)\n  --extra-package PKG      Additional package to install (repeatable)\n  --efi / --bios           Force boot mode\n  --offline                Refuse network package installation\n  --skip-bootloader        Do not install a bootloader (testing)\n  --yes                    Confirm destructive installation without prompting\n  --json                   Print final result as JSON\n  --list-disks | --list-disks-json\n  --list-partitions-json DEV\n  --part-wipe DEV | --part-add DEV SIZE_MIB ROLE | --part-delete DEV PARTN\n  --list-desktops | --list-dms\n  --version\n";

fn run(args: &[&str]) -> (i32, String, String) {
    let mut c = Command::new(args[0]);
    c.args(&args[1..]);
    c.stdout(Stdio::piped()).stderr(Stdio::piped());
    match c.output() {
        Ok(o) => (o.status.code().unwrap_or(-1), String::from_utf8_lossy(&o.stdout).to_string(), String::from_utf8_lossy(&o.stderr).to_string()),
        Err(e) => (127, String::new(), e.to_string()),
    }
}

fn run_input(args: &[&str], input: &str) -> (i32, String, String) {
    let mut c = Command::new(args[0]);
    c.args(&args[1..]);
    c.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    match c.spawn() {
        Ok(mut child) => {
            if let Some(mut si) = child.stdin.take() { let _ = si.write_all(input.as_bytes()); }
            match child.wait_with_output() {
                Ok(o) => (o.status.code().unwrap_or(-1), String::from_utf8_lossy(&o.stdout).to_string(), String::from_utf8_lossy(&o.stderr).to_string()),
                Err(e) => (1, String::new(), e.to_string()),
            }
        }
        Err(e) => (127, String::new(), e.to_string()),
    }
}

pub fn list_disks(include_loops: bool) -> Vec<Value> {
    let (rc, out, _) = run(&["lsblk", "-J", "-b", "-d", "-o", "NAME,PATH,SIZE,MODEL,TYPE,TRAN,RM"]);
    if rc != 0 { return vec![]; }
    let val: Value = serde_json::from_str(&out).unwrap_or(Value::Null);
    let mut disks = Vec::new();
    let Some(arr) = val.get("blockdevices").and_then(|v| v.as_array()) else { return vec![] };
    for dev in arr {
        let typ = dev.get("type").and_then(|v| v.as_str()).unwrap_or("");
        if typ != "disk" { continue; }
        let name = dev.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if !include_loops && (name.starts_with("loop") || name.starts_with("ram") || name.starts_with("zram") || name.starts_with("sr")) { continue; }
        let path = dev.get("path").and_then(|v| v.as_str()).map(|s| s.to_string()).unwrap_or_else(|| format!("/dev/{name}"));
        let size = match dev.get("size") { Some(Value::Number(n)) => n.as_u64().unwrap_or(0), Some(Value::String(s)) => s.parse().unwrap_or(0), _ => 0 };
        let model = dev.get("model").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        let transport = dev.get("tran").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let removable = match dev.get("rm") { Some(Value::Bool(b)) => *b, Some(Value::Number(n)) => n.as_i64().unwrap_or(0) != 0, Some(Value::String(s)) => s == "1" || s == "true", _ => false };
        disks.push(json!({"name": name, "path": path, "size": size, "model": model, "transport": transport, "removable": removable, "type": typ}));
    }
    disks
}

pub fn list_partitions(disk: &str) -> Result<Value, String> {
    let (rc, out, err) = run(&["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,FSTYPE,TYPE,PARTTYPE,PARTN,MOUNTPOINT,LABEL", disk]);
    if rc != 0 { return Err(format!("lsblk failed for {disk}: {}", err.trim())); }
    let val: Value = serde_json::from_str(&out).map_err(|e| e.to_string())?;
    let mut parts = Vec::new();
    fn collect(node: &Value, parts: &mut Vec<Value>) {
        if node.get("type").and_then(|v| v.as_str()) == Some("part") {
            let size = match node.get("size") { Some(Value::Number(n)) => n.as_u64().unwrap_or(0), Some(Value::String(s)) => s.parse().unwrap_or(0), _ => 0 };
            let partn = match node.get("partn") { Some(Value::Number(n)) => n.as_u64().unwrap_or(0), Some(Value::String(s)) => s.parse().unwrap_or(0), _ => 0 };
            parts.push(json!({
                "name": node.get("name").cloned().unwrap_or(Value::Null),
                "path": node.get("path").cloned().unwrap_or(Value::Null),
                "size": size,
                "fstype": node.get("fstype").cloned().unwrap_or(Value::Null),
                "parttype": node.get("parttype").cloned().unwrap_or(Value::Null),
                "number": partn,
                "mountpoint": node.get("mountpoint").cloned().unwrap_or(Value::Null),
                "label": node.get("label").cloned().unwrap_or(Value::Null),
            }));
        }
        if let Some(children) = node.get("children").and_then(|v| v.as_array()) {
            for c in children { collect(c, parts); }
        }
    }
    if let Some(arr) = val.get("blockdevices").and_then(|v| v.as_array()) {
        for dev in arr { collect(dev, &mut parts); }
    }
    Ok(Value::Array(parts))
}

fn role_guid(role: &str) -> Result<&'static str, String> {
    match role {
        "efi" => Ok("C12A7328-F81F-11D2-BA4B-00A0C93EC93B"),
        "swap" => Ok("0657FD6D-A4AB-43C4-84E5-0933C84B4F4F"),
        "root" | "home" | "linux" => Ok("0FC63DAF-8483-4772-8E79-3D69D8477DE4"),
        "biosboot" => Ok("21686148-6449-6E6F-744E-656564454649"),
        _ => Err(format!("unknown partition role '{role}' (use efi, root, home, swap, biosboot or linux)")),
    }
}

fn check_block(dev: &str) -> Result<(), String> {
    use std::os::unix::fs::FileTypeExt;
    let md = fs::metadata(dev).map_err(|_| format!("device does not exist: {dev}"))?;
    if !md.file_type().is_block_device() { return Err(format!("not a block device: {dev}")); }
    Ok(())
}

fn reread(disk: &str) {
    let _ = run(&["partprobe", disk]);
    let _ = run(&["partx", "-u", disk]);
}

fn part_wipe(disk: &str) -> Result<Value, String> {
    check_block(disk)?;
    let _ = run(&["wipefs", "-a", disk]);
    let (rc, _, err) = run_input(&["sfdisk", "--wipe", "always", "--wipe-partitions", "always", disk], "label: gpt\n");
    if rc != 0 { return Err(format!("sfdisk failed: {}", err.trim())); }
    reread(disk);
    Ok(json!({"ok": true, "disk": disk}))
}

fn part_add(disk: &str, size_mib: u64, role: &str) -> Result<Value, String> {
    check_block(disk)?;
    let guid = role_guid(role)?;
    let before: Vec<String> = list_partitions(disk).ok().and_then(|v| v.as_array().cloned()).map(|a| a.iter().filter_map(|p| p.get("path").and_then(|x| x.as_str()).map(|s| s.to_string())).collect()).unwrap_or_default();
    let line = if size_mib > 0 { format!("size={size_mib}M, type={guid}\n") } else { format!("type={guid}\n") };
    let (rc, _, err) = run_input(&["sfdisk", "--append", disk], &line);
    if rc != 0 { return Err(format!("sfdisk --append failed: {}", err.trim())); }
    reread(disk);
    let mut after: Vec<String> = Vec::new();
    for _ in 0..50 {
        if let Ok(v) = list_partitions(disk) {
            after = v.as_array().cloned().unwrap_or_default().iter().filter_map(|p| p.get("path").and_then(|x| x.as_str()).map(|s| s.to_string())).collect();
        }
        if after.iter().any(|p| !before.contains(p)) { break; }
        std::thread::sleep(Duration::from_millis(100));
    }
    let new_dev = after.iter().find(|p| !before.contains(p)).cloned();
    Ok(json!({"ok": true, "disk": disk, "device": new_dev, "partitions": after}))
}

fn part_delete(disk: &str, partn: u32) -> Result<Value, String> {
    check_block(disk)?;
    let (rc, _, err) = run(&["sfdisk", "--delete", disk, &partn.to_string()]);
    if rc != 0 { return Err(format!("sfdisk --delete failed: {}", err.trim())); }
    reread(disk);
    Ok(json!({"ok": true, "disk": disk, "deleted": partn}))
}

fn parse_manual_spec(spec: &str) -> Result<ManualPartition, String> {
    let parts: Vec<&str> = spec.split(':').collect();
    if parts.len() < 2 { return Err(format!("invalid manual partition spec '{spec}' (use device:role[:format])")); }
    let device = parts[0].to_string();
    let role = parts[1].to_string();
    let format = if parts.len() >= 3 { !matches!(parts[2].to_ascii_lowercase().as_str(), "0" | "false" | "no" | "keep") } else { true };
    Ok(ManualPartition { device, role, format, mountpoint: String::new() })
}

struct Parsed {
    gui: bool,
    cli: bool,
    config: Option<String>,
    yes: bool,
    json: bool,
    dry_chroot: bool,
    list_disks: bool,
    list_disks_json: bool,
    list_desktops: bool,
    list_dms: bool,
    list_partitions_json: Option<String>,
    part_wipe: Option<String>,
    part_add: Option<(String, u64, String)>,
    part_delete: Option<(String, u32)>,
    overrides: Vec<(String, Value)>,
    manual: Vec<ManualPartition>,
    password_file: Option<String>,
    extra: Vec<String>,
    show_help: bool,
    show_version: bool,
    config_flags: bool,
}

fn parse_args(argv: &[String]) -> Result<Parsed, String> {
    let mut p = Parsed { gui: false, cli: false, config: None, yes: false, json: false, dry_chroot: false, list_disks: false, list_disks_json: false, list_desktops: false, list_dms: false, list_partitions_json: None, part_wipe: None, part_add: None, part_delete: None, overrides: Vec::new(), manual: Vec::new(), password_file: None, extra: Vec::new(), show_help: false, show_version: false, config_flags: false };
    let mut i = 0usize;
    let next = |i: &mut usize, flag: &str| -> Result<String, String> {
        *i += 1;
        if *i >= argv.len() { return Err(format!("{flag} requires an argument")); }
        Ok(argv[*i].clone())
    };
    while i < argv.len() {
        let a = argv[i].as_str();
        match a {
            "-h" | "--help" => p.show_help = true,
            "--version" => p.show_version = true,
            "--gui" => { p.gui = true; p.config_flags = true; }
            "--cli" => { p.cli = true; p.config_flags = true; }
            "--yes" => p.yes = true,
            "--json" => p.json = true,
            "--dry-chroot" => p.dry_chroot = true,
            "--offline" => p.overrides.push(("offline".into(), json!(true))),
            "--skip-bootloader" => p.overrides.push(("skip_bootloader".into(), json!(true))),
            "--efi" => p.overrides.push(("efi".into(), json!(true))),
            "--bios" => p.overrides.push(("efi".into(), json!(false))),
            "--list-disks" => p.list_disks = true,
            "--list-disks-json" => p.list_disks_json = true,
            "--list-desktops" => p.list_desktops = true,
            "--list-dms" => p.list_dms = true,
            "--list-partitions-json" => { p.list_partitions_json = Some(next(&mut i, a)?); }
            "--part-wipe" => { p.part_wipe = Some(next(&mut i, a)?); }
            "--part-add" => {
                let disk = next(&mut i, a)?;
                let size = next(&mut i, a)?;
                let role = next(&mut i, a)?;
                let mb: u64 = size.parse().map_err(|_| format!("invalid size '{size}' (MiB)"))?;
                p.part_add = Some((disk, mb, role));
            }
            "--part-delete" => {
                let disk = next(&mut i, a)?;
                let n = next(&mut i, a)?;
                let n: u32 = n.parse().map_err(|_| format!("invalid partition number '{n}'"))?;
                p.part_delete = Some((disk, n));
            }
            "--config" => { p.config = Some(next(&mut i, a)?); p.config_flags = true; }
            "--disk" => { p.overrides.push(("disk".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--target-dir" => { p.overrides.push(("target_dir".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--source" => { p.overrides.push(("source".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--source-dir" => { p.overrides.push(("source_dir".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--username" => { p.overrides.push(("username".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--fullname" => { p.overrides.push(("fullname".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--password" => { p.overrides.push(("password".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--password-file" => { p.password_file = Some(next(&mut i, a)?); p.config_flags = true; }
            "--root-password" => { p.overrides.push(("root_password".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--hostname" => { p.overrides.push(("hostname".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--timezone" => { p.overrides.push(("timezone".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--locale" => { p.overrides.push(("locale".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--keymap" => { p.overrides.push(("keymap".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--desktop" => { p.overrides.push(("desktop".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--display-manager" => { p.overrides.push(("display_manager".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--bootloader" => { p.overrides.push(("bootloader".into(), json!(next(&mut i, a)?))); p.config_flags = true; }
            "--extra-package" => { p.extra.push(next(&mut i, a)?); p.config_flags = true; }
            "--manual-partition" => { p.manual.push(parse_manual_spec(&next(&mut i, a)?)?); p.config_flags = true; }
            other => {
                if let Some((k, v)) = other.strip_prefix("--").and_then(|s| s.split_once('=')) {
                    match k {
                        "config" => { p.config = Some(v.to_string()); p.config_flags = true; }
                        "disk" | "target-dir" | "source" | "source-dir" | "username" | "fullname" | "password" | "root-password" | "hostname" | "timezone" | "locale" | "keymap" | "desktop" | "display-manager" | "bootloader" => {
                            p.overrides.push((k.replace('-', "_"), json!(v)));
                            p.config_flags = true;
                        }
                        "extra-package" => { p.extra.push(v.to_string()); p.config_flags = true; }
                        "manual-partition" => { p.manual.push(parse_manual_spec(v)?); p.config_flags = true; }
                        _ => return Err(format!("unknown option {other}")),
                    }
                } else {
                    return Err(format!("unknown option {other}"));
                }
            }
        }
        i += 1;
    }
    Ok(p)
}

fn print_desktops() {
    println!("Desktop environments:");
    for d in DESKTOPS {
        println!("  {:<10} {}{}", d.id, d.name, if d.included { " (included offline)" } else { " (download required)" });
        println!("             {}", d.description);
    }
    println!("\nBootloaders:");
    println!("  {:<10} GRUB (BIOS + UEFI)", "grub");
    println!("  {:<10} rEFInd (UEFI only)", "refind");
    println!("\nDisplay managers:");
    for m in DISPLAY_MANAGERS {
        println!("  {:<10} {}{}", m.id, m.name, if m.included { " (included offline)" } else { " (download required)" });
        println!("             {}", m.description);
    }
}

fn find_gui_binary() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("REICHOS_INSTALLER_GUI") {
        let pb = PathBuf::from(p);
        if pb.is_file() { return Some(pb); }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let p = dir.join("reichos-installer-gui");
            if p.is_file() { return Some(p); }
        }
    }
    if let Ok(path) = std::env::var("PATH") {
        for d in path.split(':') {
            let p = Path::new(d).join("reichos-installer-gui");
            if p.is_file() { return Some(p); }
        }
    }
    None
}

fn launch_gui() -> i32 {
    match find_gui_binary() {
        Some(gui) => match Command::new(&gui).status() {
            Ok(st) => st.code().unwrap_or(0),
            Err(e) => { eprintln!("error: cannot launch graphical installer {}: {e}", gui.display()); 1 }
        },
        None => { eprintln!("error: graphical installer (reichos-installer-gui) not found"); 1 }
    }
}

pub fn main() -> i32 {
    crate::common::init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let p = match parse_args(&args) {
        Ok(p) => p,
        Err(e) => { eprintln!("error: {e}"); return 1; }
    };
    if p.show_version { println!("reichos-installer {VERSION}"); return 0; }
    if p.show_help { print!("{HELP}"); return 0; }
    if p.list_disks {
        for d in list_disks(true) {
            let path = d.get("path").and_then(|v| v.as_str()).unwrap_or("");
            let size = d.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
            let model = d.get("model").and_then(|v| v.as_str()).unwrap_or("");
            let tran = d.get("transport").and_then(|v| v.as_str()).unwrap_or("");
            println!("{:<16} {:>10}  {} {}", path, human_size(size), model, tran);
        }
        return 0;
    }
    if p.list_disks_json { println!("{}", serde_json::to_string_pretty(&list_disks(false)).unwrap_or_default()); return 0; }
    if let Some(disk) = &p.list_partitions_json {
        return match list_partitions(disk) {
            Ok(v) => { println!("{}", serde_json::to_string_pretty(&v).unwrap_or_default()); 0 }
            Err(e) => { eprintln!("error: {e}"); 1 }
        };
    }
    if let Some(disk) = &p.part_wipe {
        return match part_wipe(disk) {
            Ok(v) => { println!("{}", serde_json::to_string(&v).unwrap_or_default()); 0 }
            Err(e) => { eprintln!("error: {e}"); 1 }
        };
    }
    if let Some((disk, size, role)) = &p.part_add {
        return match part_add(disk, *size, role) {
            Ok(v) => { println!("{}", serde_json::to_string(&v).unwrap_or_default()); 0 }
            Err(e) => { eprintln!("error: {e}"); 1 }
        };
    }
    if let Some((disk, n)) = &p.part_delete {
        return match part_delete(disk, *n) {
            Ok(v) => { println!("{}", serde_json::to_string(&v).unwrap_or_default()); 0 }
            Err(e) => { eprintln!("error: {e}"); 1 }
        };
    }
    if p.list_desktops || p.list_dms { print_desktops(); return 0; }

    let graphical = std::env::var("DISPLAY").map(|v| !v.is_empty()).unwrap_or(false) || std::env::var("WAYLAND_DISPLAY").map(|v| !v.is_empty()).unwrap_or(false);
    if p.gui || (!p.config_flags && graphical) {
        return launch_gui();
    }
    if !p.config_flags {
        print!("{HELP}");
        return 2;
    }
    let mut cfg = match &p.config {
        Some(path) => match InstallConfig::from_json_file(path) { Ok(c) => c, Err(e) => { eprintln!("error: {e}"); return 1; } },
        None => InstallConfig::default(),
    };
    // Apply CLI overrides through serde Value to keep typed conversion simple.
    if !p.overrides.is_empty() || p.password_file.is_some() || !p.extra.is_empty() || !p.manual.is_empty() {
        let mut base = serde_json::to_value(&cfg).unwrap_or(Value::Null);
        if let Some(obj) = base.as_object_mut() {
            for (k, v) in &p.overrides { obj.insert(k.clone(), v.clone()); }
            if let Some(pf) = &p.password_file {
                match fs::read_to_string(pf) {
                    Ok(s) => { obj.insert("password".into(), json!(s.trim_end_matches('\n'))); }
                    Err(e) => { eprintln!("error: cannot read password file {pf}: {e}"); return 1; }
                }
            }
            if !p.extra.is_empty() {
                let mut all = cfg.extra_packages.clone();
                all.extend(p.extra.iter().cloned());
                obj.insert("extra_packages".into(), json!(all));
                cfg.extra_packages = all;
            }
            if !p.manual.is_empty() {
                let mut all = cfg.manual_partitions.clone();
                all.extend(p.manual.iter().cloned());
                obj.insert("manual_partitions".into(), json!(all));
            }
        }
        cfg = match serde_json::from_value(base) { Ok(c) => c, Err(e) => { eprintln!("error: {e}"); return 1; } };
    }
    let errors = cfg.validate();
    if !errors.is_empty() {
        for e in errors { eprintln!("error: {e}"); }
        return 1;
    }
    if !p.yes {
        println!("Refusing to modify disks without --yes. Planned configuration:");
        println!("{}", serde_json::to_string_pretty(&cfg.public_dict()).unwrap_or_default());
        return 2;
    }
    let log = |line: &str| { println!("{line}"); let _ = std::io::stdout().flush(); };
    match install(&cfg, &log, p.dry_chroot) {
        Ok(result) => {
            if p.json {
                println!("{}", serde_json::to_string_pretty(&result).unwrap_or_default());
            } else {
                println!("ReichOS installed successfully ({} + {}).", result.get("desktop").and_then(|v| v.as_str()).unwrap_or(""), result.get("display_manager").and_then(|v| v.as_str()).unwrap_or(""));
            }
            0
        }
        Err(e) => { eprintln!("error: {e}"); 1 }
    }
}

#[allow(dead_code)]
fn _unused(_: &InstallConfig, _: &Path, _: &str) {
    let _ = partition_path("/dev/a", 1);
    let _ = find_desktop("xfce");
    let _ = find_dm("lightdm");
    let _ = SystemTime::now().duration_since(UNIX_EPOCH);
}
