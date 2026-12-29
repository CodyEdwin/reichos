//! Command line interface for rpkg (pacman-style operations).

use crate::rpkg::config::{load_config, Config};
use crate::rpkg::db::LocalDB;
use crate::rpkg::model::{title_case_date, PkgMeta};
use crate::rpkg::repo::{load_sync_dbs, repo_add, repo_remove, sync_all};
use crate::rpkg::resolve::{resolve_install, resolve_remove, resolve_upgrade, Universe};
use crate::rpkg::transaction::{execute_install_plan, human_size, remove_package, transaction_lock};
use crate::rpkg::vercmp::vercmp;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufRead, IsTerminal, Write};
use std::path::{Path, PathBuf};

const VERSION: &str = env!("CARGO_PKG_VERSION");

const HELP: &str = "usage: rpkg <operation> [options] [targets]\n\noperations:\n  -S, --sync [targets]     install packages from repositories\n      -y                   refresh package databases (-Syu / -Sy)\n      -u                   upgrade installed packages\n      -s                   search repositories (-Ss <regex>)\n      -i                   show repository package info (-Si <pkg>)\n      -w                   download only (-Sw)\n  -U, --upgrade <files>    install local package files\n  -R, --remove <targets>   remove installed packages\n      -s                   also remove unneeded dependencies\n      -n                   do not save modified config files as .pacsave\n      -c                   cascade removal of dependent packages\n  -Q, --query [targets]    query the local package database\n      -i                   package info (-Qi)\n      -l                   list files owned by package (-Ql)\n      -o                   find owner of a file (-Qo <path>)\n      -s                   search installed packages (-Qs <regex>)\n      -e                   only explicitly installed packages\n      -d                   only dependencies\n  repo-add <db> <pkg...>   add packages to a repository database\n  repo-remove <db> <name...> remove packages from a repository database\n  vercmp <a> <b>           compare two package versions\n\noptions:\n  --root <dir>             operate on an alternate root filesystem\n  --config <file>          alternate configuration (default /etc/rpkg/rpkg.conf)\n  --noconfirm              do not ask for confirmation\n  --needed                 skip reinstallation of up-to-date packages\n  --no-scripts             do not run package install scriptlets\n  -h, --help               show this help\n  -V, --version            show version\n";

#[derive(Default)]
struct Options {
    op: Option<char>,
    flags: HashSet<char>,
    targets: Vec<String>,
    noconfirm: bool,
    needed: bool,
    no_scripts: bool,
    root: Option<String>,
    config: Option<String>,
}

fn parse_args(argv: &[String]) -> Result<Options, String> {
    let mut o = Options::default();
    let mut i = 0usize;
    while i < argv.len() {
        let arg = &argv[i];
        if arg == "--" {
            o.targets.extend(argv[i + 1..].iter().cloned());
            break;
        }
        if arg == "-h" || arg == "--help" {
            print!("{HELP}");
            std::process::exit(0);
        }
        if arg == "-V" || arg == "--version" {
            println!("rpkg {VERSION}");
            std::process::exit(0);
        }
        if arg == "--noconfirm" {
            o.noconfirm = true;
        } else if arg == "--needed" {
            o.needed = true;
        } else if arg == "--no-scripts" {
            o.no_scripts = true;
        } else if arg == "--root" {
            i += 1;
            if i >= argv.len() { return Err("--root requires an argument".into()); }
            o.root = Some(argv[i].clone());
        } else if let Some(v) = arg.strip_prefix("--root=") {
            o.root = Some(v.to_string());
        } else if arg == "--config" {
            i += 1;
            if i >= argv.len() { return Err("--config requires an argument".into()); }
            o.config = Some(argv[i].clone());
        } else if let Some(v) = arg.strip_prefix("--config=") {
            o.config = Some(v.to_string());
        } else if arg == "--sync" {
            o.op = Some('S');
        } else if arg == "--remove" {
            o.op = Some('R');
        } else if arg == "--query" {
            o.op = Some('Q');
        } else if arg == "--upgrade" {
            o.op = Some('U');
        } else if arg.starts_with("--") {
            return Err(format!("unknown option {arg}"));
        } else if arg.starts_with('-') && arg.len() > 1 {
            let chars: Vec<char> = arg[1..].chars().collect();
            let first = chars[0];
            if o.op.is_none() && matches!(first, 'S' | 'R' | 'Q' | 'U') {
                o.op = Some(first);
                for c in chars.iter().skip(1) {
                    o.flags.insert(*c);
                }
            } else {
                for c in &chars {
                    o.flags.insert(*c);
                }
            }
        } else {
            o.targets.push(arg.clone());
        }
        i += 1;
    }
    Ok(o)
}

