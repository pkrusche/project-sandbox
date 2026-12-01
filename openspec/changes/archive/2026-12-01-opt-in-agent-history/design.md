# Design

## Context

- The persisted history is at `$XDG_STATE_HOME/project-sandbox/mounts/projects/<hash>/history/claude_projects/` (`mount_storage.history_paths`, `paths.ensure_history_paths`). Interactive sessions of every agent, `bash` included, mount it read-write at `/home/agent/.claude/projects` (`HISTORY_CLAUDE_PROJECTS_TARGET`); headless sessions don't mount it.
- Shell history lives next to it in `history/shell/` and is mounted at `HISTORY_SHELL_TARGET` for interactive sessions.

## Goals / Non-Goals

**Goals:**
- A session cannot change what later sessions read as their history, unless the user opted in.
- No earlier persisted history reaches a session without the opt-in.

**Non-Goals:**
- History of agents other than Claude. They have no persisted project history today.
- Filtering or reviewing history content.
- A read-only view of earlier history. The v0.5.x draft proposed one; main's rule exposes nothing without the flag.

## Decisions

### 1. Mount only with the flag

- **Default:** `history/claude_projects` is not mounted, in any session kind. The host directory is not created for a session that does not use it.
- **`--persist-agent-history`:** mounts the directory read-write at `HISTORY_CLAUDE_PROJECTS_TARGET`, for interactive and headless sessions. Headless sessions gain persisted history only through the flag.
- **Shell history:** unchanged, and independent of the flag.

**Alternative considered:** a read-only persisted copy seeded into a writable in-container copy (the v0.5.x draft). Rejected: earlier history is itself an injection channel into later sessions, and main's rule keeps it out unless the user opts in.

### 2. Telling the user

An interactive session without the flag prints one line at start: earlier agent history is not shown and this session's history won't be kept; `--persist-agent-history` changes that. When persisted history exists for the project, the line says so, so users notice the change.

## Risks / Trade-offs

- [Users lose access to memory they expected to keep] → **BREAKING**, announced at session start and in the release notes. The data stays on the host and returns with the flag.
- [Claude may write history elsewhere in a future version] → The e2e check in task 2.2 fails when a memory file persists without the flag.
