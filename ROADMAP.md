# Roadmap

This file contains functionality researched but not yet planned for execution
in the next release via <TODO.md>.

## Isolate concurrent subagents in separate clones, merge back on teardown

Full-access `--branch` jj agents share one repo's `.jj/repo` store through a
read/write bind mount. Colocated jj projects also share the checkout's `.git`
backend. That fits jj's concurrent-workspace model on a shared-kernel runtime,
but concurrent writes from *inside* multiple containers to a single shared store
are not obviously safe across separate VMs (Apple `container` + VirtioFS), where
lock-file and rename atomicity may not hold.

Plan: give each subagent its own clone, then merge/rebase the agent's bookmark
back into the parent repo during teardown. This removes the shared-store race
entirely and keeps each agent's blast radius isolated.

Note the git-worktree (`--branch` non-jj) path — which shares `.git` the same way —
should use the same approach.

Interim mitigation already in place: one host-side exclusive lock
(`_workspace_lock`) serializes workspace setup, finalization, and build-failure
cleanup, so those shared-store mutations cannot interleave. It does not address
concurrent in-container writes; this item supersedes it.

## VCS defaults and isolated host capture

- **Writable metadata remains the default.** `--vcs-access full` preserves
  read/write Git/jj metadata access; users can select `read-only` or `hidden`
  for their scenario. Restricted modes protect existing metadata but are not
  snapshots against other host processes or concurrent full sessions.
