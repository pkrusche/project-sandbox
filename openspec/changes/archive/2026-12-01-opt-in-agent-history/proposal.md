# Proposal

## Why

Claude's `~/.claude/projects` history holds session transcripts and auto-memory. Interactive sessions mount the project's persisted copy read-write (`cli.py`, `HISTORY_CLAUDE_PROJECTS_TARGET`), so an agent can change what later sessions read as their own memory and past conversations. A prompt injection in one session can therefore steer every later one. Headless sessions get no history at all.

The ROADMAP's session state lifecycle item settles the rule: persisted Claude history is an explicit opt-in for interactive and headless sessions alike. Without the opt-in, a session neither sees earlier persisted history nor persists new history. The history is already in private host storage (`$XDG_STATE_HOME/project-sandbox/mounts/projects/<hash>/history/`).

This change replaces the v0.5.x `read-only-agent-history` draft. That draft exposed earlier history read-only by default; main's rule exposes nothing without the flag.

## What Changes

- **No persisted agent history by default.**
  - Interactive and headless sessions do not mount the project's persisted Claude history.
  - Claude writes its transcripts and memory into the container's own `~/.claude/projects`, which is discarded with the container.
  - **BREAKING:** interactive sessions no longer see earlier transcripts or memory, and no longer persist new ones.
- **`--persist-agent-history`** opts in. The persisted history is mounted read-write, in interactive and headless sessions, and the session reads and writes it as interactive sessions do today. `--dry-run` states the mode.
- **Existing data is kept.** The history directory on the host is neither moved nor deleted; the next session that passes the flag sees it again.
- **Shell history is unchanged:** interactive only, read-write.

## Capabilities

### New Capabilities

- `session-history`: which history a sandbox sees, whether it is persisted, and the opt-in for persisted agent history.

### Modified Capabilities

(none)

## Impact

- **Code:** `cli.py` (mounts, the flag, dry-run, start notice), `paths.py` / `mount_storage.py` (history paths, unchanged layout).
- **Depends on:** nothing new; the private history storage already exists.
- **Users:** memory and transcripts are not carried between sessions unless the flag is given. The release notes and the session start output say so.
- **Docs:** `docs/usage.md` (history, the flag), `docs/security.md`.
