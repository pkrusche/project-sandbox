# TODO

## Security proposals in implementation order

Five minimal OpenSpec changes cover the next implementation steps (reduced from the eleven pre-reconciliation drafts on `b12e8cfb`). **P0** closes an active host-access or privilege boundary, **P1** hardens policy enforcement or image reuse, and **P2** covers deferred follow-ups.

| Order | Priority | Change | Readiness | Dependency / reason for placement |
| --- | --- | --- | --- | --- |
| 1 | P0 | [Validate mount sources and targets](openspec/changes/validate-all-mount-sources/proposal.md) | Ready now | Independent. Closes firewall-mode access to sidecar state/policy and protects privileged startup targets before step 3 mounts session firewall policy there. Fails closed on unverified comma runtimes/templates. |
| 2 | P1 | [Redact sidecar logs and report the applied policy](openspec/changes/sidecar-policy-hardening/proposal.md) | Ready now (parallel with 1) | Independent, small change. Stops `%ru` leaking URL userinfo/query strings into raw Squid logs and surfaces the existing `reload_fingerprint` in `status` and apply output. |
| 3 | P1 | [Mount the CLI firewall policy per session](openspec/changes/mount-session-firewall/proposal.md) | After 1 + confirm devcontainer choice | Replaces templated CLI `init-firewall.sh` with one static helper reading a privately mounted JSON policy (folding in Colima's `sandbox-firewall` switch) and rejects legacy images via OCI label. Unlocks 4 and 5. |
| 4 | P1 | [Narrow firewall destination and port rules](openspec/changes/scope-firewall-allowlist/proposal.md) | After 3 + resolve CLI defaults/syntax | Applies agent-scoped provider hosts, TCP-443 defaults and public-only DNS filtering through step 3's JSON policy and Python resolver. |
| 5 | P1 | [Supply private build assets and verify prebuilt images](openspec/changes/private-build-context/proposal.md) | After 3 (parallel with 4) + Apple `container` check | After 3, the compatibility fingerprint excludes per-session firewall policy. Prefer inline heredocs in a private Dockerfile (or `--build-context` if verified on Apple `container`). The `--no-build` OCI label check has no runtime blocker and can land first if private whole-project contexts hit an Apple `container` limit. |

## Open decisions

### Blocking open proposals (#3–#5)

Proposals **1** and **2** have no blocking open decisions.

| Blocks | Decision | Simplest default / notes |
| --- | --- | --- |
| Proposal 3 (`mount-session-firewall`) | How should generated devcontainers receive firewall policy across IDE restarts? | **Recommended default:** keep `Dockerfile.devcontainer` and `init-firewall-devcontainer.sh` separate so CLI images move to mounted policy without redesigning IDE persistence. Both paths retain one-shot privileged init. |
| Proposal 4 (`scope-firewall-allowlist`) | (a) Which default providers should `bash` and multi-provider agents (`opencode`, `pi`) receive in firewall mode? (b) What CLI syntax authorizes non-443 ports and private destinations? (c) How to migrate `--allow-github` (TCP 443 only vs SSH 22), Copilot firewall mode and GHE.com tenants (which lack a sidecar profile)? | Ordinary provider and `--extra-domain` pins default to TCP 443 and public IPs with no new flags; only custom ports, private opt-ins and legacy defaults need explicit choices before changing CLI defaults. |
| Proposal 5 (`private-build-context`) | (a) On Apple `container`, Docker and Podman, verify out-of-context `-f <private-dockerfile>` plus inline heredoc `COPY <<'EOF'` vs `--build-context`, and confirm Apple `container image inspect` exposes OCI `LABEL`s. (b) Document what `--no-build` verifies vs leaves outside its guarantee for user Dockerfiles / whole-project contexts. | Inline heredocs avoid extra context flags and `.dockerignore` interactions if all three runtimes support them. If Apple `container` blocks private whole-project contexts, `--no-build` label verification can ship independently. |

### Deferred / follow-up decisions (not blocking #1–#5)

| Priority / Area | Decision |
| --- | --- |
| P1 follow-up to 1 (credential binds) | The older draft refused explicit binds of known credential stores, even read-only; the current [credential contract](openspec/specs/agent-credential-forwarding/spec.md) permits user-authorized binds. Decide whether to adopt the breaking refusal and for which stores. |
| P1 follow-up to 2 (sidecar rules) | Should plain HTTP require an explicit exception? Should wildcards exclude the apex and public suffixes? Decide shared provider defaults, Copilot methods/paths from captures, and which GitHub repository hosts to block; document TLS-splicing and upstream-enforcement limits alongside those rules. |
| P1 VCS design | Decide whether isolated Git/jj capture is opt-in or replaces the writable default, how work returns to the host repo, and whether users need a report of agent/IDE config edits. The old `protect-host-executed-project-config` watcher/restore plan assumed a shared-mode lease absent from the current CLI. Tracked in [VCS roadmap](ROADMAP.md#vcs-defaults-and-isolated-host-capture). |
| P2 state and history | Decide which default log and generated paths to migrate out of the checkout, how to handle live legacy sessions, and whether devcontainer generation becomes explicit. For `read-only-agent-history`, decide whether headless Claude should ever see prior history and how interactive users opt in to persistence. |
| P2 sidecar operations | Decide how manual `egress.toml` edits should conflict with CLI edits, whether immediate revocation may interrupt other sessions' open tunnels, and log retention/access policy per runtime. |

## Disposition of earlier security drafts

- `quote-generated-build-inputs` is covered for literal Cargo paths and Dockerfile image/version tokens. Full OCI reference checking for every CLI tag would be a separate compatibility decision. [Dockerfile input encoding](openspec/specs/dockerfile-input-encoding/spec.md)
- `pin-launch-image-identity` already has runtime locking and a verified launch alias. Its remaining compatibility check moved to step 5. `private-session-state` already has private per-session inputs, link-safe writes, private masks and host locks. Reclaiming abandoned inputs or aliases must account for surviving containers. [Image identity](openspec/specs/image-identity/spec.md) · [Host state storage](openspec/specs/host-state-storage/spec.md)
- `serialize-egress-policy-updates` already serializes CLI edits and re-reads under the policy lock at apply time. Step 2 keeps revision reporting. Coordination with external editors is a separate decision. [Sidecar management](openspec/specs/egress-sidecar-management/spec.md)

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
