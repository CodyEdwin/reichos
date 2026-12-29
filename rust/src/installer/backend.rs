//! Backend engine for reichos-installer (Rust port with manual partitioning and
//! GRUB/rEFInd bootloader selection).

use crate::installer::{
    find_desktop, find_dm, find_session_file, plan_desktop_packages, render_lightdm_session,
    InstallConfig, DISPLAY_MANAGERS, VERSION,
};
use serde_json::Value;
use std::fs;
use std::io::{Read, Write};
use std::os::unix::fs::{FileTypeExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const LIVE_ARTIFACTS: &[&str] = &[
    "etc/systemd/system/getty@tty1.service.d/autologin.conf",
    "etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf",
    "etc/systemd/system/getty@tty1.service.d/10-reichos-live.conf",
    "etc/systemd/system/multi-user.target.wants/reichos-live-setup.service",
    "etc/lightdm/lightdm.conf.d/50-reichos-live.conf",
    "etc/reichos/live",
    "etc/sudoers.d/10-reichos-live",
    "usr/lib/sysusers.d/reichos-live.conf",
    "usr/lib/tmpfiles.d/reichos-live.conf",
    "etc/mkinitcpio.conf.d/archiso.conf",
    "usr/lib/systemd/system/reichos-live-setup.service",
    "usr/bin/reichos-live-setup",
];

const INSTALLER_SUDOERS: &str = "# ReichOS: members of wheel may administer the system (password required).\n%wheel ALL=(ALL:ALL) ALL\nDefaults:%wheel timestamp_timeout=15\n";
const GREETD_CONFIG: &str = "[terminal]\nvt = 1\n\n[default_session]\ncommand = \"tuigreet --time --remember\"\nuser = \"greetd\"\n";
const GPT_EFI: &str = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B";
const GPT_BIOS: &str = "21686148-6449-6E6F-744E-656564454649";
const GPT_LINUX: &str = "0FC63DAF-8483-4772-8E79-3D69D8477DE4";

fn now_epoch() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

fn random_hex(n: usize) -> String {
    let mut buf = vec![0u8; n];
    if let Ok(mut f) = fs::File::open("/dev/urandom") {
        let _ = f.read_exact(&mut buf);
    } else {
        let seed = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        for (i, b) in buf.iter_mut().enumerate() {
            *b = ((seed >> ((i % 16) * 4)) ^ (i as u128 * 31)) as u8;
        }
    }
    buf.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn partition_path(disk: &str, number: u32) -> String {
    let name = Path::new(disk).file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    if name.starts_with("nvme") || name.starts_with("mmcblk") || name.starts_with("loop") || name.starts_with("md") {
        format!("{disk}p{number}")
    } else {
        format!("{disk}{number}")
    }
}

fn run_cmd(args: &[String], input: Option<&str>) -> Result<(i32, String, String), String> {
    let mut cmd = Command::new(&args[0]);
    cmd.args(&args[1..]);
    cmd.stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() });
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("failed to run {}: {e}", args[0]))?;
    if let Some(data) = input {
        if let Some(mut si) = child.stdin.take() {
            let _ = si.write_all(data.as_bytes());
        }
    }
    let out = child.wait_with_output().map_err(|e| format!("failed waiting for {}: {e}", args[0]))?;
    Ok((out.status.code().unwrap_or(-1), String::from_utf8_lossy(&out.stdout).to_string(), String::from_utf8_lossy(&out.stderr).to_string()))
}

fn args_of(parts: &[&str]) -> Vec<String> {
    parts.iter().map(|s| s.to_string()).collect()
}

fn copy_tree(src: &Path, dest: &Path) -> Result<(), String> {
    fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    let from = format!("{}/.", src.display());
    let to = dest.to_string_lossy().to_string();
    let (rc, _, err) = run_cmd(&args_of(&["cp", "-a", &from, &to]), None)?;
    if rc != 0 {
        return Err(format!("cp -a failed: {}", err.trim()));
    }
    Ok(())
}

struct ChrootCtx<'b> {
    root: PathBuf,
    enabled: bool,
    log: &'b dyn Fn(&str),
    mounted: Vec<PathBuf>,
}

impl<'b> ChrootCtx<'b> {
    fn enter(root: &Path, enabled: bool, log: &'b dyn Fn(&str)) -> ChrootCtx<'b> {
        let mut ctx = ChrootCtx { root: root.to_path_buf(), enabled, log, mounted: Vec::new() };
        if enabled {
            for (src, rel) in [("/dev", "dev"), ("/dev/pts", "dev/pts"), ("/proc", "proc"), ("/sys", "sys"), ("/run", "run")] {
                if !Path::new(src).exists() { continue; }
                let target = root.join(rel);
                if fs::create_dir_all(&target).is_err() { continue; }
                let _ = run_cmd(&args_of(&["mount", "--bind", src, &target.to_string_lossy()]), None);
                ctx.mounted.push(target);
            }
        }
        ctx
    }

    fn run(&self, cmd: &[String], input: Option<&str>, check: bool) -> Result<(i32, String, String), String> {
        let log = self.log;
        if !self.enabled {
            log(&format!("[dry-chroot] {}", cmd.join(" ")));
            return Ok((0, String::new(), String::new()));
        }
        let mut full = vec!["chroot".to_string(), self.root.to_string_lossy().to_string()];
        full.extend(cmd.iter().cloned());
        log(&format!("$ {}", full.join(" ")));
        let (rc, out, err) = run_cmd(&full, input)?;
        if check && rc != 0 {
            return Err(format!("command failed ({rc}): {}\n{}", full.join(" "), err.trim()));
        }
        Ok((rc, out, err))
    }

    fn leave(&mut self) {
        for target in self.mounted.drain(..).rev() {
            let r = run_cmd(&args_of(&["umount", &target.to_string_lossy()]), None);
            if r.map(|(rc, _, _)| rc != 0).unwrap_or(true) {
                let _ = run_cmd(&args_of(&["umount", "-l", &target.to_string_lossy()]), None);
            }
        }
    }
}

impl<'b> Drop for ChrootCtx<'b> {
    fn drop(&mut self) {
        self.leave();
    }
}

pub struct Installer<'a> {
    cfg: &'a InstallConfig,
    log: &'a dyn Fn(&str),
    dry_chroot: bool,
    efi: bool,
    root: Option<PathBuf>,
    mode: &'static str,
    root_part: Option<String>,
    efi_part: Option<String>,
    home_part: Option<String>,
    swap_part: Option<String>,
    mounts: Vec<PathBuf>,
    temp_root: Option<PathBuf>,
    session_file: Option<String>,
    boot_part: Option<String>,
}

