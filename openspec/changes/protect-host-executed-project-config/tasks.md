# Tasks

## 1. Spike

- [x] 1.1 (Done on the `sec-fixing-claude` branch, 2026-11-09.) Check the hard read-only mechanisms with a throwaway repository. On Linux with Docker and Podman: a read-only bind of `.git/config` over itself inside a read-write project mount. On macOS with Apple `container`, Docker Desktop and Podman machine: `chflags uchg` on the host file, then try from the container to write, truncate, rename over, rename away and delete it. Verify by recording the result per platform and runtime in design.md Decision 2, and by naming the fallback platforms.
- [x] 1.2 Repeat the `uchg` spike of task 1.1 on Colima (VZ driver; QEMU if available), with and without the `.git` self-bind. Verify by adding a Colima column to design.md Decision 2's table, and by listing Colima as a fallback platform if the flag doesn't hold. Done 2026-12-01 with `scripts/e2e-config-protection.py` (VZ/virtiofs; QEMU unavailable): the flag holds with the self-bind, so Colima now uses `uchg`.

## 2. Read-only Git directories

- [x] 2.1 Add read-write self-binds of `.git/`, `.jj/` and `.jj/repo/` (those that exist), then read-only binds of `.git/hooks/` and `.git/info/` (created if missing), after the workspace mount, for full-access sessions only. Verify with argv tests per runtime, including mount order, and with a test that `read-only` and `hidden` sessions get none of them.
- [x] 2.2 Add an opt-in container test (`PROJECT_SANDBOX_CONTAINER_TESTS=1`): writing `.git/hooks/pre-commit` and `.git/info/attributes` fails, and an existing `pre-commit` hook still runs on an in-sandbox `git commit`. The opt-in test exists and passes on chroot. Verify on Docker, Apple `container` and Colima. Docker and Apple passed in the full e2e runs; `scripts/e2e-config-protection.py` (suite `config-protection`) covers the same checks plus renaming `.git`/`.jj`/`.jj/repo` and config edits, and passed on Apple `container` and Colima on 2026-12-01.

## 3. Config files

- [x] 3.1 Implement the per-repository, reference-counted baseline and the no-follow quarantine and restore (design Decision 3), called first in the last full session's `finally` block. Include a test with two overlapping full sessions in which the first edits `.git/config`: the second's start doesn't capture the edit, and the file is restored when the last one ends. Verify with tests for: a modified file; a file replaced by a symlink (target untouched); a `config.worktree` or `.jj/repo/config.toml` created during the session (moved aside); a `.jj/repo/config.toml` that existed at launch and was modified (restored); changed jj config pointers; restoration on the interrupt and timeout paths.
- [x] 3.2 Implement the hard read-only per platform from task 1.1, with flag bookkeeping in session state, clearing at teardown, stale-flag clearing at launch and in `doctor`, and the launch notice on fallback platforms. Verify with argv tests (Linux binds), tests on the flag calls with a stubbed `chflags`, and a killed-session test that the next launch clears the flag. Flag bookkeeping and abandoned leases are covered with a stubbed filesystem flag. Live macOS verification: the `config-protection` e2e suite SIGKILLs the launcher mid-session and checks that the flag stays set, then that `doctor` and the next launch clear it and restore the config; passed on Apple `container` and Colima on 2026-12-01.
- [x] 3.3 Parse quarantined configs with `git config --file … --list --null` through `host_tools`, and flag the exec-capable keys from design Decision 4. Verify with table tests covering each key family.
- [x] 3.4 Document the protected files, the in-session failures, the quarantine files and the manual flag-clearing command in `docs/security.md` and `docs/usage.md`. Verify the documented commands against the tests of 3.1 and 3.2.

## 4. Report

- [x] 4.1 Implement no-follow manifests with the enumeration cap and the diff kinds (added, removed, modified, changed type). Watch the `core.hooksPath` directory taken from the snapshot. Verify with tests for each scenario in the "Changes to watched paths are reported" requirement.
- [x] 4.2 Print the report after the egress-denial summary, and add `config_changes` to the JSON summary without changing existing fields. Run the end-of-session comparison on the worktree or workspace for `--branch` sessions. Verify with CLI tests for a full-access session, a `hidden --branch` session, no changes (no output), and a summary consumed the way project-sandbox-tui reads it.
- [x] 4.3 Document the report and the `config_changes` fields in `docs/security.md` and `docs/usage.md`. Verify that `uv run pytest -q`, `uv run ruff check src scripts tests` and `uv run python -m compileall -q src tests` pass.

## Workflow follow-up

- Archive with `/opsx:archive`, creating `openspec/specs/host-executed-config-protection/`.
