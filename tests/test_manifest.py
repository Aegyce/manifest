#!/usr/bin/env python3.12
"""Unit tests for the Aegyce public git-repo manifest and scripts/aegyce-repo.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "aegyce-repo.py"
DEFAULT_MANIFEST = REPO_ROOT / "default.xml"


def load_module():
    spec = importlib.util.spec_from_file_location("aegyce_repo", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["aegyce_repo"] = module
    spec.loader.exec_module(module)
    return module


MOD = load_module()


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def git_run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr}")
    return proc


def init_commit_repo(repo_dir: Path, branch: str = "main", origin: str | None = None) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    git_run(repo_dir, "init", "-b", branch)
    git_run(repo_dir, "config", "user.name", "Aegyce Test")
    git_run(repo_dir, "config", "user.email", "test@aegyce.invalid")
    (repo_dir / "README.md").write_text("demo\n", encoding="utf-8")
    git_run(repo_dir, "add", "README.md")
    git_run(repo_dir, "commit", "-m", "init")
    if origin is not None:
        git_run(repo_dir, "remote", "add", "origin", origin)


class PublicManifestTests(unittest.TestCase):
    def test_default_manifest_includes_remotes_and_layers(self) -> None:
        manifest = MOD.parse_manifest(DEFAULT_MANIFEST)
        included_rel = [p.relative_to(REPO_ROOT).as_posix() for p in manifest.included_files]
        self.assertEqual(
            included_rel,
            [
                "base/remotes.xml",
                "base/agents.xml",
                "base/ecosystem.xml",
                "base/web.xml",
                "base/references.xml",
            ],
        )

        self.assertEqual(manifest.remotes["aegyce"].fetch, "https://github.com/Aegyce/")
        self.assertEqual(manifest.remotes["aegyce-ssh"].fetch, "ssh://git@github.com/Aegyce/")
        self.assertEqual(manifest.remotes["github"].fetch, "https://github.com/")
        self.assertEqual(manifest.default.remote, "aegyce")
        self.assertEqual(manifest.default.revision, "main")
        self.assertEqual(manifest.default.sync_j, 4)

        layer_counts: dict[str, int] = {}
        for proj in manifest.projects:
            layer_counts[proj.primary_layer] = layer_counts.get(proj.primary_layer, 0) + 1
            self.assertTrue(proj.remote_url.startswith("https://"))
            for grp in proj.groups:
                self.assertNotIn(grp, MOD.FORBIDDEN_GROUPS)

        self.assertEqual(
            layer_counts,
            {
                "agents": 6,
                "ecosystem": 2,
                "web": 1,
                "references": 5,
            },
        )
        self.assertEqual(len(manifest.projects), 14)
        self.assertEqual(sum(1 for p in manifest.projects if not p.is_notdefault), 9)
        self.assertEqual(sum(1 for p in manifest.projects if p.is_notdefault), 5)

        by_path = {p.path: p for p in manifest.projects}
        expected_agents = {
            "Development/Agents/builtin/Aesy": "agent-aesy",
            "Development/Agents/builtin/Aeco": "agent-aeco",
            "Development/Agents/domain/AppCompat": "agent-app-compat",
            "Development/Agents/domain/CodeCraft": "agent-codecraft",
            "Development/Agents/domain/DocCraft": "agent-doccraft",
            "Development/Agents/domain/SysOps": "agent-sysops",
        }
        for agent_path, agent_repo in expected_agents.items():
            self.assertEqual(by_path[agent_path].name, agent_repo)
            self.assertEqual(by_path[agent_path].groups, ("agents",))
            self.assertEqual(
                by_path[agent_path].remote_url,
                f"https://github.com/Aegyce/{agent_repo}.git",
            )

        self.assertEqual(by_path["Development/Tools/agt"].name, "agt")
        self.assertEqual(by_path["Development/Tools/agt"].groups, ("ecosystem",))
        self.assertEqual(by_path["Development/Tools/agt"].remote_url, "https://github.com/Aegyce/agt.git")

        self.assertEqual(by_path["Development/Marketplace"].name, "aegyce-marketplace")
        self.assertEqual(by_path["Development/Marketplace"].groups, ("ecosystem",))

        self.assertEqual(by_path["Development/Web/Profile"].name, "Aegyce")
        self.assertEqual(by_path["Development/Web/Profile"].groups, ("web",))

        self.assertEqual(by_path["Development/References/ascii"].name, "ascii")
        self.assertEqual(by_path["Development/References/awesome-design-md"].name, "awesome-design-md")
        self.assertEqual(by_path["Development/References/archify"].name, "archify")
        self.assertEqual(by_path["Development/References/learn-claude-code"].name, "learn-claude-code")
        self.assertEqual(by_path["Development/References/learn-claude-code"].revision, "main")

        self.assertEqual(by_path["Development/References/omarchy"].name, "omacom/omarchy")
        self.assertEqual(by_path["Development/References/omarchy"].remote, "github")
        self.assertEqual(by_path["Development/References/omarchy"].revision, "quattro")
        self.assertEqual(
            by_path["Development/References/omarchy"].remote_url,
            "https://github.com/omacom/omarchy.git",
        )

        # Effective SSH URL switches aegyce-remote repos only, leaving github-remote intact.
        self.assertEqual(
            MOD.effective_remote_url(manifest, by_path["Development/Tools/agt"], use_ssh=True),
            "ssh://git@github.com/Aegyce/agt.git",
        )
        self.assertEqual(
            MOD.effective_remote_url(manifest, by_path["Development/References/omarchy"], use_ssh=True),
            "https://github.com/omacom/omarchy.git",
        )

    def test_git_repo_virtual_group_filtering(self) -> None:
        manifest = MOD.parse_manifest(DEFAULT_MANIFEST)
        self.assertEqual(len(MOD.select_projects(manifest, None)), 9)
        self.assertEqual(len(MOD.select_projects(manifest, "default")), 9)
        self.assertEqual(len(MOD.select_projects(manifest, "agents")), 6)
        self.assertEqual(len(MOD.select_projects(manifest, "ecosystem")), 2)
        self.assertEqual(len(MOD.select_projects(manifest, "web")), 1)
        self.assertEqual(len(MOD.select_projects(manifest, "references")), 5)
        self.assertEqual(len(MOD.select_projects(manifest, "default,-web")), 8)
        self.assertEqual(len(MOD.select_projects(manifest, "-agents")), 3)
        self.assertEqual(len(MOD.select_projects(manifest, "default,references")), 14)
        self.assertEqual(len(MOD.select_projects(manifest, "all")), 14)

    def test_validate_cli_and_hygiene(self) -> None:
        res = run_cli("validate", "--manifest", str(DEFAULT_MANIFEST), "--repo-hygiene", "--json")
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["project_count"], 14)
        self.assertEqual(payload["default_project_count"], 9)
        self.assertEqual(payload["optional_project_count"], 5)
        self.assertEqual(payload["remotes"], ["aegyce", "aegyce-ssh", "github"])

        res_ver = run_cli("--version")
        self.assertEqual(res_ver.returncode, 0)
        self.assertEqual(res_ver.stdout.strip(), "aegyce-repo 1.0")

    def test_validate_rejects_invalid_manifests(self) -> None:
        bad_cases = [
            (
                "Hidden dot-prefixed path",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="hidden" path=".config/demo" groups="web" />
                   </manifest>""",
            ),
            (
                "Visibility tag 'public'",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/a" groups="public,web" />
                   </manifest>""",
            ),
            (
                "Redundant 'default' tag",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/a" groups="web,default" />
                   </manifest>""",
            ),
            (
                "Multiple primary layers",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/a" groups="agents,ecosystem" />
                   </manifest>""",
            ),
            (
                "Reference missing notdefault",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/References/a" groups="references" />
                   </manifest>""",
            ),
            (
                "Non-reference carrying notdefault",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/a" groups="web,notdefault" />
                   </manifest>""",
            ),
            (
                "Parent traversal path",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="esc" path="../outside" groups="web" />
                   </manifest>""",
            ),
            (
                "Include path escape",
                """<manifest>
                     <include name="../escape.xml" />
                   </manifest>""",
            ),
            (
                "Overlapping nested paths",
                """<manifest>
                     <remote name="aegyce" fetch="https://github.com/Aegyce/" />
                     <default remote="aegyce" revision="main" />
                     <project name="a" path="Development/Tools" groups="ecosystem" />
                     <project name="b" path="Development/Tools/agt" groups="agents" />
                   </manifest>""",
            ),
            (
                "Malformed XML",
                """<manifest><remote name="aegyce" fetch="https://github.com/Aegyce/"></manifest>""",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            for idx, (label, xml_text) in enumerate(bad_cases):
                mpath = Path(tmp) / f"bad-{idx}.xml"
                mpath.write_text(xml_text, encoding="utf-8")
                res = run_cli("validate", "--manifest", str(mpath))
                self.assertNotEqual(res.returncode, 0, f"Expected failure for {label}")

    def test_validate_rejects_include_cycles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.xml").write_text('<manifest><include name="b.xml" /></manifest>', encoding="utf-8")
            (root / "b.xml").write_text('<manifest><include name="a.xml" /></manifest>', encoding="utf-8")
            res = run_cli("validate", "--manifest", str(root / "a.xml"))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("cycle", res.stderr.lower())


class WorkspaceCommandsTests(unittest.TestCase):
    def test_status_validate_and_bind_remotes_in_temp_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "base").mkdir()
            ws = root / "ws"
            ws.mkdir()

            (root / "base" / "remotes.xml").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="aegyce" fetch="https://github.com/Aegyce/" />
  <remote name="aegyce-ssh" fetch="ssh://git@github.com/Aegyce/" />
  <default remote="aegyce" revision="main" sync-j="2" />