impl<'a> Installer<'a> {
    pub fn new(cfg: &'a InstallConfig, log: &'a dyn Fn(&str), dry_chroot: bool) -> Self {
        let efi = cfg.efi.unwrap_or_else(|| Path::new("/sys/firmware/efi").is_dir());
        let mode = if cfg.target_dir.is_some() { "dir" } else if !cfg.manual_partitions.is_empty() { "manual" } else { "disk" };
        Installer { cfg, log, dry_chroot, efi, root: None, mode, root_part: None, efi_part: None, home_part: None, swap_part: None, mounts: Vec::new(), temp_root: None, session_file: None, boot_part: None }
    }

    fn log(&self, msg: &str) {
        (self.log)(msg);
    }

    fn run_checked(&self, args: &[String], input: Option<&str>) -> Result<(i32, String, String), String> {
        self.log(&format!("$ {}", args.join(" ")));
        let (rc, out, err) = run_cmd(args, input)?;
        if rc != 0 {
            return Err(format!("command failed ({rc}): {}\n{}", args.join(" "), err.trim()));
        }
        Ok((rc, out, err))
    }

    fn run_ok(&self, args: &[String], input: Option<&str>) -> (i32, String, String) {
        self.log(&format!("$ {}", args.join(" ")));
        run_cmd(args, input).unwrap_or((-1, String::new(), String::new()))
    }