- **Host capture can still execute workspace-controlled code.** Git capture
  uses the repository's restored configuration. In every VCS mode, tracked
  `.gitattributes` can still route files through a configured filter driver.
  A filter can run a script that lives in the workspace.

  Host invocations now resolve tools through trusted PATH entries. Automatic
  Git snapshots disable hooks and fsmonitor. Host jj disables signing,
  fsmonitor and paging and selects the trusted Git executable. Git still
  honors configured signing and filter drivers. Private VCS stores with
  sandbox-side capture and trusted object import remain a possible way to
  isolate this. [Host command execution](openspec/specs/host-command-execution/spec.md)

  Branch mounts now validate pointers against host-known repo paths. Full
  sessions protect repo config and quarantine changes before host capture.
  Runtime checks remain in [TODO](TODO.md#openspec-implementation-status).

  The v0.5.x `isolated-vcs-access` draft (private throwaway repositories) was
  not ported: `hidden --branch` already keeps the main metadata away from the
  agent and captures from host-owned metadata, and now also refuses capture
  when the agent left a nested repository. Revisit only if agents need working
  Git or jj inside the sandbox, or Git branch sessions on Apple `container`.

See [VCS security](docs/security.md#vcs-metadata-access) and
[VCS access limitations](docs/vcs-access.md#scope-and-remaining-risks).

## Egress sidecar follow-ups

- **Log access and retention:** Provide private, owner-accessible sidecar logs
  across supported runtimes, retained until the user removes them. A shared
  sidecar's log covers its sessions. Investigate automatic expiry or a purge
  command as a follow-up, including runtime-managed log storage and access.

- **Per-sandbox denial attribution** (egress-sidecar-macos). Sandboxes reach the
  sidecar through the runtime's port forwarder, so Squid's `client` address does
  not identify a sandbox, and the session-end summary counts the denials of
  every client of the sidecar during the session's window. Attribution needs a
  per-session identity on the proxy connection, for example a per-session
  listener or proxy credential.
- **Per-sandbox denial attribution from internal-network source IPs**
  (isolated-sidecar-network). On Colima's isolated network, sandboxes reach
  Squid directly, so each connection carries the sandbox's own address and no
  port forwarder sits in between. Spike S6 (`spikes.md` in that change) found
  distinct per-sandbox addresses in Squid's access log on both Colima and
  Apple `container`'s internal network. Sequential sandboxes reuse addresses,
  though, so the launch must record the sandbox's internal address *and* the
  session's time window. The session-end summary can then filter denials by
  both, with no per-session listener or credential.
- **Upstream proxy authentication** (egress-sidecar-macos). Basic, NTLM or
  Kerberos to the `[egress.upstream]` parent. Today a 407 from the parent fails
  the request.
- **Business and enterprise Copilot hosts** (egress-sidecar-macos). Capture them
  with `scripts/e2e-copilot-egress.py`: `api.{business,enterprise}.githubcopilot.com`
  are admitted by analogy with the individual-plan capture (egress-sidecar-macos
  design.md Decision 5).
- **GHE.com tenants for `--copilot-host` in sidecar mode** (egress-sidecar-macos;
  rejected today). Capture the tenant host set and add a tenant profile.

## Namespace-owner gateway for Linux sidecar mode

Deferred by `isolated-sidecar-network`, which makes the container network the
containment boundary only on Colima. On Docker Engine,
rootless Podman, Docker Desktop and Podman machine, sidecar-mode sandboxes
still hold `NET_ADMIN`/`NET_RAW` and contain themselves with their own
firewall.

- A per-session privileged gateway container owns the session's network
  namespace and installs its nftables policy: default-deny, with only the
  sidecar endpoint and this session's local-service ports admitted.
- The sandbox joins that namespace with `--network container:<gateway>` and
  holds no network capabilities, so nothing running in the sandbox can change
  the rules that contain it.
- The gateway does nothing after setup and is removed with the session.
- This isn't possible on Apple `container`: each container is its own VM, and
  there is no way to share a network namespace between containers.

## Isolated sidecar network on Apple `container`

Dropped from `isolated-sidecar-network` after its spikes (S3–S5 in that change's
`spikes.md`). Apple `container` keeps the published endpoint, and its sandbox
firewall stays the containment boundary, because:

- its `--internal` network is host-only: a sandbox on it reaches every Mac
  service that listens on all interfaces, and every Mac loopback service through
  the `203.0.113.113` redirect behind `host.docker.internal`, which the sidecar
  itself needs;
- `container run` has no `--add-host`, so `egress` can't be pinned without DNS;
- a container's address changes on every stop/start and recreation.

It becomes possible with packet-filter rules on the Mac for the host-only
network (administrator rights, which project-sandbox never uses), or with a
future `container` network mode that has no host path.

## GitHub Copilot agent follow-ups

Deferred by `add-copilot-agent-support`:

- **Self-hosted GitHub Enterprise Server (GHES) hosts for `--copilot-host`**
  (currently rejected): needs its own host/endpoint model and firewall entries.
- **Transcript renderer from real captures.** Tighten the Copilot transcript
  renderer and exit reclassification from real e2e captures
  (`scripts/e2e-copilot.py --capture-dir`): replace the synthetic JSONL fixtures
  in `tests/test_transcript.py` with captured ones, and confirm the record kinds
  in `transcript.py` and `observability.copilot_json_stream_failure`.

## Remote proxy endpoints (implemented)

Both proxy options now share HTTP loopback and remote HTTP/HTTPS endpoint
validation. Remote endpoints connect directly; only local services use runtime
forwarding. Sandbox startup resolves and pins each endpoint separately and
permits its exact address/port pairs, with verified TLS on the host and through
the final firewall. Optional public CAs apply with either proxy.

See [endpoint rules](docs/networking.md#endpoint-rules) for supported URLs, session DNS
lifetime, trust, and compatibility; [development](docs/development.md#proxy-endpoint-verification)
records verification and runtime acceptance limitations. Deferred authentication
and dynamic DNS refresh are listed below.

Items still to be considered:

- Let concurrent Apple container sessions share one `--internet-proxy` relay; today the fixed, firewall-baked relay port makes a second session using the same proxy fail.
- Consider authenticated Internet proxies without exposing credentials or forwarding gateway keys; this release intentionally rejects URL credentials and has no authentication negotiation.
- Consider privileged DNS refresh for long sessions; current endpoint pins require a session restart after DNS changes.
- Run the opt-in `proxy-endpoints` suite on Docker, Podman, and Apple container, including its native IPv6 scenario. Separately verify pinned bundled Pi/OpenCode versions, DNS-name pinning, and IPv6-disabled fallback. The implementation environment has no container runtime or network-administration capabilities.
- A remote `--agent-proxy` on Apple container has the same VPN routing gap as `--internet-proxy` had; consider relaying it through the host as well.

## Additional hardening

- **Image alias lifecycle:** Include abandoned image aliases in runtime-aware
  session recovery.
- **Session state lifecycle:** Move all default-managed logs, generated build
  inputs and bookkeeping outside the project into private state storage,
  preserving explicitly user-selected output paths. Migrate legacy files
  safely; there are no live legacy sessions to accommodate. Reap
  abandoned session inputs only after checking whether a surviving container
  still needs them. Claude transcripts and project memory now persist only
  with `--persist-agent-history`. See [Session history](docs/security.md#session-history).
- **Sidecar policy:** Review tunnel lifetimes and detect concurrent manual
  policy edits before the CLI writes changes. Decided: when `egress.toml`
  changed since the CLI read it, abort without overwriting and ask the user to
  retry. External editors do not take the lock, so detection cannot close
  every race. Revocation that must end existing tunnels can use a sidecar and
  session restart; immediate tunnel termination is not required.
- **Mount encoding:** Docker and rootless Podman currently refuse bind paths
  containing a comma; accept them only after a positive live roundtrip test
  shows a quoted CSV field reaches the intended target.
  Verify live CSV mount round trips for unusual project names (including commas, quotes,
  dollars, spaces, and wildcards) on each runtime, and fail closed for unsupported
  control characters and mount forms. Keep raw user mount parsing aligned with
  runtime grammar; JSON or argv escaping alone does not cover nested syntax.
- **Host lock waits:** Add bounded waits with useful diagnostics for locks that
  currently block indefinitely. Never unlink a live lock file to recover it,
  since that can create two independently locked inodes.
- **Sidecar log retention:** Squid access logs record destination hosts and
  denial causes. Define retention and owner access rules across runtimes,
  including whether to add a purge command. Target: private, owner-accessible
  shared logs kept until the user removes them. The request path is omitted
  because Squid 6 builds `%rp` from the request path, which can contain query
  text; log it only once a query-free value can be produced before emission.
  [Squid format implementation](https://github.com/squid-cache/squid/blob/v6/src/format/Format.cc)
- **Supply chain:** exact top-level npm versions are useful, but global
  `npm install -g package@version` does not freeze all transitive dependency
  resolution. Use reviewed lockfiles/integrity metadata or reproducible tool
  layers, and define a deliberate image/security-update cadence. Project build
  scripts and user-supplied Dockerfiles remain trusted image-producing code.

## Pi Ollama context limits

The Pi Ollama `models.json` (`config_agents._pi_ollama_models_json`) sets no
`contextWindow` or `maxTokens`, so Pi assumes 128,000/16,384 tokens whatever
the model's or server's real `num_ctx` is. Options:

- Query each model's context length from Ollama's `/api/show` when the config
  is rendered.
- Add a user-supplied cap (CLI flag or config). This is still needed with the
  query, because the server's `num_ctx`/`OLLAMA_CONTEXT_LENGTH` can be lower
  than the model's maximum, and `/api/show` does not reflect that server setting.

## Agentgateway trace grouping

Consider an opt-in per-session `traceparent` to group all requests in one
Jaeger trace, and record its trace ID in the sandbox session record.
Agentgateway v1.7.0 uses the incoming trace ID. Jaeger shows a missing-parent
warning when the client supplies a synthetic parent ID without exporting its
span.

## Colima QEMU driver

Config protection on macOS relies on the host enforcing the `uchg` flag on
writes that arrive through the VM's file sharing. The `config-protection` e2e
suite verified this on Colima with VZ and virtiofs only. Colima's QEMU driver
shares files through sshfs or 9p, which has not been tested. Create a profile
with `--vm-type qemu` and run
`scripts/e2e-config-protection.py --runtime colima --colima-profile NAME`
before documenting QEMU as supported.

## Session observability runtime verification

Lifecycle and stop behavior are covered by the `sessions` e2e suite. Still
to verify live, with deterministic Bash sessions and no LLM calls:

- Artifact discovery, existing launch flags and `sessions list --json`
  consumers, and retention of explicit output when a registry entry is removed.
- Caller correlation and launcher identity through existing and versioned
  monitoring paths, including the scheduler v0.2 fallback.
- Status and exit-code handling for legacy (unversioned) records, which unit
  tests cover but no live run has produced.

## IPv6 firewall verification gaps

- **sysctl fallback.** When `ip6tables` is unavailable, the firewall helper
  falls back to disabling IPv6 through sysctl. No e2e run has exercised this
  path, because every supported image ships `ip6tables`. Testing it needs a
  test-only image (or kernel) without `ip6tables`.
- **IPv6-enabled Colima.** The Colima `launch` and `firewall` e2e checks confirm
  that sandboxes cannot connect over IPv6 (2026-12-01). A default Colima VM has
  only link-local IPv6 and Docker's bridge has IPv6 off, so this shows there is
  no IPv6 path, not that the firewall blocks one. Rerun the checks on a profile
  with IPv6 egress and IPv6 enabled in the VM's Docker daemon.

## Known issues

- **Headless prompt that is exactly a subcommand name.** Prompts starting with
  `-` are staged with a leading space (implemented 2026-11-17), but a prompt
  that is exactly a subcommand name, such as `resume` for `codex exec`, is
  still parsed as that subcommand.

## Podman machine shared-folder staleness

Observed 2026-11-11 on macOS with Podman 6.0 (Podman machine VM): the firewall e2e suite's second container failed with `FileNotFoundError` creating `/workspace/firewall.ok` after the host had deleted that file following the first session. Overwriting files that still existed worked. Unconfirmed cause: the VM's shared-folder (virtiofs) cache still lists the deleted file across containers. The suite now writes one marker per session, which avoids the case but does not fix it. Users hit the same problem if they delete a workspace file on the host between Podman sessions and the agent re-creates it. Reproduce outside the suite (create a file in one container, delete it on the host, create it again in a fresh container); if it reproduces, document it in `docs/` and check whether the machine's cache mode or a mount option avoids it.
