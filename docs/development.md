# Development guide

- [Local Setup](#local-setup)
- [Image build cache](#image-build-cache)
- [Tests](#tests)
- [Agent proxy model limits](#agent-proxy-model-limits)
- [Releasing](#releasing)
- [Proxy endpoint verification](#proxy-endpoint-verification)
- [Squid build-network verification](#squid-build-network-verification)
- [Egress sidecar verification](#egress-sidecar-verification)
- [Colima verification](#colima-verification)
- [Shared local-service forwarder verification](#shared-local-service-forwarder-verification)

## Local Setup

Use uv for the local environment:

```bash
uv sync
uv run project-sandbox --help
uv run python -m compileall src tests
uv run pytest -q
./scripts/check-ruff.sh
uv run ty check
```

`uv sync` installs dependencies from `pyproject.toml` / `uv.lock`. The compile
command catches syntax errors. `pytest -q` runs the unit tests without probing
Docker/Podman or launching containers. The Git and jj container integration
classes require an explicit opt-in (and may download their test images):

```bash
PROJECT_SANDBOX_CONTAINER_TESTS=1 uv run pytest -q tests/test_worktree.py tests/test_jj_workspace.py
```

`scripts/run_all_supported_e2e_tests.sh` sets this opt-in for its unit-test run.

The repository TUI's `:test` command runs pytest in parallel with
`-n auto --dist loadfile`. Keep tests from each file on the same worker because
the relay session tests share a fixed host port.

`scripts/check-ruff.sh` verifies that Python files have Ruff formatting applied
and contain no Ruff lint violations, and `uv run ty check` runs static type
checks. For behavior previews, use `uv run project-sandbox --dry-run ...`;
dry-run must not write files or start containers.

## Image build cache

`build_cache.py` fingerprints the generated build inputs and records the
fingerprint plus image tag in `.project-sandbox/.build-state.json`. `cli.py`
skips the build when the fingerprint matches and `container_cli.image_exists()`
confirms the image is present. Flavor and project-context builds rely on the
builder's layer cache. `flavor_context.py` stages flavor inputs in a private
context and scopes the project's ordered ignore patterns to the staged project
subdirectory. A mismatch or inconclusive cache check falls through to a normal
build.

## Tests

Tests cover CLI surface, runtime selection, dry-run non-mutation, renderer
output, container `argv` construction,
gitignore helpers, image-build caching, and Python-native unsupervised-session
timeout handling.

A self-contained end-to-end smoke test creates a throwaway hello-world project,
runs the tool against it, and validates every generated artefact:

```bash
./scripts/e2e-test.sh                  # portable asset generation
./scripts/e2e-test.sh --with-container # also exercises direct CLI container runs
```

The test prints the temp project path on success so the generated files can be
inspected.

Branch workflow end-to-end tests exercise real headless bash-agent runs against
throwaway git and jj repositories. They verify the finish actions that integrate
or leave agent work after the session:

```bash
./scripts/e2e-env-injection.sh
./scripts/e2e-git-workflow.sh
./scripts/e2e-jj-workflow.sh
```

All three scripts default to `--runtime auto` (Apple `container` on macOS,
otherwise Docker, then Podman) and accept
`--runtime chroot|auto|apple-container|docker|podman`, `--base-image IMAGE`,
`--no-build`, and `--keep`.

The host lock end-to-end test runs real bash-agent sessions with a private
`XDG_STATE_HOME`, so it never touches your real state directory, and checks
that [host locks](security.md#host-locks) are stored and enforced as
documented. It checks that:

- locks are created `0700`/`0600` under the state root;
- a launch waits while another process holds the project's build lock;
- a second session on a leased `--branch` is refused;
- a sandbox can neither `--mount` nor see the locks directory;
- a group-accessible or symlinked locks directory is refused;
- no lock file appears in the system temp dir.

```bash
./scripts/e2e-host-locks.sh
./scripts/run-e2e-tests.sh --only host-locks --runtime docker
```

It accepts the same options as the workflow scripts, plus `--wait SECONDS`
(default 8): how long a launch must stay blocked behind a held lock to count
as waiting.

The `vcs-access` suite runs three real `--agent bash` sessions in one throwaway
colocated Git/jj workspace. Full access creates a commit verified on the host;
read-only access saves commit titles to a persistent source file while Git
add/commit and direct metadata writes must fail; hidden access checks that every
original metadata file is absent and both metadata mount points are empty.
Host checks also verify that restricted sessions leave the metadata unchanged.
These are working-copy sessions, so host branch finalization cannot create the
commit on the agent's behalf. No AI credentials or host jj installation are needed.

```bash
./scripts/run-e2e-tests.sh --only vcs-access --runtime docker
uv run python scripts/e2e-vcs-access.py --runtime apple-container --keep
```

It runs by default for container runtimes when builds are enabled, and in Docker
CI. It accepts `--base-image`, retains logs/workdirs on failure (or `--keep`),
and skips chroot and aggregate `--no-build` runs.

The `config-protection` suite checks repository config protection in
full-access sessions. On macOS it first sets `chflags uchg` on a throwaway
`.git/config` and runs raw runtime containers that try to change it, with and
without the `.git` self-bind; the self-bound case must block every operation.
A live `--agent bash` session must fail to write `.git/hooks`, `.git/info` or
rename `.git`, `.jj` and `.jj/repo` away, an existing pre-commit hook must
still run, and `.git/config` edits must fail where the platform locks the file
(or be restored afterwards where it does not). In a `jj git init --no-colocate`
repository (skipped without `jj` on the host), the same checks run against the
internal Git backend `.jj/repo/store/git`, which must also not be renamed away.
Finally it SIGKILLs the launcher
during a session and checks that `doctor`, and in a second run the next launch,
clears the immutable flag and restores the config.

```bash
./scripts/run-e2e-tests.sh --only config-protection --runtime docker
./scripts/run-e2e-tests.sh --only config-protection --runtime apple-container --with-colima
uv run python scripts/e2e-config-protection.py --runtime colima --keep
```

It runs by default for container runtimes when builds are enabled; with
`--with-colima` and a running profile it runs again against Colima as
`config-protection-colima`. `--parts probe,live,noncolocated,killed` selects a
subset.

The `sessions` suite (`scripts/e2e-sessions.py`) checks session lifecycle and
graceful stop with deterministic `--agent bash` sessions, no credentials and no
firewall. It uses an isolated `XDG_STATE_HOME`, so the registry holds only its
own sessions.

- `timeout`: `--timeout` ends a sleeping session with exit 124, outcome
  `timeout` and status `completed`; the container is gone.
- `sigterm`: SIGTERM to the launcher of a `--branch` session gives exit 143 and
  status `interrupted`, and the work written before the signal is committed to
  the branch at `capture.git_commit_id`.
- `stop`: `project-sandbox sessions stop` on a running session. Where the record
  holds a local Docker socket (Docker Engine, Docker Desktop, Colima) it must
  confirm termination and the launcher exits 143. On Apple `container` and
  Podman it must report termination unresolved (exit 1) and leave the session
  running.
- `killed`: after SIGKILL to the launcher, `sessions show` reports `orphaned`
  with `launcher_state` `gone`; `sessions stop` then stops the container where a
  Docker socket is recorded and reports unresolved elsewhere.

```bash
./scripts/run-e2e-tests.sh --only sessions --runtime docker
uv run python scripts/e2e-sessions.py --runtime podman --parts stop,killed --keep
```

It runs by default for container runtimes when builds are enabled, and again
against Colima as `sessions-colima` with `--with-colima`. `results.json` in the
work directory records whether each runtime confirmed termination.

The `firewall` suite also runs by default on container runtimes with builds and
in Docker CI. Two fresh `--agent bash` containers reuse the same image with the
firewall enabled. Each checks that initialization created the root-owned guard,
removed the sudoers entry, and left the script root-only. Both `sudo -n -l` for
the script and an actual `sudo -n` execution must fail. A rejection from the
script's reinitialization guard does **not** count as revoked sudo permission.
No AI credentials are needed; failures retain the workdir and sudo diagnostics.

```bash
./scripts/run-e2e-tests.sh --only firewall --runtime docker
uv run python scripts/e2e-firewall.py --runtime apple-container --keep
```

A separate suite covers `--python-uv`, checking inside the sandbox that the
agent user can actually run `uv` against the baked `/opt/venv`. It builds one
project with `python-preference = "only-managed"`, so uv downloads
its own interpreter during the build even if a suitable system Python is
installed. That interpreter must stay outside root's home or the agent cannot
read it. It synthesises its own Dockerfile, so
it needs a real container runtime and takes no `--base-image` / `--no-build`:

```bash
./scripts/e2e-python-uv.sh --runtime apple-container
```

Run `./scripts/run-e2e-tests.sh` to execute the complete E2E matrix available
on the host. This also includes Dockerfile-tamper checks, container timeout
teardown when a real runtime is selected, and availability-gated Ollama checks. Pass `--with-agent-proxy` only when you intend
to run the gateway-only network/credential isolation audit followed by two
billable Pi/OpenCode LLM requests and the `pi-agent-proxy-models` suite, which
makes three more (one headless Pi reply each from `gpt-6-luna`,
`claude-haiku-5-5`, and `gemini-4-hydrogen`).

To cover every runtime this host supports in one go, run
`./scripts/run_all_supported_e2e_tests.sh`. It detects runtimes with
`project-sandbox doctor --json` (Apple `container`, Docker, rootless Podman,
chroot) and calls `run-e2e-tests.sh` once per runtime. On container runtimes it
enables `proxy-endpoints`, `egress-sidecar`, the `security` verification
suite, and `build-proxy` when an `../internet-proxy-locally` checkout exists. The agent-proxy
suites run whenever `../agentgateway-locally` exists, and
`internet-proxy-isolation` whenever both checkouts exist. The agent-proxy
suites need the gateway listening on `127.0.0.1:4000` and fail otherwise. The
isolation audit starts a stopped Internet proxy (`127.0.0.1:18080`) itself and
stops it afterwards, but it also needs the gateway up. It stops and restarts
both services; pass `--no-internet-proxy-isolation` to leave them alone.
The security suite automatically uses another selected container runtime for
cross-runtime policy checks. It is omitted for chroot and `--no-build`. Known
hardening gaps (XFAIL) and skipped prerequisites (SKIP) are listed in its log
but do not fail it; `--strict-security-coverage` makes them fail, as detailed
in [Security verification](security-verification.md).
Two options are on by default here:

- **`--incremental`:** suites that already passed on the current source and
  configuration are skipped (see below). Pass `--no-incremental` for a full
  run.
- **`--replace-existing`:** the `egress-sidecar`, `copilot-egress`, `colima` and
  `security` suites replace an existing global egress sidecar instead of refusing to
  start, so running sidecar-mode sandboxes lose egress. Pass
  `--no-replace-existing` to keep the refusal.

Missing checkouts (suites skipped) and stopped services (suites still run) are
reported as notes before and after the run. The billable
Copilot suites (`copilot`, `copilot-egress`) run by default and need a Copilot
token; pass `--no-copilot` to skip them. When `colima` is on `PATH` and the
profile (`project-sandbox`, or `--colima-profile NAME`) exists, the `colima`
suite runs once, with the first selected container runtime. A stopped profile
is started with `colima start --profile NAME --activate=false --ssh-config=false`
before the plan and stopped again afterwards, so the active Docker context is
not switched to Colima. A profile that was already running is left running. A
missing profile is never created; the notes print the `project-sandbox colima
init` command instead. `--no-colima` and `--no-build` leave Colima alone.

A preflight runs before the test plan:

- **Docker context.** The active Docker context, its endpoint, and any
  `DOCKER_HOST`/`DOCKER_CONTEXT` are printed. The `docker` runtime uses that
  context. When it is a Colima engine (`colima`, `colima-*`, or an endpoint
  under `~/.colima`), a detected `docker` runtime is skipped with a note and the
  other runtimes still run. The run is refused (exit 64), before the static
  checks, when `docker` is named by `--runtimes` or `--security-peer-runtime`,
  or is the only runtime. To test Docker, switch to a context that is not
  Colima's (`docker context ls` lists them). If starting the profile changes the context,
  the run stops and prints the `docker context use` command that restores it.
- **Colima profile.** A profile whose Colima runtime is not `docker` is
  skipped. A running profile must pass `project-sandbox doctor --colima-profile
  NAME`: its `colima-NAME` context must point at that profile's Docker socket
  and its engine must answer. The VM must also resolve `registry-1.docker.io`
  within 45 seconds. Otherwise the `colima` suite is dropped and the outcome
  reports `FAIL colima-preflight`.

Starting a stopped profile gives up after 10 minutes
(`--colima-start-timeout SECONDS`). A start that this script began is stopped
again even when it fails, times out or is interrupted with Ctrl-C, so no
half-booted VM is left running.

#### Colima VM without DNS

Symptoms: `colima start` hangs at ``Waiting for the final requirement 1 of 1:
`boot scripts must have finished` `` for about half an hour. Or the VM comes up
and builds fail with `lookup registry-1.docker.io on 192.168.5.N:53: … i/o
timeout`. The preflight reports `FAIL colima (NAME) DNS` with the VM's
`nameserver` line.

Cause: when Colima first provisions a profile, it runs dnsmasq inside the VM.
It writes `/etc/dnsmasq.d/01-colima.conf` with `listen-address=<VM address>`,
`bind-interfaces`, `server=192.168.5.2`, and `address=` entries for
`host.docker.internal`, `host.lima.internal` and `colima.internal`. It then
writes `/etc/resolv.conf` (`# Generated by Colima`) as `nameserver <VM address>`.
The VM address is the DHCP address `eth0` had at that moment on Lima's
`user-v2` network (`192.168.5.0/24`). That network and its DHCP server are
shared by all Colima profiles and do not keep leases across restarts. Profiles
running or created earlier can push a new profile to a later address (for
example `.6`). After the shared network restarts, the profile can get another
address (for example `.1` or `.3`).

Neither file is rewritten on later starts. dnsmasq then fails to start
(`FAILED to start up`, because it cannot bind the old address), and the VM asks
an address nobody holds. Check with:

```bash
colima ssh --profile project-sandbox -- sh -c \
  'cat /etc/resolv.conf /etc/dnsmasq.d/01-colima.conf; ip -4 -br addr show eth0'
```

Lima's boot scripts need DNS (`apt-get` for `rsync`) before Colima can do
anything, so the start stalls.

Fix: point the VM at the resolver dnsmasq forwards to, Lima's gateway
`192.168.5.2`. Unlike the VM address, it is fixed (Colima's `gatewayAddress`),
it is not a loopback address (Docker still passes it to containers), and it also
resolves `host.lima.internal` and `host.docker.internal`. Only
`colima.internal`, which project-sandbox does not use, stops resolving. The
failed dnsmasq unit is then harmless. Restart the profile:

```bash
colima ssh --profile project-sandbox -- \
  sudo sh -c 'printf "nameserver 192.168.5.2\n" > /etc/resolv.conf'
colima stop --profile project-sandbox
colima start --profile project-sandbox --activate=false --ssh-config=false
```

`scripts/e2e-cleanup.py` sweeps the
detected container runtimes before the first and after the last run; a failed
cleanup fails the overall result. Before anything runs, the script prints a
test plan table (suite x runtime: RUN/SKIP/FAIL, with skip reasons) built from
`run-e2e-tests.sh --plan`, which decides every suite like a real run but
executes nothing. Afterwards it prints an outcome table (PASS/FAIL/SKIP per
suite and runtime, with failure log paths) and the per-runtime and cleanup exit
status. Use `--dry-run` to print only the plan and commands, and `-- OPTIONS` to
forward extra options such as `--ca-cert` to every run.

Before the first suite, the runner stops sandbox containers left running by an
earlier sandbox CLI that was killed (for example with SIGKILL) before it could
tear down. Only containers whose session record is `orphaned` (the recorded CLI
PID no longer exists) are stopped; sandboxes still in use are left alone.

Suites tag a fresh image per temporary project, and interrupted runs can leave
containers and forwarders behind. Sweep them afterwards with:

```bash
uv run python scripts/e2e-cleanup.py --dry-run   # list what would be removed
uv run python scripts/e2e-cleanup.py             # every runtime found on PATH
uv run python scripts/e2e-cleanup.py --runtime docker
```

It removes sandbox containers running an e2e image, the IPL Squid fixture
started by the build-proxy suite (recognised by its config mount in a
`project-sandbox-build-proxy.*` temp directory, so a real IPL proxy is never
touched), the Apple container fixture forwarder started by the proxy-endpoints
suite (recognised by its `project-sandbox-e2e-forwarder-` name and
`io.project-sandbox.e2e-fixture=forwarder` label), shared local-service
forwarders (`project_sandbox.egress_relay
--lease` processes with a `local-forward` state directory) that no session
leases any more, and images whose tags the suites generate. A forwarder that a
session still leases, and images of real projects, are left alone. It refuses
to run while an e2e script is active unless `--force` is given.

That sweep removes only what the suites create. Builds still fill the disk
with build caches and unused images, and the Apple container builder's cache
alone can grow past 100 GB. A full disk shows up as unrelated e2e failures
("No space left on device", jj lock errors). To reclaim the space:

```bash
scripts/container-system-cleanup.sh --dry-run   # show what would run
scripts/container-system-cleanup.sh             # asks before running
scripts/container-system-cleanup.sh --yes --runtimes docker,podman
```

For each runtime that is installed and answering, it runs
`container builder delete --force`, which drops the builder and its cache (the
next build starts cold), and `docker` / `podman system prune --all --force`.
Running containers and the images they use are kept. Volumes are pruned only
with `--volumes`. Do not run it during a build or an e2e run.

The Node/npm smoke script creates a small Vite app, resolves and locks
`@playwright/test`, Vite, and `lodash-es` on the host, and builds the sandbox.
Each of two sessions runs a production build, checks its output, and runs the
page-rendering/click test against both system Chromium and Playwright's bundled
Chromium with the firewall enabled. Importing `lodash-es` exercises dependency
pre-bundling; the script asserts that Vite emitted `.vite` cache metadata and
JavaScript inside the writable/executable `node_modules` tmpfs. It also checks
host-directory isolation and fresh dependencies/cache state in the second
session. The first session asserts the default 2 GiB `/dev/shm`; the second
asserts an explicit `--shm-size 1g` override. It uses a Bash agent without AI
credentials.
Requires host npm, uv, build-time Internet access, and a running image-based
runtime:

```bash
./scripts/e2e-node-npm.sh --runtime apple-container --keep
./scripts/e2e-node-npm.sh --runtime docker
./scripts/run-e2e-tests.sh --only node-npm --runtime docker --keep
```

Workdirs live under `.project-sandbox/e2e/`. Failures retain the workdir for
debugging; `--keep` also retains successful runs and Playwright screenshots.

By default every suite that is available on the host runs. To iterate on a
single one, pass `--only SUITE`; `--list` prints the accepted suite names:

```bash
./scripts/run-e2e-tests.sh --list
./scripts/run-e2e-tests.sh --only git-workflow
```

To resume a long run after fixing a failure, pass `--incremental` to
`run-e2e-tests.sh`; `run_all_supported_e2e_tests.sh` does this by default
(`--no-incremental` turns it off). Every suite that
passes is recorded in the gitignored `.e2e-state/` directory, keyed by the
checkout's current file contents and the run's configuration. Later
`--incremental` runs then report those suites as `PASS (cached)` instead of
running them again:

```bash
./scripts/run-e2e-tests.sh --incremental --runtime docker
```

- **Source:** the source is the jj working copy (or, without jj, the git
  working tree), uncommitted edits included. Any edit to a tracked file
  invalidates every earlier result. Describing or rebasing a jj change without
  changing its files does not.
- **Configuration:** the configuration is the runtime plus the options that
  change how a suite behaves, such as `--base-image`, `--no-build`, fixture
  hosts, `--ca-cert` paths and the proxy checkout paths. Options that only
  select suites (`--only`, `--with-*`, `--all-tests`), `--keep` and
  `--replace-existing` are not part
  of it, so `--only SUITE --incremental` reuses results from a full run.
- **What always runs:** failed and skipped suites always run again.
- **Not covered:** the contents of the external checkouts and the state of host
  services (gateway, Internet proxy, credentials) are not part of the key.
  Delete `.e2e-state/` to force a full run.
- **Overrides:** set `PROJECT_SANDBOX_E2E_STATE_DIR` to keep the state
  elsewhere.

`--all-tests` runs every suite, including all opt-in ones. It implies
`--with-agent-proxy`, `--with-internet-proxy`, `--with-proxy-endpoints`,
`--with-build-proxy`, `--with-copilot`, `--with-copilot-egress`, and
`--with-egress-sidecar`, and exits early (64) unless `--internet-proxy-dir` and
`--agentgateway-dir` are supplied (and `--no-build` is not). These suites are
billable and destructive:

```bash
./scripts/run-e2e-tests.sh --all-tests --runtime docker \
  --internet-proxy-dir DIR --agentgateway-dir DIR
```

Two suites cover [`--egress sidecar`](egress-sidecar.md):

- `egress-sidecar` (`scripts/e2e-egress-sidecar.py`, not billable): real
  sessions on the runtime's global sidecar, which the sandbox reaches at its
  published endpoint through local-service forwarding. Its checks:
  - `policy`: probes graded from inside the sandbox and from the sidecar log,
    direct egress and host ports that are not local services, the session-end
    denial count, and the endpoint answering on host loopback only.
  - `shared`: two concurrent sandboxes on one sidecar, reuse across launches,
    a live `allow add`, and `down`.
  - `parent`: chaining through an intercepting Squid fixture. On Apple
    `container` it also checks that the sidecar-owned relay survives the first
    session's hung-up process group.
  - `local`: a fake agent gateway that listens only on the host's `127.0.0.1`,
    reached through local-service forwarding rather than the sidecar.

  It needs network access and image builds, uses a temporary
  `XDG_CONFIG_HOME`/`XDG_STATE_HOME`, and refuses to start while a global
  sidecar exists (`--replace-existing` overrides that). `--port` changes the
  sidecar's published port (default 3129).
- `copilot-egress` (`scripts/e2e-copilot-egress.py`, billable): captures the
  Copilot CLI's hosts and paths through an intercepting fixture, verifies the
  Copilot-only profile, and checks that GitHub repository access stays blocked.
  Its `sidecar` phase then runs a Copilot session and the same block probes
  through the real global sidecar with `[egress.copilot] enabled = true`,
  graded on the sidecar's log. That phase uses a temporary
  `XDG_CONFIG_HOME`/`XDG_STATE_HOME` (linking your `containers` and `gh`
  config) and refuses to start while a global sidecar exists
  (`--replace-existing` overrides that). It writes a report to
  `--copilot-egress-report-dir`.

On Podman, leave `DOCKER_HOST` unset (or pointed at Docker) for the
`egress-sidecar` suite. The parent fixture runs on Docker, and with
`DOCKER_HOST` set to the Podman socket, `docker build` uses a buildx
`docker-container` builder that does not load the image, so `parent` fails
with a pull error.

The Internet isolation audit expects the proxy to deny `--blocked-url`, which
defaults to `https://example.com`; pass it only to check a different URL. It
sends a small Responses API request through the gateway before and after
stopping the Internet proxy (model `gpt-6-luna`, or `AGENT_PROXY_TEST_MODEL`),
bounded by `max_output_tokens`; a response cut off by that limit still passes.
If the Internet checks pass but all AI checks fail, read the `DIAGNOSTIC:`
lines in the log (HTTP status and bounded error body, gateway key redacted;
also in `result.json` under `gateway_diagnostics` with `--keep`). An API
rejection can fail this probe even when agent sessions work.

Naming an opt-in suite with `--only` is itself the opt-in, so `--only
proxy-endpoints`, `--only agent-proxy`, `--only agent-proxy-isolation`,
`--only pi-agent-proxy-models`, `--only
copilot`, `--only copilot-egress`, `--only egress-sidecar`, and `--only
internet-proxy-isolation` run without their corresponding `--with-*` flags
(the destructive Internet audit still requires its `--internet-proxy-dir` and
`--agentgateway-dir` arguments).
Availability gates still apply: a selected suite that needs a container
runtime, `jj`, or Ollama reports a skip when that dependency is missing.

Run the billable `agent-proxy` suite with a running gateway and its checkout
to verify session attribution for Pi and OpenCode. Each agent must return a
valid reply, and `uv run agw sessions <id>` must report request-log rows for
the ID from that sandbox's JSON summary.

```bash
./scripts/run-e2e-tests.sh --runtime docker --only agent-proxy \
  --agentgateway-dir ../agentgateway-locally
```

The default models use the Responses API. To check OpenCode's chat
completions route, select a Claude or Gemini model served by the gateway.

```bash
uv run python scripts/check-agent-proxy.py --runtime docker \
  --agentgateway-dir ../agentgateway-locally --opencode-model claude-haiku-5-5
```

The console output is one progress line per suite:

```
[1/12] smoke                      PASS (0s)
[4/12] jj-workflow                SKIP (jj not found on PATH)
[2/12] env-injection              FAIL (0s)  log: /tmp/project-sandbox-e2e-logs.BNS540/env-injection.log
```

Each suite's stdout and stderr go to `<suite>.log` in a per-run temp directory.
A failing suite's log is kept, its path is printed with the failure, and its
last 20 lines are echoed inline for immediate context. A passing suite's log is
deleted unless `--keep` is given, which retains every suite's log; when the run
leaves no logs behind, its temp directory is removed too.

Every run ends with a summary listing each suite it considered, in execution
order, as `PASS`, `FAIL`, or `SKIP` (with the skip reason), followed by a
`Ran N suite(s): ...` count. Skipped suites are not counted as run.

When a real container runtime is selected, the aggregate suite also runs a
non-destructive Internet-proxy smoke test. If no listener is available at
`http://127.0.0.1:18080`, it prints a `SKIP` note without creating a project,
building an image, or starting a container. When the listener is present, it
verifies that allowlisted HTTPS succeeds through the proxy and that
`curl --noproxy '*'` cannot bypass the sandbox firewall. If Agentgateway is
also listening on `http://127.0.0.1:4000/v1` and its key is available, the same
no-credential-forwarding sandbox also verifies authenticated Agent proxy access
and the absence of forwarded host credential files. Otherwise it prints a skip
note for that combined scenario. Run it directly with:

```bash
uv run python scripts/e2e-internet-proxy-smoke.py --runtime apple-container
```

For a TLS-inspecting proxy, repeat `--ca-cert` for the public proxy CA
certificate chain:

```bash
uv run python scripts/e2e-internet-proxy-smoke.py \
  --runtime docker --ca-cert /path/to/extra-roots.pem
```

The full Internet-routing acceptance test is deliberately opt-in because it
stops and restarts both external services and makes real Agentgateway requests:

```bash
./scripts/run-e2e-tests.sh --runtime docker --with-internet-proxy \
  --internet-proxy-dir ../internet-proxy-locally \
  --agentgateway-dir ../agentgateway-locally \
  --ca-cert /path/to/extra-roots.pem
```

Use a denied public-domain fixture configured by the proxy, not the placeholder
above. The script verifies the proxy-policy denial separately
from firewall failures; direct curl, unset-proxy, raw TCP, UDP, and DNS bypasses;
a real AI completion; cross-service routing; independent failure; fail-closed
proxy loss; and stable endpoint recovery through `uv run ipl restart`. The
Internet proxy control defaults to `uv run ipl {action}` and Agentgateway
control to `uv run agw {action}`. Both can be overridden on the standalone
script when an installation uses a different lifecycle command; by default we
assume the internetproxy-locally and agentgateway-locally examples.

### GitHub Copilot suite

The `copilot` suite (`scripts/e2e-copilot.py`) runs real GitHub Copilot CLI
sessions, so it is opt-in and **billable**: each check except the bash half of
`isolation` sends Copilot requests that count against the account's premium
request allowance. It runs only with `--with-copilot`, `--only copilot`, or
`--all-tests`; a default run skips it without any token lookup.

Prerequisites: a Copilot subscription, a real container runtime, and a token the
CLI can resolve, either a fine-grained PAT with only "Copilot Requests" in pass
(`pass insert copilot-github-token`, or `copilot-github-token/<tenant>.ghe.com`)
or a `gh auth login --hostname <host>`.

| Check | Account | Verifies |
|---|---|---|
| `headless-ok` | personal | a trivial prompt exits 0, the JSONL parses, the transcript renders |
| `headless-fail` | personal | an invalid `--model` gives a nonzero CLI exit; prints the raw exit and final record |
| `trusted-folder` | personal | no trust prompt/error in a `-p` run; `config.json` lists `/workspace` |
| `isolation` | personal | Copilot API reachable, `example.com` blocked, no built-in MCP tools; a bash session has no token mount or env |
| `tenant` | GHE.com tenant | tenant token resolution and a headless run through the pinned tenant hosts; `copilot-api.<tenant>` reachable |

```bash
# Personal account (tenant check reported as skipped)
./scripts/run-e2e-tests.sh --only copilot --runtime docker
uv run python scripts/e2e-copilot.py --runtime docker

# Also exercise a GHE.com data-residency tenant
./scripts/run-e2e-tests.sh --only copilot --runtime docker --copilot-host acme.ghe.com
uv run python scripts/e2e-copilot.py --runtime docker --copilot-host acme.ghe.com

# One check, keeping redacted captures
uv run python scripts/e2e-copilot.py --check headless-fail --capture-dir /tmp/copilot-captures
```

`--capture-dir DIR` writes `<check>.jsonl` (the session's JSON records) and
`<check>.exit.json` (exit code, record count, final record) per check, with the
token replaced by `[REDACTED]`; `--copilot-capture-dir` forwards it from the
runner. Copilot's JSONL schema and failed-run exit codes are undocumented, so
these captures are the source for `tests/fixtures` transcript fixtures and for
tightening the renderer in `transcript.py` and the exit reclassification in
`observability.copilot_json_stream_failure`. `--output-tail N` controls how many
redacted lines of CLI output a failing check prints (default 40).

Use the unified host-side entry point for full local verification:

```bash
./scripts/run_all_supported_e2e_tests.sh
./scripts/run_all_supported_e2e_tests.sh --runtimes docker
./scripts/run_all_supported_e2e_tests.sh --no-checks   # e2e suites only
```

After detecting runtimes it runs `uv sync --locked`, compile checks, and
`scripts/run-sandboxed-checks.sh` with `PROJECT_SANDBOX_CONTAINER_TESTS=1`, so
the real-container unit tests run too. They use the first detected container
runtime; set `PROJECT_SANDBOX_TEST_RUNTIME` to choose another. A failed check
stops the run before any runtime starts. It then runs the end-to-end suites on
every detected runtime, as described above. `--dry-run` prints the checks and
the plan without running them. Pass `--runtimes chroot` on Linux for a
host-only run without Docker or Podman.

Inside a sandbox, where no container runtime is available, run the checks that
must pass there:

```bash
./scripts/run-sandboxed-checks.sh                       # pytest -q
./scripts/run-sandboxed-checks.sh -n auto --dist loadfile
```

It runs Ruff formatting, Ruff lint, `ty check`, and pytest. Every check runs even
after a failure, a summary lists the results, and arguments go to pytest.

## Agent proxy model limits

With `--agent-proxy`, Pi and OpenCode get each model's context window, output
limit, and API (Responses or chat completions) from
`config_agents._PROXY_MODEL_LIMITS` and `_PROXY_CHAT_COMPLETIONS_FAMILY`. These
match gateway model IDs by family, and the limits follow Pi's built-in catalog.
When you bump the Pi pin (`_PI_NPM_VERSION_PIN`, for example through
`scripts/update-pins.py`) or add model families to the gateway, check the
table against the new Pi catalog. Then run the `pi-agent-proxy-models` suite to
confirm that each family still answers over the expected API.

## Updating pinned dependencies

```bash
uv run python scripts/update-pins.py                 # interactive; asks per update
uv run python scripts/update-pins.py --min-age-hours 48
```

It checks exact PyPI pins in `pyproject.toml` (regenerating `uv.lock`),
lockfile-only pins in `uv.lock`, the global npm tool pins in the Dockerfile
template, the Node.js, jj and Antigravity CLI releases with their per-architecture SHA-256
checksums, the `ghcr.io/astral-sh/uv` image tag and digest, and the egress
sidecar's Alpine digest and Squid release. Only stable releases older than the
safety window (24 hours by default; `0` disables it) are offered, and pins never
move backwards. Run the usual verification afterwards.

## Releasing

Before creating a release, run the comprehensive host test suite against every
supported real container runtime available to you:

```bash
./scripts/run_all_supported_e2e_tests.sh
```

It covers Apple `container` on macOS and Docker and Podman where they are
installed. The local agent gateway (`../agentgateway-locally`) and its key must
be configured and running: the agent-proxy suites then run the non-billable
gateway isolation audit followed by five billable Pi/OpenCode LLM requests.
Confirm that every applicable runtime passes before starting the
release workflow; record any unavailable runtime in the release notes or pull
request verification summary.

`scripts/make-release.sh` drives the full release workflow interactively:

1. Verifies the working copy is clean (jj-aware).
2. Runs Ruff, `ty check`, and pytest with `PROJECT_SANDBOX_CONTAINER_TESTS=1`
   to include the Git and jj sandbox container tests when their runtimes are
   available.
3. Prompts to confirm or bump the version in `pyproject.toml`. If changed, the
   script describes the jj change and opens a new empty change, or creates a Git
   commit, then exits so you can push the bump and re-run.
4. Creates a GitHub release and tag via the `gh` CLI (`gh` must be installed and
   authenticated).

5. Builds the wheel and source distribution with `uv build`.
6. Publishes to `test.pypi.org` after explicit confirmation and a hidden token prompt.
7. Publishes to `pypi.org` after explicit confirmation and a separate hidden token prompt.

Progress is tracked in `.release-status/` (git-ignored).  Re-running the script
after a failure resumes from the last incomplete step.  Delete `.release-status/`
to start a fresh release cycle.

## Proxy endpoint verification

An optional end-to-end suite creates temporary HTTP/HTTPS gateway, proxy, and
origin fixtures, then launches normal headless Bash sessions through the CLI.
It uses a dummy gateway key and makes no billable requests. Existing services
are left running. Enable it explicitly:

```bash
./scripts/run-e2e-tests.sh --only proxy-endpoints --runtime docker
# Add to the full matrix with --with-proxy-endpoints.
```

The fixtures need a non-loopback address that the sandbox treats as a remote
endpoint. With Docker Desktop or Podman on macOS the default is the runtime's
host-loopback alias address (`host.docker.internal` or
`host.containers.internal`, resolved in a throwaway container from the base
image): the proxy fixtures listen on `127.0.0.1` and the runtime forwards the
alias to it, so the host itself only carries loopback traffic. This avoids
security software that intercepts traffic to the Mac's own LAN address, where
a connection opens but no data arrives. The host cannot reach the alias
address, so these runs pass `--no-internet-proxy-preflight` and serve the
gateway on loopback, where the CLI forwards it as a local service and can
discover its models; the mapped-IPv4 gateway scenario, which needs a remote
gateway, is skipped.

Apple container on macOS has no host-loopback address the host can reach too:
its `host.docker.internal` redirect to `203.0.113.113` (see
[apple-container-dns.md](apple-container-dns.md), which these runs require)
only applies to container traffic, while the CLI relays a remote Internet
proxy from the host. The default there is a throwaway forwarder container
(`project-sandbox-e2e-forwarder-*`, started from the base image): the fixtures
listen on `127.0.0.1` on ports reserved for the run, and the forwarder relays
the same ports on its container address to them through `203.0.113.113`. The
host and the sandbox both reach that address without touching the Mac's LAN
address, so the host-side proxy check, the remote gateway, and the mapped-IPv4
scenario all run as on Linux. A failing round trip through the forwarder
usually means a missing or stale alias. Linux uses the outbound IPv4 source
address for everything. `--proxy-fixture-host IP` overrides the default: all
fixtures then listen on that address, and the sandbox connects to it.

HTTPS endpoints must be named by DNS, so the HTTPS scenario runs only with
`--proxy-fixture-hostname` (`--fixture-hostname` for the standalone script): a
name that resolves to the fixture IP (the alias address with Docker Desktop or
Podman on macOS, for example `192-168-65-254.sslip.io`) both on the host and
inside the sandbox. An Apple container forwarder gets a new address each run,
so HTTPS there needs `--proxy-fixture-host`.
A wildcard-DNS service such as sslip.io works if your resolver allows public
names to answer with private addresses; a local DNS or `/etc/hosts` entry that
the runtime also sees works too. Without it the HTTPS scenario is skipped.

Docker, Podman, and Apple container are accepted. The host needs OpenSSL and an
address the selected runtime can reach, including access to temporary listener
ports. The test binds only the listen address (loopback behind an alias or a
forwarder, or the override); the proxy accepts only its own fixture origin and cannot relay
arbitrary destinations. Images are built normally, so
build-time Internet access is required; `--no-build` is unsupported because each
run selects fresh ports and generates a temporary CA.

The suite checks remote HTTP and HTTPS, private CA installation, literal API
paths containing braces/brackets, authenticated direct gateway access from
Python/curl/Node, HTTP requests and HTTPS CONNECT through the Internet proxy,
and absence of gateway keys at that proxy. A separate live listener must receive
an administrative firewall denial, preventing closed-port false passes. An IPv4
fixture address also exercises an IPv4-mapped IPv6 gateway URL. To add native
IPv6 routing (over HTTP), pass `--proxy-fixture-ipv6-host` with a local unscoped
IPv6 address reachable from the runtime, or run the script directly:

```bash
uv run python scripts/e2e-proxy-endpoints.py --runtime docker \
  --fixture-host 192.168.1.10 --fixture-hostname 192-168-1-10.sslip.io \
  --ipv6-host fd12:3456:789a::10 --keep
```

Temporary listeners always stop at exit. Successful runs remove their workdir
and test image; failures retain artifacts under `.project-sandbox/e2e/`, and
`--keep` retains successful artifacts too. This tests the generated image and
firewall with representative clients; real Pi/OpenCode requests, DNS-name
pinning, and IPv6-disabled fallback remain separate acceptance checks.

The controlled fixtures run without a container runtime or public Internet:

```bash
uv run pytest -q tests/test_proxy_endpoint.py tests/test_remote_proxy_cli.py tests/test_proxy_firewall.py tests/test_proxy_transport.py tests/test_e2e_proxy_endpoints.py
```

They cover parsing and dry-run combinations, executable sandbox resolution and
address/port rule selection, generated final TCP/TLS probes, private CA discovery,
redirect rejection, HTTP 407, expiry/name mismatch, and gateway key isolation.
The fixtures use temporary local servers and a temporary CA; synthetic DNS maps
remote fixture names to the server only within host-side transport tests. They
do not change host trust or install host firewall rules.

On 2026-10-14 the client transport checks passed with Python 3.11, curl 8.14.1
(OpenSSL 3.5.6), and Node v26.10.0 on Linux ARM64:

| Client path | HTTP proxy | HTTPS proxy | Trust/bypass tested |
| --- | --- | --- | --- |
| curl HTTP requests and CONNECT | Pass | Pass | Separate proxy CA and destination CA |
| Node built-in fetch | Pass | Pass | `NODE_USE_ENV_PROXY=1`, private CA, direct gateway via `NO_PROXY` |
| Python gateway discovery | Direct | Direct TLS | Ambient proxies ignored, private CA, no redirects |

Node's test uses `NODE_EXTRA_CA_CERTS` for an isolated fixture trust file; images
install the CA into OS trust and use `NODE_USE_SYSTEM_CA=1`. Proxy-aware Node
fetch requires `NODE_USE_ENV_PROXY=1` (or a client-specific proxy dispatcher).
This does not certify every bundled SDK: the image pins Node v26.13.1, and actual
Pi/OpenCode client execution still needs the runtime matrix below. Public-CA
live service checks were not run; normal system trust remains enabled and the
fixture tests confirm that an unknown private CA is rejected.

The generated isolation audit checks direct IP/TCP and UDP/DNS, unset proxy
variables, curl `--noproxy '*'`, cross-endpoint port attempts for distinct
admitted pairs, and either service stop order. Shared IPs necessarily share
already-authorized ports and are excluded from cross-port denial assertions.
Cross-port checks require an administrative rejection; a refused connection or
timeout is inconclusive and fails the audit rather than proving firewall isolation.
Run the existing checker twice on a host with controlled external services:

```bash
uv run python scripts/e2e-internet-proxy-isolation.py --runtime docker \
  --internet-proxy https://proxy.test:8443 --gateway https://models.test/v1 \
  --ca-cert /path/to/test-ca.pem --blocked-url https://denied.test/ \
  --internet-proxy-dir /path/to/proxy --agentgateway-dir /path/to/gateway \
  --stop-order proxy-first
# Repeat with --stop-order gateway-first, then with podman and apple-container.
```

This checker stops/restarts the named external services, so use dedicated test
instances and provide their control-command overrides where appropriate. If the
Internet proxy listener is down at start, the checker runs its control command
with each `--internet-proxy-start` action (default `setup,up`, which builds a
missing image first) and with `down` when finished; a running proxy is left
running. The
normal CLI never manages external services. Check local Ollama separately with
the existing Ollama runtime acceptance suite, including a remote Internet proxy.

Docker, Podman, and Apple container were unavailable in the implementation
environment, which also lacked network-administration capabilities. Actual
firewall enforcement against bypassing/unsupported clients, IPv6 routing,
runtime forwarding, full Pi/OpenCode requests, and live service-stop independence
remain runtime acceptance checks. Unit tests execute the generated audit with
controlled successes/failures and ensure each failed probe makes it fail.

With `--python-uv` or this repository's custom `Dockerfile`, sandbox commands
use `/opt/venv` and managed Python
installations under `/opt/uv-python`. These paths stay inside the container,
so running `uv` on the host can update the host `.venv` independently. The
generated Codex configuration forwards both `UV_PROJECT_ENVIRONMENT` and
`UV_PYTHON_INSTALL_DIR` to its shell commands. Rebuild the sandbox after updating
project-sandbox to regenerate that configuration for an existing image.

## Squid build-network verification

The opt-in test uses [internet-proxy-locally](https://github.com/pkrusche/internet-proxy-locally)
with Squid and TLS interception. Supply its checkout:

```bash
./scripts/run-e2e-tests.sh --only build-proxy --runtime docker \
  --internet-proxy-dir ../internet-proxy-locally
```

With Docker or Podman on macOS the fixture address defaults to the runtime's
host-loopback alias address, as for [proxy endpoint verification](#proxy-endpoint-verification):
Squid is published on `127.0.0.1`, the builds and sandbox connect to the alias
address, and the allowed-phase session passes `--no-internet-proxy-preflight`
because the host cannot reach that address. Otherwise it defaults to the host’s
outbound IPv4 source address, which Squid is published on. Detection sends no
packets. The selected address is printed; it must be reachable from both the
builder and runtime. On VPN or multi-interface hosts, override it with
`--proxy-fixture-host IP` (`--fixture-host IP` for the standalone harness).
Detection failures require an explicit override. Docker and Apple `container`
are supported; with Apple `container`, the builds exercise the host-loopback forwarder.
Apple `container` forwards published ports for loopback traffic only, so there the
Squid fixture is published on `127.0.0.1` for its health check and the builds and
sandbox reach it at its container address. Rootless Podman is accepted too. IPL
has no Podman backend, so the Squid fixture runs on Docker (which must also be
installed). Use `--with-build-proxy` instead of `--only build-proxy` to include
it in the full suite. Builds must be enabled. Run the standalone harness with:

```bash
uv run python scripts/e2e-build-proxy.py --runtime docker \
  --internet-proxy-dir ../internet-proxy-locally \
  --keep
```

The harness copies the proxy sources into a temporary workspace, extends only
that workspace's build-domain allowlist, chooses a separate endpoint, and runs
`ipl --engine squid setup --tls-interception`, `up --tls-interception`, and
`ca export`. It neither copies the caller's signing key nor controls existing
proxy instances. Squid is stopped on completion, including failure.

The test makes real, uncached HTTPS apt, curl, npm, and uv requests, checks
specific missing-CA and unreachable-proxy failures, and verifies decrypted
requests in Squid logs. It also builds the actual egress sidecar image without
cache using the fixture's proxy and CA, and checks for Alpine repository requests
in the Squid log. It does not start or replace a running sidecar. Runtime probes use separate images with blocked and
allowed firewall policies to verify absence of build proxy settings, retained
CA trust, blocked access without `--internet-proxy`, and successful access with it
while direct bypass remains blocked. It needs no LLM credentials or API calls.
Setup failures are failures, not skips. Logs and structured results are retained
on failure; `--keep` also retains successful artifacts and tagged test images.

## Egress sidecar verification

The opt-in `egress-sidecar` suite (`scripts/e2e-egress-sidecar.py`) runs real
`--egress sidecar` sessions (agent `bash`, no credentials, not billable) against
the runtime's global sidecar. It grades every probe twice: from inside the
sandbox, and in the sidecar's access log. It needs network access, a container
runtime and image builds. All of its state lives in a temporary
`XDG_CONFIG_HOME`/`XDG_STATE_HOME`. The suite refuses to start while a global
sidecar exists on that runtime, unless you pass `--replace-existing`.

```bash
./scripts/run-e2e-tests.sh --only egress-sidecar --with-egress-sidecar --runtime docker
# One check, keeping the test projects and logs
uv run python scripts/e2e-egress-sidecar.py --runtime podman --checks policy --keep
```

| Check | Verifies |
|---|---|
| `policy` | the probe set of design.md Decision 15 in direct mode: allowed splice, unlisted host, IP literals, ports, metadata by name, SNI mismatch, raw tunnels, direct egress, DNS, GitHub repository access and concurrency; also the session-end denial count, session-input cleanup, and the endpoint answering on its one published address only (host loopback; on Docker Engine the default bridge gateway) |
| `intercept` | with the Copilot profile on, the intercepted `api.github.com`: CA trust, an allowed path reaching GitHub, labelled 403 pages, a foreign or missing SNI, and raw tunnels |
| `shared` | two concurrent sandboxes on one sidecar, reuse across launches, a live `allow add`, and `down` cutting both off |
| `parent` | chaining through an intercepting fixture parent proxy; on Apple `container`, the host relay surviving a hung-up session; on Docker Engine and rootless Podman, a parent listening only on host loopback, refused from the sandbox, and on Docker Engine the parent forwarder (live, in `status`, closing another container on the default bridge without the parent seeing it) |
| `local` | a service listening only on host loopback, reached through local-service forwarding rather than the sidecar |

A CONNECT denial passes only if the sidecar sends zero bytes and then closes or
resets the connection. A reply, a timeout or an unreachable sidecar fails it.

Results (egress-sidecar-macos task 9.1, 2026-11-08, macOS):

| Runtime | Result |
|---|---|
| Apple `container` CLI 1.7.1 | 88/88 passed |
| Docker Desktop 4.98.0 (Engine 29.9.2) | 87/87 passed |
| Podman machine, rootless (client 6.0.0, server 6.0.1) | 87/87 passed |

Apple `container` has one extra check, `parent:relay-survives-first-session`,
because only Apple `container` reaches the parent proxy through the host relay.

Results (egress-sidecar-linux task 5.1, 2026-11-08, Debian 13, kernel 6.12):

```bash
uv run python scripts/e2e-egress-sidecar.py --runtime docker
uv run python scripts/e2e-egress-sidecar.py --runtime podman
```

| Runtime | Endpoint | Result |
|---|---|---|
| Docker Engine 29.9.2 (rootful) | `172.17.0.1:3129` | 94/94 passed |
| Rootless Podman 5.4.2 with pasta | `127.0.0.1:3129` | 89/89 passed |

The Linux runs add `parent:loopback-only` (the fixture parent answers on
`127.0.0.1` only) and `parent:sandbox-refused:host.docker.internal:<parent
port>`. Docker Engine also checks `parent:forwarder-live`,
`parent:forwarder-in-status`, `parent:forwarder-closes-other-peers` (a container
on the default bridge gets a close and `relay.log` records `refused peer`),
`parent:never-saw-other-peer` and `parent:sandbox-refused:172.17.0.1:<forwarder
port>`. `policy:endpoint-loopback-only` becomes `policy:endpoint-gateway-only`
there: the endpoint answers on the gateway and not on `127.0.0.1` or any other
host address. The parent fixture runs on Docker in both runs. ufw was not
installed on the test host.

The Copilot profile through the real sidecar (egress-sidecar-macos task 9.2,
2026-11-08, Apple `container` CLI 1.7.1, individual plan):

```bash
uv run python scripts/e2e-copilot-egress.py --runtime apple-container --phases sidecar
```

- `sidecar`: passed. The Copilot session exited 0 with the expected reply.
  Copilot traffic went to `api.individual.githubcopilot.com`. On the
  intercepted `api.github.com`, `/copilot_internal/user` (200) and
  `/copilot_internal/managed_settings` (404, from GitHub) went through. The
  only denials were the expected ones: the CLI's update check
  `/repos/github/copilot-cli/releases` (`path-not-allowed`) and
  `telemetry.individual.githubcopilot.com` (`host-not-allowed`).
- `sidecar-block`: passed. Every GitHub repository probe was denied with the
  profile on. CONNECTs to `github.com`, `raw.githubusercontent.com`,
  `codeload.github.com` and `gist.github.com` were reset (`host-not-allowed`).
  `api.github.com` `/repos/…` and `/gists/public` got the sidecar's labelled
  403 (`path-not-allowed`), and `git ls-remote` exited 128.

## Colima verification

The opt-in `colima` suite (`scripts/e2e-colima.py`) runs real `--runtime colima`
sessions (agent `bash`, no credentials, not billable) against a **running**
Colima profile and grades them from inside the sandbox and from the VM. It
never creates, starts or stops a VM and never changes the Docker context
(`run_all_supported_e2e_tests.sh` starts and stops an existing profile around
it). It
needs network access and image builds, and takes a few minutes. Its checks:

- `launch`: one `--egress sidecar` session. The proxy variables name
  `egress:3128`; the sandbox has one interface and no default route; an allowed
  host is reached through Squid and an unlisted one is denied; raw TCP, UDP,
  DNS, IPv6, the VM's bridge gateway, the network gateway, the sidecar's uplink
  address and `host.docker.internal` all fail. The sidecar publishes nothing,
  does not forward IP, sits on both networks, and the denial is logged with the
  sandbox's own address.
- `concurrent`: two sandboxes at once share one sidecar and create no network.
- `recover`: `restart`, a sidecar detached behind its back, and `down` (which
  keeps both networks) all recover on the next launch.
- `firewall`: `--egress firewall` on Colima uses the default bridge, reaches an
  extra domain, denies an unlisted host, has none of the private pieces, and
  cannot connect over IPv6. The result notes whether the sandbox had a global
  IPv6 address and default route; a default Colima VM has neither, so the
  check then shows there is no IPv6 path rather than that the firewall blocks
  one.
- `policies`: concurrent `--no-build` sessions on one image each apply their
  own mounted firewall policy. A sidecar session with `--sandbox-firewall`
  runs next to one with `--no-sandbox-firewall` (NET_ADMIN kept or dropped,
  sudo revoked in both), and two `--egress firewall` sessions with different
  `--extra-domain` values each reach only their own domain.

```bash
./scripts/run-e2e-tests.sh --only colima --colima-profile work    # skipped if "work" is not running
uv run python scripts/e2e-colima.py --colima-profile default --checks launch --keep
```

State lives in a temporary `XDG_CONFIG_HOME`/`XDG_STATE_HOME` inside the
repository (Colima exports only the home directory, so the VM cannot see
`$TMPDIR`); the suite refuses to start while the profile has a sidecar unless you
pass `--replace-existing`, removes only the networks and images it created, and
sizes the sandboxes to the VM (a default Colima profile has 2 CPUs, fewer than
the sandbox default of 4). The graders are tested without a runtime in
`tests/test_e2e_colima.py`.

The opt-in `hardened` check is the only one that creates a VM. It runs
`project-sandbox colima init` for a throwaway profile `psbx-hardened-e2e` (4 CPUs,
6 GiB, 30 GiB), runs `launch` and `recover` against it, asserts that the profile
exports exactly its workspace root and the four state subtrees and that the VM
cannot see `~/.ssh`, `~/.aws` or the session records, then deletes the profile and
confirms the active Docker context and every other profile are unchanged. It runs
alone and needs no running profile:

```bash
uv run python scripts/e2e-colima.py --checks hardened          # a few minutes; --keep leaves the profile
```

## Shared local-service forwarder verification

Manual check for the shared bridge forwarder (OpenSpec change
`share-local-service-forwarders`, task 5.2). Run on 2026-11-08 on Debian 13 with
Docker Engine 29.9.3 and Ollama 0.34.0 (`qwen3.5:9b`). A stub `socat` that logs
every call came first on `PATH`; it was never called.

Each session ran `--agent pi --pi-ollama --prompt-text …` and asked Pi to probe
`http://host.docker.internal:11434/api/version` once a second. A host-side loop
recorded forwarder processes and listeners on port 11434 every second.

- Both sessions reach Ollama: passed. Both selected `linux-bridge-forwarder`
  (`172.17.0.1:11434 -> 127.0.0.1:11434`) and shared a single forwarder process.
  Session A got 30/30 probes and session B got 90/90, and both model turns
  completed.
- Ending the first session does not break the second: passed. B's probes and its
  final model turn after A exited all succeeded.
- The forwarder goes away after the last session ends: passed. It exited 1–2 s
  after the last session ended (`no session holds a lease; stopping` in
  `fwd.log`), and the `172.17.0.1:11434` listener went with it.
- `kill -9` releases correctly: partly verified. Killing one of two concurrent
  sessions' CLI left the forwarder running for the survivor, which got 60/60
  probes. The forwarder stopped 1 s after the survivor ended. The killed
  session's container stayed running as an orphan but did not keep the
  forwarder alive. Killing the only session, and then attaching a fresh session,
  was not run manually (automated in [Security verification](security-verification.md)).

Pre-build with `--build-only --pi-ollama`: this installs Pi and includes the
Ollama firewall rule. The automated sole-owner SIGKILL/re-attach fixture is
documented in [Security verification](security-verification.md).

The [security verification suite](security-verification.md) maps the remaining
hardening probes and verification items to executable tests, with an optional
strict coverage gate and per-runtime prerequisites. It is separate from the default unit suite.
