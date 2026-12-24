# Aegyce Manifest

[![English (current)](https://img.shields.io/badge/English-8C2F39?style=flat-square)](README.md) [![简体中文 (available)](https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-555555?style=flat-square)](README.zh-CN.md)

**Aegyce Manifest** is the official public `git-repo` manifest repository for assembling, inspecting, and synchronizing open-source [Aegyce](https://github.com/Aegyce/Aegyce) ([aegyce.com](https://aegyce.com)) developer workspaces.

It defines modular `base/*.xml` layer fragments composed through [`default.xml`](default.xml) using standard `<include>` directives, defaults to HTTPS (`https://github.com/Aegyce/`) so developers can clone immediately without SSH keys, and includes an optional `aegyce-ssh` remote for contributors who prefer SSH.

## Modular Structure & Repositories

Every `<project>` declares a single primary layer and uses standard `git-repo` virtual `default` semantics (all projects without `notdefault` sync by default). The modular `base/*.xml` layout is structured to accommodate additional open-source layers (such as `runtime` and `frontend`) cleanly as more Aegyce repositories are published.

| Fragment | Primary Layer | `groups` Attribute | Default Sync | Repositories & Local Workspace Paths |
| --- | --- | --- | --- | --- |
| [`base/remotes.xml`](base/remotes.xml) | — | — | — | `aegyce` (`https://github.com/Aegyce/`, default), `aegyce-ssh` (`ssh://git@github.com/Aegyce/`), `github` (`https://github.com/`) |
| [`base/agents.xml`](base/agents.xml) | `agents` | `agents` | Yes | [`Aegyce/agent-aesy`](https://github.com/Aegyce/agent-aesy) → `Development/Agents/builtin/Aesy` (`main`)<br>[`Aegyce/agent-aeco`](https://github.com/Aegyce/agent-aeco) → `Development/Agents/builtin/Aeco` (`main`)<br>[`Aegyce/agent-app-compat`](https://github.com/Aegyce/agent-app-compat) → `Development/Agents/domain/AppCompat` (`main`)<br>[`Aegyce/agent-codecraft`](https://github.com/Aegyce/agent-codecraft) → `Development/Agents/domain/CodeCraft` (`main`)<br>[`Aegyce/agent-doccraft`](https://github.com/Aegyce/agent-doccraft) → `Development/Agents/domain/DocCraft` (`main`)<br>[`Aegyce/agent-sysops`](https://github.com/Aegyce/agent-sysops) → `Development/Agents/domain/SysOps` (`main`) |
| [`base/ecosystem.xml`](base/ecosystem.xml) | `ecosystem` | `ecosystem` | Yes | [`Aegyce/agt`](https://github.com/Aegyce/agt) → `Development/Tools/agt` (`main`)<br>[`Aegyce/aegyce-marketplace`](https://github.com/Aegyce/aegyce-marketplace) → `Development/Marketplace` (`main`) |
| [`base/web.xml`](base/web.xml) | `web` | `web` | Yes | [`Aegyce/Aegyce`](https://github.com/Aegyce/Aegyce) → `Development/Web/Profile` (`main`) |
| [`base/references.xml`](base/references.xml) | `references` | `references,notdefault` | Opt-in | [`Aegyce/ascii`](https://github.com/Aegyce/ascii) → `Development/References/ascii` (`main`)<br>[`Aegyce/awesome-design-md`](https://github.com/Aegyce/awesome-design-md) → `Development/References/awesome-design-md` (`main`)<br>[`Aegyce/archify`](https://github.com/Aegyce/archify) → `Development/References/archify` (`main`)<br>[`Aegyce/learn-claude-code`](https://github.com/Aegyce/learn-claude-code) → `Development/References/learn-claude-code` (`main`)<br>[`omacom/omarchy`](https://github.com/omacom/omarchy) → `Development/References/omarchy` (`github`, `quattro`) |

## Quick Start with `git-repo`

Clone the default open-source developer workspace over HTTPS (no SSH key required):

```bash
mkdir -p Aegyce && cd Aegyce
repo init -u https://github.com/Aegyce/manifest.git -b main
repo sync -j4
```

Filter by modular group or opt in to reference repositories with `-g`:

```bash
# Agents layer only
repo init -u https://github.com/Aegyce/manifest.git -b main -g agents
repo sync -j4

# Ecosystem toolchain and marketplace only
repo init -u https://github.com/Aegyce/manifest.git -b main -g ecosystem
repo sync -j4

# Default workspace excluding web profile
repo init -u https://github.com/Aegyce/manifest.git -b main -g default,-web
repo sync -j4

# Default workspace plus opt-in public reference repositories
repo init -u https://github.com/Aegyce/manifest.git -b main -g default,references
repo sync -j4
```

Contributors who prefer SSH for `github.com/Aegyce` repositories can rewrite HTTPS URLs automatically in Git:

```bash
git config --global url."ssh://git@github.com/Aegyce/".insteadOf "https://github.com/Aegyce/"
```

## Standalone Usage (`scripts/aegyce-repo.py`)

`scripts/aegyce-repo.py` (`1.0`) requires only Python `3.12` (zero external dependencies), resolves `<include>` manifests recursively, and works on hosts where Google `repo` is not installed.

Validate the manifest and repository hygiene:

```bash
python3.12 scripts/aegyce-repo.py validate --manifest default.xml --repo-hygiene
python3.12 scripts/aegyce-repo.py validate --manifest default.xml --workspace /path/to/Aegyce
```

Inspect workspace repository presence, layer, branch alignment, dirty counts, and `origin` URLs:

```bash
python3.12 scripts/aegyce-repo.py status --workspace /path/to/Aegyce
python3.12 scripts/aegyce-repo.py status --workspace /path/to/Aegyce --group ecosystem --json
```

Preview or bind `origin` remote URLs to match the manifest (never pushes; skips `notdefault` unless explicitly selected; pass `--ssh` to use `aegyce-ssh`):

```bash
python3.12 scripts/aegyce-repo.py bind-remotes --workspace /path/to/Aegyce --dry-run
python3.12 scripts/aegyce-repo.py bind-remotes --workspace /path/to/Aegyce --ssh --force
```

Preview or synchronize repositories concurrently (`-j 4` by default):

```bash
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce --dry-run
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce -j 4
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce --group default,references -j 4
```

## Running Tests

```bash
python3.12 -m unittest discover -s tests -v
```

## License

Original materials are licensed under [CC BY-NC 4.0](LICENSE). Commercial use requires [separate written permission](COMMERCIAL-LICENSE.md).
