//! Dependency resolution for rpkg.

use crate::rpkg::db::LocalDB;
use crate::rpkg::model::{is_package_file, read_package_meta, split_dep, PkgMeta};
use crate::rpkg::vercmp::vercmp;
use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::path::PathBuf;

pub fn version_satisfies(version: &str, op: &str, wanted: &str) -> bool {
    if op.is_empty() {
        return true;
    }
    let c = vercmp(version, wanted);
    match op {
        "=" => c == 0,
        ">=" => c >= 0,
        "<=" => c <= 0,
        ">" => c > 0,
        "<" => c < 0,
        _ => false,
    }
}

fn provide_parts(entry: &str) -> (String, String, String) {
    let (name, op, ver) = split_dep(entry);
    if op != "=" {
        (name, String::new(), String::new())
    } else {
        (name, op, ver)
    }
}

pub fn satisfies(meta: &PkgMeta, dep: &str) -> bool {
    let (dep_name, dep_op, dep_ver) = split_dep(dep);
    if meta.name == dep_name && version_satisfies(&meta.version, &dep_op, &dep_ver) {
        return true;
    }
    for prov in &meta.provides {
        let (pname, pop, pver) = provide_parts(prov);
        if pname != dep_name {
            continue;
        }
        if dep_op.is_empty() {
            return true;
        }
        if pop == "=" && version_satisfies(&pver, &dep_op, &dep_ver) {
            return true;
        }
    }
    false
}

fn conflict_match(pattern: &str, meta: &PkgMeta) -> bool {
    let (cname, cop, cver) = split_dep(pattern);
    if meta.name == cname {
        if cop.is_empty() || version_satisfies(&meta.version, &cop, &cver) {
            return true;
        }
    }
    for prov in &meta.provides {
        let (pname, pop, pver) = provide_parts(prov);
        if pname == cname {
            if cop.is_empty() {
                return true;
            }
            if pop == "=" && version_satisfies(&pver, &cop, &cver) {
                return true;
            }
        }
    }
    false
}

fn replaces_match(pattern: &str, meta: &PkgMeta) -> bool {
    let (rname, rop, rver) = split_dep(pattern);
    if meta.name != rname {
        return false;
    }
    if rop.is_empty() {
        return true;
    }
    version_satisfies(&meta.version, &rop, &rver)
}

pub struct Universe {
    repos: Vec<(String, Vec<PkgMeta>)>,
    by_name: HashMap<String, PkgMeta>,
    arch: Option<String>,
}

impl Universe {
    pub fn new(sync: Vec<(String, Vec<PkgMeta>)>, arch: Option<String>) -> Universe {
        let mut by_name = HashMap::new();
        for (_repo, pkgs) in &sync {
            for meta in pkgs {
                if let Some(a) = &arch {
                    if meta.arch != "any" && &meta.arch != a {
                        continue;
                    }
                }
                by_name.entry(meta.name.clone()).or_insert_with(|| meta.clone());
            }
        }
        Universe { repos: sync, by_name, arch }
    }

    pub fn find_exact(&self, name: &str) -> Option<PkgMeta> {
        self.by_name.get(name).cloned()
    }

    pub fn find_provider(&self, dep: &str) -> Option<PkgMeta> {
        for (_repo, pkgs) in &self.repos {
            let mut sorted: Vec<&PkgMeta> = pkgs.iter().collect();
            sorted.sort_by(|a, b| a.name.cmp(&b.name));
            for meta in sorted {
                if let Some(a) = &self.arch {
                    if meta.arch != "any" && &meta.arch != a {
                        continue;
                    }
                }
                if satisfies(meta, dep) {
                    return Some(meta.clone());
                }
            }
        }
        None
    }

    pub fn find(&self, dep: &str) -> Option<PkgMeta> {
        let (name, _, _) = split_dep(dep);
        if let Some(exact) = self.by_name.get(&name) {
            if satisfies(exact, dep) {
                return Some(exact.clone());
            }
        }
        self.find_provider(dep)
    }

    pub fn repo_order(&self) -> Vec<String> {
        self.repos.iter().map(|(n, _)| n.clone()).collect()
    }

    pub fn repos(&self) -> &[(String, Vec<PkgMeta>)] {
        &self.repos
    }
}