fn joined(v: &[String]) -> String {
    if v.is_empty() { "None".to_string() } else { v.join("  ") }
}

fn print_info(meta: &PkgMeta, local: bool) {
    let mut rows: Vec<(String, String)> = vec![
        ("Name".into(), meta.name.clone()),
        ("Version".into(), meta.version.clone()),
        ("Description".into(), if meta.desc.is_empty() { "None".into() } else { meta.desc.clone() }),
        ("Architecture".into(), if meta.arch.is_empty() { "any".into() } else { meta.arch.clone() }),
        ("URL".into(), if meta.url.is_empty() { "None".into() } else { meta.url.clone() }),
        ("Licenses".into(), joined(&meta.license)),
        ("Groups".into(), joined(&meta.groups)),
        ("Provides".into(), joined(&meta.provides)),
        ("Depends On".into(), joined(&meta.depends)),
        ("Conflicts With".into(), joined(&meta.conflicts)),
        ("Replaces".into(), joined(&meta.replaces)),
    ];
    if local {
        rows.extend([
            ("Installed Size".into(), human_size(meta.installed_size as f64)),
            ("Install Date".into(), title_case_date(meta.install_date)),
            ("Install Reason".into(), if meta.explicit() { "Explicitly installed".into() } else { "Installed as a dependency".into() }),
            ("Install Script".into(), if meta.install_script.is_empty() { "No".into() } else { "Yes".into() }),
        ]);
    } else {
        rows.extend([
            ("Download Size".into(), human_size(meta.csize as f64)),
            ("Installed Size".into(), human_size(meta.installed_size as f64)),
            ("Packager".into(), if meta.packager.is_empty() { "None".into() } else { meta.packager.clone() }),
            ("Build Date".into(), title_case_date(meta.builddate)),
            ("Repository".into(), if meta.repo.is_empty() { "None".into() } else { meta.repo.clone() }),
            ("SHA-256 Sum".into(), if meta.sha256.is_empty() { "None".into() } else { meta.sha256.clone() }),
        ]);
    }
    let width = rows.iter().map(|(k, _)| k.len()).max().unwrap_or(0);
    for (k, v) in rows {
        println!("{k:<width$} : {v}");
    }
}

/// Small regex subset matcher (^, $, ., *, +, ?) with case-insensitive search.
fn regex_match(pattern: &str, text: &str, anchored_full: bool) -> bool {
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    let t: Vec<char> = text.to_lowercase().chars().collect();
    fn match_here(p: &[char], t: &[char]) -> bool {
        if p.is_empty() {
            return true;
        }
        if p.len() >= 2 && p[1] == '*' {
            let mut i = 0;
            loop {
                if match_here(&p[2..], &t[i..]) {
                    return true;
                }
                if i >= t.len() || (p[0] != '.' && t[i] != p[0]) {
                    return false;
                }
                i += 1;
            }
        }
        if p.len() >= 2 && p[1] == '+' {
            if t.is_empty() || (p[0] != '.' && t[0] != p[0]) {
                return false;
            }
            return match_here(&p[2..], &t[1..]) || {
                let mut rest = &t[1..];
                loop {
                    if match_here(&p[2..], rest) { return true; }
                    if rest.is_empty() || (p[0] != '.' && rest[0] != p[0]) { return false; }
                    rest = &rest[1..];
                }
            };
        }
        if p.len() >= 2 && p[1] == '?' {
            if t.is_empty() { return false; }
            return match_here(&p[2..], &t[1..]);
        }
        if t.is_empty() {
            return false;
        }
        if p[0] == '.' || p[0] == t[0] {
            return match_here(&p[1..], &t[1..]);
        }
        false
    }
    let mut pat = p.as_slice();
    let anchor_start = pat.first() == Some(&'^');
    if anchor_start {
        pat = &pat[1..];
    }
    let anchor_end = pat.last() == Some(&'$');
    if anchor_end {
        pat = &pat[..pat.len() - 1];
    }
    let _ = anchored_full;
    if anchor_start {
        if anchor_end {
            return matches_end(pat, &t);
        }
        return match_here(pat, &t);
    }
    if anchor_end {
        return (0..=t.len()).any(|i| matches_end(pat, &t[i..]));
    }
    (0..=t.len()).any(|i| match_here(pat, &t[i..]))
}

