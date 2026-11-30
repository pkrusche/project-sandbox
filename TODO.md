# TODO

## OpenSpec implementation status

| Change | Implemented | Remaining verification or decision |
| --- | --- | --- |
| [Validate mount sources and targets](openspec/changes/validate-all-mount-sources/proposal.md) | Checks the private state tree and egress policy in all egress modes, rejects protected targets and workspace symlink escapes, and emits validated CSV binds. | Docker and rootless Podman pass the security suite's literal roundtrips (space, `$`, `]`) and refuse comma, colon, quote, glob and control-character paths. Accepting comma paths on either runtime needs a positive roundtrip test first. Verify rejection on Apple `container`. Chroot consumes paths directly. Restricted VCS modes retain their existing workspace-mount restrictions. |
| [Sidecar logs and applied policy revision](openspec/changes/sidecar-policy-hardening/proposal.md) | Squid records the destination host and cause. Policy management reports configured and applied revisions, including when restart-only drift remains. | Live Squid on Docker and rootless Podman logs `host=` only, and session denial counts match. Squid URL-encodes IPv6 literals in that field (`%5B::1%5D`); the CLI decodes them. Synthetic URL userinfo, query and header tokens stay out of the raw log for allowed and denied plain HTTP and intercepted HTTPS (`test_access_log_omits_userinfo_query_and_headers`). Spliced HTTPS is opaque to Squid. No runtime verification remains on Linux. |
| [Mount session firewall policy](openspec/changes/mount-session-firewall/proposal.md) | A static isolated Python helper reads a private read-only JSON policy. Colima uses that policy for its mode and declared service ports. Image inspection checks the policy label. | Concurrent sessions on one image get private session inputs and launch by image digest on Docker and rootless Podman. Verify the directory bind is root-readable in Apple `container`, rootless Podman and Colima. Run concurrent sessions with different policies and one image on each runtime. Verify dedicated endpoint probes, one-shot sudo revocation and both Colima modes. |
| [Scope firewall destinations and ports](openspec/changes/scope-firewall-allowlist/proposal.md) | Provider-scoped DNS pins, public-address filtering, TCP 443 defaults and exact custom TCP ports. | On Docker and rootless Podman the `firewall` suite and the security suite's firewall tests pass, including refusal of a non-allowlisted TCP port to a pinned domain. `test_ipv6_enforcement_or_sysctl_fallback` finds `ip6tables` applied on both. Under rootless Podman, which routes IPv6, only the pinned domain's TCP 443 pair stays open; Docker's default bridge has no IPv6 route. The sysctl fallback ran on neither; verify it with an image or kernel without `ip6tables`, and IPv6 on Apple `container` and Colima. GitHub uses DNS pins in place of the old published CIDR ranges. |
| [Private build contexts and prebuilt image compatibility](openspec/changes/private-build-context/proposal.md) | Default and built-in flavor builds use fresh private contexts. Custom Dockerfile builds use their existing project context and `.project-sandbox` layout. Image inspection checks the OCI compatibility labels under the image lock. | On Docker and rootless Podman, `--python-uv` and `--node-npm` builds pass through the ordinary build command, the security suite builds `--rust-cargo`, and `--no-build` launches check the OCI compatibility label against live images (a launch missing the recorded Dockerfile or build CA is refused). `test_flavor_build_applies_project_ignore_rules` shows the builder applying the scoped project ignore rules (root anchoring, `**` suffixes, negation) on both, with Podman preferring `.containerignore`. Verify all of these on Apple `container`. |
| [Harden host command execution](openspec/changes/archive/2026-11-30-harden-host-command-execution/proposal.md) | Complete. Host tool resolution, neutral working directory, Git and jj overrides, and the doctor check are in place. | Unit tests and the Git/jj chroot workflows passed. |
| [Derive VCS mounts from host-known paths](openspec/changes/derive-vcs-mounts-from-host/proposal.md) | Branch mounts use the main repository and registered worktree layout. In-place read-only sessions check metadata structure, back-references and protected paths. | Git and jj chroot branch workflows passed. Run the pointer-refusal security e2e on Docker and Apple `container`. |
| [Protect host-executed project config](openspec/changes/protect-host-executed-project-config/proposal.md) | Full-session metadata binds, shared config restoration and quarantine, and watched-path reporting are implemented. | Linux/chroot fixtures cover restoration and reports. Verify live binds on Docker, Podman and Apple `container`, macOS flag recovery, and the Colima immutable-flag spike. Colima uses restoration until verified. |
| [Opt-in agent history](openspec/changes/opt-in-agent-history/proposal.md) | Claude history is temporary by default. The flag restores the read-write mount for interactive and headless sessions. | Live chroot verified isolation, byte-identical saved history after a default run, and opt-in persistence. Run the security test on Docker and Podman. |