#[derive(Default)]
pub struct Plan {
    pub items: BTreeMap<String, PkgMeta>,
    pub explicit: HashMap<String, bool>,
    pub upgrades: HashSet<String>,
    pub replaced_removals: Vec<PkgMeta>,
    pub local_files: HashMap<String, PathBuf>,
}

impl Plan {
    pub fn add(&mut self, meta: PkgMeta, explicit: bool) -> bool {
        if let Some(existing) = self.items.get_mut(&meta.name) {
            if explicit {
                self.explicit.insert(meta.name.clone(), true);
            }
            let _ = existing;
            return false;
        }
        self.explicit.insert(meta.name.clone(), explicit);
        self.items.insert(meta.name.clone(), meta);
        true
    }

    pub fn ordered(&self) -> Vec<PkgMeta> {
        let mut visited: HashSet<String> = HashSet::new();
        let mut temp: HashSet<String> = HashSet::new();
        let mut order: Vec<PkgMeta> = Vec::new();
        fn visit(
            name: &str,
            items: &BTreeMap<String, PkgMeta>,
            visited: &mut HashSet<String>,
            temp: &mut HashSet<String>,
            order: &mut Vec<PkgMeta>,
        ) {
            if visited.contains(name) || temp.contains(name) {
                return;
            }
            temp.insert(name.to_string());
            let meta = &items[name];
            for dep in &meta.depends {
                let mut names: Vec<&String> = items.keys().collect();
                names.sort();
                for other_name in names {
                    if other_name != name && satisfies(&items[other_name], dep) {
                        visit(other_name, items, visited, temp, order);
                        break;
                    }
                }
            }
            temp.remove(name);
            visited.insert(name.to_string());
            order.push(items[name].clone());
        }
        let mut names: Vec<String> = self.items.keys().cloned().collect();
        names.sort();
        for name in names {
            visit(&name, &self.items, &mut visited, &mut temp, &mut order);
        }
        order
    }
}

fn installed_satisfies(local: &LocalDB, dep: &str, excluded: &HashSet<String>) -> Option<PkgMeta> {
    for meta in local.packages.values() {
        if excluded.contains(&meta.name) {
            continue;
        }
        if satisfies(meta, dep) {
            return Some(meta.clone());
        }
    }
    None
}

fn resolve_closure(plan: &mut Plan, universe: &Universe, local: &LocalDB, excluded_installed: &HashSet<String>) -> Result<(), String> {
    let mut queue: VecDeque<PkgMeta> = plan.items.values().cloned().collect();
    while let Some(meta) = queue.pop_front() {
        for dep in &meta.depends {
            if plan.items.values().any(|other| satisfies(other, dep)) {
                continue;
            }
            let mut excl = excluded_installed.clone();
            for name in plan.items.keys() {
                excl.insert(name.clone());
            }
            if installed_satisfies(local, dep, &excl).is_some() {
                continue;
            }
            let Some(candidate) = universe.find(dep) else {
                return Err(format!("unable to satisfy dependency '{dep}' required by {}", meta.name));
            };
            if !satisfies(&candidate, dep) {
                return Err(format!("unable to satisfy dependency '{dep}' required by {}", meta.name));
            }
            if let Some(existing) = plan.items.get(&candidate.name) {
                return Err(format!(
                    "conflicting versions for {}: {} and {}",
                    candidate.name, existing.version, candidate.version
                ));
            }
            let old = local.get(&candidate.name).is_some();
            plan.add(candidate.clone(), false);
            if old {
                plan.upgrades.insert(candidate.name.clone());
            }
            queue.push_back(candidate);
        }
    }
    Ok(())
}