fn matches_end(pat: &[char], text: &[char]) -> bool {
    // match_here normally ignores trailing text; implement exact-full matcher.
    fn full(p: &[char], t: &[char]) -> bool {
        if p.is_empty() {
            return t.is_empty();
        }
        if p.len() >= 2 && p[1] == '*' {
            let mut i = 0;
            loop {
                if full(&p[2..], &t[i..]) { return true; }
                if i >= t.len() || (p[0] != '.' && t[i] != p[0]) { return false; }
                i += 1;
            }
        }
        if p.len() >= 2 && p[1] == '+' {
            if t.is_empty() || (p[0] != '.' && t[0] != p[0]) { return false; }
            let mut i = 1;
            loop {
                if full(&p[2..], &t[i..]) { return true; }
                if i >= t.len() || (p[0] != '.' && t[i] != p[0]) { return false; }
                i += 1;
            }
        }
        if p.len() >= 2 && p[1] == '?' {
            if t.is_empty() { return full(&p[2..], t); }
            if full(&p[2..], &t[1..]) { return true; }
            return full(&p[2..], t);
        }
        if t.is_empty() { return false; }
        (p[0] == '.' || p[0] == t[0]) && full(&p[1..], &t[1..])
    }
    full(pat, text)
}

fn regex_search(pattern: &str, text: &str) -> bool {
    regex_match(pattern, text, false)
}

fn search_sync(universe: &Universe, local: &LocalDB, pattern: &str) -> i32 {
    let mut hits = 0;
    for (repo_name, pkgs) in universe.repos() {
        for meta in pkgs {
            let matched = pattern == meta.name || pattern == meta.desc
                || regex_search(pattern, &meta.name) || regex_search(pattern, &meta.desc);
            if matched {
                let suffix = match local.get(&meta.name) {
                    Some(inst) if inst.version == meta.version => " [installed]".to_string(),
                    Some(inst) => format!(" [installed: {}]", inst.version),
                    None => String::new(),
                };
                println!("{}/{} {}{}", if meta.repo.is_empty() { repo_name.as_str() } else { meta.repo.as_str() }, meta.name, meta.version, suffix);
                println!("    {}", meta.desc);
                hits += 1;
            }
        }
    }
    if hits > 0 { 0 } else { 1 }
}

fn prompt(noconfirm: bool, question: &str) -> bool {
    if noconfirm || !std::io::stdin().is_terminal() {
        return true;
    }
    print!("{question} [Y/n] ");
    let _ = std::io::stdout().flush();
    let mut line = String::new();
    if std::io::stdin().lock().read_line(&mut line).is_err() {
        return false;
    }
    matches!(line.trim().to_ascii_lowercase().as_str(), "" | "y" | "yes")
}

fn op_sync(cfg: &Config, opts: &Options) -> Result<i32, String> {
    let f = &opts.flags;
    let mutating = f.contains(&'y') || f.contains(&'u') || f.contains(&'w')
        || (!opts.targets.is_empty() && !f.contains(&'i') && !f.contains(&'s'));
    let _guard = if mutating { Some(transaction_lock(cfg)?) } else { None };

    if f.contains(&'y') {
        let (failures, _) = sync_all(cfg, false);
        if failures > 0 && opts.targets.is_empty() && !f.contains(&'u') && !f.contains(&'s') && !f.contains(&'i') {
            return Ok(1);
        }
    }
    if f.contains(&'s') {
        let universe = Universe::new(load_sync_dbs(cfg), Some(cfg.arch.clone()));
        let local = LocalDB::open(cfg.clone())?;
        let pattern = if opts.targets.is_empty() { ".*".to_string() } else { opts.targets.join(" ") };
        return Ok(search_sync(&universe, &local, &pattern));
    }
    if f.contains(&'i') {
        let universe = Universe::new(load_sync_dbs(cfg), Some(cfg.arch.clone()));
        if opts.targets.is_empty() {
            eprintln!("error: no targets specified (use -h for help)");
            return Ok(1);
        }
        let mut rc = 0;
        for (idx, target) in opts.targets.iter().enumerate() {
            match universe.find_exact(target).or_else(|| universe.find_provider(target)) {
                Some(meta) => {
                    print_info(&meta, false);
                    if opts.targets.len() > 1 && idx + 1 < opts.targets.len() {
                        println!();
                    }
                }
                None => {
                    eprintln!("error: package '{target}' was not found");
                    rc = 1;
                }
            }
        }
        return Ok(rc);
    }
    let universe = Universe::new(load_sync_dbs(cfg), Some(cfg.arch.clone()));
    let mut local = LocalDB::open(cfg.clone())?;
    let plan = if !opts.targets.is_empty() {
        resolve_install(&universe, &local, &opts.targets, opts.needed)?
    } else if f.contains(&'u') {
        resolve_upgrade(&universe, &local)?
    } else {
        if f.contains(&'y') {
            return Ok(0);
        }
        eprintln!("error: no targets specified (use -h for help)");
        return Ok(1);
    };
    if plan.items.is_empty() && plan.replaced_removals.is_empty() {
        println!(" there is nothing to do");
        return Ok(0);
    }
    if !prompt(opts.noconfirm, ":: Proceed with installation?") {
        println!(" cancelled");
        return Ok(1);
    }
    execute_install_plan(cfg, &mut local, &plan, opts.no_scripts, f.contains(&'w'))?;
    Ok(0)
}

