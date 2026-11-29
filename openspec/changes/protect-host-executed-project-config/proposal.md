# Proposal

## Why

In `--vcs-access full` sessions (the default), the repository's real `.git` and `.jj` are writable: in place without `--branch`, and through the main `.git` or the shared `.jj/repo` store mounted read-write with `--branch`. The agent can then write files that the user's *own* host tools execute later, outside the sandbox:

- **Git metadata.** An agent can:
  - plant `.git/hooks/*`;
  - set `core.hooksPath`, `core.fsmonitor`, filter/diff/merge drivers, `core.sshCommand`, `gpg.program`, `!`-aliases or `include.path` in `.git/config`;
  - select drivers through `.git/info/attributes`.

  Each runs as the host user on the user's next `git status`, `commit`, `pull` or `push`. `jj git push` and `jj git fetch` are affected too, because jj runs `git` for them (`git.executable-path`).
- **jj config pointers.** `.jj/repo/config-id` and `.jj/workspace-config-id` select which host-side config the user's `jj` loads. A legacy `.jj/repo/config.toml` is read from the repository itself by older jj releases.
- **Agent and IDE project config** that runs commands without a fresh trust prompt once a project is trusted:
  - Claude Code's `.claude/settings*.json` (hooks, `apiKeyHelper`, `statusLine`) and `.mcp.json` (MCP server commands);
  - Codex's `.codex/`, Pi's `.pi/` and OpenCode's `opencode.json`/`.opencode/` (plugins are code);
  - VS Code's `.vscode/tasks.json` (`runOn: folderOpen`), `settings.json` and `launch.json`;
  - JetBrains run configurations;
  - Dev Container config in `.devcontainer/` (`initializeCommand` runs on the host). project-sandbox no longer generates or masks `.devcontainer/` since devcontainer support was removed, so the directory is ordinary agent-writable project content.

`read-only` and `hidden` sessions don't have the first two problems. Every mode can change the third group, which then arrives in the working copy or the session's result commit.

This change ports the `sec-fixing-claude` branch's draft (spike done there on 2026-11-09) to main, where full access is the default.

Files with their own change confirmation are out of scope:
- direnv's `.envrc` and mise's config re-prompt on change;
- project-sandbox-tui confirms changes to `.project-sandbox-tui.toml`.

## What Changes

- **Git hooks and info are read-only in full-access sessions.** The real `.git/hooks/` and `.git/info/` are bind-mounted read-only over themselves. Existing hooks keep running inside the sandbox, but can't be changed.
- **Config files can't be changed during a full-access session, where the platform allows it.** This covers `.git/config`, `.git/worktrees/*/config.worktree`, `.jj/repo/config-id`, `.jj/workspace-config-id` and a legacy `.jj/repo/config.toml` that exists at launch:
  - on Linux, each file is bind-mounted read-only over itself;
  - on macOS (Apple `container`, Docker Desktop and Podman machine), where Apple `container` can't bind single files, the host sets the user-immutable flag on each file for the session's lifetime, and clears it afterwards.

  The spike (design Decision 2) confirmed the flag on those three runtimes. Colima and native Linux are untested: Colima runs restore-only until task 1.2 passes. **BREAKING:** `git config` writes, `git remote add` and similar fail inside a full-access session. On macOS the user's own host writes to those files fail too while the session runs.
- **Config files are restored after full-access sessions.** The host snapshots the files before launch; overlapping full sessions on one repository share the first one's snapshot, and the last one to end restores. After that container exits, a file that differs is moved aside to `<name>.project-sandbox-<session-id>`, and the snapshot is restored, without following links. A `.jj/repo/config.toml` that appeared during the session is moved aside. This is the only protection on a platform where the hard read-only isn't available, and a backstop elsewhere.
- **Changes to agent and IDE project config are reported in every mode.** After each session, the CLI lists each watched path that was added, removed, modified or changed type, and adds the list to the `--json-summary` (`config_changes`). For `--branch` sessions the comparison runs on the session's worktree or workspace. The report never blocks or reverts. Many of these files are legitimately edited and committed.

## Capabilities

### New Capabilities

- `host-executed-config-protection`: which repository files that host tools execute are made read-only in full-access sessions, restored after sessions or reported, and how the report is delivered.

### Modified Capabilities

(none. The JSON summary gains one additive field. The fields project-sandbox-tui reads, `pid`, `exit_code` and `session_id`, are unchanged.)

## Impact

- **Code:**
  - A new `host_config_guard.py` (snapshot, immutable flag, restore, manifests, report).
  - `cli.py`: guard setup before `run`, restore and report right after the container exits (before the summary), the `config_changes` summary field.
  - `container_cli.py`: read-only `hooks/` and `info/` sub-mounts, and the Linux file binds.
- **Depends on:**
  - `harden-host-command-execution`, for the `git config --file` parse.
  - the existing no-follow write helpers (`generated_files`) for safe restoration.
- **Interplay:** concurrent `full` sessions on one repository are allowed on main, so the baseline is shared per repository and reference-counted (design Decision 3). `derive-vcs-mounts-from-host` decides where the metadata is mounted; this change adds the self-binds and read-only sub-mounts at those targets.
- **Docs:** `docs/security.md` (what `full` mode exposes, what is protected), `docs/usage.md` (the report, quarantine files, the summary field).
- **Out of scope:**
  - Reporting changes while a session runs. Choosing full access means trusting what happens during the run; the lock, the restore and the end-of-session report cover what persists (user decision, 2026-11-30).
  - Blocking or reverting agent edits to watched project files: they are reported only.
  - Arbitrary project code the user later runs (build scripts, tests, `Makefile`s), which is reviewed as part of the diff.
