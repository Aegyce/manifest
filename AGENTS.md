# Aegyce Manifest Repository Guidelines

This public repository maintains the modular `git-repo` XML manifest (`default.xml` + `base/*.xml`) and the standalone zero-dependency helper (`scripts/aegyce-repo.py`) used by developers to assemble, inspect, and synchronize open-source Aegyce multi-repository workspaces.

- **Public cloneability invariant**: Every `<project>` entry in `default.xml` and `base/*.xml` must reference a real, live, publicly cloneable repository and branch so `repo init -u https://github.com/Aegyce/manifest.git -b main && repo sync` succeeds without authentication errors.
- **Modular single source of truth**: Define `<remote>` and `<project>` entries once in `base/*.xml` and compose `default.xml` via `<include name="base/..." />`. Keep all project paths normalized relative paths under `Development/`.
- **Layering & groups**: Every `<project>` must declare exactly one primary layer in `{agents, ecosystem, web, references, runtime, frontend}`; `notdefault` appears iff the primary layer is `references`. Never place visibility (`public`, `private`, `internal`) or `default` tokens in `groups`.
- **HTTPS-first remotes**: Keep `aegyce` (`https://github.com/Aegyce/`) as the default remote so external developers without SSH keys can sync immediately; preserve `aegyce-ssh` (`ssh://git@github.com/Aegyce/`) and `github` (`https://github.com/`).
- **Python & versioning**: All Python scripts must use an explicit Python minor version shebang (`#!/usr/bin/env python3.12`), zero external dependencies, and two-part version strings (`1.0`).
- **Security & hygiene**: Never commit signing keys, access tokens, credentials, symlinks, or unrelated third-party operating system distribution names (outside standard CI runner declarations).
- **Documentation**: `README.md` is the default English entry point with a synchronized `README.zh-CN.md`; place Shields.io `flat-square` language badges directly under the top heading (`#8C2F39` current, `#555555` available). Keep any `docs/` strictly user-facing without internal development logs.
- **Verification before commit**: Run `python3.12 -m unittest discover -s tests -v` and `python3.12 scripts/aegyce-repo.py validate --manifest default.xml --repo-hygiene`.
- **Licensing**: Original materials are licensed under CC BY-NC 4.0 (`LICENSE`); commercial use requires separate written permission (`COMMERCIAL-LICENSE.md`).
