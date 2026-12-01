# Tasks

## 1. Default without history

- [x] 1.1 Stop mounting `history/claude_projects` for sessions without `--persist-agent-history`, keep the shell history mount for interactive sessions, and add the session-start notice (design Decision 2). Verify with CLI tests on the mounts and the notice for interactive and headless sessions, and that the host history directory is left untouched.

## 2. Opt-in

- [x] 2.1 Add `--persist-agent-history`: mount the directory read-write at `HISTORY_CLAUDE_PROJECTS_TARGET` for interactive and headless sessions, and show the mode in `--dry-run`. Verify with CLI tests with and without the flag, and that dry-run creates no history directory.
- [x] 2.2 Add an e2e check that, without the flag, a session sees no file from the persisted history and a memory file it writes does not persist, and the persisted history is byte-identical afterwards; with the flag, earlier files are visible and new ones persist. The security test is implemented and the scenario passed on chroot. Verify on Docker and Podman. Verified by the full end-to-end runs on Linux and macOS (2026-12-01).
- [x] 2.3 Document the default, the flag and what changes for existing users in `docs/usage.md` and `docs/security.md`, add the BREAKING note to the CHANGELOG, and update the ROADMAP and TODO history items. Verify that `uv run pytest -q`, `uv run ruff check src scripts tests` and `uv run python -m compileall -q src tests` pass.

## Workflow follow-up

- Archive with `/opsx:archive`, creating `openspec/specs/session-history/`.
