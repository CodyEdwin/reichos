"""Dependency resolution for rpkg."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .db import LocalDB
from .models import PkgMeta, is_package_file, read_package_meta, split_dep
from .vercmp import vercmp


class ResolveError(RuntimeError):
    pass


def version_satisfies(version: str, op: str, wanted: str) -> bool:
    if not op:
        return True
    c = vercmp(version, wanted)
    if op == "=":
        return c == 0
    if op == ">=":
        return c >= 0
    if op == "<=":
        return c <= 0
    if op == ">":
        return c > 0
    if op == "<":
        return c < 0
    return False


def _provide_parts(entry: str) -> tuple[str, str, str]:
    name, op, ver = split_dep(entry)
    if op != "=":
        return name, "", ""
    return name, op, ver


def satisfies(meta: PkgMeta, dep: str) -> bool:
    dep_name, dep_op, dep_ver = split_dep(dep)
    if meta.name == dep_name and version_satisfies(meta.version, dep_op, dep_ver):
        return True
    for prov in meta.provides:
        pname, pop, pver = _provide_parts(prov)
        if pname != dep_name:
            continue
        if not dep_op:
            return True
        if pop == "=" and version_satisfies(pver, dep_op, dep_ver):
            return True
    return False


def _conflict_match(pattern: str, meta: PkgMeta) -> bool:
    cname, cop, cver = split_dep(pattern)
    if meta.name == cname:
        if not cop:
            return True
        if version_satisfies(meta.version, cop, cver):
            return True
    for prov in meta.provides:
        pname, pop, pver = _provide_parts(prov)
        if pname == cname:
            if not cop:
                return True
            if pop == "=" and version_satisfies(pver, cop, cver):
                return True
    return False


def _replaces_match(pattern: str, meta: PkgMeta) -> bool:
    rname, rop, rver = split_dep(pattern)
    if meta.name != rname:
        return False
    if not rop:
        return True
    return version_satisfies(meta.version, rop, rver)


class Universe:
    """All packages available from configured sync repositories."""

    def __init__(self, sync: dict[str, list[PkgMeta]], arch: str | None = None):
        self.repo_order = list(sync.keys())
        self.repos = sync
        self.by_name: dict[str, PkgMeta] = {}
        for repo in self.repo_order:
            for meta in sync[repo]:
                if arch and meta.arch not in ("any", arch):
                    continue
                self.by_name.setdefault(meta.name, meta)

    def find_exact(self, name: str) -> PkgMeta | None:
        return self.by_name.get(name)

    def find_provider(self, dep: str) -> PkgMeta | None:
        for repo in self.repo_order:
            for meta in sorted(self.repos[repo], key=lambda m: m.name):
                if satisfies(meta, dep):
                    return meta
        return None

    def find(self, dep: str) -> PkgMeta | None:
        name, _, _ = split_dep(dep)
        exact = self.by_name.get(name)
        if exact is not None and satisfies(exact, dep):
            return exact
        return self.find_provider(dep)


@dataclass
class Plan:
    items: dict[str, PkgMeta] = field(default_factory=dict)
    explicit: dict[str, bool] = field(default_factory=dict)
    upgrades: set[str] = field(default_factory=set)
    replaced_removals: list[PkgMeta] = field(default_factory=list)
    local_files: dict[str, Path] = field(default_factory=dict)

    def add(self, meta: PkgMeta, explicit: bool) -> bool:
        if meta.name in self.items:
            if explicit:
                self.explicit[meta.name] = True
            return False
        self.items[meta.name] = meta
        self.explicit[meta.name] = explicit
        return True

    def ordered(self) -> list[PkgMeta]:
        """Dependencies before dependents (cycles broken deterministically)."""
        visited: set[str] = set()
        temp: set[str] = set()
        order: list[PkgMeta] = []

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in temp:
                return
            temp.add(name)
            meta = self.items[name]
            for dep in meta.depends:
                for other_name, other in self.items.items():
                    if other_name != name and satisfies(other, dep):
                        visit(other_name)
                        break
            temp.discard(name)
            visited.add(name)
            order.append(meta)

        for name in sorted(self.items):
            visit(name)
        return order


def _installed_satisfies(local: LocalDB, dep: str, excluded: set[str] | None = None) -> PkgMeta | None:
    excluded = excluded or set()
    for meta in local.packages.values():
        if meta.name in excluded:
            continue
        if satisfies(meta, dep):
            return meta
    return None


def _resolve_closure(
    plan: Plan,
    universe: Universe,
    local: LocalDB,
    excluded_installed: set[str],
) -> None:
    """Add dependencies until every dependency of every planned package is met."""
    queue = list(plan.items.values())
    while queue:
        meta = queue.pop(0)
        for dep in meta.depends:
            dep_provider = None
            for name, other in plan.items.items():
                if satisfies(other, dep):
                    dep_provider = name
                    break
            if dep_provider is not None:
                continue
            if _installed_satisfies(local, dep, excluded_installed | set(plan.items)):
                continue
            candidate = universe.find(dep)
            if candidate is None:
                raise ResolveError(
                    f"unable to satisfy dependency '{dep}' required by {meta.name}"
                )
            if not satisfies(candidate, dep):
                raise ResolveError(
                    f"unable to satisfy dependency '{dep}' required by {meta.name}"
                )
            existing = plan.items.get(candidate.name)
            if existing is not None:
                raise ResolveError(
                    f"conflicting versions for {candidate.name}: "
                    f"{existing.version} and {candidate.version}"
                )
            old = local.get(candidate.name)
            plan.add(candidate, explicit=False)
            if old is not None:
                plan.upgrades.add(candidate.name)
            queue.append(candidate)


def _plan_conflicts(plan: Plan, local: LocalDB, excluded_installed: set[str]) -> tuple[list[PkgMeta], bool]:
    """Check conflicts, returning (new replacement removals, changed)."""
    replacements: list[PkgMeta] = []
    changed = False
    plan_metas = list(plan.items.values())
    for i, a in enumerate(plan_metas):
        for b in plan_metas[i + 1:]:
            if a.name == b.name:
                continue
            if any(_conflict_match(c, b) for c in a.conflicts) or any(
                _conflict_match(c, a) for c in b.conflicts
            ):
                raise ResolveError(f"{a.name} and {b.name} are in conflict")
        for c in a.conflicts:
            for inst in local.packages.values():
                if inst.name == a.name or inst.name in plan.items or inst.name in excluded_installed:
                    continue
                if _conflict_match(c, inst):
                    if any(_replaces_match(r, inst) for r in a.replaces):
                        replacements.append(inst)
                        changed = True
                    else:
                        raise ResolveError(
                            f"{a.name} and installed {inst.name} are in conflict ({c})"
                        )
        # Installed packages may also declare conflicts against the new package.
        for inst in local.packages.values():
            if inst.name in plan.items or inst.name in excluded_installed:
                continue
            if any(_conflict_match(c, a) for c in inst.conflicts):
                if any(_replaces_match(r, inst) for r in a.replaces):
                    replacements.append(inst)
                    changed = True
                else:
                    raise ResolveError(
                        f"installed {inst.name} conflicts with {a.name}"
                    )
    return replacements, changed


def resolve_install(
    universe: Universe,
    local: LocalDB,
    targets: list[str],
    *,
    needed: bool = False,
    arch: str | None = None,
) -> Plan:
    plan = Plan()
    for target in targets:
        tpath = Path(target)
        if tpath.is_file() or is_package_file(target):
            meta = read_package_meta(tpath, repo="local")
            old = local.get(meta.name)
            if old is not None and old.version == meta.version and needed:
                continue
            plan.add(meta, explicit=True)
            plan.local_files[meta.name] = tpath
            if old is not None:
                plan.upgrades.add(meta.name)
            continue
        meta = universe.find_exact(target)
        if meta is None:
            # Allow installing a virtual package directly if exactly one
            # repository package provides it.
            meta = universe.find_provider(target)
        if meta is None:
            raise ResolveError(f"target not found: {target}")
        old = local.get(meta.name)
        if old is not None and old.version == meta.version and needed:
            continue
        plan.add(meta, explicit=True)
        if old is not None:
            plan.upgrades.add(meta.name)

    replaced: list[PkgMeta] = []
    while True:
        excluded = set(plan.items) | {m.name for m in replaced}
        before = len(plan.items)
        _resolve_closure(plan, universe, local, excluded)
        new_replacements, changed = _plan_conflicts(plan, local, set(plan.items) | {m.name for m in replaced})
        for r in new_replacements:
            if r.name not in {x.name for x in replaced}:
                replaced.append(r)
        if len(plan.items) == before and not changed:
            break
        if len(plan.items) == before and changed:
            # Replacements changed; rerun closure with them excluded once more.
            excluded = set(plan.items) | {m.name for m in replaced}
            _resolve_closure(plan, universe, local, excluded)
            break
    plan.replaced_removals = replaced
    return plan


def resolve_upgrade(universe: Universe, local: LocalDB) -> Plan:
    plan = Plan()
    for name, inst in sorted(local.packages.items()):
        cand = universe.find_exact(name)
        if cand is None:
            continue
        if vercmp(cand.version, inst.version) <= 0:
            continue
        plan.add(cand, explicit=inst.explicit)
        plan.upgrades.add(name)
    if not plan.items:
        return plan
    replaced: list[PkgMeta] = []
    while True:
        excluded = set(plan.items) | {m.name for m in replaced}
        before = len(plan.items)
        _resolve_closure(plan, universe, local, excluded)
        new_replacements, changed = _plan_conflicts(plan, local, set(plan.items) | {m.name for m in replaced})
        for r in new_replacements:
            if r.name not in {x.name for x in replaced}:
                replaced.append(r)
        if len(plan.items) == before and not changed:
            break
    plan.replaced_removals = replaced
    return plan


def resolve_remove(
    local: LocalDB,
    names: list[str],
    *,
    recursive: bool = False,
    cascade: bool = False,
) -> list[PkgMeta]:
    for name in names:
        if local.get(name) is None:
            raise ResolveError(f"target not found: {name}")
    remove: set[str] = set(names)
    pkgs = local.packages

    def unmet(remaining: dict[str, PkgMeta]) -> list[tuple[PkgMeta, str]]:
        problems: list[tuple[PkgMeta, str]] = []
        values = list(remaining.values())
        for meta in values:
            for dep in meta.depends:
                if not any(satisfies(other, dep) for other in values):
                    problems.append((meta, dep))
        return problems

    if cascade:
        changed = True
        while changed:
            changed = False
            remaining = {n: m for n, m in pkgs.items() if n not in remove}
            for meta, dep in unmet(remaining):
                if meta.name not in remove:
                    remove.add(meta.name)
                    changed = True

    if recursive:
        # Only consider dependencies of packages being removed, and only
        # packages that were installed as dependencies (reason == 1).
        frontier: set[str] = set()
        for name in list(remove):
            meta = pkgs.get(name)
            if meta is None:
                continue
            for dep in meta.depends:
                provider = _installed_satisfies(local, dep)
                if provider is not None:
                    frontier.add(provider.name)
        changed = True
        while changed:
            changed = False
            remaining = {n: m for n, m in pkgs.items() if n not in remove}
            for name in sorted(frontier):
                meta = remaining.get(name)
                if meta is None or meta.reason != 1:
                    continue
                without = {n: m for n, m in remaining.items() if n != name}
                if unmet(without):
                    continue
                # Not needed by anything remaining -> autoremove.
                remove.add(name)
                changed = True
                for dep in meta.depends:
                    provider = _installed_satisfies(local, dep, remove)
                    if provider is not None:
                        frontier.add(provider.name)
                break

    remaining = {n: m for n, m in pkgs.items() if n not in remove}
    problems = unmet(remaining)
    if problems:
        meta, dep = problems[0]
        raise ResolveError(f"removing packages breaks dependency '{dep}' required by {meta.name}")

    # Removal order: dependents before their dependencies.
    order: list[PkgMeta] = []
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        visited.add(name)
        meta = pkgs[name]
        # First visit packages that depend on this one.
        for other_name in remove:
            if other_name == name:
                continue
            other = pkgs[other_name]
            if any(satisfies(meta, dep) for dep in other.depends):
                visit(other_name)
        order.append(meta)

    for name in sorted(remove):
        visit(name)
    return order