</manifest>
""",
                encoding="utf-8",
            )
            (root / "base" / "projects.xml").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project name="repo-match" path="Development/repo-match" groups="web" />
  <project name="repo-no-origin" path="Development/repo-no-origin" groups="agents" />
  <project name="repo-conflict" path="Development/repo-conflict" revision="main" groups="ecosystem" />
  <project name="repo-missing" path="Development/repo-missing" groups="ecosystem" />
  <project name="ref-opt" path="Development/References/ref-opt" groups="references,notdefault" />
</manifest>
""",
                encoding="utf-8",
            )
            manifest_file = root / "test.xml"
            manifest_file.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <include name="base/remotes.xml" />
  <include name="base/projects.xml" />
</manifest>
""",
                encoding="utf-8",
            )

            init_commit_repo(
                ws / "Development" / "repo-match",
                branch="main",
                origin="https://github.com/Aegyce/repo-match.git",
            )
            init_commit_repo(ws / "Development" / "repo-no-origin", branch="main", origin=None)
            (ws / "Development" / "repo-no-origin" / "dirty.txt").write_text("x\n", encoding="utf-8")
            init_commit_repo(
                ws / "Development" / "repo-conflict",
                branch="main",
                origin="https://example.invalid/other/repo-conflict.git",
            )
            init_commit_repo(
                ws / "Development" / "References" / "ref-opt",
                branch="main",
                origin="https://github.com/upstream/ref-opt.git",
            )

            val_res = run_cli(
                "validate",
                "--manifest",
                str(manifest_file),
                "--workspace",
                str(ws),
                "--json",
            )
            self.assertEqual(val_res.returncode, 0, val_res.stderr)
            val = json.loads(val_res.stdout)
            self.assertEqual(val["workspace_checks"]["present_repos"], 4)
            self.assertEqual(val["workspace_checks"]["default_present"], 3)
            self.assertEqual(val["workspace_checks"]["default_total"], 4)

            st_res = run_cli("status", "--workspace", str(ws), "--manifest", str(manifest_file), "--json")
            self.assertEqual(st_res.returncode, 0, st_res.stderr)
            st = json.loads(st_res.stdout)
            self.assertEqual(st["summary"]["total"], 5)
            self.assertEqual(st["summary"]["present"], 4)
            self.assertEqual(st["summary"]["missing"], 1)
            self.assertEqual(st["summary"]["dirty"], 1)
            self.assertEqual(st["summary"]["origin_match"], 1)
            self.assertEqual(st["summary"]["origin_missing"], 1)
            self.assertEqual(st["summary"]["origin_mismatch"], 2)

            dry_res = run_cli(
                "bind-remotes",
                "--workspace",
                str(ws),
                "--manifest",
                str(manifest_file),
                "--dry-run",
                "--json",
            )
            self.assertEqual(dry_res.returncode, 0, dry_res.stderr)
            dry_by_path = {a["path"]: a["action"] for a in json.loads(dry_res.stdout)["actions"]}
            self.assertEqual(dry_by_path["Development/repo-match"], "unchanged")
            self.assertEqual(dry_by_path["Development/repo-no-origin"], "dry_run_add")
            self.assertEqual(dry_by_path["Development/repo-conflict"], "conflict")
            self.assertNotIn("Development/References/ref-opt", dry_by_path)

            bind_res = run_cli(
                "bind-remotes",
                "--workspace",
                str(ws),
                "--manifest",
                str(manifest_file),
                "--json",
            )
            self.assertEqual(bind_res.returncode, 0, bind_res.stderr)
            self.assertEqual(
                git_run(ws / "Development" / "repo-no-origin", "remote", "get-url", "origin").stdout.strip(),
                "https://github.com/Aegyce/repo-no-origin.git",
            )
            self.assertEqual(
                git_run(ws / "Development" / "repo-conflict", "remote", "get-url", "origin").stdout.strip(),
                "https://example.invalid/other/repo-conflict.git",
            )

            force_ssh_res = run_cli(
                "bind-remotes",
                "--workspace",
                str(ws),
                "--manifest",
                str(manifest_file),
                "--ssh",
                "--force",
                "--json",
            )
            self.assertEqual(force_ssh_res.returncode, 0, force_ssh_res.stderr)
            self.assertEqual(
                git_run(ws / "Development" / "repo-conflict", "remote", "get-url", "origin").stdout.strip(),
                "ssh://git@github.com/Aegyce/repo-conflict.git",
            )
            self.assertEqual(
                git_run(ws / "Development" / "References" / "ref-opt", "remote", "get-url", "origin").stdout.strip(),
                "https://github.com/upstream/ref-opt.git",
            )

    def test_sync_dry_run_and_local_bare_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remotes_dir = root / "remotes"
            remotes_dir.mkdir()
            seed_dir = root / "seed"
            ws = root / "workspace"

            bare_a = remotes_dir / "alpha.git"
            bare_a.mkdir()
            git_run(bare_a, "init", "--bare", "-b", "main")
            init_commit_repo(seed_dir, branch="main", origin=str(bare_a))
            git_run(seed_dir, "push", "-u", "origin", "main")

            manifest_file = root / "local.xml"
            manifest_file.write_text(
                f"""<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="local" fetch="file://{remotes_dir.as_posix()}/" />
  <default remote="local" revision="main" sync-j="2" />
  <project name="alpha.git" path="Development/alpha" groups="ecosystem" />
  <project name="opt.git" path="Development/References/opt" groups="references,notdefault" />