    fn write(&self, rel: &str, content: &str, mode: Option<u32>) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let path = root.join(rel);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        if fs::symlink_metadata(&path).map(|m| m.file_type().is_symlink()).unwrap_or(false) {
            let _ = fs::remove_file(&path);
        }
        fs::write(&path, content).map_err(|e| format!("cannot write {}: {e}", path.display()))?;
        if let Some(m) = mode {
            let _ = fs::set_permissions(&path, fs::Permissions::from_mode(m));
        }
        Ok(())
    }

    fn read(&self, rel: &str) -> String {
        self.root.as_ref().and_then(|r| fs::read_to_string(r.join(rel)).ok()).unwrap_or_default()
    }

    // ------------------------------------------------------------ disk setup
    fn partition_script(&self) -> String {
        let first = if self.efi {
            format!("start=2048, size=512M, type={GPT_EFI}, name=\"EFI system\"")
        } else {
            format!("start=2048, size=8M, type={GPT_BIOS}, name=\"BIOS boot\"")
        };
        format!("label: gpt\n{first}\ntype={GPT_LINUX}, name=\"ReichOS root\"\n")
    }

    fn assert_block_device(&self, disk: &str) -> Result<(), String> {
        let md = fs::metadata(disk).map_err(|_| format!("disk does not exist: {disk}"))?;
        if !md.file_type().is_block_device() {
            return Err(format!("not a block device: {disk}"));
        }
        let name = Path::new(disk).file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
        if !name.starts_with("loop") && (name.starts_with("ram") || name.starts_with("zram") || name.starts_with("sr")) {
            return Err(format!("refusing to install to special device: {disk}"));
        }
        Ok(())
    }

    fn prepare_disk(&mut self) -> Result<(), String> {
        let disk = self.cfg.disk.clone();
        self.assert_block_device(&disk)?;
        self.log(&format!(":: Preparing disk {disk} ({} / GPT)", if self.efi { "UEFI" } else { "BIOS" }));
        self.run_ok(&args_of(&["wipefs", "-a", &disk]), None);
        let script = self.partition_script();
        self.run_checked(&args_of(&["sfdisk", "--wipe", "always", "--wipe-partitions", "always", &disk]), Some(&script))?;
        self.reread(&disk);
        self.root_part = Some(partition_path(&disk, 2));
        self.efi_part = if self.efi { Some(partition_path(&disk, 1)) } else { None };
        let mut expected = vec![self.root_part.clone().unwrap()];
        if let Some(e) = &self.efi_part { expected.push(e.clone()); }
        if !self.wait_paths(&expected, 15.0) {
            self.reread(&disk);
            if !self.wait_paths(&expected, 10.0) {
                return Err(format!("partitions did not appear: {}", expected.join(", ")));
            }
        }
        if let Some(efi) = self.efi_part.clone() {
            self.run_checked(&args_of(&["mkfs.vfat", "-F32", "-n", "REICHOSEFI", &efi]), None)?;
        }
        let rp = self.root_part.clone().unwrap();
        self.run_checked(&args_of(&["mkfs.ext4", "-F", "-L", "REICHOS_ROOT", &rp]), None)?;
        Ok(())
    }

    fn reread(&self, disk: &str) {
        let _ = run_cmd(&args_of(&["partprobe", disk]), None);
        let _ = run_cmd(&args_of(&["partx", "-u", disk]), None);
    }

    fn wait_paths(&self, paths: &[String], timeout: f64) -> bool {
        let start = std::time::Instant::now();
        while start.elapsed().as_secs_f64() < timeout {
            if paths.iter().all(|p| Path::new(p).exists()) { return true; }
            std::thread::sleep(Duration::from_millis(200));
        }
        paths.iter().all(|p| Path::new(p).exists())
    }

    fn prepare_manual(&mut self) -> Result<(), String> {
        let parts = &self.cfg.manual_partitions;
        for p in parts {
            if !p.device.starts_with("/dev/") {
                return Err(format!("manual partition device must be under /dev/: {}", p.device));
            }
            let md = fs::metadata(&p.device).map_err(|_| format!("manual partition does not exist: {}", p.device))?;
            if !md.file_type().is_block_device() {
                return Err(format!("manual partition is not a block device: {}", p.device));
            }
        }
        let root_dev = parts.iter().find(|p| p.role == "root").map(|p| p.device.clone());
        let Some(root_dev) = root_dev else { return Err("manual partitioning requires a partition with role 'root'".into()) };
        let efi_dev = parts.iter().find(|p| p.role == "efi").map(|p| p.device.clone());
        if self.efi && efi_dev.is_none() {
            return Err("UEFI manual partitioning requires a partition with role 'efi'".into());
        }
        let home_dev = parts.iter().find(|p| p.role == "home").map(|p| p.device.clone());
        let swap_dev = parts.iter().find(|p| p.role == "swap").map(|p| p.device.clone());
        if !self.efi && !parts.iter().any(|p| p.role == "biosboot") {
            return Err("BIOS manual partitioning on GPT requires a BIOS boot partition (role 'biosboot', 8 MiB, unformatted)".into());
        }
        self.log(":: Preparing manual partitions");
        for p in parts {
            if p.role == "biosboot" { continue; }
            if p.role == "efi" && !self.efi { continue; }
            if p.role == "root" && !p.format {
                return Err("the root partition must be formatted (format=true)".into());
            }
            if !p.format { continue; }
            match p.role.as_str() {
                "efi" => { self.run_checked(&args_of(&["mkfs.vfat", "-F32", "-n", "REICHOSEFI", &p.device]), None)?; }
                "root" => { self.run_checked(&args_of(&["mkfs.ext4", "-F", "-L", "REICHOS_ROOT", &p.device]), None)?; }
                "home" => { self.run_checked(&args_of(&["mkfs.ext4", "-F", "-L", "REICHOS_HOME", &p.device]), None)?; }
                "swap" => { self.run_checked(&args_of(&["mkswap", &p.device]), None)?; }
                other => return Err(format!("unknown manual partition role: {other}")),
            }
        }
        self.root_part = Some(root_dev);
        self.efi_part = if self.efi { efi_dev } else { None };
        self.home_part = home_dev;
        self.swap_part = swap_dev;
        Ok(())
    }

    fn mount_root(&mut self) -> Result<(), String> {
        let root = self.root.clone().ok_or("root not set")?;
        let rp = self.root_part.clone().ok_or("root partition unknown")?;
        self.run_checked(&args_of(&["mount", &rp, &root.to_string_lossy()]), None)?;
        self.mounts.push(root);
        Ok(())
    }

    fn mount_secondary(&mut self) -> Result<(), String> {
        let root = self.root.clone().ok_or("root not set")?;
        if let Some(efi) = self.efi_part.clone() {
            let efi_dir = root.join("boot/efi");
            fs::create_dir_all(&efi_dir).map_err(|e| e.to_string())?;
            self.run_checked(&args_of(&["mount", &efi, &efi_dir.to_string_lossy()]), None)?;
            self.mounts.push(efi_dir);
        }
        if let Some(home) = self.home_part.clone() {
            let home_dir = root.join("home");
            fs::create_dir_all(&home_dir).map_err(|e| e.to_string())?;
            self.run_checked(&args_of(&["mount", &home, &home_dir.to_string_lossy()]), None)?;
            self.mounts.push(home_dir);
        }
        if let Some(swap) = self.swap_part.clone() {
            self.run_checked(&args_of(&["swapon", &swap]), None)?;
        }
        Ok(())
    }

    fn cleanup(&mut self) {
        for target in self.mounts.drain(..).rev() {
            let r = run_cmd(&args_of(&["umount", &target.to_string_lossy()]), None);
            if r.map(|(rc, _, _)| rc != 0).unwrap_or(true) {
                let _ = run_cmd(&args_of(&["umount", "-l", &target.to_string_lossy()]), None);
            }
        }
        if let Some(swap) = &self.swap_part {
            let _ = run_cmd(&args_of(&["swapoff", swap]), None);
        }
        if let Some(tmp) = self.temp_root.take() {
            let _ = fs::remove_dir_all(tmp);
        }
    }

    // ---------------------------------------------------------------- unpack
    fn find_source(&self) -> Result<(String, PathBuf), String> {
        if let Some(sd) = &self.cfg.source_dir {
            let p = PathBuf::from(sd);
            if !p.is_dir() { return Err(format!("source_dir does not exist: {}", p.display())); }
            return Ok(("dir".into(), p));
        }
        let mut candidates: Vec<PathBuf> = Vec::new();
        if let Some(s) = &self.cfg.source { candidates.push(PathBuf::from(s)); }
        if let Ok(s) = std::env::var("REICHOS_AIROOTFS_SFS") { if !s.is_empty() { candidates.push(PathBuf::from(s)); } }
        candidates.push(PathBuf::from("/run/archiso/bootmnt/arch/x86_64/airootfs.sfs"));
        if let Ok(rd) = fs::read_dir("/run/archiso/bootmnt/arch") {
            for e in rd.flatten() {
                let p = e.path().join("airootfs.sfs");
                if p.is_file() { candidates.push(p); }
            }
        }
        for c in candidates {
            if c.is_file() { return Ok(("squashfs".into(), c)); }
        }
        Err("could not find the live root filesystem (airootfs.sfs); pass --source or run from the ReichOS live image".into())
    }

    fn unpack(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let (kind, source) = self.find_source()?;
        self.log(&format!(":: Unpacking live system from {}", source.display()));
        if kind == "dir" {
            self.run_checked(&args_of(&["cp", "-a", &format!("{}/.", source.display()), &root.to_string_lossy()]), None)?;
        } else {
            self.run_checked(&args_of(&["unsquashfs", "-f", "-no-xattrs", "-no-progress", "-d", &root.to_string_lossy(), &source.to_string_lossy()]), None)?;
        }
        Ok(())
    }

    fn prepare_resolv(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let target = root.join("etc/resolv.conf");
        if let Some(parent) = target.parent() { fs::create_dir_all(parent).map_err(|e| e.to_string())?; }
        let data = match fs::read("/etc/resolv.conf") { Ok(d) => d, Err(_) => return Ok(()) };
        if fs::symlink_metadata(&target).map(|m| m.file_type().is_symlink()).unwrap_or(false) {
            let _ = fs::remove_file(&target);
        }
        fs::write(&target, data).map_err(|e| e.to_string())
    }

    // ---------------------------------------------------------- live cleanup
    fn remove_live_artifacts(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let cfg = self.cfg;
        for rel in LIVE_ARTIFACTS {
            let p = root.join(rel);
            let _ = fs::remove_file(&p);
            if let Some(parent) = p.parent() {
                if parent != root { let _ = fs::remove_dir(parent); }
            }
        }
        let live_home = root.join("home/reich");
        if live_home.exists() { let _ = fs::remove_dir_all(&live_home); }
        for rel in ["etc/passwd", "etc/group", "etc/shadow", "etc/gshadow"] {
            let path = root.join(rel);
            if !path.is_file() || fs::symlink_metadata(&path).map(|m| m.file_type().is_symlink()).unwrap_or(false) { continue; }
            let text = fs::read_to_string(&path).unwrap_or_default();
            let mut kept: Vec<String> = Vec::new();
            for line in text.lines() {
                let mut parts: Vec<String> = line.split(':').map(|s| s.to_string()).collect();
                if parts[0] == "reich" || parts[0] == cfg.username { continue; }
                if rel == "etc/group" && parts.len() >= 4 && !parts[3].is_empty() {
                    let members: Vec<&str> = parts[3].split(',').filter(|m| !m.is_empty() && *m != "reich").collect();
                    parts[3] = members.join(",");
                } else if rel == "etc/gshadow" && parts.len() >= 4 {
                    for idx in [2usize, 3usize] {
                        if !parts[idx].is_empty() {
                            let members: Vec<&str> = parts[idx].split(',').filter(|m| !m.is_empty() && *m != "reich").collect();
                            parts[idx] = members.join(",");
                        }
                    }
                }
                kept.push(parts.join(":"));
            }
            let _ = fs::write(&path, kept.join("\n") + if kept.is_empty() { "" } else { "\n" });
        }
        for rel in ["etc/subuid", "etc/subgid"] {
            let path = root.join(rel);
            if path.is_file() {
                let text = fs::read_to_string(&path).unwrap_or_default();
                let kept: Vec<&str> = text.lines().filter(|l| !l.starts_with("reich:")).collect();
                let _ = fs::write(&path, kept.join("\n") + if kept.is_empty() { "" } else { "\n" });
            }
        }
        Ok(())
    }

    // ---------------------------------------------------------- system config
    fn configure_system(&self, ch: &ChrootCtx) -> Result<(), String> {
        let cfg = self.cfg;
        let root = self.root.as_ref().ok_or("root not set")?;
        self.log(":: Configuring system");
        self.write("etc/hostname", &format!("{}\n", cfg.hostname), None)?;
        self.write("etc/hosts", &format!("127.0.0.1\tlocalhost\n::1\t\tlocalhost\n127.0.1.1\t{}.localdomain\t{}\n", cfg.hostname, cfg.hostname), None)?;
        let zone = root.join("usr/share/zoneinfo").join(&cfg.timezone);
        if !zone.is_file() { return Err(format!("unknown timezone: {}", cfg.timezone)); }
        let localtime = root.join("etc/localtime");
        if fs::symlink_metadata(&localtime).is_ok() { let _ = fs::remove_file(&localtime); }
        std::os::unix::fs::symlink(format!("/usr/share/zoneinfo/{}", cfg.timezone), &localtime).map_err(|e| e.to_string())?;
        self.write("etc/timezone", &format!("{}\n", cfg.timezone), None)?;

        let locale = &cfg.locale;
        let locale_gen = self.read("etc/locale.gen");
        let entry = format!("{locale} UTF-8");
        let mut found = false;
        let mut out_lines: Vec<String> = Vec::new();
        for line in locale_gen.lines() {
            let stripped = line.trim();
            if stripped.starts_with('#') && stripped[1..].trim().starts_with(&format!("{locale} ")) {
                out_lines.push(entry.clone());
                found = true;
            } else if stripped.starts_with(&format!("{locale} ")) {
                out_lines.push(entry.clone());
                found = true;
            } else {
                out_lines.push(line.to_string());
            }
        }
        if !found { out_lines.push(entry); }
        self.write("etc/locale.gen", &(out_lines.join("\n") + "\n"), None)?;
        ch.run(&args_of(&["locale-gen"]), None, true)?;
        self.write("etc/locale.conf", &format!("LANG={locale}\n"), None)?;
        self.write("etc/vconsole.conf", &format!("KEYMAP={}\n", cfg.keymap), None)?;
        ch.run(&args_of(&["hwclock", "--systohc", "--utc"]), None, false)?;
        Ok(())
    }

    // ---------------------------------------------------------- desktop / DM
    fn install_desktop(&mut self, ch: &ChrootCtx) -> Result<(), String> {
        let cfg = self.cfg;
        let root = self.root.as_ref().ok_or("root not set")?;
        let desktop = find_desktop(&cfg.desktop).ok_or_else(|| format!("unknown desktop: {}", cfg.desktop))?;
        let dm = find_dm(&cfg.display_manager).ok_or_else(|| format!("unknown display manager: {}", cfg.display_manager))?;
        let packages = plan_desktop_packages(&cfg.desktop, &cfg.display_manager, &cfg.extra_packages)?;
        if !packages.is_empty() {
            if cfg.offline {
                return Err(format!("the selected desktop/display manager needs extra packages ({}) which cannot be installed offline; choose XFCE 4 + LightDM for an offline install", packages.join(", ")));
            }
            self.log(&format!(":: Installing {} + {} packages (network): {}", desktop.name, dm.name, packages.join(" ")));
            ch.run(&args_of(&["pacman", "-Sy", "--noconfirm"]), None, true)?;
            let mut pa = vec!["pacman".to_string(), "-S".into(), "--needed".into(), "--noconfirm".into()];
            pa.extend(packages);
            ch.run(&pa, None, true)?;
        }
        match cfg.display_manager.as_str() {
            "lightdm" => {
                let conf = render_lightdm_session(root, &cfg.desktop);
                self.write("etc/lightdm/lightdm.conf.d/60-reichos.conf", &conf, None)?;
            }
            "greetd" => { self.write("etc/greetd/config.toml", GREETD_CONFIG, None)?; }
            "sddm" => {
                self.write("etc/sddm.conf.d/10-reichos.conf", "[General]\nNumlock=on\nHaltCommand=/usr/bin/systemctl poweroff\nRebootCommand=/usr/bin/systemctl reboot\n", None)?;
            }
            _ => {}
        }
        self.session_file = find_session_file(root, &cfg.desktop);
        if root.join("usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1").is_file() {
            self.write("etc/xdg/autostart/polkit-gnome-authentication-agent-1.desktop", "[Desktop Entry]\nType=Application\nName=PolicyKit Authentication Agent\nComment=PolicyKit Authentication Agent\nExec=/usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1\nTerminal=false\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n", None)?;
        }
        Ok(())
    }

    // --------------------------------------------------------------- account
    fn create_user(&self, ch: &ChrootCtx) -> Result<(), String> {
        let cfg = self.cfg;
        let root = self.root.as_ref().ok_or("root not set")?;
        self.log(&format!(":: Creating user {}", cfg.username));
        ch.run(&args_of(&["groupadd", "-f", "reichos-agent"]), None, false)?;
        let mut existing: Vec<String> = Vec::new();
        if let Ok(text) = fs::read_to_string(root.join("etc/group")) {
            for line in text.lines() {
                if let Some((name, _)) = line.split_once(':') { existing.push(name.to_string()); }
            }
        }
        let wanted = ["wheel", "reichos-agent", "audio", "video", "storage", "optical", "network", "rfkill", "users"];
        let groups: Vec<&str> = wanted.iter().filter(|g| existing.iter().any(|e| e == *g) || *g == &"wheel" || *g == &"reichos-agent").cloned().collect();
        ch.run(&args_of(&["useradd", "-m", "-G", &groups.join(","), "-s", "/bin/bash", "-c", if cfg.fullname.is_empty() { &cfg.username } else { &cfg.fullname }, &cfg.username]), None, true)?;
        ch.run(&args_of(&["chown", "-R", &format!("{}:{}", cfg.username, cfg.username), &format!("/home/{}", cfg.username)]), None, true)?;
        ch.run(&args_of(&["chpasswd"]), Some(&format!("{}:{}\n", cfg.username, cfg.password)), true)?;
        if let Some(rp) = &cfg.root_password {
            ch.run(&args_of(&["chpasswd"]), Some(&format!("root:{rp}\n")), true)?;
        } else {
            ch.run(&args_of(&["passwd", "-l", "root"]), None, false)?;
        }
        self.write("etc/sudoers.d/10-reichos", INSTALLER_SUDOERS, Some(0o440))?;
        Ok(())
    }

    // -------------------------------------------------------------- services
    fn enable_services(&self, ch: &ChrootCtx) -> Result<(), String> {
        let cfg = self.cfg;
        let dm = find_dm(&cfg.display_manager).ok_or_else(|| format!("unknown display manager: {}", cfg.display_manager))?;
        self.log(":: Enabling services");
        for other in DISPLAY_MANAGERS {
            ch.run(&args_of(&["systemctl", "disable", other.service]), None, false)?;
        }
        for unit in [dm.service, "NetworkManager.service", "reichos-agentd.service"] {
            ch.run(&args_of(&["systemctl", "enable", unit]), None, true)?;
        }
        for unit in ["bluetooth.service", "fstrim.timer", "serial-getty@ttyS0.service"] {
            ch.run(&args_of(&["systemctl", "enable", unit]), None, false)?;
        }
        ch.run(&args_of(&["systemctl", "set-default", "graphical.target"]), None, false)?;
        Ok(())
    }

    // ------------------------------------------------------------ bootloader
    fn root_uuid(&self) -> Option<String> {
        let dev = self.root_part.clone()?;
        let (rc, out, _) = run_cmd(&args_of(&["blkid", "-s", "UUID", "-o", "value", &dev]), None).ok()?;
        if rc == 0 { Some(out.trim().to_string()) } else { None }
    }

    fn prepare_kernel(&self, ch: &ChrootCtx) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let boot = root.join("boot");
        fs::create_dir_all(&boot).map_err(|e| e.to_string())?;
        let mut modules: Vec<PathBuf> = Vec::new();
        if let Ok(rd) = fs::read_dir(root.join("usr/lib/modules")) {
            for e in rd.flatten() {
                let p = e.path().join("vmlinuz");
                if p.is_file() { modules.push(p); }
            }
        }
        modules.sort();
        if let Some(last) = modules.last() {
            fs::copy(last, boot.join("vmlinuz-linux")).map_err(|e| format!("cannot copy kernel: {e}"))?;
        } else {
            let mut cands: Vec<PathBuf> = Vec::new();
            if let Ok(rd) = fs::read_dir("/run/archiso/bootmnt/arch/boot") {
                let mut dirs: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
                dirs.sort();
                for d in dirs {
                    for name in ["vmlinuz-linux", "vmlinuz"] {
                        let p = d.join(name);
                        if p.is_file() { cands.push(p); }
                    }
                }
            }
            let Some(first) = cands.first() else { return Err("could not find a Linux kernel image (vmlinuz) to install in /boot".into()) };
            fs::copy(first, boot.join("vmlinuz-linux")).map_err(|e| format!("cannot copy kernel: {e}"))?;
        }
        self.log(":: Generating initramfs (mkinitcpio -P)");
        ch.run(&args_of(&["mkinitcpio", "-P"]), None, true)?;
        if !self.dry_chroot && !boot.join("initramfs-linux.img").is_file() {
            return Err("mkinitcpio did not produce /boot/initramfs-linux.img".into());
        }
        Ok(())
    }

    /// Copy the installed rEFInd tree to the removable default path
    /// (EFI/BOOT/BOOTX64.EFI) so firmware boots it without an NVRAM entry.
    fn install_refind_fallback(&self, ch: &ChrootCtx, efi_dev: &str) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let esp = root.join("boot/efi");
        let boot_dir = esp.join("EFI/BOOT");
        if boot_dir.join("BOOTX64.EFI").is_file() {
            return Ok(());
        }
        let r = ch.run(&args_of(&["refind-install", "--usedefault", efi_dev, "--yes"]), None, false);
        if boot_dir.join("BOOTX64.EFI").is_file() {
            return Ok(());
        }
        // Manual tree copy fallback: BOOTX64.EFI must sit next to its config/icons/drivers.
        let src = esp.join("EFI/refind");
        if !src.join("refind_x64.efi").is_file() {
            return Err(format!(
                "rEFInd fallback failed: {} not found after refind-install{}",
                src.display(),
                r.map(|x| format!(": {}", x.2.trim())).unwrap_or_default()
            ));
        }
        copy_tree(&src, &boot_dir).map_err(|e| format!("copy rEFInd to EFI/BOOT: {e}"))?;
        fs::rename(boot_dir.join("refind_x64.efi"), boot_dir.join("BOOTX64.EFI"))
            .map_err(|e| format!("rename BOOTX64.EFI: {e}"))?;
        Ok(())
    }

    fn install_refind(&self, ch: &ChrootCtx) -> Result<(), String> {
        if !self.efi {
            return Err("rEFInd requires UEFI boot mode (cannot be installed on BIOS)".into());
        }
        let efi_dev = self.efi_part.clone().ok_or("rEFInd requires an EFI system partition")?;
        let uuid = self.root_uuid().unwrap_or_default();
        let linux_conf = format!("\"Boot ReichOS\" \"root=UUID={uuid} rw quiet loglevel=3\"\n\"Boot ReichOS (fallback initramfs)\" \"root=UUID={uuid} rw quiet loglevel=3 initrd=\\initramfs-linux-fallback.img\"\n");
        self.write("boot/refind_linux.conf", &linux_conf, None)?;
        self.log(":: Installing rEFInd (UEFI)");
        let primary = ch.run(&args_of(&["refind-install", "--yes"]), None, false)?;
        if primary.0 != 0 {
            let r = ch.run(&args_of(&["refind-install", "--usedefault", &efi_dev, "--yes"]), None, false)?;
            if r.0 != 0 {
                return Err(format!("refind-install failed:\n{}\n{}", primary.2.trim(), r.2.trim()));
            }
        }
        // Always provide the removable-media fallback path so the ESP boots
        // even when NVRAM entries cannot be written (chroot, firmware quirks).
        self.install_refind_fallback(ch, &efi_dev)?;
        // Best-effort host-side NVRAM entry (chroot efibootmgr may lack efivars).
        if Path::new("/sys/firmware/efi/efivars").is_dir() {
            let digits: String = efi_dev.chars().rev().take_while(|c| c.is_ascii_digit()).collect::<String>().chars().rev().collect();
            if let (Ok(partnum), Some(base)) = (digits.parse::<u32>(), efi_dev.strip_suffix(&digits).map(|s| s.strip_suffix('p').filter(|b| b.chars().last().map(|c| c.is_ascii_digit()).unwrap_or(false)).unwrap_or(s))) {
                let _ = run_cmd(&args_of(&["efibootmgr", "-c", "-d", base, "-p", &partnum.to_string(), "-L", "rEFInd", "-l", "\\EFI\\refind\\refind_x64.efi"]), None);
            }
        }
        Ok(())
    }

    fn install_bootloader(&self, ch: &ChrootCtx) -> Result<(), String> {
        if self.cfg.skip_bootloader {
            self.log(":: Skipping bootloader (disabled by configuration)");
            return Ok(());
        }
        let root = self.root.as_ref().ok_or("root not set")?;
        self.prepare_kernel(ch)?;
        if self.cfg.bootloader == "refind" {
            return self.install_refind(ch);
        }
        self.log(&format!(":: Installing GRUB ({})", if self.efi { "UEFI" } else { "BIOS" }));
        let default_grub = self.read("etc/default/grub");
        if !default_grub.is_empty() {
            let mut lines: Vec<String> = default_grub.lines().map(|s| s.to_string()).collect();
            let mut replaced = false;
            for line in lines.iter_mut() {
                if line.starts_with("GRUB_DISTRIBUTOR=") {
                    *line = "GRUB_DISTRIBUTOR=\"ReichOS\"".into();
                    replaced = true;
                }
            }
            if !replaced { lines.push("GRUB_DISTRIBUTOR=\"ReichOS\"".into()); }
            self.write("etc/default/grub", &(lines.join("\n") + "\n"), None)?;
        }
        if self.efi {
            fs::create_dir_all(root.join("boot/efi")).map_err(|e| e.to_string())?;
            let primary = ch.run(&args_of(&["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi", "--bootloader-id=ReichOS", "--recheck"]), None, false)?;
            let removable = ch.run(&args_of(&["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi", "--removable", "--no-nvram", "--recheck"]), None, false)?;
            if primary.0 != 0 && removable.0 != 0 {
                return Err(format!("grub-install (UEFI) failed:\n{}\n{}", primary.2.trim(), removable.2.trim()));
            }
        } else {
            ch.run(&args_of(&["grub-install", "--target=i386-pc", "--recheck", &self.cfg.disk]), None, true)?;
        }
        ch.run(&args_of(&["grub-mkconfig", "-o", "/boot/grub/grub.cfg"]), None, true)?;
        Ok(())
    }

    // ----------------------------------------------------------------- fstab
    fn write_fstab(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        if self.mode == "dir" || self.root_part.is_none() {
            if !root.join("etc/fstab").exists() {
                self.write("etc/fstab", "# /etc/fstab: static file system information\n", None)?;
            }
            return Ok(());
        }
        self.log(":: Generating /etc/fstab");
        if let Ok((rc, out, _)) = run_cmd(&args_of(&["genfstab", "-U", &root.to_string_lossy()]), None) {
            if rc == 0 && !out.trim().is_empty() {
                self.write("etc/fstab", &out, None)?;
                return Ok(());
            }
        }
        let ruuid = self.root_uuid().unwrap_or_default();
        let mut lines = vec![
            "# /etc/fstab: static file system information (generated by reichos-installer)".to_string(),
            format!("UUID={ruuid}\t/\text4\trw,relatime\t0 1"),
        ];
        if let Some(efi) = &self.efi_part {
            let (rc, out, _) = run_cmd(&args_of(&["blkid", "-s", "UUID", "-o", "value", efi]), None).unwrap_or((-1, String::new(), String::new()));
            if rc == 0 {
                lines.push(format!("UUID={}\t/boot/efi\tvfat\trw,relatime,fmask=0022,dmask=0022,codepage=437,iocharset=ascii,shortname=mixed,utf8,errors=remount-ro\t0 2", out.trim()));
            }
        }
        self.write("etc/fstab", &(lines.join("\n") + "\n"), None)
    }

    // -------------------------------------------------------------- finalize
    fn rewrite_rpkg_conf(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let conf = root.join("etc/rpkg/rpkg.conf");
        if !conf.is_file() { return Ok(()); }
        let text = fs::read_to_string(&conf).unwrap_or_default();
        let mut sections: Vec<(Option<String>, Vec<String>)> = Vec::new();
        let mut cur_name: Option<String> = None;
        let mut cur_lines: Vec<String> = Vec::new();
        for line in text.lines() {
            let t = line.trim();
            if t.starts_with('[') && t.ends_with(']') {
                sections.push((cur_name.clone(), cur_lines.clone()));
                cur_name = Some(t[1..t.len() - 1].to_string());
                cur_lines = vec![line.to_string()];
            } else {
                cur_lines.push(line.to_string());
            }
        }
        sections.push((cur_name, cur_lines));
        let mut out: Vec<String> = Vec::new();
        for (name, lines) in sections {
            let block = lines.join("\n");
            if name.as_deref() == Some("reichos") && block.contains("/opt/reichos/repo") {
                out.push("# [reichos] local live repository is not available after installation".into());
                continue;
            }
            out.push(block.trim_matches('\n').to_string());
        }
        fs::write(&conf, out.join("\n\n") + "\n").map_err(|e| e.to_string())
    }

    fn finalize(&self) -> Result<(), String> {
        let root = self.root.as_ref().ok_or("root not set")?;
        let cfg = self.cfg;
        self.log(":: Finalizing installed system");
        let machine_id = random_hex(16);
        self.write("etc/machine-id", &format!("{machine_id}\n"), Some(0o444))?;
        self.write("var/lib/dbus/machine-id", &format!("{machine_id}\n"), Some(0o444))?;
        let live_sync = root.join("opt/reichos/pacman-sync");
        if live_sync.is_dir() {
            let target_sync = root.join("var/lib/pacman/sync");
            fs::create_dir_all(&target_sync).map_err(|e| e.to_string())?;
            if let Ok(rd) = fs::read_dir(&live_sync) {
                for e in rd.flatten() {
                    if e.path().extension().map(|x| x == "db").unwrap_or(false) {
                        let _ = fs::copy(e.path(), target_sync.join(e.file_name()));
                    }
                }
            }
        }
        let live_opt = root.join("opt/reichos");
        if live_opt.exists() { let _ = fs::remove_dir_all(&live_opt); }
        for rel in ["var/lib/rpkg/local/db.json", "var/log/reichos/agent.log", "var/lib/pacman/db.lck", "var/lib/rpkg/rpkg.lock"] {
            let _ = fs::remove_file(root.join(rel));
        }
        for rel in ["var/lib/rpkg/sync", "var/lib/reichos/backups", "var/cache/rpkg/pkg"] {
            let d = root.join(rel);
            if d.is_dir() {
                if let Ok(rd) = fs::read_dir(&d) {
                    for e in rd.flatten() {
                        if e.path().is_dir() { let _ = fs::remove_dir_all(e.path()); } else { let _ = fs::remove_file(e.path()); }
                    }
                }
            }
        }
        self.rewrite_rpkg_conf()?;
        for rel in LIVE_ARTIFACTS { let _ = fs::remove_file(root.join(rel)); }
        self.write("etc/reichos/installed.json", &(serde_json::to_string_pretty(&serde_json::json!({
            "distro": "ReichOS", "version": VERSION, "desktop": cfg.desktop, "display_manager": cfg.display_manager,
            "bootloader": cfg.bootloader, "session": self.session_file, "efi": self.efi, "installed_at": now_epoch(),
        })).unwrap_or_default() + "\n"), None)?;
        let _ = fs::remove_file(root.join("var/log/reichos/agent.log"));
        for rel in ["etc/reichos", "var/lib/reichos/backups"] {
            let _ = fs::create_dir_all(root.join(rel));
        }
        Ok(())
    }

    // ------------------------------------------------------------------- main
    fn install_inner(&mut self) -> Result<Value, String> {
        let cfg = self.cfg;
        let started = std::time::Instant::now();
        self.log(&format!(":: ReichOS installer {VERSION}: desktop={}, dm={}, bootloader={}, boot={}, mode={}",
            cfg.desktop, cfg.display_manager, cfg.bootloader, if self.efi { "UEFI" } else { "BIOS" }, self.mode));
        match self.mode {
            "disk" => {
                if self.dry_chroot { return Err("disk mode requires root; dry_chroot only works with target_dir".into()); }
                let tmp = PathBuf::from(format!("/tmp/reichos-target-{}-{}", std::process::id(), now_epoch()));
                fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
                self.temp_root = Some(tmp.clone());
                self.root = Some(tmp);
                self.prepare_disk()?;
                self.mount_root()?;
            }
            "manual" => {
                if self.dry_chroot { return Err("manual partitioning requires root; dry_chroot only works with target_dir".into()); }
                let tmp = PathBuf::from(format!("/tmp/reichos-target-{}-{}", std::process::id(), now_epoch()));
                fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
                self.temp_root = Some(tmp.clone());
                self.root = Some(tmp);
                self.prepare_manual()?;
                self.mount_root()?;
            }
            _ => {
                let td = cfg.target_dir.clone().ok_or("target_dir missing")?;
                let p = PathBuf::from(td);
                fs::create_dir_all(&p).map_err(|e| e.to_string())?;
                self.root = Some(p);
            }
        }
        self.unpack()?;
        if self.mode != "dir" {
            self.mount_secondary()?;
        }
        self.prepare_resolv()?;
        {
            let root = self.root.clone().unwrap();
            let ch = ChrootCtx::enter(&root, !self.dry_chroot, self.log);
            self.remove_live_artifacts()?;
            self.configure_system(&ch)?;
            self.install_desktop(&ch)?;
            self.create_user(&ch)?;
            self.enable_services(&ch)?;
            self.install_bootloader(&ch)?;
        }
        self.write_fstab()?;
        self.finalize()?;
        self.log(&format!(":: Installation finished in {:.1}s", started.elapsed().as_secs_f64()));
        Ok(serde_json::json!({
            "ok": true,
            "root": if self.mode == "dir" { self.root.as_ref().map(|p| p.to_string_lossy().to_string()) } else { Some("unmounted".to_string()) },
            "disk": if cfg.disk.is_empty() { Value::Null } else { serde_json::json!(cfg.disk) },
            "efi": self.efi,
            "desktop": cfg.desktop,
            "display_manager": cfg.display_manager,
            "bootloader": cfg.bootloader,
            "session": self.session_file,
            "username": cfg.username,
        }))
    }

    pub fn install(&mut self) -> Result<Value, String> {
        let errors = self.cfg.validate();
        if !errors.is_empty() {
            return Err(format!("invalid configuration: {}", errors.join("; ")));
        }
        if !self.dry_chroot && unsafe { libc::geteuid() } != 0 {
            return Err("reichos-installer must be run as root (use sudo)".into());
        }
        let res = self.install_inner();
        self.cleanup();
        res
    }
}

pub fn install(cfg: &InstallConfig, log: &dyn Fn(&str), dry_chroot: bool) -> Result<Value, String> {
    let mut inst = Installer::new(cfg, log, dry_chroot);
    inst.install()
}
