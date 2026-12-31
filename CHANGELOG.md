# Changelog

Notable changes to `project-sandbox` are documented here.

## [0.6.0]

### Added

- Run Google Antigravity CLI interactively or headlessly with `--agent agy`
  (alias `antigravity`). Use a host Antigravity login, sign in inside the
  sandbox, or supply a Gemini API key from `pass` (fallback `gemini-api-key`
  or forced with `--agy-api-key-pass`) or environment injection. Sandbox runs
  seed workspace trust, terminal colors, auto-approval settings, and the
  onboarding cache to skip the startup color-scheme prompt. See
  [Google Antigravity CLI](docs/usage.md#google-antigravity-cli).

### Changed

- Updated pinned dependencies, build tools, base images and supported agent
  CLIs, including Node.js, jj, OpenSpec, Claude Code, Codex, Pi, Copilot and
  the egress sidecar's Alpine and Squid versions.

### Fixed

- When adding a jj workspace from an empty working copy, the new workspace now
  starts from the working copy's parent instead of jj's closest immutable
  ancestor, preserving the user's unpushed work.
- `--vcs-access hidden` works with Podman on macOS when the machine does not
  share the temporary directory: the masks live under the state root.
- With Podman on macOS, reusing a recently removed `--branch` workspace's path
  no longer fails with `no such file or directory` or `not a git repository`.
  The machine can serve stale entries for about 5 s, so a container now starts
  no earlier than 6 s after its workspace was created.
- With Colima, every new `--branch` workspace, git or jj, now waits until 1.5 s
  after its creation before the container starts. Previously only a recreated
  `.git/worktrees` did, so a reused path could still have been hidden.
- The opt-in real-container tests and the `egress-sidecar`, `build-proxy`,
  `copilot-egress`, `agent-proxy` and `agent-proxy-isolation` e2e suites keep
  mounted files under `.project-sandbox/e2e`, so they no longer fail when a
  runtime's VM does not share the macOS temporary directory.
- The `copilot-egress` and `security` e2e suites empty their result files
  between sessions instead of deleting them, which a Podman machine could not
  recreate at once.
- The `build-proxy` e2e suite allows `cdn.alpinelinux.org`, the package host of
  the pinned Alpine image.
- With Podman on macOS, changing the egress policy twice within about 5 s no
  longer fails with `can't stat '/project-sandbox-egress/squid.conf'`, which left
  a host allowed after `project-sandbox-egress allow remove`. A reload now waits
  until the sidecar sees the new Squid config, on every runtime, and fails if it
  does not within 15 s.
- On macOS, an egress sidecar started right after its config changed no longer
  fails because the VM still hides the new files. The start waits until 6 s
  after the change with Podman and 1.5 s with Docker or Colima; a first start,
  an unchanged config and Apple `container` do not wait.
- The all-runtime end-to-end runner skips an auto-detected `docker` runtime with
  a note when the active Docker context is a Colima engine, instead of stopping
  after the static checks. Naming `docker` explicitly is still refused, now
  before those checks.

## [0.5.0]

### Breaking

- Claude transcripts and project memory are now temporary by default. Use
  `--persist-agent-history` to use and update saved history in interactive or
  headless sessions. Existing saved history stays on the host.
- Firewall mode admits only the providers a session needs. Claude reaches
  Anthropic, Codex OpenAI, and Copilot GitHub; Bash, OpenCode and Pi reach no
  provider unless you add `--allow-anthropic`, `--allow-openai` or
  `--allow-github` (combinable), and the launcher warns when none is selected.
  Provider hosts and `--extra-domain` pins admit only public addresses on TCP
  443; use the new repeatable `--allow-destination HOST:PORT` for another port.
  Private DNS answers are dropped and reported. GitHub's published IP ranges
  and Git over SSH are no longer allowed automatically. See
  [Network Firewall](docs/security.md#network-firewall).
- `--no-build` requires the image's build label to match the requested
  generated assets, base image reference, installed agents, build UID/GID and
  CA contents. Rebuild once after upgrading. The label is a compatibility
  check, not an integrity guarantee. See [usage](docs/usage.md).
- Devcontainer generation and the `/workspace/.devcontainer` mask are removed.
  The next run cleans obsolete assets from `.project-sandbox/`. Existing
  project editor settings stay in place.
  [Upgrade notes](docs/runtime.md#upgrading-from-generated-devcontainers).

### Added

- Session observability: `project-sandbox sessions show SESSION_ID --json`
  reads one session record, and `sessions stop SESSION_ID` requests a graceful
  shutdown and reports whether termination is confirmed (exit 0), still in
  progress (3) or unresolved (1). Running containers on Docker Engine, Docker
  Desktop and Colima can be stopped; other runtimes support cancellation
  during preparation only. `--caller-id ID` adds caller correlation to the
  record and summary. See [session records](docs/usage.md#session-records-and-summaries).
- Session records and `--json-summary` objects carry `schema_version: 2`, a
  lifecycle `phase`, separate outcome, effective/launcher/agent exit codes,
  capture and finalization results, and absolute artifact paths. Records are
  written atomically, and a session whose launcher is demonstrably gone
  (including PID reuse) is reported as `orphaned`. Accepted runs that fail
  during preparation also get a record and summary. Unversioned records
  remain readable.
- Pi and OpenCode send `x-project-sandbox-session-id` to a configured
  `--agent-proxy` gateway, and Bash sessions get the same ID in
  `AGENTGATEWAY_SESSION_ID`, so agentgateway request logs and usage can be
  grouped per sandbox session. See
  [per-session tracking](docs/agent-proxy.md#per-session-tracking).
- Full-access sessions, in containers and `chroot`, mount Git hooks and info
  directories read-only, including the internal Git backend of a
  non-colocated jj repository. The launcher locks config files in-session
  (read-only binds on Linux Docker and Podman; the user immutable flag on
  macOS, including Colima) and restores changed repository config from a
  private baseline. Watched project-config changes are reported for review and
  appear under `config_changes` in `--json-summary`.
- `scripts/container-system-cleanup.sh` reclaims disk space from the container
  runtimes: it deletes the Apple container builder (and its build cache) and
  runs `docker` / `podman system prune --all` where available. It asks for
  confirmation (or `--yes`), supports `--dry-run` and `--runtimes`, and prunes
  volumes only with `--volumes`.
- `scripts/run-sandboxed-checks.sh` runs the checks that must pass inside a
  sandbox (Ruff format and lint, `ty check`, pytest) and summarizes each result.
- New e2e suite `config-protection` (`scripts/e2e-config-protection.py`)
  checks full-session config protection on a live runtime: the macOS `uchg`
  probe with and without the `.git` self-bind, blocked hook, `info` and config
  writes and `.git`/`.jj` renames (also for the internal Git backend of a
  non-colocated jj repository), and recovery after a SIGKILLed launcher
  through `doctor` and the next launch. With `--with-colima` it also runs
  against the Colima profile.
- New e2e suite `sessions` (`scripts/e2e-sessions.py`) checks session
  lifecycle and graceful stop on a live runtime: timeout, SIGTERM with branch
  capture, `sessions stop`, and stop after a killed launcher, recording which
  runtimes confirm termination.
- The Colima e2e suite has a new `policies` check (concurrent `--no-build`
  sessions with different firewall policies on one image) and checks that
  direct `--egress firewall` sessions cannot connect over IPv6.

### Changed

- The firewall rules are no longer baked into images. Each session mounts its
  own policy read-only from private session storage, so changing
  `--extra-domain` or provider flags does not rebuild the image, and
  concurrent `--no-build` sessions each apply their own rules. Images without
  mounted-policy support are refused with a rebuild hint.
- Default and built-in flavor images build from a fresh private context
  outside the checkout, with only the project inputs each flavor needs staged
  under the same ignore rules. A stale `.project-sandbox` directory in the
  project no longer affects these builds. `--dockerfile` builds keep their
  context layout.
- Mount validation is stricter: the launcher's whole private state tree and
  the sidecar policy file are protected in every egress mode; a bind inside the
  workspace must resolve inside it; user mounts cannot cover the workspace
  root, launcher masks or privileged startup paths; and bind paths are passed
  with the shared CSV encoder (Apple `container` refuses a comma in a bind
  source). See [Explicit bind mounts](docs/security.md#explicit-bind-mounts).
- Egress sidecar access logs omit URL user information, query strings and
  request header values. `project-sandbox-egress status` (and `--json`)
  reports `configured_revision` and `applied_revision`, so an edited but
  unapplied or failed policy is visible. See
  [egress sidecar](docs/egress-sidecar.md).
- Branch sessions derive Git and jj mount locations from the host checkout
  layout and validate metadata pointers before launch and capture. In-place
  read-only sessions support relative Git worktree and jj workspace pointers.
- `--vcs-access read-only|hidden` with `--branch` skips automatic capture, and
  keeps the workspace for inspection, when the agent left a `.git` or `.jj`
  below the workspace root. Host tools or editors could otherwise open that
  nested repository and run its configuration. See
  [VCS access](docs/vcs-access.md).
- Host tool lookup ignores relative and project-local `PATH` entries and
  `project-sandbox doctor` lists ignored matches for missing tools. Run from a
  linked worktree or secondary jj workspace, `doctor`, `sessions`, `colima`
  and `project-sandbox-egress` also ignore entries in the main repository;
  outside a repository they ignore entries under the current directory unless
  it is your home directory or one of its parents. Automatic Git snapshots
  disable hooks and use `git commit --no-verify`.
- Updated pins for uv, OpenSpec, Claude Code, Codex CLI, OpenCode and its
  OpenAI provider, Pi, GitHub Copilot CLI, tomlkit, Ruff and ty.
- `scripts/run_all_supported_e2e_tests.sh` replaces `scripts/run-host-tests.sh`
  as the single local verification entry point. It runs `uv sync --locked`,
  compile checks, Ruff, `ty check` and pytest with
  `PROJECT_SANDBOX_CONTAINER_TESTS=1` (on the first detected container
  runtime) before the end-to-end suites; a failed check stops the run.
  `--no-checks` runs the end-to-end suites only.
- `scripts/run_all_supported_e2e_tests.sh` checks, before any suite runs, that
  the shared egress sidecar port (127.0.0.1:3129) is usable by every selected
  container runtime. A sidecar left running on another runtime, or another
  listener, used to fail the egress-sidecar, copilot-egress and security
  suites of every other runtime; the run now stops early and prints the
  `project-sandbox-egress down --runtime NAME` command to free the port.

### Fixed

- Git works in Apple `container` and macOS Podman sessions. Those runtimes show
  `/workspace` (and the `--branch` `.git` mount) as root-owned, and Git refused
  the repository as "dubious ownership". The image now sets
  `safe.directory = *` in its system Git config.
- jj works in sessions that lock repository config. On first use in a fresh
  home, jj 0.47 rewrites `.jj/repo/config-id` and `.jj/workspace-config-id`,
  which the session keeps read-only, so every jj command failed with
  "Operation not permitted". The entrypoint now seeds jj's per-repo and
  per-workspace metadata in the agent home, so jj only reads those files.
- `--rust-cargo` builds work with Apple `container` when workspace member
  folders contain glob characters such as `[`. Apple's builder rejects every
  escaped form (`[[]`, `\[`) in a COPY source, so member manifests are now
  staged as `cargo-members/<n>/Cargo.toml` in the private build context and
  copied from there to their literal paths.

## [0.4.2]

### Fixed

- Agent proxy: Gemini models in Pi returned empty replies because Pi sent them
  to the gateway's Responses API, and agentgateway's Responses-to-Gemini
  translation drops the reply text. Pi and OpenCode now use chat completions
  for `gemini-*` and `claude-*` models (agentgateway does not translate Responses
  for Anthropic either) and keep the Responses API for OpenAI models.
- Agent proxy: Pi and OpenCode now get each known model family's real context
  window and output limit, instead of 262,144 tokens with Pi's 16,384-token
  default output cap for every model. Unknown models use the agent's defaults.
- `scripts/check-agent-proxy.py` passed when its marker appeared anywhere in the
  session output, including Pi's echo of the prompt, so an empty reply passed.
  It now checks the final assistant message in Pi's and OpenCode's JSON
  session logs, which must contain the marker and end with stop reason `stop`.

### Added

- `scripts/e2e-pi-agent-proxy-models.py` (suite `pi-agent-proxy-models`,
  opt-in with `--with-agent-proxy`) runs a headless Pi prompt through
  `gpt-6-luna`, `claude-haiku-5-5`, and `gemini-4-hydrogen`. It checks the reply
  text, stop reason, and API of Pi's final assistant message.

## [0.4.1]

### Added

- `--runtime colima` (with `--colima-profile`, default `project-sandbox`) runs
  sandboxes in a Colima VM through an explicit `docker --context
  colima-<profile>`; the user's Docker context is never changed and the VM is
  never created or modified. A launch verifies the profile and that every host
  path it mounts is visible in the VM. See `docs/runtimes.md`.
- `--egress sidecar` on Colima reaches Squid at `egress:3128` over a private
  in-VM network (`psbx-egress-uplink` and an `--internal` `psbx-sandbox`)
  with no published port; `project-sandbox-egress` accepts `--runtime colima` and
  `--colima-profile`. The internal network is created with an isolated gateway
  mode, so a sandbox cannot reach the VM's own listeners; this needs Docker
  Engine 28 or later in the VM. Squid also denies Apple's localhost alias range.
- Colima sidecar services: `project-sandbox-egress service add|remove|list`
  declares Mac loopback HTTP services (local Ollama, a loopback `--agent-proxy`)
  in `[egress.services]`. The sidecar relays each one on `egress:<port>`, with
  live reload and no restart, and `status` and `doctor` probe them from inside
  the sidecar. A launch that needs an undeclared service fails early and prints
  the command. See [egress sidecar](docs/egress-sidecar.md#colima-services-through-the-sidecar).
- `--sandbox-firewall` turns on the sandbox's own firewall for Colima sidecar
  sessions; it is off by default because the isolated network already contains
  the sandbox. See [sandbox firewall](docs/egress-sidecar.md#sandbox-firewall).
- `project-sandbox doctor` reports a Colima profile (context, VM size, mount
  visibility, networks, sidecar); `--colima-profile NAME` selects it.
- `project-sandbox colima init --workspace-root PATH` creates a dedicated Colima
  profile that exports only the workspace roots and the sandbox's four state
  subtrees (never `$HOME`), with `--activate=false` and `--ssh-config=false`, and
  `colima add-root PATH` extends it without dropping exports. `doctor` warns when
  a profile exports `$HOME` and reports drift from the chosen roots. See
  `docs/runtimes.md`.
- `scripts/e2e-colima.py` (`run-e2e-tests.sh --only colima`): an opt-in
  end-to-end suite against a running Colima profile.
- Sidecar image builds launched by `project-sandbox --egress sidecar` use
  `--build-proxy`, `--build-no-proxy` and `--build-ca-cert`. The sidecar
  installs build CA certificates before downloading packages. See
  [build networking](docs/networking.md#proxies-for-image-builds).

### Changed

- The default `--cpus` is capped to the CPUs a Docker VM has.
- Updated pins for Node.js, uv, OpenSpec, Claude Code, Codex CLI, OpenCode's
  OpenAI provider, Pi, GitHub Copilot CLI, the Alpine sidecar base image,
  Ruff and ty. Refreshed the Python lockfile.
- The all-runtime end-to-end runner skips suites that already passed for the
  same source and configuration and replaces existing global egress sidecars
  by default. Replacing a sidecar interrupts egress for active sessions.
  Use `--no-incremental` to rerun suites and `--no-replace-existing` to
  preserve running sidecars. The cross-runtime security test requires
  `--security-peer-runtime NAME`.
- The all-runtime end-to-end runner checks the Docker context and Colima
  profile before running suites, bounds Colima startup with
  `--colima-start-timeout`, and checks DNS inside the VM.
- Host lock files moved from the shared system temp dir to the private
  `$XDG_STATE_HOME/project-sandbox/locks` (default
  `~/.local/state/project-sandbox/locks`), so another local user can no longer
  pre-create or hold them to block launches. An unsafe locks directory is
  refused, and a sandbox cannot mount it. Finish or stop running sessions before
  upgrading: old and new versions do not serialize against each other. Leftover
  `$TMPDIR/project-sandbox-*.lock` files are harmless. See
  [host locks](docs/security.md#host-locks).

### Fixed

- Headless prompts beginning with `-` are staged with a leading space so agents
  receive them as prompt text. Pass inline values as `--prompt-text=VALUE`.
  See [usage](docs/usage.md).
- Host-side Git branch finalization disables `core.fsmonitor` to prevent
  repository-configured fsmonitor programs from running on the host. See
  [security](docs/security.md).
- Rootless Podman sidecar builds use the shared pasta network to reach
  a host-loopback build proxy.
- `--branch` and `--branch-start-at` values that start with `-` (which git and
  jj would parse as options) or are invalid ref names are refused, and so is a
  worktree path (`--worktree-dir`) that mounts cannot encode.
- Staged agent credential copies are created `0600` from the start and replace
  a planted symlink instead of following it.
- Colima: each profile has its own image-store lock and build-cache key;
  `colima add-root` makes a read-only export of the path writable instead of
  reporting it as already exported; every `findmnt` escape in an export path is
  decoded (not only spaces); hidden-VCS mask parents are created private and an
  unsafe existing parent is refused.
- Failing to remove hidden-VCS mask sources no longer replaces the session's
  exit code with an exception.
- Generated build stages declare the build-proxy `ARG`s in every stage, so
  `--build-proxy` applies to all of them.
- Racing launches no longer fail with a spurious `ENOENT` when creating a host
  lock file.

## [0.4.0]

### Breaking

- `--agent bash` no longer turns on GitHub network access when the prompt's
  first word is `copilot`; the `_uses_github_copilot_cli` heuristic is removed.
  Prompt text never widens the firewall. Migration: use
  `--agent copilot --prompt-text '…'`, or pass `--allow-github` and bring your
  own token to a bash session. Bash sessions never receive the Copilot token.
- Project paths containing control characters (such as a newline), the glob
  characters `*`, `?` and `[`, quotes, commas, colons or backslashes are refused
  before anything is written. Migration: rename or move the project directory.
- The firewall initializer removes its passwordless sudo entry after installing
  the policy and refuses to run twice in one container. Restarting a previously
  initialized container, including a devcontainer, no longer works. Migration:
  create a fresh container from the image (rebuild/recreate devcontainers).

### Added

- `--agent copilot` runs the GitHub Copilot CLI (`@github/copilot`, pinned and
  maintained by `scripts/update-pins.py`) on a Copilot subscription, in
  interactive and headless runs, with `--model`/`--effort` support and a
  Markdown transcript. See [usage](docs/usage.md#github-copilot).
- `--copilot-host` selects `github.com` (default) or a `<tenant>.ghe.com`
  data-residency tenant, whose hosts the firewall also pins. Self-hosted GHES is
  rejected.
- The Copilot token is resolved at every launch from `pass` (default entry
  `copilot-github-token`, or `copilot-github-token/<host>`; override with
  `--copilot-token-pass`), falling back to `gh auth token` with a scope warning.
  It is staged as a 0600 file, mounted only into Copilot sessions, and redacted
  from headless logs. See [security](docs/security.md#github-copilot-token).
- Opt-in, billable `copilot` e2e suite (`scripts/e2e-copilot.py`;
  `run-e2e-tests.sh --with-copilot`).
- `--egress sidecar` (opt-in): one global Squid sidecar per runtime filters
  Internet traffic by hostname (wildcards, SNI checks, no IP pinning). It
  publishes its proxy on host loopback (on Docker Engine, on the default
  bridge's gateway), and the sandbox reaches it like an `--internet-proxy`.
  Supported on Apple container, Docker Desktop, Podman machine, Docker Engine
  (rootful) and rootless Podman on Linux; rootless Docker is rejected. The only
  policy is `$XDG_CONFIG_HOME/project-sandbox/egress.toml`, and concurrent
  policy edits are serialized. GitHub repository access is blocked;
  `[egress.copilot] enabled = true` admits the Copilot CLI, and ambiguous
  Copilot API paths (dot segments, backslashes, encoded separators) are
  refused. An upstream parent proxy can sit behind the sidecar. A session-end
  summary counts the sidecar's denials. See [egress sidecar](docs/egress-sidecar.md).
- `project-sandbox-egress`: `up`, `down`, `restart`, `status`, `reload`,
  `allow list|add|remove` and `log` for the global sidecar.
- New runtime dependencies: `cryptography` (the sidecar CA) and `tomlkit`
  (comment-preserving `egress.toml` edits).
- `scripts/update-pins.py` also updates the sidecar's Alpine image digest and
  Squid release.
- Opt-in e2e suites `egress-sidecar` (`scripts/e2e-egress-sidecar.py`) and
  `copilot-egress` (`scripts/e2e-copilot-egress.py`, billable).
- `--vcs-access read-only|hidden` restricts `.git`/`.jj` access in CLI sessions
  and generated devcontainers (default `full`). See [VCS access](docs/vcs-access.md).
- `--no-internet-proxy-preflight` skips the host-side Internet-proxy check for
  proxies that only containers can reach; the in-sandbox check still runs.
  Rejected on Apple container. See [Network access](docs/networking.md#internet-proxy).
- `--pi-ollama` works with `--build-only`, so a later `--no-build` Pi session
  gets Ollama's configuration and firewall rules baked into the image.
- End-to-end tooling: `scripts/run_all_supported_e2e_tests.sh` runs the suites
  on every available runtime with plan and outcome tables; the proxy suites are
  enabled by default; an opt-in incremental mode skips suites that already
  passed on the same source; and a live security verification suite
  (`scripts/security_e2e`, see [security verification](docs/security-verification.md))
  runs in normal all-runtime runs.

### Changed

- Concurrent sessions are isolated: the build context is locked through image
  selection, builds within one runtime queue on a shared image-store lock, and
  every session pins its image under a private
  `localhost/project-sandbox-session:<random>` alias until teardown, so another
  project moving a shared `--image-tag` cannot change or delete it. See
  [concurrent sessions](docs/runtime.md#concurrent-sessions).
- Session configs, credentials, prompts and env files are staged in a private
  per-session directory outside the checkout, so concurrent sessions of one
  project no longer share them.
- Shell and agent history and mask mounts moved from the repository to private
  host storage under `$XDG_STATE_HOME/project-sandbox/mounts` (default
  `~/.local/state/project-sandbox/mounts`). See [runtime](docs/runtime.md).
- Docker Engine sessions share one leased host forwarder per bridge address and
  port for local services, which exits shortly after the last session ends;
  that forwarding no longer needs `socat`.
- `--branch` sessions protect workspace ownership: a second session on a leased
  workspace is refused, and live external Git index locks are left intact.

### Fixed

- Generated files can no longer be written through symlinks planted in the
  repository: managed directories are checked before generation, and every write
  walks parent directories with `O_NOFOLLOW`.
- Extra mounts are validated against the egress sidecar's isolation boundaries.
- Cargo workspace member paths with spaces, quotes or shell metacharacters are
  quoted in generated build steps, and generated build inputs are validated.
- Private state directories are created `0700` regardless of umask; under
  umask `002` they were group-writable and later sessions refused them.
- The egress sidecar is waited for after a policy reload, and a port in
  `TIME_WAIT` is no longer mistaken for a taken sidecar port.
- The chroot runtime mounts `/proc` correctly on hosts with submounts under
  `/proc`.

## [0.3.1]

### Added

- `--fast` enables fast mode for Claude (`fastMode` setting via `--settings`)
  and Codex (`service_tier = "fast"`) in interactive and headless runs. It is
  rejected for other agents. See [usage](docs/usage.md).
- Claude managed settings consent: when the host has accepted server-managed
  settings, `~/.claude/remote-settings-consent.json` is staged and provisioned
  with the other Claude credentials, so sandboxed Claude sessions no longer
  re-prompt for the managed settings dialog.

### Changed

- Refreshed pinned sandbox tooling and build inputs: Node.js, uv, Claude Code,
  Codex CLI, OpenCode, its OpenAI provider package, pytest, Ruff, and ty,
  along with the lockfile.

## [0.3.0]

### Breaking

- Rootful Podman is no longer supported. `--runtime podman`, and `auto` when it
  selects Podman, refuses to start unless `podman info` reports rootless.
- HTTPS `--agent-proxy` and `--internet-proxy` endpoints must be named by DNS
  hostname; HTTPS endpoints addressed by IP are rejected because Node.js-based
  agents cannot verify them. Plain HTTP to an IP is still accepted.

### Added

- Remote proxy endpoints: `--internet-proxy` and `--agent-proxy` now accept
  remote HTTP or verified-TLS HTTPS proxies and gateways in addition to host
  loopback. The sandbox pins each endpoint's DNS answers in `/etc/hosts` and
  the firewall allows only those addresses and ports. On Apple container, a
  remote `--internet-proxy` is reached through a host-loopback relay so the
  host's VPN routes and DNS apply. See [endpoint rules](docs/networking.md#endpoint-rules).
- [proxied network access during image builds](docs/networking.md#proxies-for-image-builds):
  `--build-proxy` routes image-build downloads through a credential-free
  HTTP/HTTPS proxy (via a host-loopback forwarder on Apple container), without
  persisting proxy values in generated Dockerfiles. `--build-no-proxy` adds
  `no_proxy` entries, and `--build-ca-cert` installs PEM CA certificates or
  bundles before build downloads.
- [`project-sandbox doctor`](docs/usage.md#install) checks host prerequisites
  (Python, container runtimes, `socat`, Git and jj) without starting services
  or writing files, with a `--json` report for scripts and CI.
- Rootless Podman on Linux forwards host-loopback services (Ollama, agent
  proxy, Internet proxy) over pasta, and Podman sessions use their own address
  so proxies on the host's LAN address stay reachable.
- End-to-end tooling: `run-e2e-tests.sh --all-tests` runs every suite including
  the proxy suites, and new cleanup scripts remove leftover e2e containers,
  forwarders, and images.

### Changed

- Podman runs pass `--userns=keep-id` so the sandbox user can write the
  bind-mounted workspace.
- The e2e runner defaults to `--runtime auto` on all platforms, starts the
  Internet proxy for `internet-proxy-isolation` when it is not running, and
  defaults `--blocked-url` to `https://example.com`.
- jj `--branch` sessions now always create non-colocated workspaces
  (`jj workspace add --no-colocate` on jj 0.46 and later), even from a
  colocated repository. A kept workspace that is colocated is rejected on reuse
  with instructions to recreate it.
- `--python-uv` sandboxes keep their virtual environment and managed Python
  installations in container-only paths (`/opt/venv`, `/opt/uv-python`), so
  host `uv` runs and sandbox runs no longer share the project `.venv`. The
  generated Codex configuration forwards these uv settings to its tool shells.
- Refreshed pinned sandbox tooling and build inputs, including Node.js, uv,
  OpenSpec, Claude Code, Codex CLI, OpenCode, its OpenAI provider package, Pi,
  Ruff, and ty, along with the lockfile.
- Git and jj sandbox container tests now require
  `PROJECT_SANDBOX_CONTAINER_TESTS=1`; default unit-test collection and execution
  do not probe Docker/Podman or start containers. The release checks enable
  these tests and run `ty check` alongside Ruff and pytest.
- Strengthened behavioral coverage for ICMPv6 firewall rules, per-agent model
  arguments, cross-process locking, shutdown order, proxy failure diagnostics
  and isolation, Pi failure reporting, credential expiry, and gitignore rules.
  Consolidated overlapping Pi parser cases and made timestamp tests deterministic.

### Fixed

- Oversized numeric credential expiry values now return unknown expiry instead
  of crashing Claude, Codex, or OpenCode credential parsing.
- The nested gitignore test now keeps all writes inside its temporary project,
  avoiding a stray `.gitignore` in the system temporary directory.
- jj `--branch` sessions no longer fail to open the repository inside the
  container with jj 0.46, which colocated new workspaces with a Git worktree
  whose `.git` pointer cannot resolve from `/workspace`.
- SIGTERM and SIGHUP now unwind the CLI cleanly, so `socat` forwarders and
  headless containers are cleaned up instead of left running.
- The local-service port probe no longer fails on ports still in `TIME_WAIT`
  from a previous session.

## [0.2.2]

### Added

- `--node-npm` for npm projects and workspaces, with dependencies installed at
  image build time, Chromium and matching Playwright browser support, and an
  ephemeral `node_modules` tmpfs that hides host dependencies. Branch sessions
  build from the resolved Git worktree or jj workspace.
- `--shm-size` for configuring container shared memory, defaulting to `2g` for
  Node/npm sessions to support Chromium.
- [Headless browser testing](docs/headless-browser-testing.md) documentation,
  including Playwright setup, agent instructions, and Internet-proxy guidance,
  plus Node/npm end-to-end coverage.

### Changed

- Refreshed pinned sandbox tooling and build inputs, including uv, OpenSpec,
  Claude Code, Codex CLI, OpenCode, its OpenAI provider package, Pi, and Ruff,
  along with the lockfile.

### Fixed

- Interactive Codex sessions now launch with `--no-daemon` to avoid background
  app-server startup failures inside the sandbox. Generated Codex configurations
  use `check_for_update_on_startup = false` to disable startup update checks.

## [0.2.1]

- Bump dependency versions.

## [0.2.0]

### Breaking

- This release switches to expecting the agent proxy to use the Responses API instead
  of chat completions. This means it is not backwards compatible with older versions
  of the [agentgateway-locally](https://github.com/pkrusche/agentgateway-locally) config
  (before commit [d50d25cd](https://github.com/pkrusche/agentgateway-locally/commit/d50d25cdce1a8704a846f3d6e5b3bda56ccc4ddc)).

### Added

- Pi and OpenCode agent proxy configurations now use the OpenAI Responses API;
  OpenCode images include a pinned, compatible `@ai-sdk/openai` provider package,
  and Pi proxied models advertise a 262,144-token context window.
- New [Apple container host alias](docs/apple-container-dns.md) documentation
  covering the shared `host.docker.internal` localhost DNS domain, how to
  recognize a stale alias (connections time out rather than being refused), and
  how to recover one by deleting and re-creating the domain before restarting
  the container system. The firewall hints and the Apple setup notice now name
  the delete step, which re-running `dns create` alone does not cover.
- Internet-proxy smoke and isolation tests now accept repeatable `--ca-cert`
  options for TLS-intercepting proxies.

### Changed

- Claude Code sandbox profiles now disable Auto mode outside the Auto profile and
  correctly suppress the related startup notices and bypass-permission prompt.
- The pin updater now waits for stable releases to age past a configurable safety
  window (24 hours by default), selects the newest eligible release, ignores
  prereleases, and never moves a pin backward. The window can be changed with
  `--min-age-hours`.
- Refreshed pinned sandbox tooling and build inputs, including Node.js, uv,
  OpenSpec, Claude Code, Codex CLI, OpenCode, Ruff, and ty, along with the lockfile.
- Clarified that Pi agent proxy URLs must include the gateway's `/v1` suffix.

### Fixed

- The Internet-proxy isolation test now uses the Responses API, matching Pi and
  OpenCode, instead of sending Chat Completions requests that can be rejected by
  the gateway's current configuration. The probe bounds output and reasoning
  tokens and accepts responses stopped by that token limit.
- Failed gateway probes now report HTTP errors or connection/parse exceptions
  in session logs, suite logs, and the retained `result.json`, with bounded error
  details and the gateway key redacted.
- Corrected the HTTP error test fixture's headers type so it passes `ty` checks.

## [0.1.4]

### Added

- Host-loopback HTTP Internet proxy support with firewall enforcement that blocks
  direct network fallback, including Docker and Apple `container` networking,
  proxy preflight checks, and isolation end-to-end tests.
- `--ca-cert` for installing trusted CA certificates into proxy sessions, with
  strict PEM and CA validation and support for generated images and
  devcontainers.
- Python/uv environment setup from the resolved branch workspace, including
  dependency caching and end-to-end coverage for `--python-uv`.
- A GitHub security policy and expanded security documentation.

### Changed

- Unsupervised sessions now isolate staged credentials and expose only the
  required configuration and authentication files; stale prompt mounts,
  directories masquerading as files, and persistent session history are hidden.
- Ollama and other local services share runtime-selected networking and
  hostnames, while generated firewalls allow only their exact ports.
- Branch workspaces wait for macOS shared-filesystem metadata to become visible,
  and generated OCI image tags are valid for arbitrary project directory names.
- Added type-checking and broader host and end-to-end test coverage.

## [0.1.3]

### Added

- Local agent-proxy support for Pi, OpenCode, and interactive or headless Bash,
  including model discovery and automatic Pi/OpenCode proxy configuration.
- Gateway-only network policy for proxy sessions, with explicit domain opt-ins.
- End-to-end checks for proxy network isolation, injected credentials, Pi and
  OpenCode configuration, local Ollama, workflow integration, timeout cleanup,
  and generated Dockerfile integrity.
- A single host-side test runner and an end-to-end confirmation during releases.
- Unsupervised session records, live Markdown output, and stronger host locking.
- Rust formatting and linting components for Cargo projects.

### Changed

- Apple container forwarding for Ollama and agent proxy now consistently uses
  `host.docker.internal` and documents the required container-system DNS setup.
- Agent session observability, cleanup, and best-effort record handling are more
  robust.

## [0.1.2]

### Added

- Local Ollama support and a Pi agent integration.
- Separate agent configuration and credential handling.
- Cached Docker image builds based on generated build inputs.
- TestPyPI and PyPI publishing in the release workflow.
- OpenSpec telemetry opt-out inside generated environments.

### Changed

- Refined the interactive release workflow and version updates.

## [0.1.1]

### Added

- Support for Git dependencies in uv-based Python projects.

### Changed

- Made jj renderer tests independent of the installed jj version.

## [0.1.0]

Initial public release.

### Added

- Sandboxed Claude Code, Codex CLI, OpenCode, Pi, and Bash sessions using Apple
  container, Docker, Podman, or the portable test chroot.
- Generated devcontainer files, restricted network access, and selective agent
  credential forwarding.
- Git worktree and jj workspace workflows with headless execution support.
- Python/uv and Rust/Cargo project setup with pinned agent dependencies.
- Build caching, dry-run support, timeout teardown, end-to-end tests, and CI.
- Ruff, pytest, and release preflight checks.

[0.6.0]: https://github.com/pkrusche/project-sandbox/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/pkrusche/project-sandbox/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/pkrusche/project-sandbox/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/pkrusche/project-sandbox/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/pkrusche/project-sandbox/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/pkrusche/project-sandbox/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/pkrusche/project-sandbox/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/pkrusche/project-sandbox/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/pkrusche/project-sandbox/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/pkrusche/project-sandbox/compare/v0.1.4...v0.2.0
[0.1.4]: https://github.com/pkrusche/project-sandbox/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/pkrusche/project-sandbox/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/pkrusche/project-sandbox/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/pkrusche/project-sandbox/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/pkrusche/project-sandbox/releases/tag/v0.1.0