</manifest>
""",
                encoding="utf-8",
            )

            dry = run_cli("sync", "--workspace", str(ws), "--manifest", str(manifest_file), "--dry-run", "--json")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            dry_json = json.loads(dry.stdout)
            self.assertEqual(len(dry_json["results"]), 1)
            self.assertEqual(dry_json["results"][0]["action"], "dry_run_clone")
            self.assertFalse(ws.exists())

            synced = run_cli("sync", "--workspace", str(ws), "--manifest", str(manifest_file), "--json")
            self.assertEqual(synced.returncode, 0, synced.stderr)
            self.assertEqual(json.loads(synced.stdout)["results"][0]["action"], "cloned")
            self.assertTrue((ws / "Development" / "alpha" / "README.md").is_file())

            (seed_dir / "CHANGELOG.md").write_text("v1.0\n", encoding="utf-8")
            git_run(seed_dir, "add", "CHANGELOG.md")
            git_run(seed_dir, "commit", "-m", "second")
            git_run(seed_dir, "push", "origin", "main")

            ff = run_cli("sync", "--workspace", str(ws), "--manifest", str(manifest_file), "--json")
            self.assertEqual(ff.returncode, 0, ff.stderr)
            self.assertEqual(json.loads(ff.stdout)["results"][0]["action"], "synced")
            self.assertTrue((ws / "Development" / "alpha" / "CHANGELOG.md").is_file())


if __name__ == "__main__":
    unittest.main()