fn plan_conflicts(plan: &Plan, local: &LocalDB, excluded_installed: &HashSet<String>) -> Result<(Vec<PkgMeta>, bool), String> {
    let mut replacements = Vec::new();
    let mut changed = false;
    let plan_metas: Vec<&PkgMeta> = plan.items.values().collect();
    for (i, a) in plan_metas.iter().enumerate() {
        for b in plan_metas.iter().skip(i + 1) {
            if a.name == b.name {
                continue;
            }
            if a.conflicts.iter().any(|c| conflict_match(c, b)) || b.conflicts.iter().any(|c| conflict_match(c, a)) {
                return Err(format!("{} and {} are in conflict", a.name, b.name));
            }
        }
        for c in &a.conflicts {
            for inst in local.packages.values() {
                if inst.name == a.name || plan.items.contains_key(&inst.name) || excluded_installed.contains(&inst.name) {
                    continue;
                }
                if conflict_match(c, inst) {
                    if a.replaces.iter().any(|r| replaces_match(r, inst)) {
                        replacements.push(inst.clone());
                        changed = true;
                    } else {
                        return Err(format!("{} and installed {} are in conflict ({c})", a.name, inst.name));
                    }
                }
            }
        }
        for inst in local.packages.values() {
            if plan.items.contains_key(&inst.name) || excluded_installed.contains(&inst.name) {
                continue;
            }
            if inst.conflicts.iter().any(|c| conflict_match(c, a)) {
                if a.replaces.iter().any(|r| replaces_match(r, inst)) {
                    replacements.push(inst.clone());
                    changed = true;
                } else {
                    return Err(format!("installed {} conflicts with {}", inst.name, a.name));
                }
            }
        }
    }
    Ok((replacements, changed))
}

pub fn resolve_install(universe: &Universe, local: &LocalDB, targets: &[String], needed: bool) -> Result<Plan, String> {
    let mut plan = Plan::default();
    for target in targets {
        let tpath = PathBuf::from(target);
        if tpath.is_file() || is_package_file(target) {
            let meta = read_package_meta(&tpath, "local")?;
            let old = local.get(&meta.name);
            if needed && old.map(|o| o.version == meta.version).unwrap_or(false) {
                continue;
            }
            let name = meta.name.clone();
            plan.add(meta, true);
            plan.local_files.insert(name.clone(), tpath);
            if old.is_some() {
                plan.upgrades.insert(name);
            }
            continue;
        }
        let meta = match universe.find_exact(target).or_else(|| universe.find_provider(target)) {
            Some(m) => m,
            None => return Err(format!("target not found: {target}")),
        };
        let old = local.get(&meta.name);
        if needed && old.map(|o| o.version == meta.version).unwrap_or(false) {
            continue;
        }
        let name = meta.name.clone();
        plan.add(meta, true);
        if old.is_some() {
            plan.upgrades.insert(name);
        }
    }

    let mut replaced: Vec<PkgMeta> = Vec::new();
    loop {
        let mut excluded: HashSet<String> = plan.items.keys().cloned().collect();
        for r in &replaced {
            excluded.insert(r.name.clone());
        }
        let before_items = plan.items.len();
        resolve_closure(&mut plan, universe, local, &excluded)?;
        let mut excl_conf = excluded.clone();
        let (new_rep, _changed) = plan_conflicts(&plan, local, &excl_conf)?;
        let before_rep = replaced.len();
        for r in new_rep {
            if !replaced.iter().any(|x| x.name == r.name) {
                replaced.push(r);
            }
        }
        excl_conf = plan.items.keys().cloned().collect();
        for r in &replaced {
            excl_conf.insert(r.name.clone());
        }
        if plan.items.len() == before_items && replaced.len() == before_rep {
            break;
        }
        // Run closure once more with replacements excluded; loop re-checks conflicts.
        resolve_closure(&mut plan, universe, local, &excl_conf)?;
        if plan.items.len() == before_items && replaced.len() == before_rep {
            break;
        }
    }
    plan.replaced_removals = replaced;
    Ok(plan)
}

pub fn resolve_upgrade(universe: &Universe, local: &LocalDB) -> Result<Plan, String> {
    let mut plan = Plan::default();
    for (name, inst) in &local.packages {
        let Some(cand) = universe.find_exact(name) else { continue };
        if vercmp(&cand.version, &inst.version) <= 0 {
            continue;
        }
        plan.add(cand, inst.explicit());
        plan.upgrades.insert(name.clone());
    }
    if plan.items.is_empty() {
        return Ok(plan);
    }
    let mut replaced: Vec<PkgMeta> = Vec::new();
    loop {
        let mut excluded: HashSet<String> = plan.items.keys().cloned().collect();
        for r in &replaced {
            excluded.insert(r.name.clone());
        }
        let before_items = plan.items.len();
        resolve_closure(&mut plan, universe, local, &excluded)?;
        let (new_rep, _changed) = plan_conflicts(&plan, local, &excluded)?;
        let before_rep = replaced.len();
        for r in new_rep {
            if !replaced.iter().any(|x| x.name == r.name) {
                replaced.push(r);
            }
        }
        if plan.items.len() == before_items && replaced.len() == before_rep {
            break;
        }
    }
    plan.replaced_removals = replaced;
    Ok(plan)
}