fn op_upgrade_local(cfg: &Config, opts: &Options) -> Result<i32, String> {
    if opts.targets.is_empty() {
        eprintln!("error: no targets specified (use -h for help)");
        return Ok(1);
    }
    let _guard = transaction_lock(cfg)?;
    let mut local = LocalDB::open(cfg.clone())?;
    let universe = Universe::new(load_sync_dbs(cfg), Some(cfg.arch.clone()));
    let plan = resolve_install(&universe, &local, &opts.targets, opts.needed)?;
    if plan.items.is_empty() {
        println!(" there is nothing to do");
        return Ok(0);
    }
    if !prompt(opts.noconfirm, ":: Proceed with installation?") {
        println!(" cancelled");
        return Ok(1);
    }
    execute_install_plan(cfg, &mut local, &plan, opts.no_scripts, false)?;
    Ok(0)
}

fn op_remove(cfg: &Config, opts: &Options) -> Result<i32, String> {
    if opts.targets.is_empty() {
        eprintln!("error: no targets specified (use -h for help)");
        return Ok(1);
    }
    let f = &opts.flags;
    let _guard = transaction_lock(cfg)?;
    let mut local = LocalDB::open(cfg.clone())?;
    let remove = resolve_remove(&local, &opts.targets, f.contains(&'s'), f.contains(&'c'))?;
    println!("\nPackages ({})", remove.len());
    for meta in &remove {
        println!("    {} {}", meta.name, meta.version);
    }
    println!();
    if !prompt(opts.noconfirm, ":: Do you want to remove these packages?") {
        println!(" cancelled");
        return Ok(1);
    }
    for meta in &remove {
        if let Some(current) = local.get(&meta.name).cloned() {
            remove_package(cfg, &mut local, &current, f.contains(&'n'), opts.no_scripts)?;
        }
    }
    Ok(0)
}

