# Usage guide

- [Install](#install)
- [Quick start](#quick-start)
- [Choosing the image](#choosing-the-image)
- [Agents and credentials](#agents-and-credentials)
- [Headless sessions](#headless-sessions)
- [Session records and control](#session-records-and-control)
- [Branch sessions](#branch-sessions)

## Install

```bash
uv tool install project-sandbox      # or run without installing: uvx project-sandbox --help
project-sandbox doctor               # check runtimes, git and jj
```

From a source checkout: `uv sync`, then `uv run project-sandbox …`.

Each `project-sandbox doctor` probe times out after 10 s. The command also
recovers any stale config protection for the repository it is run in. It
exits `1` only when a check fails; `--json` prints the same report for scripts.
It checks Python ≥ 3.11; Apple `container` (version, system service and the
[`host.docker.internal` alias](apple-container-dns.md)); Docker (client and
daemon); Podman (must be rootless); the chroot runtime on Linux; which runtime
`--runtime auto` would pick and whether it works; `git`, its global identity,
and `jj` ≥ 0.46; and, per runtime, whether the [egress sidecar](egress-sidecar.md)
runs. When `colima` is on `PATH`, or with `--colima-profile NAME` (default
`project-sandbox`), it also checks that Colima profile read-only: its Docker
context, VM size, exported mounts, networks and sidecar, and probes each
`[egress.services]` entry from inside the running sidecar (see
[Colima](runtimes.md#colima)). `project-sandbox --version` prints the installed
version. Inside a jj checkout, doctor warns when `.jj/repo/config.toml` can
be adopted by the next jj command because `.jj/repo/config-id` is absent.

## Quick start

```bash
project-sandbox /path/to/repo python:3.12-slim                 # generate files only
project-sandbox --dry-run --agent claude /path/to/repo python:3.12-slim
project-sandbox --agent claude /path/to/repo python:3.12-slim  # build and start a session
```

`--dry-run` previews every action without writing files or starting a runtime.
Agents: `claude`, `codex`, `opencode`, `pi`, `copilot`, [`agy`](#google-antigravity-cli)
and `bash`. Without `--agent` the CLI only generates files, unless a prompt
is given, in which case it runs `claude`. Claude, Codex, OpenCode and Pi need
their host config directories by default. [GitHub Copilot](#github-copilot)
needs a token. Antigravity supports sandbox sign-in. Bash is always available.

**Runtimes.** `--runtime auto` (default) picks Apple `container` on macOS and
Docker, then Podman, on Linux; pass
`--runtime apple-container|docker|podman|colima|chroot` to choose. Podman must
be rootless, Colima is used only when selected explicitly, and `chroot` (Linux)
only inspects the mount layout; it is not a sandbox. What each runtime supports,
and its prerequisites, is in [Runtimes](runtimes.md).

**Project paths** must not contain control characters, `*`, `?`, `[`, quotes,
commas, colons or backslashes; rename such directories.

**Resources.** `--memory`, `--cpus` and `--shm-size` (default `2g` with
`--node-npm`) are passed to the runtime.

**Extra mounts.** `--mount` takes Docker's `--mount` syntax with CSV quoting
(quote a whole field to include a comma, e.g.
`'type=bind,"source=/host/cache,shared",target=/cache'`). Only bind mounts with
a checkable host source are accepted; `bind-propagation`, `bind-recursive`,
`bind-nonrecursive` and `consistency` are passed through. Mounts that would
expose project-sandbox's private state tree or the egress policy are refused in
every egress mode, as are mounts over the workspace root, the managed masks and
the paths the image uses during privileged startup, and workspace sources that
resolve through a symlink to outside the workspace.

## Choosing the image

Give either a base image, a generated flow, or your own Dockerfile.

| Option | Base | Notes |
| --- | --- | --- |
| `IMAGE` (e.g. `python:3.12-slim`) | That image | Debian or Ubuntu based |
| `--python-uv [--python 3.12]` | `python:<version>-slim` (default `3.11`) | Dependencies from `uv.lock` baked in |
| `--rust-cargo [--rust 1.87]` | `rust:<version>-slim` (default `rust:slim`) | Dependencies fetched, best-effort build |
| `--node-npm` | `debian:trixie-slim` | npm dependencies and Chromium baked in |
| `--dockerfile PATH [--docker-context DIR]` | Your Dockerfile's final stage | Sandbox layers added on top |

The default and generated flows build from a fresh private context outside the
checkout, holding the generated Dockerfile, entrypoint, firewall helper and CA
files. `--python-uv` and `--rust-cargo` stage the project source they use for
offline setup; `--node-npm` stages its root and workspace manifests and
lockfiles. Staging applies the project's ignore rules (Podman prefers
`.containerignore`); without an ignore file, virtualenvs, `node_modules` and
tool caches are left out. Stale root `.project-sandbox` assets and symlinks
that leave the project are never staged.

The flows set up the environment so the agent works offline: uv's cache,
environment (`/opt/venv`) and interpreters live in the image; Cargo
dependencies are fetched; npm dependencies and browsers are installed. With
`--branch`, they build from the session's worktree or workspace.

### Python with uv

`--python-uv` installs the project's locked dependencies in two layers
(dependencies only, then the project) and sets `UV_CACHE_DIR`,
`UV_PROJECT_ENVIRONMENT=/opt/venv` and `UV_PYTHON_INSTALL_DIR`, so `uv sync` and
`uv run` work without PyPI. A custom `--dockerfile` must set
`UV_PROJECT_ENVIRONMENT` itself: otherwise sandbox and host uv keep replacing
the shared `.venv` in the mounted project (symptom: "Ignoring existing virtual
environment linked to non-existent Python interpreter"). Generated Codex configs
pass the uv variables through to tool shells.

### Rust with Cargo

`--rust-cargo` copies workspace member manifests before sources to keep the
dependency cache. When `Cargo.lock` exists, the build fetches dependencies into
`CARGO_HOME` and runs a best-effort `cargo build` into a container-local
`CARGO_TARGET_DIR` outside `/workspace`, so offline builds reuse compiled
dependencies. Member paths are used literally (spaces, quotes and other
shell characters are safe); paths that escape the project, absolute paths,
control characters and backslashes are rejected.

### Node.js with npm

`--node-npm` needs `package.json` and a committed `package-lock.json` or
`npm-shrinkwrap.json` (npm only; workspaces supported through the lockfile;
pnpm, yarn and bun are not).

- `npm ci` runs at build time from the manifests and lockfile only, into
  `/opt/node-project/node_modules`; a root lifecycle script that needs sources
  fails the build. `.npmrc` is not copied, so private registries and options
  such as `legacy-peer-deps` need a custom Dockerfile.
- Debian Chromium and fonts are always installed; when the lockfile has
  Playwright, its matching Chromium goes to `/opt/ms-playwright`. `CHROME_BIN`,
  `PUPPETEER_EXECUTABLE_PATH` and `PLAYWRIGHT_BROWSERS_PATH` are set. Node.js is
  the sandbox's pinned version.
- At runtime `/workspace/node_modules` is a tmpfs filled from the image: host
  binaries are hidden, writes never reach the host, and every session starts
  fresh. It counts against `--memory` (default `8g`), as does `/dev/shm`.
- Chromium needs `--no-sandbox` in the container (Playwright's default).

See [Headless browser testing](headless-browser-testing.md) for a Playwright
setup and [Network access](networking.md#tests-that-need-external-hosts) for
tests that need external hosts.

### Your own Dockerfile

With `--dockerfile`, project-sandbox adds a dependency stage (apt tooling,
Node.js, jj, OpenSpec, agents) that your final stage inherits, then appends the
sandbox user, firewall and entrypoint. The build context is the project root
unless `--docker-context` says otherwise. The generated Dockerfile, entrypoint,
firewall helper and build assets are written to the project's
`.project-sandbox/` directory, so the context must contain it and its ignore
rules must let the builder read them.

- Put prerequisites such as mirrors or CA files in a stage named `prefix` that
  the final stage inherits from; the dependency stage is inserted right after
  it. Use stage names, not numeric `--from=<N>`, for stages after `prefix`.
- Your instructions run as root, before the `agent` user exists. Your own user
  setup is removed with a warning (a `RUN` mixing it with other work is
  rejected); the sandbox creates `agent` with your host UID/GID on Linux Docker
  and Podman, 1000 elsewhere.
- Only the default `\` line continuation is supported, and the final stage must
  be Debian or Ubuntu based.
- The Dockerfile's hash is recorded after each build, and a later change prints
  a warning ([tamper detection](runtime.md#project-dockerfile-tamper-detection)).

For build-time proxies and CAs, see [Proxies for image builds](networking.md#proxies-for-image-builds).

### Image builds

Builds are skipped when the generated inputs and image are unchanged
(`Reusing cached image (inputs unchanged)`); flavor and project-context builds
always invoke the builder and rely on its layer cache.

- `--force-build` rebuilds even when the cache is valid.
- `--no-build` requires an existing image whose build label matches the
  requested generated assets, base image reference, installed agents, build
  UID/GID and CA contents; rebuild once when upgrading from older images. The
  label is an unauthenticated compatibility check, not an integrity or
  provenance guarantee: rebuild yourself when the user Dockerfile, project
  build inputs or the image behind a mutable base tag change. The firewall
  policy is a per-session input, so firewall rules, destination ports and
  `--ollama-model` can change with `--no-build`; a proxy change that needs a
  different baked CA needs a rebuild.
- `--build-only` builds without starting a session. Add `--pi-ollama` to prepare
  a later Pi + Ollama session; Ollama isn't contacted until that session starts.
- `--image-tag TAG` overrides the generated per-project tag
  ([Image tags](runtime.md#image-tags-and-openspec)).
- `--no-verify-dockerfile` skips the `--dockerfile` tamper prompt after an
  intentional edit; a real build still updates the stored baseline.

See [Concurrent sessions](runtime.md#concurrent-sessions) for locking and image
pinning.

## Agents and credentials

Named agents get only their own forwarded credentials, staged privately per
session. `--agent bash` gets every detected credential except Copilot and
Antigravity logins.
Before staging, the host refreshes Claude and Codex tokens with their own CLIs
(`--no-token-refresh` skips this), and the launch prints how long the staged
token stays valid. See [Security](security.md#credential-isolation).

- `--model MODEL` and `--effort {low,medium,high,xhigh,max}` become each agent's
  own flags (Claude `--effort`, Codex `model_reasoning_effort`, OpenCode
  `--variant`, Pi `--thinking`, Copilot and Antigravity `--effort`). Bash
  ignores both options.
- `--fast` enables fast mode for Claude and Codex (billed at a higher rate);
  rejected for other agents.
- `--no-forward-credentials` starts unauthenticated. With it,
  `--api-key-env NAME` and `--api-key-env-file FILE` inject specific keys as
  environment variables (redacted in dry-run; visible in runtime metadata).
- `--agent-proxy URL` routes model traffic through a gateway; see
  [Agent proxy](agent-proxy.md).
- Pi: `--pi-tools read,grep,find,ls` limits its tools; `--pi-ollama` uses a
  host Ollama server on `127.0.0.1:11434` (forwarding per runtime is described
  in [runtime](runtime.md#end-to-end-flow); Apple needs the
  [alias](apple-container-dns.md)); `--ollama-model` (repeatable) replaces the
  default model list.
- In firewall mode Claude, Codex, Copilot and Antigravity reach their own
  providers. OpenCode, Pi and Bash reach none unless you add `--allow-anthropic`,
  `--allow-openai`, `--allow-github` or `--extra-domain` (see
  [Security](security.md)).

### Google Antigravity CLI

`--agent agy` (alias `antigravity`) installs the pinned Linux CLI in the
sandbox, even if you have never installed it on the host.

```bash
# Use your existing Antigravity login or a Gemini API key stored in pass.
project-sandbox --agent agy /path/to/repo python:3.12-slim

# Always use a Gemini API key from pass, even when logged in with OAuth.
project-sandbox --agent agy --agy-api-key-pass gemini-api-key /path/to/repo python:3.12-slim

# Run a single prompt with a Gemini API key already exported on the host.
project-sandbox --agent agy --no-forward-credentials --api-key-env GEMINI_API_KEY \
  --prompt-text "Summarize the test suite" /path/to/repo python:3.12-slim
```

For repeat runs with a Google account, run `agy login` on the host first.
The launcher looks for the active login in macOS Keychain, Linux Secret Service
(via `secret-tool`), or Antigravity's file storage. If there's no active login,
it tries `pass show gemini-api-key` on the host. Store the key on the first
line with `pass insert gemini-api-key`. Both interactive and headless runs
select the Gemini provider when using a key.

Pass `--agy-api-key-pass ENTRY` (for example `--agy-api-key-pass gemini-api-key`)
to skip host OAuth lookups and read the key from that `pass` entry instead. It
fails if the entry cannot be read and cannot be combined with
`--no-forward-credentials`.

`--no-forward-credentials` skips both host login and `pass` lookups. Use it
to sign in interactively for one session or to supply a key explicitly with
`--api-key-env GEMINI_API_KEY` or `--api-key-env-file FILE`. With default
forwarding and no credentials, interactive runs offer sign-in and headless
runs stop before creating a worktree. See Google's [sign-in guide](https://antigravity.google/docs/install/?tab=cli).

Use `--model` and `--effort` for either mode. Run `agy models` on the host to
check the models available to your account. Sandbox runs seed
`~/.gemini/antigravity-cli/settings.json` with `/workspace` trusted, terminal
colors, and auto-approval (`toolPermission: "always-proceed"`,
`agentMode: "accept-edits"`, `artifactReviewPolicy: "always-proceed"`,
`allowNonWorkspaceAccess: true`, `enableTerminalSandbox: false`), and mark
onboarding complete in `~/.gemini/antigravity-cli/cache/onboarding.json` so
`agy` skips the startup color-scheme prompt. **Headless
runs also pass `--dangerously-skip-permissions`**, automatically approving tool
calls, file changes, and shell commands. See [credential and network access](security.md#google-antigravity-cli)
before running unattended or using a shared egress sidecar.

### GitHub Copilot

`--agent copilot` runs the pinned GitHub Copilot CLI on your Copilot
subscription (no `--agent-proxy`, no `--fast`).

- **Host.** `--copilot-host` is `github.com` (default; personal, Business and
  Enterprise on GitHub.com) or `<tenant>.ghe.com` (data residency). GitHub
  Enterprise Server is rejected.
- **Token**, resolved on the host at every launch: `pass show
  copilot-github-token` (or `copilot-github-token/<host>`;
  `--copilot-token-pass ENTRY` to rename), then `gh auth token --hostname
  <host>` with a warning, because that token usually has broad `repo` scope.
  Recommended: a fine-grained token with only the **Copilot Requests**
  permission, stored with `pass insert copilot-github-token`. Classic `ghp_`
  tokens are rejected.
- **In the sandbox** the token is a read-only file exported as
  `COPILOT_GITHUB_TOKEN` to the Copilot process only. Copilot runs with
  `--allow-all --no-auto-update --disable-builtin-mcps`; the folder-trust
  prompt is pre-answered. `--agent copilot` opens GitHub network access in
  firewall mode; with `--egress sidecar` it needs the Copilot profile.

### Repository config changes

Full-access sessions protect Git hooks and repository config. Where the runtime
supports in-session config locking, Git and jj config updates can fail while
the session is active. At teardown, replaced configs are quarantined beside
the original path. See [repository config protection](security.md#repository-config-protection).

In every VCS mode, the launcher reports edits to watched agent and IDE config
in the session checkout. The optional JSON summary has a `config_changes`
list. Each entry has a `tree` (`workspace`, `git`, or `jj`), a relative
`path`, and a `kind`. Restored entries may also have a `quarantine` path
and `exec_keys` found in the saved Git config.

## Headless sessions

```bash
project-sandbox --agent claude --prompt /path/to/prompt.txt /path/to/repo python:3.12-slim
project-sandbox --agent codex --prompt-text "Fix the failing test" /path/to/repo python:3.12-slim
```

A prompt makes the session unsupervised: no TTY, agents run without permission
prompts (Claude `--dangerously-skip-permissions`, Codex `approval_policy =
"never"`, Pi `--approve`), and output goes to a log. Bash history persists
only in interactive sessions.

Claude transcripts and project memory stay in the session by default.
Existing saved history stays on the host. Pass `--persist-agent-history`
in an interactive or headless session to mount that history read-write
and retain new transcripts and memory for future opted-in sessions.
`--dry-run` shows the selected history mode.

- A prompt starting with `-` (such as `--help` or a Markdown list) is staged
  with one leading space so the agent CLI doesn't read it as an option. On the
  command line, attach it with `=` (`--prompt-text=--help`).
- `--log FILE` overrides the default
  `.project-sandbox/sessions/<agent>-main-<timestamp>.log`. Claude, Codex, Pi,
  OpenCode, Copilot and Antigravity keep the raw JSON log and write a Markdown transcript
  beside it.
- `--json-summary PATH` (or `-` for stdout) writes one JSON object after
  capture and cleanup, also for accepted runs that failed during preparation
  (see [Session records and control](#session-records-and-control)).
  `--caller-id ID` adds your own correlation ID to the record and summary.
- `--timeout SECONDS` stops the session and returns `124`. A session that ends
  on HTTP 429 returns `75`. The agent's exit code is passed through otherwise;
  Pi and Copilot runs that exit `0` with an errored final turn report `1`.
- `--verbose` streams build output, the firewall banner and raw output, and
  prints the resolved agent configuration.

A prompt injection in the workspace can still steer an unsupervised agent; keep
prompts narrow and review the diff.

## Session records and control

A direct session gets a generated ID after input validation, before workspace,
credentials, and image preparation. The launcher reports the ID and, for
container runs, a derived container name. Dry runs, image-only builds, and
asset generation create no session record.

Private session records are stored in
`$XDG_STATE_HOME/project-sandbox/sessions/` (default
`~/.local/state/project-sandbox/sessions/`). List records to discover sessions,
then poll a single ID with `show`.

```bash
project-sandbox sessions list --json
project-sandbox sessions show SESSION_ID --json
project-sandbox sessions stop SESSION_ID
```

`list --json` returns an array. `show --json` reads the exact registry entry and
prints one object on success (exit 0). A missing, unsafe, unreadable, or invalid
entry returns exit 1. An invalid ID argument returns exit 2. Errors go to
stderr and leave stdout empty. Both reads leave the registry unchanged.

### Session records and summaries

The registry and file summaries use atomic replacement. Readers can open them
while the launcher writes. A replacement failure leaves the previous file
intact and reports the affected destination on launcher stderr. A summary
and a registry snapshot are each published independently. At a reused summary
path, match `session_id` before treating the file as the current result.

New records and summaries have `schema_version: 2`. Unversioned records remain
readable. Clients can ignore unknown fields and should allow missing optional
fields in legacy records. Times use ISO 8601 UTC. Registry `started_at` records
acceptance, `updated_at` the snapshot time, and `ended_at` the terminal
transition. Summary `started_at` records the runtime command's start and is
null if the launch never started. Summary `ended_at` records result
generation after cleanup.

| Registry phase | Meaning |
| --- | --- |
| `preparing` | Runtime, image, workspace, or credentials are being prepared. |
| `executing` | The launcher started the runtime command. |
| `stopping` | A stop request, timeout, or interruption is being handled. |
| `finalizing` | The launcher is attempting capture, resource cleanup, and result publication. |
| `finished` | The launcher finished the applicable attempts and recorded their results. |

| Fields | Meaning |
| --- | --- |
| `session_id`, `caller_id` | Generated ID and optional caller-supplied correlation. `--caller-id ID` accepts 1–256 UTF-8 bytes without control characters. It is echoed exactly in the record and summary. Duplicate IDs are allowed for caller correlation. |
| `project_path`, `workspace_path`, `bookmark`, `agent` | Canonical project, actual workspace (nullable until known), selected Git branch or jj bookmark (nullable), and agent. The workspace path is retained after teardown. |
| `runtime`, `runtime_context`, `container_name`, `runtime_endpoint`, `runtime_launch_attempted` | Runtime and optional recorded context, reserved container name, available local Docker socket identity, and whether a runtime launch could have taken place. A reserved name can precede container creation. |
| `pid`, `process_identity`, `launcher_state` | Host launcher PID, opaque start and boot tokens where available, and the reader's `verified`, `gone`, or `unknown` finding. Linux uses procfs start ticks and the boot ID. macOS uses the process start timeval from libproc and the boot session UUID. A live PID alone gives a legacy record an `unknown` finding. |
| `status`, `outcome`, `failure_stage`, `rate_limited` | Active sessions retain `running`. Terminal status is `completed`, `rate_limited`, or `interrupted`. Outcomes are independently `success`, `failure`, `timeout`, `interrupted`, `rate_limited`, or `unknown`. Before a result is known the outcome is null. Preparation and launch failures use `failure_stage`. |
| `exit_code`, `launcher_exit_code`, `agent_exit_code` | Effective CLI result, launcher process exit status as observed by a shell, and raw agent result when it can be attributed to the agent. Unavailable values are null. Rate limiting can produce effective exit 75 even when the raw agent result differs. A real timeout has exit 124 and outcome `timeout`. An ordinary command that exits 124 has outcome `failure`. |
| `capture` | `status` is `not_applicable`, `captured`, `failed`, or `unknown`. Nullable `git_commit_id`, `jj_commit_id`, and `jj_change_id` identify the verified workspace tip when available. A clean workspace can verify the existing tip. In summaries, the separate legacy `jj_change_id` field still resolves the selected bookmark. |
| `finalization_status`, `cleanup_errors` | Finalization is `completed`, `failed`, or `unknown` after its attempts. The error array names failed cleanup operations. Execution and effective exit values are retained if capture or cleanup fails. |
| `summary_publication` | `published`, `failed`, or `not_configured` in a finished registry record. It is null initially. A file or stdout summary includes the execution and finalization results. |
| `artifacts` | Absolute `agent_log`, `transcript`, and file `summary` paths when configured and available. `summary_destination` is `file`, `stdout`, or null. |
| `agent_proxy_session_header` | Present and true when the agent gateway session correlation header is configured. |

Discovery reports a running record as `orphaned` when the launcher is
demonstrably gone, including PID reuse. The record's last phase and execution
evidence remain available. Runtime termination and workspace capture require
their own evidence. A launcher crash can leave a container or workspace and
can occur after a summary is published but before the terminal registry update.

### Native output and retention

For headless commands, tail the absolute path in `artifacts.agent_log`.
`--log FILE` selects an explicit destination. By default, logs go under
`.project-sandbox/sessions/` with the agent, branch, and timestamp in the name.
Bash writes plain output. Claude, Codex, Pi, OpenCode, Copilot and Antigravity produce
JSON event lines mixed with any plain startup output. The launcher flushes each
received line. Agents and runtime clients may buffer output before delivery,
so readers should tolerate delayed file creation and incomplete trailing
lines. A reused explicit path can temporarily hold an earlier session's log.

Structured headless logs can have a readable Markdown sidecar. The launcher
advertises its planned path and clears it if no transcript is produced. A
log ending in `.md` gets a separate `.transcript.md` sidecar. Live Markdown on
the terminal is available as events arrive. The file transcript is written
during finalization. Interactive sessions have no native headless log or
transcript.

Logs, sidecars, and summaries persist until removed by the caller, including
user-selected output paths. Registry maintenance can delete an individual
record without deleting any of those files. Private stop control snapshots
and receipts live under the host lock directory in `session-stop/` and may
be removed for a retired session after its runtime and launcher are resolved.

### Graceful shutdown

`sessions stop SESSION_ID` waits briefly for evidence of termination. Exit 0
confirms that the verified runtime resource stopped or that the launcher
finished without attempting a runtime launch. Exit 3 means shutdown is still
in progress. Exit 1 means the target or its termination could not be resolved,
or the record could not be opened. Exit 2 indicates invalid arguments.
Repeat the same command to check progress. Inspect the session record separately
for execution and capture results.

During preparation, Linux and macOS launchers with verified identity handle
a session-specific request at their next checkpoint. Running and orphaned
Docker Engine, Docker Desktop, and Colima containers can be reconciled through
a recorded local Unix socket. The launcher labels the container and uses
Docker's init process to forward TERM. The stop command verifies container
ownership and the runtime's exact execution handle before sending TERM.
Partial work uses the normal interrupted-session capture and retention
rules. A workload that does not exit after TERM may remain in progress.

Apple container, Podman, chroot, and Docker connections without a verified
local Unix socket currently support cooperative cancellation during
preparation only. Running or orphaned sessions on those backends report
unresolved state when termination cannot be confirmed. Legacy records lack
native stop control state. Direct SIGTERM and the existing `--timeout`
behavior are still available to callers managing their own launcher process.

## Branch sessions

`--branch NAME` runs the agent in a Git worktree (or a jj workspace when the
project has `.jj/`) on `NAME`, instead of your working tree:

```bash
project-sandbox --branch feature/login --agent claude --prompt /path/to/prompt.txt /path/to/repo python:3.12-slim
```

At the end, uncommitted changes are committed onto the branch (Git), or the
working copy is snapshotted and the bookmark moved to it (jj). Nothing is merged
or pushed; integrate the branch yourself. The worktree is then removed unless
the session failed or `--keep-workspace` was given, in which case a later run
for the same branch reuses it.

- `--branch-start-at REV` sets the start of a **new** branch (default `HEAD` /
  `@`); it is an error for an existing branch.
- `--worktree-dir DIR` changes the default `<repo>-worktrees/` (Git) or
  `<repo>-workspaces/` (jj); names with `/` become `<name with ->-<6 hex>`.
  The JSON summary's `workspace_path` gives the exact path.
- Concurrent sessions need distinct branches; the same branch is refused while
  in use. jj workspaces are always non-colocated, so the agent uses `jj` there.
- `--vcs-access read-only|hidden` protects the repository metadata from the
  session; see [VCS access](vcs-access.md).