fn unmet(remaining: &BTreeMap<String, PkgMeta>) -> Option<(String, String)> {
    let values: Vec<&PkgMeta> = remaining.values().collect();
    for meta in &values {
        for dep in &meta.depends {
            if !values.iter().any(|other| satisfies(other, dep)) {
                return Some((meta.name.clone(), dep.clone()));
            }
        }
    }
    None
}

pub fn resolve_remove(local: &LocalDB, names: &[String], recursive: bool, cascade: bool) -> Result<Vec<PkgMeta>, String> {
    for name in names {
        if local.get(name).is_none() {
            return Err(format!("target not found: {name}"));
        }
    }
    let pkgs = &local.packages;
    let mut remove: HashSet<String> = names.iter().cloned().collect();

    if cascade {
        loop {
            let remaining: BTreeMap<String, PkgMeta> = pkgs.iter()
                .filter(|(n, _)| !remove.contains(*n))
                .map(|(n, m)| (n.clone(), m.clone())).collect();
            match unmet(&remaining) {
                Some((name, _dep)) => {
                    if remove.insert(name.clone()) {
                        continue;
                    }
                    break;
                }
                None => break,
            }
        }
    }

    if recursive {
        let mut frontier: HashSet<String> = HashSet::new();
        for name in names {
            if let Some(meta) = pkgs.get(name) {
                for dep in &meta.depends {
                    if let Some(provider) = installed_satisfies(local, dep, &HashSet::new()) {
                        frontier.insert(provider.name.clone());
                    }
                }
            }
        }
        loop {
            let remaining: BTreeMap<String, PkgMeta> = pkgs.iter()
                .filter(|(n, _)| !remove.contains(*n))
                .map(|(n, m)| (n.clone(), m.clone())).collect();
            let mut changed = false;
            let mut frontier_sorted: Vec<String> = frontier.iter().cloned().collect();
            frontier_sorted.sort();
            for name in frontier_sorted {
                let Some(meta) = remaining.get(&name) else { continue };
                if meta.reason != 1 {
                    continue;
                }
                let without: BTreeMap<String, PkgMeta> = remaining.iter()
                    .filter(|(n, _)| **n != name)
                    .map(|(n, m)| (n.clone(), m.clone())).collect();
                if unmet(&without).is_some() {
                    continue;
                }
                remove.insert(name.clone());
                changed = true;
                for dep in &meta.depends {
                    if let Some(provider) = installed_satisfies(local, dep, &remove) {
                        frontier.insert(provider.name.clone());
                    }
                }
                break;
            }
            if !changed {
                break;
            }
        }
    }

    let remaining: BTreeMap<String, PkgMeta> = pkgs.iter()
        .filter(|(n, _)| !remove.contains(*n))
        .map(|(n, m)| (n.clone(), m.clone())).collect();
    if let Some((meta, dep)) = unmet(&remaining) {
        return Err(format!("removing packages breaks dependency '{dep}' required by {meta}"));
    }

    let mut visited: HashSet<String> = HashSet::new();
    let mut order: Vec<PkgMeta> = Vec::new();
    fn visit(name: &str, pkgs: &BTreeMap<String, PkgMeta>, remove: &HashSet<String>, visited: &mut HashSet<String>, order: &mut Vec<PkgMeta>) {
        if visited.contains(name) || !pkgs.contains_key(name) {
            return;
        }
        visited.insert(name.to_string());
        let meta = &pkgs[name];
        let mut others: Vec<String> = remove.iter().cloned().collect();
        others.sort();
        for other_name in others {
            if other_name == name {
                continue;
            }
            if let Some(other) = pkgs.get(&other_name) {
                if other.depends.iter().any(|dep| satisfies(meta, dep)) {
                    visit(&other_name, pkgs, remove, visited, order);
                }
            }
        }
        order.push(meta.clone());
    }
    let mut sorted_remove: Vec<String> = remove.iter().cloned().collect();
    sorted_remove.sort();
    for name in sorted_remove {
        visit(&name, pkgs, &remove, &mut visited, &mut order);
    }
    Ok(order)
}