fn op_query(cfg: &Config, opts: &Options) -> Result<i32, String> {
    let local = LocalDB::open(cfg.clone())?;
    let f = &opts.flags;
    let packages = local.all();
    if f.contains(&'o') {
        if opts.targets.is_empty() {
            eprintln!("error: no file was specified");
            return Ok(1);
        }
        let mut rc = 0;
        for target in &opts.targets {
            let p = Path::new(target);
            let rel: String = if p.is_absolute() {
                p.strip_prefix(&cfg.root).map(|x| x.to_string_lossy().to_string()).unwrap_or_else(|_| target.clone())
            } else {
                let cand = fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
                cand.strip_prefix(&cfg.root).map(|x| x.to_string_lossy().to_string()).unwrap_or_else(|_| target.clone())
            };
            match local.owner_of(&rel) {
                Some(owner) => println!("{target} is owned by {} {}", owner.name, owner.version),
                None => {
                    eprintln!("error: No package owns {target}");
                    rc = 1;
                }
            }
        }
        return Ok(rc);
    }
    if f.contains(&'i') {
        let targets: Vec<String> = if opts.targets.is_empty() { packages.iter().map(|m| m.name.clone()).collect() } else { opts.targets.clone() };
        let mut rc = 0;
        for (idx, target) in targets.iter().enumerate() {
            match local.get(target) {
                Some(meta) => {
                    print_info(meta, true);
                    if idx + 1 < targets.len() { println!(); }
                }
                None => {
                    eprintln!("error: package '{target}' was not found");
                    rc = 1;
                }
            }
        }
        return Ok(rc);
    }
    if f.contains(&'l') {
        if opts.targets.is_empty() {
            eprintln!("error: no targets specified (use -h for help)");
            return Ok(1);
        }
        let mut rc = 0;
        for target in &opts.targets {
            match local.get(target) {
                Some(meta) => {
                    let prefix = if cfg.root != Path::new("/") { cfg.root.to_string_lossy().to_string() } else { String::new() };
                    for entry in &meta.files {
                        println!("{} {}/{}", meta.name, prefix, entry);
                    }
                }
                None => {
                    eprintln!("error: package '{target}' was not found");
                    rc = 1;
                }
            }
        }
        return Ok(rc);
    }
    if f.contains(&'s') {
        let pattern = if opts.targets.is_empty() { ".*".to_string() } else { opts.targets.join(" ") };
        let mut hits = 0;
        for meta in &packages {
            if regex_search(&pattern, &meta.name) || regex_search(&pattern, &meta.desc) {
                if f.contains(&'e') && !meta.explicit() { continue; }
                if f.contains(&'d') && meta.explicit() { continue; }
                println!("local/{} {}", meta.name, meta.version);
                println!("    {}", meta.desc);
                hits += 1;
            }
        }
        return Ok(if hits > 0 { 0 } else { 1 });
    }
    let selected: Vec<&PkgMeta> = packages.iter().filter(|m| {
        if f.contains(&'e') && !m.explicit() { return false; }
        if f.contains(&'d') && m.explicit() { return false; }
        true
    }).collect();
    if !opts.targets.is_empty() {
        let mut rc = 0;
        for target in &opts.targets {
            match local.get(target) {
                Some(meta) => println!("{} {}", meta.name, meta.version),
                None => {
                    eprintln!("error: package '{target}' was not found");
                    rc = 1;
                }
            }
        }
        return Ok(rc);
    }
    for meta in selected {
        println!("{} {}", meta.name, meta.version);
    }
    Ok(0)
}

pub fn run(argv: &[String]) -> i32 {
    if argv.is_empty() {
        print!("{HELP}");
        return 1;
    }
    if argv[0] == "repo-add" || argv[0] == "repo-remove" {
        if argv.len() < 3 {
            eprintln!("error: usage: rpkg {} <db> <pkg|name>...", argv[0]);
            return 1;
        }
        let res = if argv[0] == "repo-add" {
            repo_add(Path::new(&argv[1]), &argv[2..])
        } else {
            repo_remove(Path::new(&argv[1]), &argv[2..])
        };
        return match res {
            Ok(_) => 0,
            Err(e) => { eprintln!("error: {e}"); 1 }
        };
    }
    if argv[0] == "vercmp" {
        if argv.len() != 3 {
            eprintln!("error: usage: rpkg vercmp <a> <b>");
            return 1;
        }
        println!("{}", vercmp(&argv[1], &argv[2]));
        return 0;
    }
    let opts = match parse_args(argv) {
        Ok(o) => o,
        Err(e) => { eprintln!("error: {e}"); return 1; }
    };
    let Some(op) = opts.op else {
        eprintln!("error: no operation specified (use -h for help)");
        return 1;
    };
    let cfg = match load_config(opts.config.as_deref(), opts.root.as_deref()) {
        Ok(c) => c,
        Err(e) => { eprintln!("error: {e}"); return 1; }
    };
    let res = match op {
        'S' => op_sync(&cfg, &opts),
        'U' => op_upgrade_local(&cfg, &opts),
        'R' => op_remove(&cfg, &opts),
        'Q' => op_query(&cfg, &opts),
        _ => Err(format!("unsupported operation {op}")),
    };
    match res {
        Ok(code) => code,
        Err(e) => { eprintln!("error: {e}"); 1 }
    }
}

pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    run(&args)
}

// Prevent unused import warnings for helper kept for future.
#[allow(dead_code)]
fn _unused(_p: &HashMap<String, String>, _b: PathBuf) {}
