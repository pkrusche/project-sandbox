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
