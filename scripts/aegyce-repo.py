#!/usr/bin/env python3.12
"""Standalone zero-dependency git-repo manifest validator and workspace helper for Aegyce."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
from typing import Iterable
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

VERSION = "1.0"
REPO_ROOT = Path(__file__).resolve().parent.parent

PRIMARY_LAYERS: frozenset[str] = frozenset(
    {"agents", "ecosystem", "web", "references", "runtime", "frontend"}
)
CONTROL_GROUPS: frozenset[str] = frozenset({"notdefault"})
ALLOWED_GROUPS: frozenset[str] = PRIMARY_LAYERS | CONTROL_GROUPS
FORBIDDEN_GROUPS: frozenset[str] = frozenset({"public", "private", "internal", "default"})

SCP_GIT_URL_RE = re.compile(r"^(?:(?P<user>[^@:/]+)@)?(?P<host>[^:/]+):(?P<path>.+)$")
SECRET_RE = re.compile(
    r"BEGIN\s+[A-Z0-9 ]*PRIVATE KEY|BEGIN RSA|BEGIN EC|BEGIN OPENSSH|ghp_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}",
    re.IGNORECASE,
)
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".agt", ".pyc"}
VALID_FETCH_SCHEMES = ("ssh://", "https://", "http://", "git://", "file://")


@dataclass(frozen=True)
class Remote:
    name: str
    fetch: str


@dataclass(frozen=True)
class DefaultConfig:
    remote: str | None = None
    revision: str | None = None
    sync_j: int = 4


@dataclass(frozen=True)
class Project:
    name: str
    path: str
    remote: str
    revision: str
    groups: tuple[str, ...]
    primary_layer: str
    remote_url: str

    @property
    def is_notdefault(self) -> bool:
        return "notdefault" in self.groups


@dataclass(frozen=True)
class Manifest:
    source_path: Path
    included_files: tuple[Path, ...]
    remotes: dict[str, Remote]
    default: DefaultConfig
    projects: tuple[Project, ...]


@dataclass
class ValidationReport:
    manifest: str
    included_files: list[str]
    project_count: int
    default_project_count: int
    optional_project_count: int
    layers: dict[str, int]
    remotes: list[str]
    errors: list[str] = field(default_factory=list)
    workspace_checks: dict[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


class ManifestError(ValueError):
    """Raised when a manifest XML document violates structure, include, or layering rules."""


def resolve_manifest_path(manifest_arg: str) -> Path:
    candidate = Path(manifest_arg)
    if candidate.is_file():
        return candidate.resolve()
    repo_candidate = REPO_ROOT / manifest_arg
    if repo_candidate.is_file():
        return repo_candidate.resolve()
    return candidate.resolve()


def normalize_relative_path(raw_path: str) -> str:
    if not raw_path or raw_path != raw_path.strip():
        raise ManifestError(f"Invalid empty or whitespace-padded path: {raw_path!r}")
    if "\\" in raw_path:
        raise ManifestError(f"Backslashes are not allowed in manifest path: {raw_path!r}")
    posix = PurePosixPath(raw_path)
    if posix.is_absolute():
        raise ManifestError(f"Absolute path is not allowed in manifest: {raw_path!r}")
    parts = posix.parts
    if not parts or "." in parts or ".." in parts:
        raise ManifestError(f"Unsafe relative path in manifest: {raw_path!r}")
    if any(part.startswith(".") for part in parts):
        raise ManifestError(f"Hidden dot-prefixed path segment is not allowed: {raw_path!r}")
    normalized = "/".join(parts)
    if raw_path.rstrip("/") != normalized:
        raise ManifestError(f"Path must be normalized without redundant separators: {raw_path!r}")
    return normalized


def build_remote_url(fetch: str, name: str) -> str:
    if fetch.startswith("file://"):
        base = fetch.rstrip("/")
        rel = name.lstrip("/")
        return f"{base}/{rel}"
    if SCP_GIT_URL_RE.match(fetch) and not fetch.startswith(VALID_FETCH_SCHEMES):
        sep = "" if fetch.endswith((":", "/")) else "/"
        url = f"{fetch}{sep}{name.lstrip('/')}"
    else:
        url = f"{fetch.rstrip('/')}/{name.lstrip('/')}"
    if not url.endswith(".git"):
        url = f"{url}.git"
    return url


def effective_remote_url(manifest: Manifest, project: Project, *, use_ssh: bool = False) -> str:
    if not use_ssh or project.remote != "aegyce":
        return project.remote_url
    ssh_remote = manifest.remotes.get("aegyce-ssh")
    if ssh_remote is None:
        raise ManifestError("--ssh requested, but manifest does not declare remote 'aegyce-ssh'")
    return build_remote_url(ssh_remote.fetch, project.name)


def canonical_git_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        return ""
    if cleaned.startswith(VALID_FETCH_SCHEMES):
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc
        if "@" in netloc:
            user, host = netloc.rsplit("@", 1)
            netloc = f"{user}@{host.lower()}"
        else:
            netloc = netloc.lower()
        path = parsed.path.rstrip("/")
        if path.endswith(".git"):
            path = path[:-4]
        return f"{scheme}://{netloc}{path}"

    scp = SCP_GIT_URL_RE.match(cleaned)
    if scp:
        user = scp.group("user") or "git"
        host = scp.group("host").lower()
        path = scp.group("path").lstrip("/").rstrip("/")
        if path.endswith(".git"):
            path = path[:-4]
        return f"ssh://{user}@{host}/{path}"

    normalized = cleaned.rstrip("/")
    if normalized.endswith(".git"):
        normalized = normalized[:-4]
    return normalized


def _validate_project_groups(project_name: str, raw_groups: str | None) -> tuple[tuple[str, ...], str]:
    if not raw_groups or not raw_groups.strip():
        raise ManifestError(f"<project name={project_name!r}> is missing required 'groups' attribute")
    tokens = [token.strip() for token in raw_groups.split(",") if token.strip()]
    if not tokens:
        raise ManifestError(f"<project name={project_name!r}> has empty 'groups' attribute")
    if len(set(tokens)) != len(tokens):
        raise ManifestError(f"<project name={project_name!r}> has duplicate group tokens: {raw_groups!r}")

    for token in tokens:
        if token in FORBIDDEN_GROUPS:
            raise ManifestError(
                f"<project name={project_name!r}> uses forbidden visibility/redundant group {token!r}"
            )
        if token not in ALLOWED_GROUPS:
            raise ManifestError(
                f"<project name={project_name!r}> uses unsupported group {token!r}; "
                f"allowed groups: {sorted(ALLOWED_GROUPS)}"
            )

    group_set = set(tokens)
    primaries = sorted(group_set & PRIMARY_LAYERS)
    if len(primaries) != 1:
        raise ManifestError(
            f"<project name={project_name!r}> must belong to exactly 1 primary layer "
            f"in {sorted(PRIMARY_LAYERS)}, found {primaries}"
        )
    primary = primaries[0]

    if primary == "references" and "notdefault" not in group_set:
        raise ManifestError(
            f"<project name={project_name!r}> in 'references' layer must include 'notdefault'"
        )
    if primary != "references" and "notdefault" in group_set:
        raise ManifestError(
            f"<project name={project_name!r}> in layer {primary!r} must not include 'notdefault'"
        )

    return tuple(tokens), primary


def _load_manifest_elements(
    xml_path: Path,
    root_dir: Path,
    include_stack: tuple[Path, ...],
    included_files: list[Path],
    collected: list[tuple[Path, ET.Element]],
) -> None:
    resolved = xml_path.resolve()
    try:
        resolved.relative_to(root_dir)
    except ValueError as exc:
        raise ManifestError(
            f"Included manifest escapes manifest root {root_dir}: {xml_path}"
        ) from exc

    if resolved in include_stack:
        chain = " -> ".join(str(p.relative_to(root_dir)) for p in (*include_stack, resolved))
        raise ManifestError(f"Circular <include> cycle detected: {chain}")

    if not resolved.is_file():
        raise ManifestError(f"Manifest file not found: {xml_path}")

    try:
        tree = ET.parse(resolved)
    except ET.ParseError as exc:
        raise ManifestError(f"Malformed XML in {resolved}: {exc}") from exc

    root = tree.getroot()
    if root.tag != "manifest":
        raise ManifestError(f"Manifest root element must be <manifest>, got <{root.tag}> in {resolved}")

    allowed_children = {
        "include",
        "remote",
        "default",
        "project",
        "notice",
        "manifest-server",
        "repo-hooks",
    }
    next_stack = (*include_stack, resolved)

    for child in root:
        if not isinstance(child.tag, str):
            continue
        if child.tag not in allowed_children:
            raise ManifestError(f"Unsupported element <{child.tag}> in {resolved}")
        if child.tag == "include":
            raw_inc = child.attrib.get("name")
            if not raw_inc:
                raise ManifestError(f"<include> element missing required 'name' attribute in {resolved}")
            norm_inc = normalize_relative_path(raw_inc)
            inc_path = root_dir / norm_inc
            if inc_path.is_symlink():
                raise ManifestError(f"Symlink <include> target is not allowed: {norm_inc!r}")
            inc_resolved = inc_path.resolve()
            try:
                inc_resolved.relative_to(root_dir)
            except ValueError as exc:
                raise ManifestError(f"<include name={norm_inc!r}> escapes manifest root") from exc
            if inc_resolved not in included_files:
                included_files.append(inc_resolved)
            _load_manifest_elements(inc_resolved, root_dir, next_stack, included_files, collected)
        else:
            collected.append((resolved, child))


def parse_manifest(manifest_path: Path) -> Manifest:
    resolved_manifest = manifest_path.resolve()
    if not resolved_manifest.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")
    root_dir = resolved_manifest.parent

    included_files: list[Path] = []
    collected: list[tuple[Path, ET.Element]] = []
    _load_manifest_elements(resolved_manifest, root_dir, (), included_files, collected)

    remotes: dict[str, Remote] = {}
    default_cfg: DefaultConfig | None = None
    raw_projects: list[ET.Element] = []

    for source, child in collected:
        if child.tag == "remote":
            name = (child.attrib.get("name") or "").strip()
            fetch = (child.attrib.get("fetch") or "").strip()
            if not name:
                raise ManifestError(f"<remote> element is missing required 'name' attribute in {source}")
            if not fetch:
                raise ManifestError(f"<remote name={name!r}> is missing required 'fetch' attribute in {source}")
            if not (fetch.startswith(VALID_FETCH_SCHEMES) or SCP_GIT_URL_RE.match(fetch)):
                raise ManifestError(f"<remote name={name!r}> has invalid fetch URL: {fetch!r}")
            if name in remotes:
                raise ManifestError(f"Duplicate <remote> name: {name!r}")
            remotes[name] = Remote(name=name, fetch=fetch)
        elif child.tag == "default":
            if default_cfg is not None:
                raise ManifestError("Manifest (including <include> fragments) must contain at most one <default>")
            def_remote = (child.attrib.get("remote") or "").strip() or None
            def_revision = (child.attrib.get("revision") or "").strip() or None
            sync_j_raw = (child.attrib.get("sync-j") or "4").strip()
            try:
                sync_j = int(sync_j_raw)
                if sync_j < 1:
                    raise ValueError
            except ValueError as exc:
                raise ManifestError(
                    f"<default sync-j={sync_j_raw!r}> must be a positive integer"
                ) from exc
            default_cfg = DefaultConfig(remote=def_remote, revision=def_revision, sync_j=sync_j)
        elif child.tag == "project":
            raw_projects.append(child)

    if not remotes:
        raise ManifestError("Manifest must declare at least one <remote>")
    if default_cfg is None:
        default_cfg = DefaultConfig()
    if default_cfg.remote is not None and default_cfg.remote not in remotes:
        raise ManifestError(
            f"<default remote={default_cfg.remote!r}> references undeclared remote"
        )
    if not raw_projects:
        raise ManifestError("Manifest must declare at least one <project>")

    projects: list[Project] = []
    seen_paths: set[str] = set()
    seen_names: set[str] = set()

    for elem in raw_projects:
        raw_name = elem.attrib.get("name")
        raw_path = elem.attrib.get("path")
        if not raw_name or raw_name != raw_name.strip():
            raise ManifestError(f"<project> has missing or invalid 'name': {raw_name!r}")
        if not raw_path:
            raise ManifestError(f"<project name={raw_name!r}> is missing required 'path'")
        norm_path = normalize_relative_path(raw_path)

        if norm_path in seen_paths:
            raise ManifestError(f"Duplicate project path in manifest: {norm_path!r}")
        if raw_name in seen_names:
            raise ManifestError(f"Duplicate project name in manifest: {raw_name!r}")

        remote_name = (elem.attrib.get("remote") or default_cfg.remote or "").strip()
        if not remote_name or remote_name not in remotes:
            raise ManifestError(
                f"<project name={raw_name!r}> references undeclared remote: {remote_name!r}"
            )
        revision = (elem.attrib.get("revision") or default_cfg.revision or "").strip()
        if not revision:
            raise ManifestError(
                f"<project name={raw_name!r}> has no revision and no <default revision>"
            )

        groups, primary_layer = _validate_project_groups(raw_name, elem.attrib.get("groups"))
        remote_url = build_remote_url(remotes[remote_name].fetch, raw_name)

        seen_paths.add(norm_path)
        seen_names.add(raw_name)
        projects.append(
            Project(
                name=raw_name,
                path=norm_path,
                remote=remote_name,
                revision=revision,
                groups=groups,
                primary_layer=primary_layer,
                remote_url=remote_url,
            )
        )

    sorted_paths = sorted(seen_paths)
    for prev, curr in zip(sorted_paths, sorted_paths[1:]):
        if curr.startswith(f"{prev}/"):
            raise ManifestError(f"Overlapping nested project paths: {prev!r} and {curr!r}")

    return Manifest(
        source_path=resolved_manifest,
        included_files=tuple(included_files),
        remotes=remotes,
        default=default_cfg,
        projects=tuple(projects),
    )


def select_projects(
    manifest: Manifest,
    group_arg: str | None,
    *,
    include_notdefault_when_unspecified: bool = False,
) -> list[Project]:
    """Filter projects using standard git-repo group semantics (virtual 'default', 'all', '-group')."""
    if not group_arg:
        if include_notdefault_when_unspecified:
            return list(manifest.projects)
        return [p for p in manifest.projects if not p.is_notdefault]

    tokens = [t.strip() for t in group_arg.split(",") if t.strip()]
    if not tokens:
        return [p for p in manifest.projects if not p.is_notdefault]

    include_all = "all" in tokens
    include_default = "default" in tokens
    excludes = {t[1:] for t in tokens if t.startswith("-") and len(t) > 1}
    includes = {t for t in tokens if not t.startswith("-") and t not in ("all", "default")}

    # If only negative filters are given (e.g. "-web"), start from virtual 'default' group.
    if not include_all and not include_default and not includes and excludes:
        include_default = True

    selected: list[Project] = []
    for project in manifest.projects:
        group_set = set(project.groups)
        if excludes & group_set:
            continue
        if "default" in excludes and not project.is_notdefault:
            continue

        matched = False
        if include_all:
            matched = True
        elif include_default and not project.is_notdefault:
            matched = True
        if includes and (includes & group_set):
            matched = True

        if matched:
            selected.append(project)
    return selected


def shebang_interpreter(line: bytes) -> str | None:
    fields = line[2:].decode("utf-8", "surrogateescape").split(None, 1)
    if not fields:
        return None
    interpreter = PurePosixPath(fields[0]).name
    if interpreter != "env" or len(fields) == 1:
        return interpreter
    arguments = re.sub(r"^(?:-[iv]*S|--split-string=)", "", fields[1])
    try:
        tokens = iter(shlex.split(arguments))
    except ValueError:
        tokens = iter(arguments.split())
    options = True
    for token in tokens:
        if options and token.startswith("-"):
            if token in ("-", "--"):
                options = False
            elif token in ("--unset", "--chdir", "--argv0") or re.fullmatch(
                r"-[iv]*[uCa]", token
            ):
                next(tokens, None)
            continue
        options = False
        if "=" not in token:
            return PurePosixPath(token).name
    return None


def validate_repo_hygiene(repo_root: Path) -> list[str]:
    errors: list[str] = []
    license_path = repo_root / "LICENSE"
    commercial_path = repo_root / "COMMERCIAL-LICENSE.md"
    if not license_path.is_file():
        errors.append("Missing LICENSE file")
    else:
        license_text = license_path.read_text(encoding="utf-8")
        if "Attribution-NonCommercial 4.0 International" not in license_text:
            errors.append("LICENSE must contain the unmodified CC BY-NC 4.0 text")
    if not commercial_path.is_file():
        errors.append("Missing COMMERCIAL-LICENSE.md file")

    xml_files: set[Path] = set()
    for path in sorted(repo_root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(repo_root).as_posix()
        if path.is_symlink():
            errors.append(f"Repository must not contain symlinks: {rel}")
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() == ".xml":
            xml_files.add(path.resolve())
        raw = path.read_bytes()
        first_line = raw.split(b"\n", 1)[0]
        if first_line.startswith(b"#!"):
            interp = shebang_interpreter(first_line)
            if interp in ("python", "python3"):
                errors.append(f"Specify an explicit Python minor version in shebang: {rel}")
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        if rel in ("scripts/aegyce-repo.py", "tests/test_manifest.py"):
            continue
        text = raw.decode("utf-8", "ignore")
        if SECRET_RE.search(text):
            errors.append(f"Potential secret or private key pattern found in {rel}")

    default_path = repo_root / "default.xml"
    if not default_path.is_file():
        errors.append("Missing default.xml manifest")
        return errors

    try:
        default_manifest = parse_manifest(default_path)
    except ManifestError as exc:
        errors.append(f"default.xml: {exc}")
        return errors

    aegyce_remote = default_manifest.remotes.get("aegyce")
    if aegyce_remote is None or aegyce_remote.fetch != "https://github.com/Aegyce/":
        errors.append("default.xml remote 'aegyce' must use https://github.com/Aegyce/")
    ssh_remote = default_manifest.remotes.get("aegyce-ssh")
    if ssh_remote is None or ssh_remote.fetch != "ssh://git@github.com/Aegyce/":
        errors.append("default.xml remote 'aegyce-ssh' must use ssh://git@github.com/Aegyce/")
    gh_remote = default_manifest.remotes.get("github")
    if gh_remote is None or gh_remote.fetch != "https://github.com/":
        errors.append("default.xml remote 'github' must use https://github.com/")
    if default_manifest.default.remote != "aegyce" or default_manifest.default.revision != "main":
        errors.append("default.xml <default> must bind remote='aegyce' and revision='main'")

    for proj in default_manifest.projects:
        if not proj.path.startswith("Development/"):
            errors.append(f"Manifest project path must reside under 'Development/': {proj.path!r}")
        if not proj.remote_url.startswith("https://"):
            errors.append(f"Public manifest default fetch URL must use HTTPS: {proj.remote_url!r}")

    referenced_xml = {default_manifest.source_path, *default_manifest.included_files}
    orphan_xml = sorted(xml_files - referenced_xml)
    for orphan in orphan_xml:
        errors.append(f"Unreferenced XML file in repository: {orphan.relative_to(repo_root).as_posix()}")

    return errors


def validate_workspace_coverage(manifest: Manifest, workspace: Path) -> tuple[list[str], dict[str, object]]:
    errors: list[str] = []
    ws = workspace.resolve()
    if not ws.is_dir():
        return [f"Workspace directory does not exist: {ws}"], {}

    present_repos = 0
    default_total = 0
    default_present = 0

    for project in manifest.projects:
        if not project.is_notdefault:
            default_total += 1
        target = ws / project.path
        if target.exists():
            resolved = target.resolve()
            try:
                resolved.relative_to(ws)
            except ValueError:
                errors.append(
                    f"Workspace path {project.path!r} resolves outside workspace: {resolved}"
                )
                continue
            if target.is_dir() and (target / ".git").exists():
                present_repos += 1
                if not project.is_notdefault:
                    default_present += 1

    checks: dict[str, object] = {
        "workspace": str(ws),
        "total_projects": len(manifest.projects),
        "present_repos": present_repos,
        "missing_repos": len(manifest.projects) - present_repos,
        "default_total": default_total,
        "default_present": default_present,
    }
    return errors, checks


def run_git(repo_dir: Path, args: Iterable[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def inspect_project_status(
    manifest: Manifest, workspace: Path, project: Project, *, use_ssh: bool = False
) -> dict[str, object]:
    expected_origin = effective_remote_url(manifest, project, use_ssh=use_ssh)
    target = workspace / project.path
    record: dict[str, object] = {
        "name": project.name,
        "path": project.path,
        "remote": "aegyce-ssh" if (use_ssh and project.remote == "aegyce") else project.remote,
        "primary_layer": project.primary_layer,
        "groups": list(project.groups),
        "default": not project.is_notdefault,
        "expected_revision": project.revision,
        "expected_origin": expected_origin,
        "exists": False,
        "is_git": False,
        "branch": None,
        "head_sha": None,
        "branch_matches": False,
        "dirty_count": 0,
        "origin": None,
        "origin_status": "missing_repo",
    }

    if not target.is_dir():
        return record
    record["exists"] = True

    if not (target / ".git").exists():
        return record
    record["is_git"] = True

    br = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = br.stdout.strip() if br.returncode == 0 else None
    sha = run_git(target, ["rev-parse", "--short", "HEAD"])
    head_sha = sha.stdout.strip() if sha.returncode == 0 else None

    porcelain = run_git(target, ["status", "--porcelain"])
    dirty_lines = [line for line in porcelain.stdout.splitlines() if line.strip()] if porcelain.returncode == 0 else []

    rem = run_git(target, ["remote", "get-url", "origin"])
    origin_url = rem.stdout.strip() if rem.returncode == 0 else None

    if not origin_url:
        origin_status = "missing"
    elif canonical_git_url(origin_url) == canonical_git_url(expected_origin):
        origin_status = "match"
    else:
        origin_status = "mismatch"

    record.update(
        {
            "branch": branch,
            "head_sha": head_sha,
            "branch_matches": branch == project.revision,
            "dirty_count": len(dirty_lines),
            "origin": origin_url,
            "origin_status": origin_status,
        }
    )
    return record


def cmd_validate(args: argparse.Namespace) -> int:
    manifest_path = resolve_manifest_path(args.manifest)
    errors: list[str] = []
    manifest: Manifest | None = None
    try:
        manifest = parse_manifest(manifest_path)
    except ManifestError as exc:
        errors.append(str(exc))

    ws_checks: dict[str, object] = {}
    if manifest is not None and args.workspace:
        ws_errors, ws_checks = validate_workspace_coverage(manifest, Path(args.workspace))
        errors.extend(ws_errors)

    if args.repo_hygiene:
        hygiene_root = manifest_path.parent
        errors.extend(validate_repo_hygiene(hygiene_root))

    layers: dict[str, int] = {}
    if manifest is not None:
        for proj in manifest.projects:
            layers[proj.primary_layer] = layers.get(proj.primary_layer, 0) + 1

    included_rel = (
        [str(p.relative_to(manifest.source_path.parent)) for p in manifest.included_files]
        if manifest
        else []
    )
    report = ValidationReport(
        manifest=str(manifest_path),
        included_files=included_rel,
        project_count=len(manifest.projects) if manifest else 0,
        default_project_count=sum(1 for p in manifest.projects if not p.is_notdefault) if manifest else 0,
        optional_project_count=sum(1 for p in manifest.projects if p.is_notdefault) if manifest else 0,
        layers=dict(sorted(layers.items())),
        remotes=sorted(manifest.remotes.keys()) if manifest else [],
        errors=errors,
        workspace_checks=ws_checks,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "ok": report.ok,
                    "manifest": report.manifest,
                    "included_files": report.included_files,
                    "project_count": report.project_count,
                    "default_project_count": report.default_project_count,
                    "optional_project_count": report.optional_project_count,
                    "layers": report.layers,
                    "remotes": report.remotes,
                    "workspace_checks": report.workspace_checks,
                    "errors": report.errors,
                },
                indent=2,
            )
        )
    else:
        if report.ok:
            layer_desc = ", ".join(f"{k}={v}" for k, v in report.layers.items())
            print(
                f"VALID: {manifest_path.name} "
                f"({report.project_count} projects: {report.default_project_count} default, "
                f"{report.optional_project_count} optional; "
                f"includes={len(report.included_files)}; remotes={','.join(report.remotes)})"
            )
            print(f"  layers: {layer_desc}")
            if report.workspace_checks:
                print(
                    "  workspace: "
                    f"default={report.workspace_checks['default_present']}/{report.workspace_checks['default_total']}, "
                    f"total_present={report.workspace_checks['present_repos']}/{report.workspace_checks['total_projects']}"
                )
        else:
            print(f"INVALID: {manifest_path}", file=sys.stderr)
            for err in report.errors:
                print(f"  - {err}", file=sys.stderr)

    return 0 if report.ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    manifest_path = resolve_manifest_path(args.manifest)
    try:
        manifest = parse_manifest(manifest_path)
    except ManifestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(f"ERROR: Workspace directory does not exist: {workspace}", file=sys.stderr)
        return 1

    if args.ssh and "aegyce-ssh" not in manifest.remotes:
        print("ERROR: --ssh requested, but manifest does not declare remote 'aegyce-ssh'", file=sys.stderr)
        return 1

    selected = select_projects(
        manifest, args.group, include_notdefault_when_unspecified=True
    )
    jobs = max(1, args.jobs or manifest.default.sync_j)

    results_by_path: dict[str, dict[str, object]] = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        future_map = {
            pool.submit(inspect_project_status, manifest, workspace, project, use_ssh=args.ssh): project.path
            for project in selected
        }
        for future in as_completed(future_map):
            path = future_map[future]
            results_by_path[path] = future.result()

    ordered = [results_by_path[p.path] for p in selected]
    summary = {
        "total": len(ordered),
        "present": sum(1 for r in ordered if r["is_git"]),
        "missing": sum(1 for r in ordered if not r["is_git"]),
        "branch_match": sum(1 for r in ordered if r["is_git"] and r["branch_matches"]),
        "branch_mismatch": sum(1 for r in ordered if r["is_git"] and not r["branch_matches"]),
        "dirty": sum(1 for r in ordered if r["is_git"] and int(r["dirty_count"]) > 0),
        "origin_match": sum(1 for r in ordered if r["origin_status"] == "match"),
        "origin_missing": sum(1 for r in ordered if r["origin_status"] == "missing"),
        "origin_mismatch": sum(1 for r in ordered if r["origin_status"] == "mismatch"),
    }

    if args.json:
        print(
            json.dumps(
                {
                    "manifest": str(manifest_path),
                    "workspace": str(workspace),
                    "use_ssh": args.ssh,
                    "summary": summary,
                    "projects": ordered,
                },
                indent=2,
            )
        )
        return 0

    path_width = max(44, *(len(str(r["path"])) for r in ordered)) if ordered else 44
    header = f"{'PATH':<{path_width}} {'LAYER':<11} {'STATE':<8} {'BRANCH':<20} {'DIRTY':>5} {'ORIGIN':<10}"
    print(header)
    print("-" * len(header))
    for r in ordered:
        path = str(r["path"])
        layer = str(r["primary_layer"])
        if not r["is_git"]:
            state = "MISSING" if not r["exists"] else "NON-GIT"
            branch_col = f"- ({r['expected_revision']})"
            dirty_col = "-"
            origin_col = "-"
        else:
            state = "OK" if r["default"] else "OPT"
            br = str(r["branch"] or "?")
            exp = str(r["expected_revision"])
            branch_col = br if br == exp else f"{br} (!={exp})"
            dirty_col = str(r["dirty_count"])
            origin_col = str(r["origin_status"]).upper()
        print(f"{path:<{path_width}} {layer:<11} {state:<8} {branch_col:<20} {dirty_col:>5} {origin_col:<10}")

    print("-" * len(header))
    print(
        f"Total: {summary['total']} | Present: {summary['present']} | Missing: {summary['missing']} | "
        f"Branch OK/Mismatch: {summary['branch_match']}/{summary['branch_mismatch']} | "
        f"Dirty: {summary['dirty']} | "
        f"Origin match/missing/mismatch: {summary['origin_match']}/{summary['origin_missing']}/{summary['origin_mismatch']}"
    )
    return 0


def cmd_bind_remotes(args: argparse.Namespace) -> int:
    manifest_path = resolve_manifest_path(args.manifest)
    try:
        manifest = parse_manifest(manifest_path)
    except ManifestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(f"ERROR: Workspace directory does not exist: {workspace}", file=sys.stderr)
        return 1

    if args.ssh and "aegyce-ssh" not in manifest.remotes:
        print("ERROR: --ssh requested, but manifest does not declare remote 'aegyce-ssh'", file=sys.stderr)
        return 1

    selected = select_projects(
        manifest, args.group, include_notdefault_when_unspecified=False
    )
    remote_name = args.remote_name
    actions: list[dict[str, object]] = []
    exit_code = 0

    for project in selected:
        target = workspace / project.path
        expected_url = effective_remote_url(manifest, project, use_ssh=args.ssh)
        if not target.is_dir() or not (target / ".git").exists():
            actions.append(
                {
                    "path": project.path,
                    "action": "skip_missing",
                    "remote": remote_name,
                    "expected_url": expected_url,
                }
            )
            if not args.json:
                print(f"[SKIP] {project.path}: repository not present")
            continue

        existing_proc = run_git(target, ["remote", "get-url", remote_name])
        existing_url = existing_proc.stdout.strip() if existing_proc.returncode == 0 else None

        if not existing_url:
            if args.dry_run:
                actions.append(
                    {
                        "path": project.path,
                        "action": "dry_run_add",
                        "remote": remote_name,
                        "expected_url": expected_url,
                    }
                )
                if not args.json:
                    print(f"[DRY-RUN ADD] {project.path}: {remote_name} -> {expected_url}")
            else:
                res = run_git(target, ["remote", "add", remote_name, expected_url])
                if res.returncode != 0:
                    exit_code = 1
                    actions.append(
                        {
                            "path": project.path,
                            "action": "error",
                            "remote": remote_name,
                            "error": res.stderr.strip(),
                        }
                    )
                    if not args.json:
                        print(f"[ERROR] {project.path}: {res.stderr.strip()}", file=sys.stderr)
                else:
                    actions.append(
                        {
                            "path": project.path,
                            "action": "added",
                            "remote": remote_name,
                            "url": expected_url,
                        }
                    )
                    if not args.json:
                        print(f"[ADD] {project.path}: {remote_name} -> {expected_url}")
        elif canonical_git_url(existing_url) == canonical_git_url(expected_url):
            actions.append(
                {
                    "path": project.path,
                    "action": "unchanged",
                    "remote": remote_name,
                    "url": existing_url,
                }
            )
            if not args.json:
                print(f"[OK] {project.path}: {remote_name} matches {existing_url}")
        elif args.force:
            if args.dry_run:
                actions.append(
                    {
                        "path": project.path,
                        "action": "dry_run_update",
                        "remote": remote_name,
                        "previous_url": existing_url,
                        "expected_url": expected_url,
                    }
                )
                if not args.json:
                    print(
                        f"[DRY-RUN UPDATE] {project.path}: {remote_name} {existing_url} -> {expected_url}"
                    )
            else:
                res = run_git(target, ["remote", "set-url", remote_name, expected_url])
                if res.returncode != 0:
                    exit_code = 1
                    actions.append(
                        {
                            "path": project.path,
                            "action": "error",
                            "remote": remote_name,
                            "error": res.stderr.strip(),
                        }
                    )
                    if not args.json:
                        print(f"[ERROR] {project.path}: {res.stderr.strip()}", file=sys.stderr)
                else:
                    actions.append(
                        {
                            "path": project.path,
                            "action": "updated",
                            "remote": remote_name,
                            "previous_url": existing_url,
                            "url": expected_url,
                        }
                    )
                    if not args.json:
                        print(
                            f"[UPDATE] {project.path}: {remote_name} {existing_url} -> {expected_url}"
                        )
        else:
            actions.append(
                {
                    "path": project.path,
                    "action": "conflict",
                    "remote": remote_name,
                    "current_url": existing_url,
                    "expected_url": expected_url,
                }
            )
            if not args.json:
                print(
                    f"[CONFLICT] {project.path}: {remote_name} is {existing_url}, "
                    f"expected {expected_url} (use --force to overwrite)"
                )

    if args.json:
        print(
            json.dumps(
                {
                    "manifest": str(manifest_path),
                    "workspace": str(workspace),
                    "use_ssh": args.ssh,
                    "dry_run": args.dry_run,
                    "force": args.force,
                    "actions": actions,
                },
                indent=2,
            )
        )
    return exit_code


def sync_single_project(
    manifest: Manifest,
    workspace: Path,
    project: Project,
    *,
    dry_run: bool,
    use_ssh: bool = False,
) -> dict[str, object]:
    target = (workspace / project.path).resolve()
    try:
        target.relative_to(workspace)
    except ValueError:
        return {
            "path": project.path,
            "action": "error",
            "ok": False,
            "message": f"Target path escapes workspace: {target}",
        }

    clone_url = effective_remote_url(manifest, project, use_ssh=use_ssh)

    if not target.exists():
        if dry_run:
            return {
                "path": project.path,
                "action": "dry_run_clone",
                "ok": True,
                "url": clone_url,
                "revision": project.revision,
                "message": f"git clone --branch {project.revision} {clone_url} {target}",
            }
        target.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["git", "clone", "--branch", project.revision, clone_url, str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return {
                "path": project.path,
                "action": "clone_failed",
                "ok": False,
                "message": proc.stderr.strip() or proc.stdout.strip(),
            }
        return {
            "path": project.path,
            "action": "cloned",
            "ok": True,
            "url": clone_url,
            "revision": project.revision,
            "message": f"Cloned {project.revision}",
        }

    if not (target / ".git").exists():
        return {
            "path": project.path,
            "action": "error",
            "ok": False,
            "message": f"Target exists but is not a git repository: {target}",
        }

    origin_proc = run_git(target, ["remote", "get-url", "origin"])
    has_origin = origin_proc.returncode == 0 and bool(origin_proc.stdout.strip())
    if dry_run:
        if has_origin:
            return {
                "path": project.path,
                "action": "dry_run_fetch",
                "ok": True,
                "url": origin_proc.stdout.strip(),
                "revision": project.revision,
                "message": f"git -C {target} fetch --prune origin (fast-forward {project.revision} if clean)",
            }
        return {
            "path": project.path,
            "action": "dry_run_skip_no_origin",
            "ok": True,
            "revision": project.revision,
            "message": "No 'origin' remote configured; run bind-remotes first",
        }

    if not has_origin:
        return {
            "path": project.path,
            "action": "skip_no_origin",
            "ok": False,
            "message": "No 'origin' remote configured; run bind-remotes first",
        }

    fetch_proc = run_git(target, ["fetch", "--prune", "origin"])
    if fetch_proc.returncode != 0:
        return {
            "path": project.path,
            "action": "fetch_failed",
            "ok": False,
            "message": fetch_proc.stderr.strip() or fetch_proc.stdout.strip(),
        }

    branch_proc = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    porcelain = run_git(target, ["status", "--porcelain"])
    is_dirty = bool(porcelain.stdout.strip()) if porcelain.returncode == 0 else True

    if current_branch != project.revision:
        return {
            "path": project.path,
            "action": "fetched_branch_mismatch",
            "ok": True,
            "message": f"Fetched origin; local branch is {current_branch!r} (manifest expects {project.revision!r})",
        }
    if is_dirty:
        return {
            "path": project.path,
            "action": "fetched_dirty",
            "ok": True,
            "message": "Fetched origin; working tree has uncommitted changes (skipped fast-forward)",
        }

    ref_check = run_git(target, ["rev-parse", "--verify", f"origin/{project.revision}"])
    if ref_check.returncode != 0:
        return {
            "path": project.path,
            "action": "fetched_no_remote_ref",
            "ok": True,
            "message": f"Fetched origin; remote ref origin/{project.revision} not found",
        }

    ff_proc = run_git(target, ["merge", "--ff-only", f"origin/{project.revision}"])
    if ff_proc.returncode != 0:
        return {
            "path": project.path,
            "action": "ff_failed",
            "ok": False,
            "message": ff_proc.stderr.strip() or ff_proc.stdout.strip(),
        }

    return {
        "path": project.path,
        "action": "synced",
        "ok": True,
        "message": f"Synced {project.revision}",
    }


def cmd_sync(args: argparse.Namespace) -> int:
    manifest_path = resolve_manifest_path(args.manifest)
    try:
        manifest = parse_manifest(manifest_path)
    except ManifestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.ssh and "aegyce-ssh" not in manifest.remotes:
        print("ERROR: --ssh requested, but manifest does not declare remote 'aegyce-ssh'", file=sys.stderr)
        return 1

    workspace = Path(args.workspace).resolve()
    if not args.dry_run:
        workspace.mkdir(parents=True, exist_ok=True)

    selected = select_projects(
        manifest, args.group, include_notdefault_when_unspecified=False
    )
    jobs = max(1, args.jobs or manifest.default.sync_j)

    results_by_path: dict[str, dict[str, object]] = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        future_map = {
            pool.submit(
                sync_single_project,
                manifest,
                workspace,
                project,
                dry_run=args.dry_run,
                use_ssh=args.ssh,
            ): project.path
            for project in selected
        }
        for future in as_completed(future_map):
            path = future_map[future]
            results_by_path[path] = future.result()

    ordered = [results_by_path[p.path] for p in selected]
    all_ok = all(bool(r["ok"]) for r in ordered)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": all_ok,
                    "manifest": str(manifest_path),
                    "workspace": str(workspace),
                    "use_ssh": args.ssh,
                    "dry_run": args.dry_run,
                    "jobs": jobs,
                    "results": ordered,
                },
                indent=2,
            )
        )
    else:
        for r in ordered:
            tag = str(r["action"]).upper()
            stream = sys.stdout if r["ok"] else sys.stderr
            print(f"[{tag}] {r['path']}: {r['message']}", file=stream)
        ok_count = sum(1 for r in ordered if r["ok"])
        print(f"Sync complete: {ok_count}/{len(ordered)} succeeded (jobs={jobs}, dry_run={args.dry_run})")

    return 0 if all_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aegyce-repo",
        description="Standalone zero-dependency git-repo manifest tool for Aegyce developer workspaces.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_validate = subparsers.add_parser(
        "validate",
        help="Validate manifest XML, recursive <include> fragments, layer rules, and optional workspace paths.",
    )
    p_validate.add_argument(
        "--manifest",
        default="default.xml",
        help="Path to manifest XML file (default: default.xml).",
    )
    p_validate.add_argument(
        "--workspace",
        default=None,
        help="Optional workspace root to inspect mapped repository paths and presence.",
    )
    p_validate.add_argument(
        "--repo-hygiene",
        action="store_true",
        help="Verify default.xml remotes, orphan XML files, licenses, shebangs, symlinks, and zero credential leaks.",
    )
    p_validate.add_argument(
        "--json",
        action="store_true",
        help="Emit validation report as JSON.",
    )
    p_validate.set_defaults(func=cmd_validate)

    p_status = subparsers.add_parser(
        "status",
        help="Report repository presence, layer, branch alignment, dirty counts, and origin URLs.",
    )
    p_status.add_argument(
        "--workspace",
        required=True,
        help="Path to workspace root directory.",
    )
    p_status.add_argument(
        "--manifest",
        default="default.xml",
        help="Path to manifest XML file (default: default.xml).",
    )
    p_status.add_argument(
        "--group",
        default=None,
        help="Optional comma-separated git-repo group filter (e.g. default, agents, ecosystem, web, references, all).",
    )
    p_status.add_argument(
        "--ssh",
        action="store_true",
        help="Compare 'aegyce' repository remotes against the 'aegyce-ssh' remote instead of HTTPS.",
    )
    p_status.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        help="Number of concurrent inspection workers (default: manifest sync-j).",
    )
    p_status.add_argument(
        "--json",
        action="store_true",
        help="Emit status report as JSON.",
    )
    p_status.set_defaults(func=cmd_status)

    p_bind = subparsers.add_parser(
        "bind-remotes",
        help="Inspect or bind git remote URLs according to the manifest (never pushes).",
    )
    p_bind.add_argument(
        "--workspace",
        required=True,
        help="Path to workspace root directory.",
    )
    p_bind.add_argument(
        "--manifest",
        default="default.xml",
        help="Path to manifest XML file (default: default.xml).",
    )
    p_bind.add_argument(
        "--group",
        default=None,
        help="Optional comma-separated group filter (notdefault projects are skipped unless selected).",
    )
    p_bind.add_argument(
        "--remote-name",
        default="origin",
        help="Git remote name to inspect or bind (default: origin).",
    )
    p_bind.add_argument(
        "--ssh",
        action="store_true",
        help="Bind 'aegyce' repositories to the 'aegyce-ssh' remote instead of HTTPS.",
    )
    p_bind.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned remote changes without modifying any repository.",
    )
    p_bind.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing remote URLs when they differ from the manifest.",
    )
    p_bind.add_argument(
        "--json",
        action="store_true",
        help="Emit remote binding actions as JSON.",
    )
    p_bind.set_defaults(func=cmd_bind_remotes)

    p_sync = subparsers.add_parser(
        "sync",
        help="Clone missing repositories and fetch/fast-forward existing repositories concurrently.",
    )
    p_sync.add_argument(
        "--workspace",
        required=True,
        help="Path to workspace root directory.",
    )
    p_sync.add_argument(
        "--manifest",
        default="default.xml",
        help="Path to manifest XML file (default: default.xml).",
    )
    p_sync.add_argument(
        "--group",
        default=None,
        help="Optional comma-separated group filter (notdefault projects are skipped unless selected).",
    )
    p_sync.add_argument(
        "--ssh",
        action="store_true",
        help="Clone 'aegyce' repositories using the 'aegyce-ssh' remote instead of HTTPS.",
    )
    p_sync.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        help="Number of concurrent sync workers (default: manifest sync-j).",
    )
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned clone/fetch operations without modifying the workspace.",
    )
    p_sync.add_argument(
        "--json",
        action="store_true",
        help="Emit sync results as JSON.",
    )
    p_sync.set_defaults(func=cmd_sync)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
