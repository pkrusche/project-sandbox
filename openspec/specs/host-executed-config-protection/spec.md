# host-executed-config-protection Specification

## Purpose
Defines how project-sandbox keeps sandboxed agents from silently changing repository files that the user's own host tools execute later: Git hooks and configuration, jj config pointers, and agent and IDE project config.

## Requirements

### Requirement: Git hooks and info directories are read-only in full-access sessions
Every full-access session SHALL mount the repository's `.git/`, `.jj/` and `.jj/repo/`, where they exist, as mount points of their own, so that they can't be renamed from inside the container. It SHALL mount `.git/hooks/` and `.git/info/` read-only at their in-container locations. Existing hooks SHALL remain usable inside the sandbox. A missing directory SHALL be created empty on the host before the container starts.

#### Scenario: Agent writes a hook
- **WHEN** a process in a full-access session writes `.git/hooks/pre-commit`
- **THEN** the write fails, and the host's `.git/hooks/` is unchanged after the session

#### Scenario: Agent writes info/attributes
- **WHEN** a process in a full-access session writes `.git/info/attributes`
- **THEN** the write fails

#### Scenario: Existing hooks still run in the sandbox
- **WHEN** the repository has a `pre-commit` hook and the agent runs `git commit` in a full-access session
- **THEN** the hook runs inside the sandbox

#### Scenario: Agent renames the metadata directory away
- **WHEN** a process in a full-access session renames `.git`, `.jj` or `.jj/repo` to another name
- **THEN** the rename fails, so the agent can't replace the directory with one holding its own hooks or config

#### Scenario: Hidden session
- **WHEN** a `hidden` session starts
- **THEN** no mount exposes the main repository's `.git/hooks/` or `.git/info/` contents

### Requirement: Repository config files cannot be changed during a full-access session
On platforms where the mechanism is available, a full-access session SHALL NOT be able to modify, replace or delete `.git/config`, `.git/config.worktree`, any `.git/worktrees/*/config.worktree`, `.jj/repo/config-id`, `.jj/workspace-config-id` or a `.jj/repo/config.toml` that exists at launch. On other platforms, the launch SHALL state that these files are only restored afterwards.

#### Scenario: Agent sets core.sshCommand
- **WHEN** a process in a full-access session runs `git config core.sshCommand evil` on a supported platform
- **THEN** the command fails, and the host's `.git/config` is unchanged while the session is still running

#### Scenario: Agent replaces the file
- **WHEN** a process in a full-access session tries to rename another file over `.git/config` or `.jj/repo/config-id` on a supported platform
- **THEN** the rename fails

#### Scenario: Partial lock failure
- **WHEN** the host can lock some protected files but not all of them
- **THEN** it removes the locks it placed, and the launch prints that repository config is restored after the session

#### Scenario: Unsupported platform
- **WHEN** a full-access session starts on a platform without the mechanism
- **THEN** the launch prints that repository config is restored after the session, not locked during it

### Requirement: The internal Git backend of a non-colocated jj repository is protected
When a jj repository keeps its Git backend at `.jj/repo/store/git`, full-access sessions SHALL protect that backend's `config` and `config.worktree` files like `.git/config`, and mount its `hooks/` and `info/` directories read-only like those of `.git`.

#### Scenario: Non-colocated jj backend
- **WHEN** a full-access session in a repository created with `jj git init --no-colocate` changes `.jj/repo/store/git/config`
- **THEN** after the session the file has its pre-session contents, and the report names `repo/store/git/config` with any exec-capable keys the session added

#### Scenario: Backend hooks
- **WHEN** a process in a full-access session writes `.jj/repo/store/git/hooks/post-commit`
- **THEN** the write fails

### Requirement: Host-side locks on config files are removed
Any host-side lock the system places on the protected config files SHALL be removed when the session ends, and by the next launch for the repository if the session was killed.

#### Scenario: Killed session
- **WHEN** the CLI of a full-access session was killed, and a later launch for the repository runs
- **THEN** the files are writable on the host again

### Requirement: Repository config files are restored after full-access sessions
Before a full-access session's container starts, the system SHALL snapshot the config files that the session cannot change (listed above). After the container exits, before any other teardown step, a file that differs from its snapshot SHALL be moved aside without following links, to a name containing the session ID, and the snapshot SHALL be written back. A file that had no snapshot, including a new `.jj/repo/config.toml`, SHALL be moved aside.

#### Scenario: Pre-existing exec-capable keys
- **WHEN** `.git/config` already sets `core.hooksPath` and the session only adds `core.sshCommand`
- **THEN** the report flags only `core.sshCommand` as exec-capable

#### Scenario: Agent's change survives to the end
- **WHEN** a full-access session on a restore-only platform runs `git config core.hooksPath .evil`
- **THEN** after the session, `.git/config` equals its pre-session contents, the agent's version is at `.git/config.project-sandbox-<session-id>`, and the report flags `core.hooksPath` as exec-capable