### Decisions and verification blockers

- On 2026-11-30, all six applicable chroot end-to-end suites passed in the
  development sandbox. Live chroot checks also covered config restoration on
  exit, timeout and Ctrl-C. This sandbox has no Docker, Podman, Apple
  `container`, or Colima runtime for the checks in the table.
- The Linux development host runs Docker 29.9.3, rootless Podman 5.4.2
  (cgroup v2, netavark) and the chroot runtime. On 2026-11-29 the
  full e2e matrix passed on Docker, Podman and chroot (colima skipped);
  Squid runs in the sidecar image. Colima and Apple `container` are not available
  here, and Apple `container` needs macOS on Apple silicon. Label parsing
  is covered by fixtures, and the expected Apple shape follows its
  [image inspection source](https://github.com/apple/container/pull/2431/files)
  and [OCI config encoding](https://github.com/apple/containerization/blob/main/Sources/ContainerizationOCI/ImageConfig.swift).
  Confirm the labels in live `container image inspect` output for the supported
  releases.
- Squid 6 implements `%rp` from the request path, which can contain query
  text. The sidecar logs the host and cause and omits the path until a
  query-free value can be produced before emission. Older runtime logs
  retain the previously recorded lines. The CLI can redact their URI field
  on read. [Squid format implementation](https://github.com/squid-cache/squid/blob/v6/src/format/Format.cc)
- The explicit asset-generation command continues to write inspectable
  Dockerfile and helper copies in `.project-sandbox`. It allocates no session
  firewall policy. The existing low-level firewall renderer remains available
  for legacy callers and fixtures. Direct CLI launches use the static helper.

### Deferred follow-up decisions

| Priority / Area | Decision |
| --- | --- |
| P2 state and history | Move all default-managed logs, generated build inputs and bookkeeping outside the project into private state storage; preserve explicitly user-selected output paths. There are no live legacy sessions to accommodate. Claude history now requires `--persist-agent-history`. |
| P2 sidecar operations | Detect a changed `egress.toml` before a CLI edit is written; abort without overwriting and ask the user to retry. External editors do not participate in the lock, so detection alone cannot eliminate every race. Revocation that must end existing tunnels can use a sidecar and session restart; immediate tunnel termination is not required. Target private, owner-accessible shared sidecar logs retained until user removal across runtimes; assess expiry or a purge command as a follow-up. |

## Disposition of earlier security drafts

- `quote-generated-build-inputs` is covered for literal Cargo paths and Dockerfile image/version tokens. Full OCI reference checking for every CLI tag would be a separate compatibility decision. [Dockerfile input encoding](openspec/specs/dockerfile-input-encoding/spec.md)
- `pin-launch-image-identity` already has runtime locking and a verified launch alias. The private build context change adds the compatibility check. `private-session-state` already has private per-session inputs, link-safe writes, private masks and host locks. Reclaiming abandoned inputs or aliases must account for surviving containers. [Image identity](openspec/specs/image-identity/spec.md) · [Host state storage](openspec/specs/host-state-storage/spec.md)
- `serialize-egress-policy-updates` already serializes CLI edits and re-reads under the policy lock at apply time. The sidecar policy hardening change adds revision reporting. Coordination with external editors is a separate decision. [Sidecar management](openspec/specs/egress-sidecar-management/spec.md)
- v0.5.x `isolated-vcs-access` is dropped in favour of `hidden --branch`. Its nested-repository capture check now applies to `read-only` and `hidden` branch sessions. See the [roadmap](ROADMAP.md#vcs-defaults-and-isolated-host-capture).
- v0.5.x `minimal-devcontainer` is superseded: devcontainer support was removed.
- v0.5.x `verify-image-inputs` is covered by the private build context change's `org.project-sandbox.build-inputs` label. It is not ported separately.
- v0.5.x `read-only-agent-history` is replaced by `opt-in-agent-history`, which follows the P2 history decision instead of a read-only default.

Longer-term work and runtime verification notes are in the [roadmap](ROADMAP.md).

## Agentgateway trace grouping

Consider an opt-in per-session `traceparent` to group all requests in one
Jaeger trace, and record its trace ID in the sandbox session record.
Agentgateway v1.7.0 uses the incoming trace ID. Jaeger shows a missing-parent
warning when the client supplies a synthetic parent ID without exporting its
span.

## Session observability runtime verification

Run deterministic Bash sessions across the supported Linux and macOS
host/runtime combinations without LLM calls.

- [ ] Verify live artifact discovery, existing launch flags and list JSON
  consumers, and retention of explicit output when a registry entry is removed.
- [ ] Verify caller correlation and launcher identity through existing and
  versioned monitoring paths, including the scheduler v0.2 fallback.
- [ ] Verify SIGTERM, timeouts, and abrupt launcher death with isolated state.
  Check terminal capture evidence and legacy status and exit-code handling.
- [ ] Verify target ownership, graceful stop, and evidence of termination on
  supported runtimes. Record which combinations can confirm termination.

## Review fixes for `main..update-specs`

### Code and spec errors

- [x] **Support non-colocated jj repositories in `jj_workspace._backend_source`**
  (`src/project_sandbox/jj_workspace.py`, `openspec/changes/derive-vcs-mounts-from-host/specs/vcs-metadata-mounts/spec.md`):
  `jj git init --no-colocate` writes `git` to `.jj/repo/store/git_target`
  (pointing to `.jj/repo/store/git`, already inside the `.jj/repo` mount), but
  `_backend_source` only accepts `<repo>/.git` and refuses all non-colocated jj
  repositories. Accept the internal `.jj/repo/store/git` target without adding a
  redundant external mount, update the `vcs-metadata-mounts` spec, and add a
  regression test.
- [x] **Accept relative pointers for in-place `read-only` jj workspaces and Git
  worktrees** (`src/project_sandbox/vcs_access.py`,
  `openspec/changes/derive-vcs-mounts-from-host/specs/vcs-metadata-mounts/spec.md`,
  `tests/test_vcs_access.py`):
  `vcs_access.check_pointer_source` requires the mount target to be under
  `/workspace` or equal to `str(source)`. Real `jj workspace add` writes a
  relative `.jj/repo` pointer (e.g. `../../../<repo>/.jj/repo`) that resolves to
  `/<repo>/.jj/repo`, so in-place `--vcs-access read-only` fails on real
  non-colocated jj workspaces and on relative-path Git worktrees
  (`worktree.useRelativePaths = true`). The existing test fixture wrote an
  absolute path to `.jj/repo`, masking this. Update the spec, target validation,
  and tests to handle real relative pointers while keeping system-target and
  protected-source checks.
- [x] **Check derived branch-session VCS mount targets against container system
  paths** (`src/project_sandbox/cli.py`):
  `_vcs_layout_for_session` checks only that derived targets do not overlap
  `/workspace` outside `/workspace/<root.name>` and never calls
  `vcs_access.check_target`. A repository named like a container system
  directory (e.g. `opt`, `etc`, `usr`, `bin`, `run`) or located under one
  produces a relative-derived mount target such as `/opt/.jj/repo` or
  `/etc/.jj/repo` without refusal.
- [x] **Detect symlinked ancestors of watched config paths in
  `config_watch.manifest`** (`src/project_sandbox/config_watch.py`):
  `manifest` opens `leaf.parent` with `O_DIRECTORY | O_NOFOLLOW` and swallows
  `NotADirectoryError`. On Linux, opening a symlink with
  `O_DIRECTORY | O_NOFOLLOW` raises `NotADirectoryError` (unlike macOS `ELOOP`),
  so creating a symlink such as `.claude -> /elsewhere` or `.vscode -> /elsewhere`
  goes completely unreported when no watched file existed previously, and
  reports `removed` instead of a type change when one did. Report symlinked
  ancestors consistently across Linux and macOS.
- [x] **Fix overlapping `--branch` teardown in `repo_config` and `cli`**
  (`src/project_sandbox/repo_config.py`, `src/project_sandbox/cli.py`):
  - On macOS, when a `--branch` full-access session finishes while another
    full-access session on the same repo is still running, `Protection.finish`
    leaves `UF_IMMUTABLE` set on the ending workspace's own files
    (`<workspace>/.jj/workspace-config-id`, `worktrees/<entry>/config.worktree`),
    causing host capture cleanup (`shutil.rmtree` / `git worktree remove`) to
    fail with `EPERM`.
  - When a jj `--branch` session fails after `Protection.start` and before
    `invocation.started_at` is set, `cli.py` discards the unused workspace via
    `jj_workspace.remove` without calling `repo_config.retire_workspace`. If an
    overlapping session is active, its later `Protection.finish` fails with
    `ValueError: Cannot restore repository config: parent of ... disappeared`.
- [x] **Report ignored `PATH` entries in all `doctor` runtime checks**
  (`src/project_sandbox/doctor.py`):
  `check_docker`, `check_podman`, `check_chroot`, and `check_colima` hardcode
  `"<tool> not found on PATH"` instead of calling
  `host_tools.missing_message(runtime.binary)`, violating
  `openspec/specs/host-command-execution/spec.md`.
- [x] **Resolve base paths in `worktree.metadata_paths` and
  `config_watch.watched_paths`** (`src/project_sandbox/worktree.py`,
  `src/project_sandbox/config_watch.py`):
  - `worktree.metadata_paths` resolves `workspace.parent` but not `repo`
    (unlike `jj_workspace.repo_store_mount`), failing backref checks when `repo`
    contains a symlink component.
  - `config_watch.watched_paths` compares `candidate.resolve()` against raw
    `workspace` instead of `workspace.resolve()`, silently dropping a
    project-local `core.hooksPath` when `workspace` contains a symlink component.
- [x] **Close remaining host-tool and recovery hardening gaps**:
  - `repo_config._save` (`src/project_sandbox/repo_config.py`) passes
    `root=path.parent` instead of the `repo-config` root, so `repo-config/`
    itself is not enforced `0700`.
  - `doctor.run_checks` (`src/project_sandbox/doctor.py`) searches for
    `(path / ".git").is_dir() or (path / ".jj").is_dir()`, so running `doctor`
    inside a Git worktree (`.git` file) or secondary jj workspace does not
    locate the main repository's baseline for stale config recovery.
  - Route remaining direct `subprocess.run(runtime.argv(...))` inspection calls
    (`container_cli.image_exists`, `container_cli.image_identity`,
    `local_service_network._runtime_info`, `local_service_network._bridge_gateway`)
    through `host_tools.run` for consistent neutral-cwd execution.

### Documentation, changelog, and roadmap inconsistencies

- [x] **Update `docs/runtime.md` for opt-in agent history**:
  Lines 83–85 still state "Interactive sessions of a project share its history;
  headless sessions mount none." Clarify that interactive sessions share only
  Bash history (`history/shell/`) by default, while Claude history
  (`history/claude_projects/`) requires `--persist-agent-history` in both
  interactive and headless sessions.
- [x] **Fix contradictory OpenCode/Pi firewall description in `docs/security.md`**:
  Under "OAuth Token Lifetime", lines 235–238 still say "The default firewall
  allows OpenAI and Anthropic endpoints", contradicting "Network Firewall"
  (lines 346–350), which correctly states that Bash, OpenCode, and Pi start
  without implicit provider hosts.
- [x] **Update `docs/vcs-access.md` for full-mode config protection and branch
  capture checks**:
  Update the `full` mode summary (lines 20–23) to mention read-only
  `.git/hooks/` and `.git/info/` mounts and config locking/restoration, and
  update "Scope and remaining risks" (lines 105–108) to note that `full --branch`
  finalization also checks metadata pointers and skips capture if another active
  full session modified protected repository config.
- [x] **Add missing `[Unreleased]` entries in `CHANGELOG.md`**:
  Document `harden-host-command-execution` (including `--no-verify`/disabled
  hooks on automatic Git snapshots and ignored relative/project `PATH` entries),
  `derive-vcs-mounts-from-host` (host-derived branch mounts and pointer
  validation), and `protect-host-executed-project-config` (read-only hooks/info,
  in-session config locking/restoration, watched-path report, and
  `config_changes` in `--json-summary`).
- [x] **Reconcile stale and contradictory statements in `ROADMAP.md`**:
  - Under "VCS defaults and isolated host capture", remove the contradiction
    between claiming full-mode agents can edit `.git/config` directly for host
    capture and noting below that full sessions now protect and restore repo
    config before capture.
  - Under "Additional hardening", update or remove bullets already implemented
    in `TODO.md` (private build contexts, mounted session firewall policy,
    prebuilt image compatibility labels, provider-scoped firewall destinations,
    and Squid `%ru` logging).
- [x] **Make link style consistent in `README.md`**:
  Lines 35–38 mix absolute `https://github.com/.../blob/main/` URLs (`docs/usage.md`,
  `docs/README.md`, `docs/security.md`) with relative links (`CHANGELOG.md`,
  `ROADMAP.md`, `LICENSE`) in the same section. Use one style consistently
  (absolute GitHub URLs if targeting PyPI rendering, or relative links).

## Follow-up critical review of `main..update-specs`

### Code, logic, and security findings

- [ ] **Protect the internal Git backend of non-colocated jj repositories**
  (`src/project_sandbox/repo_config.py`):
  `jj_workspace._backend_source` accepts non-colocated jj repositories
  (`git_target` pointing to `.jj/repo/store/git`), exposing that bare Git
  repository read-write inside `.jj/repo` during `full` sessions (in-place and
  `--branch`). `repo_config._repo_dirs`, `_files`, and `mounts` only inspect
  `<project>/.git`, `<project>/.jj`, `<project>/.jj/repo`, and
  `<workspace>/.jj`, leaving `.jj/repo/store/git/{config,hooks,info}` completely
  unprotected, unlocked, unrestored, and unreported even though host `jj git`
  commands execute Git against it.
- [ ] **Fix spurious `removed`/`added` entries when `config_watch` crosses
  `MAX_ENTRIES` or encounters an unreadable entry**
  (`src/project_sandbox/config_watch.py`):
  When a watched directory (e.g. `.codex/`) had enumerated children before the
  session and hits `MAX_ENTRIES` (or `PermissionError` -> `("unreadable", ...)`)
  after the session, `difference()` replaces the subtree with a single root
  entry and falsely reports every previously enumerated child as `removed`
  alongside `changed (not enumerated)` (and vice versa emits up to 1,999 false
  `added` entries when shrinking below `MAX_ENTRIES`). In addition, a large
  untouched directory (`>= MAX_ENTRIES`) reports `changed (not enumerated)` on
  every session even when nothing changed.
- [ ] **Do not reject `--vcs-access hidden --branch` on external targets it
  never mounts** (`src/project_sandbox/cli.py`):
  `_vcs_layout_for_session` runs `vcs_access.check_target` on external metadata
  mounts even when `args.vcs_access == "hidden"`, which only masks
  `/workspace/.git` or `/workspace/.jj` and mounts no external stores. A jj
  repository named like a container system directory (e.g. `opt`) is therefore
  refused with `Protected VCS metadata mount target: /opt/.jj/repo` even in
  `hidden --branch` mode.
- [ ] **Roll back partial immutable flags and clean up `state["flags"]` when
  `repo_config._set_flags` fails mid-way** (`src/project_sandbox/repo_config.py`):
  `_set_flags` persists each file's `[st_dev, st_ino]` to `baseline.json` before
  calling `_fchflags`. If `_fchflags` raises `OSError` on the second or later
  file, earlier files remain `UF_IMMUTABLE` and the failed file remains recorded
  in `state["flags"]`, while `Protection.start()` sets `self.lock_files = False`
  and prints the restore-only warning claiming files are not locked.
- [ ] **Wrap pointer-read `OSError`s and clean up edge cases in
  `vcs_access.inspect`** (`src/project_sandbox/vcs_access.py`):
  - `pointer()` calls `vcs_pointers.read(path, ...)` outside a `try/except`, so
    a symlinked or directory `commondir` / `git_target` raises raw
    `OSError(ELOOP, ..., 'git_target')` or `IsADirectoryError` naming only the
    basename rather than a `ValueError` naming the full pointer path.
  - On a non-colocated jj repository (`git_target = "git"`), `inspect()` adds a
    redundant nested read-only mount `/workspace/.jj/repo/store/git` inside
    `/workspace/.jj`.
  - In `check_pointer_source`, an absolute pointer containing a host symlink
    alias (e.g. `/tmp/repo/.git` on macOS where `/tmp -> /private/tmp`) fails
    `target != str(source)`.
- [ ] **Warn when `config_protection.finish()` skips branch capture**
  (`src/project_sandbox/cli.py`):
  When an overlapping `full --branch` session finishes while another full
  session has modified protected repository config, `config_protection.finish()`
  returns `(changes, False)` and `cli.py` skips `_capture_worktree` silently
  without printing any warning that automatic capture was skipped and the
  worktree/workspace was left in place (unlike `_capture_worktree`, which prints
  `[W] ...`).
- [ ] **Close remaining `host-command-execution` gaps**
  (`src/project_sandbox/host_tools.py`, `copilot_auth.py`, `oauth_refresh.py`,
  `doctor.py`, `egress_cli.py`, `container_cli.py`):
  - `host_tools.skipped_matches(name)` passes `name` to `shutil.which(name,
    path=entry)` for every `PATH` entry; for an absolute `name` inside an
    untrusted root, `shutil.which` ignores `path` and repeats the skip reason
    once per `PATH` entry.
  - `copilot_auth._pass_token` catches `FileNotFoundError` and discards
    `exc.strerror`, printing `"the pass command is not installed"` instead of
    naming ignored `PATH` entries; `oauth_refresh.refresh_host_token` only logs
    `host_tools.missing_message(command[0])` when `verbose=True`;
    `doctor.check_colima` hardcodes `"colima not on PATH; mount visibility not
    checked"` instead of `host_tools.missing_message("colima")`.
  - `host_tools.add_caller_project()` does nothing when `cwd` has no `.git`/`.jj`
    ancestor (leaving `<cwd>/bin` trusted for `doctor`, `colima`, `sessions`,
    and `project-sandbox-egress`), and when run inside a linked Git worktree or
    secondary jj workspace it does not add the main repository to
    `untrusted_roots`.
  - `egress_cli.cmd_log --follow` (`ctx.popen`) and
    `container_cli._run_quietable` / `container_cli.run` do not set
    `cwd=host_tools.neutral_dir()`, and `_run_quietable` / `run` do not use
    `host_tools.missing_message` on `FileNotFoundError`.
- [ ] **Check main-repo adoptable `config.toml` from secondary jj workspaces in
  `doctor`** (`src/project_sandbox/doctor.py`):
  `doctor.run_checks` resolves linked worktrees and secondary jj workspaces via
  `_recovery_project(cwd)` for stale config recovery, but `check_jj_repo_config`
  still inspects only `root / ".jj/repo/config.toml"`, missing an adoptable
  `config.toml` in the main repository when `doctor` runs inside a secondary jj
  workspace.
- [ ] **Resolve remaining minor edge cases in `jj_workspace`, `repo_config`, and
  `config_watch`**:
  - `jj_workspace._setup_locked` checks `ws_path.exists()` instead of
    `os.path.lexists(ws_path)` (unlike `worktree._setup_locked`), letting a
    broken symlink at `ws_path` slip past the existing-path check.
  - `repo_config._changes` flags every exec-capable key present in the
    quarantined `.git/config`, including pre-existing keys (such as the user's
    own `core.hooksPath`) that the session did not add or modify; also
    `Protection.start()` reads `core.hooksPath` only from `.git/config` and
    ignores `config.worktree` when `extensions.worktreeConfig` is enabled.
  - `repo_config.Protection.start()` forces `data=None, mode=0` for any newly
    seen `worktrees/*/config.worktree` while another full session is active; if
    Git itself creates `config.worktree` during a concurrent `worktree add`
    (e.g. with `extensions.worktreeConfig`), teardown quarantines Git's file.
  - `repo_config.mounts()` calls `_files(path.parent, path.parent)` when
    building `.git` mounts, which also validates a sibling `.jj` directory and
    rejects a symlinked `.jj` even in a Git-only `--branch` session.

### Spec and documentation inconsistencies

- [ ] **Reconcile conflicting OpenSpec specifications**:
  - `openspec/specs/vcs-session-modes/spec.md` (lines 76–80) still states that
    `"Other Git hooks, filter drivers, and signing programs remain governed by
    the repository and host configuration"`, contradicting the already-archived
    `openspec/specs/host-command-execution/spec.md` (which disables repository
    hooks and requires `--no-verify` on every host Git commit).
  - `openspec/specs/host-state-storage/spec.md` (lines 74–78) still requires
    interactive sessions to receive `"writable shell and Claude project history
    mounts"`, while `openspec/changes/opt-in-agent-history/` defines only a new
    `session-history/spec.md` without a delta updating `host-state-storage`.
  - `openspec/specs/vcs-session-modes/spec.md` (`Full mode` scenario) still
    describes unmodified read/write metadata access; add a delta before
    archiving `protect-host-executed-project-config`.
- [ ] **Fix stale and contradictory documentation statements**:
  - `docs/vcs-access.md` (lines 97–100) still says a trusted `hooks`
    configuration can execute workspace-controlled code during automatic
    finalization, contradicting `docs/security.md` and `host_tools.git` (hooks
    are disabled and `--no-verify` is passed; only filter/diff drivers and Git
    signing still run).
  - `docs/vcs-access.md` (line 21) and `CHANGELOG.md` (`[Unreleased]`) say
    `"Container runtimes"` / `"Full-access container sessions"` mount
    `.git/hooks/` and `.git/info/` read-only, omitting that `chroot` applies the
    same read-only mounts.
  - Reconcile comma-path support between `docs/security.md` (line 334) /
    `docs/vcs-access.md` (line 84), which state Docker and Podman accept
    comma-containing bind paths via quoted CSV fields, and `TODO.md` (line 7),
    which states Docker and rootless Podman refuse comma paths until a positive
    roundtrip test exists.
  - Add the post-upgrade `git config --list --show-origin` review suggestion
    promised by `openspec/changes/protect-host-executed-project-config/design.md`
    (Migration Plan) to `docs/security.md` or `docs/usage.md`, or drop it from
    the design doc.

### Test coverage gaps (to spec and unexpected inputs)

- [ ] **`protect-host-executed-project-config` coverage**:
  - Add CLI/argv tests verifying full-mode `repo_config.mounts` per runtime
    (Docker, Podman, Apple `container`, Colima, chroot) including mount order
    after `/workspace`, and asserting that `read-only` and `hidden` sessions
    emit none of those mounts (checked off in `tasks.md` 2.1 without CLI argv
    coverage).
  - Add unit tests for the restore-only launch notice (`"[W] Repository config
    is restored after the session..."`) on fallback runtimes (Colima, chroot,
    and `_fchflags` failure) and its absence on Linux Docker/Podman and working
    macOS `fchflags`.
  - Add a CLI test asserting that `Host-executed config changes` is printed
    after the egress-denial summary, and that `--json-summary` preserves all
    existing launcher fields (`session_id`, `caller_id`, `capture`,
    `finalization_status`, `cleanup_errors`) alongside `config_changes`.
  - Add negative tests for `repo_config.mounts()` rejecting overlapping user
    `--mount` specs (source or target), symlinked `.git`/`.jj` directories, and
    non-regular or hard-linked `.git/config` files at launch.
  - Extend the opt-in container test
    (`test_container_keeps_existing_hooks_but_blocks_metadata_edits`) to verify
    the spec scenarios for renaming `.git`/`.jj`/`.jj/repo` away and blocking
    `git config core.sshCommand` / rename-over on `.git/config`.
  - Add `config_watch` edge-case tests for crossing `MAX_ENTRIES` between
    `before` and `after`, unreadable (`chmod 000`) watched entries, a regular
    file replacing a watched ancestor directory (e.g. `.claude`), special
    files/FIFOs, and malformed Git config passed to `git_config()`.
  - Add tests for partial `_set_flags` failure rollback and overlapping
    `--branch` sessions with pre-existing vs newly created `config.worktree`.
- [ ] **`derive-vcs-mounts-from-host` coverage**:
  - Add `vcs_access.inspect()` negative tests for symlinked `commondir` /
    `git_target`, directory at `git_target`, control characters or NUL/newline
    bytes in pointer files, hard-linked pointer files, `$HOME` itself, and
    private state tree targets.
  - Add tests for a relative jj workspace pointer in a **colocated** repository,
    a linked Git worktree with a mismatched `gitdir` back-reference, and
    same-session `full --branch` teardown (`_capture_worktree`) refusing capture
    when the session altered `.git` or `.jj/repo`.
- [ ] **`host-command-execution` coverage**:
  - Add `CallSiteTests` coverage in `tests/test_host_tools.py` for
    `colima_mounts`, `colima_profile`, `egress_sidecar`, and `session_stop`
    (verifying absolute `argv[0]`, `neutral_dir()` cwd, and ignoring project
    look-alikes).
  - Add tests for `host_tools.jj` when `git` is missing from `PATH`,
    `host_tools.skipped_matches` with an absolute path under an untrusted root,
    ignored-`PATH` reporting in `copilot_auth` / `oauth_refresh` /
    `doctor.check_colima`, and `doctor.check_jj_repo_config` inside a secondary
    jj workspace or with a symlinked `config.toml`.
- [ ] **`opt-in-agent-history` coverage**:
  - Add CLI tests for headless runs **without** `--persist-agent-history`
    (asserting neither shell nor Claude history is mounted and no interactive
    temporary-history notice is printed) and for headless `--dry-run` with and
    without `--persist-agent-history`.


