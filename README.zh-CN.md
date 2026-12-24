# Aegyce Manifest

[![简体中文（当前）](https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-8C2F39?style=flat-square)](README.zh-CN.md) [![English (available)](https://img.shields.io/badge/English-555555?style=flat-square)](README.md)

**Aegyce Manifest** 是 [Aegyce](https://github.com/Aegyce/Aegyce)（[aegyce.com](https://aegyce.com)）官方公开的 `git-repo` 清单仓库，用于装配、巡检与同步 Aegyce 开源开发者多仓库工作区。

本仓库通过模块化 `base/*.xml` 分层片段与标准 `<include>` 机制组合生成 [`default.xml`](default.xml)，默认使用 HTTPS（`https://github.com/Aegyce/`）拉取，外部开发者无需配置 SSH 密钥即可开箱同步；同时内置 `aegyce-ssh` 远端供偏好 SSH 的贡献者使用。

## 模块化结构与仓库映射

每个 `<project>` 归属唯一主分层，并遵循标准 `git-repo` 虚拟 `default` 语义（凡未标记 `notdefault` 的项目均默认同步）。模块化 `base/*.xml` 结构便于后续更多开源分层（如 `runtime` 与 `frontend`）发布后平滑接入。

| 模块片段 | 主分层 | `groups` 属性 | 默认同步 | 仓库与本地工作区路径 |
| --- | --- | --- | --- | --- |
| [`base/remotes.xml`](base/remotes.xml) | — | — | — | `aegyce`（`https://github.com/Aegyce/`，默认）、`aegyce-ssh`（`ssh://git@github.com/Aegyce/`）、`github`（`https://github.com/`） |
| [`base/agents.xml`](base/agents.xml) | `agents` | `agents` | 是 | [`Aegyce/agent-aesy`](https://github.com/Aegyce/agent-aesy) → `Development/Agents/builtin/Aesy`（`main`）<br>[`Aegyce/agent-aeco`](https://github.com/Aegyce/agent-aeco) → `Development/Agents/builtin/Aeco`（`main`）<br>[`Aegyce/agent-app-compat`](https://github.com/Aegyce/agent-app-compat) → `Development/Agents/domain/AppCompat`（`main`）<br>[`Aegyce/agent-codecraft`](https://github.com/Aegyce/agent-codecraft) → `Development/Agents/domain/CodeCraft`（`main`）<br>[`Aegyce/agent-doccraft`](https://github.com/Aegyce/agent-doccraft) → `Development/Agents/domain/DocCraft`（`main`）<br>[`Aegyce/agent-sysops`](https://github.com/Aegyce/agent-sysops) → `Development/Agents/domain/SysOps`（`main`） |
| [`base/ecosystem.xml`](base/ecosystem.xml) | `ecosystem` | `ecosystem` | 是 | [`Aegyce/agt`](https://github.com/Aegyce/agt) → `Development/Tools/agt`（`main`）<br>[`Aegyce/aegyce-marketplace`](https://github.com/Aegyce/aegyce-marketplace) → `Development/Marketplace`（`main`） |
| [`base/web.xml`](base/web.xml) | `web` | `web` | 是 | [`Aegyce/Aegyce`](https://github.com/Aegyce/Aegyce) → `Development/Web/Profile`（`main`） |
| [`base/references.xml`](base/references.xml) | `references` | `references,notdefault` | 按需启用 | [`Aegyce/ascii`](https://github.com/Aegyce/ascii) → `Development/References/ascii`（`main`）<br>[`Aegyce/awesome-design-md`](https://github.com/Aegyce/awesome-design-md) → `Development/References/awesome-design-md`（`main`）<br>[`Aegyce/archify`](https://github.com/Aegyce/archify) → `Development/References/archify`（`main`）<br>[`Aegyce/learn-claude-code`](https://github.com/Aegyce/learn-claude-code) → `Development/References/learn-claude-code`（`main`）<br>[`omacom/omarchy`](https://github.com/omacom/omarchy) → `Development/References/omarchy`（`github`，`quattro`） |

## 配合 `git-repo` 快速开始

通过 HTTPS 拉取默认开源开发者工作区（无需配置 SSH 密钥）：

```bash
mkdir -p Aegyce && cd Aegyce
repo init -u https://github.com/Aegyce/manifest.git -b main
repo sync -j4
```

通过 `-g` 按模块分组过滤或显式启用可选参考仓库：

```bash
# 仅拉取 Agent 仓库分组
repo init -u https://github.com/Aegyce/manifest.git -b main -g agents
repo sync -j4

# 仅拉取工具链与官方市场分组
repo init -u https://github.com/Aegyce/manifest.git -b main -g ecosystem
repo sync -j4

# 拉取默认工作区并排除组织主页仓库
repo init -u https://github.com/Aegyce/manifest.git -b main -g default,-web
repo sync -j4

# 拉取默认工作区并启用可选公开参考仓库
repo init -u https://github.com/Aegyce/manifest.git -b main -g default,references
repo sync -j4
```

偏好通过 SSH 访问 `github.com/Aegyce` 仓库的贡献者，可在 Git 中配置自动协议改写：

```bash
git config --global url."ssh://git@github.com/Aegyce/".insteadOf "https://github.com/Aegyce/"
```

## 独立脚本用法（`scripts/aegyce-repo.py`）

`scripts/aegyce-repo.py`（`1.0`）仅依赖 Python `3.12` 标准库（零第三方依赖），原生递归解析 `<include>` 片段，可在未安装 Google `repo` 的主机上直接使用。

校验清单结构与仓库规范：

```bash
python3.12 scripts/aegyce-repo.py validate --manifest default.xml --repo-hygiene
python3.12 scripts/aegyce-repo.py validate --manifest default.xml --workspace /path/to/Aegyce
```

查看工作区仓库存在状态、分层、分支一致性、未提交变更数量及 `origin` 远端匹配情况：

```bash
python3.12 scripts/aegyce-repo.py status --workspace /path/to/Aegyce
python3.12 scripts/aegyce-repo.py status --workspace /path/to/Aegyce --group ecosystem --json
```

预览或按清单绑定 `origin` 远端地址（绝不执行推送；默认跳过 `notdefault` 分组；传入 `--ssh` 可切换为 `aegyce-ssh`）：

```bash
python3.12 scripts/aegyce-repo.py bind-remotes --workspace /path/to/Aegyce --dry-run
python3.12 scripts/aegyce-repo.py bind-remotes --workspace /path/to/Aegyce --ssh --force
```

预览或并发同步工作区仓库（默认 `-j 4`）：

```bash
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce --dry-run
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce -j 4
python3.12 scripts/aegyce-repo.py sync --workspace /path/to/Aegyce --group default,references -j 4
```

## 运行测试

```bash
python3.12 -m unittest discover -s tests -v
```

## 许可协议

本仓库原创内容采用 [CC BY-NC 4.0](LICENSE) 许可协议。商业用途须另行取得[书面授权](COMMERCIAL-LICENSE.md)。