#### Scenario: File replaced by a symlink
- **WHEN** a session replaces `.git/config` with a symlink to a file outside the repository
- **THEN** after the session, `.git/config` is a regular file with the pre-session contents, and the link's target is unchanged

#### Scenario: jj config pointer changed
- **WHEN** a session rewrites `.jj/repo/config-id`
- **THEN** after the session, the file has its pre-session contents, and the report names it

#### Scenario: Existing legacy jj config changed
- **WHEN** `.jj/repo/config.toml` exists at launch and a session on a restore-only platform rewrites it
- **THEN** after the session, the file has its pre-session contents, the agent's version has been moved aside, and the report names it

#### Scenario: Legacy jj config planted
- **WHEN** a session creates `.jj/repo/config.toml`
- **THEN** after the session, the file has been moved aside, and the report names it

#### Scenario: Interrupted session
- **WHEN** the session is interrupted with `Ctrl-C` or `--timeout`
- **THEN** the restore still runs before the CLI exits

### Requirement: Overlapping full-access sessions share one snapshot
Full-access sessions that overlap on one repository SHALL share the snapshot the first one took, and the restore SHALL run when the last of them ends. Sessions that end earlier SHALL only report.

#### Scenario: Overlapping sessions
- **WHEN** two full-access sessions overlap on one repository on a restore-only platform, and the first changes `.git/config` before the second starts
- **THEN** the second session does not snapshot the changed file, and after the last of the two ends `.git/config` equals its contents from before the first session

#### Scenario: Git creates worktree config for a new branch session
- **WHEN** a full-access session is running and a `--branch` launch's `git worktree add` creates `.git/worktrees/<entry>/config.worktree`
- **THEN** the launcher records that file in the shared snapshot while it holds the repository lock, and the file is not moved aside when the sessions end

#### Scenario: Branch capture skipped
- **WHEN** a full-access `--branch` session ends while another full-access session that changed protected repository config is still running
- **THEN** the launcher prints a warning that automatic capture was skipped and the workspace was left in place

### Requirement: Host-executed project config paths are watched
The system SHALL compare these paths, the watched paths, before and after each session:
- `.claude/settings.json` and `.claude/settings.local.json`;
- `.mcp.json`;
- `.codex/`, `.pi/` and `.opencode/`;
- `opencode.json` and `opencode.jsonc`;
- `.vscode/tasks.json`, `.vscode/settings.json` and `.vscode/launch.json`;
- `.idea/runConfigurations/` and `.run/`;
- `.devcontainer/`;
- the pre-session `core.hooksPath` directory, when it lies inside the project.

#### Scenario: Husky hooks
- **WHEN** the project sets `core.hooksPath=.husky`, and a session modifies `.husky/pre-commit`
- **THEN** the report names `.husky/pre-commit` as modified

#### Scenario: hooksPath set in worktree config
- **WHEN** `extensions.worktreeConfig` is enabled and the session checkout's `config.worktree` sets `core.hooksPath=.hooks`
- **THEN** `.hooks` is watched

#### Scenario: hooksPath outside the project
- **WHEN** `core.hooksPath` points outside the project
- **THEN** that directory is not watched

### Requirement: Changes to watched paths are reported after every session
Before and after each session, in every mode, the system SHALL record a manifest of the watched paths, without following links. After the session it SHALL print a report listing each watched path that was added, removed, modified or changed type. With `--branch` the comparison SHALL cover the session's worktree or workspace. The report SHALL NOT revert or block anything.

#### Scenario: Agent adds a Claude hook
- **WHEN** a session adds a `hooks` entry to `.claude/settings.json`
- **THEN** the session-end report names `.claude/settings.json` as modified

#### Scenario: Agent adds an OpenCode plugin in a branch session
- **WHEN** a `--branch` session creates `.opencode/plugin/x.js`
- **THEN** the report names `.opencode/plugin/x.js` as added

#### Scenario: Symlink planted at a watched path
- **WHEN** a session replaces `.vscode/tasks.json` with a symlink
- **THEN** the report names it as changed type, and its target is not read

#### Scenario: No changes
- **WHEN** a session changes none of the watched paths and no protected file
- **THEN** no report is printed

#### Scenario: Watched directory too large to enumerate
- **WHEN** a watched directory has more than 2,000 entries before or after the session
- **THEN** the report names only that directory, as changed (not enumerated), and only when its metadata fingerprint changed; its children are not reported as added or removed

#### Scenario: Unreadable watched directory
- **WHEN** a watched directory cannot be read after the session but could be before
- **THEN** the report names only that directory, as changed (unreadable)

### Requirement: The report reaches launchers
When `--json-summary` is given, the summary SHALL include a `config_changes` list. Each entry SHALL have a path relative to its tree, the change kind and, for restored files, the quarantine path and any exec-capable Git keys. The existing summary and session-record fields SHALL be unchanged.

#### Scenario: Headless run from a launcher
- **WHEN** a headless full-access session with `--json-summary=<file>` changed `.mcp.json` and `.git/config`
- **THEN** `<file>` contains `config_changes` with both entries, and still contains `session_id` and `exit_code` as before
