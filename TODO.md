# TODO

## Security proposals in implementation order

Five minimal OpenSpec changes cover the next implementation steps (reduced from the eleven pre-reconciliation drafts on `b12e8cfb`). **P0** closes an active host-access or privilege boundary, **P1** hardens policy enforcement or image reuse, and **P2** covers deferred follow-ups.

| Order | Priority | Change | Readiness | Dependency / reason for placement |
| --- | --- | --- | --- | --- |
| 1 | P0 | [Validate mount sources and targets](openspec/changes/validate-all-mount-sources/proposal.md) | Ready now | Independent. Closes firewall-mode access to sidecar state/policy and protects privileged startup targets before step 3 mounts session firewall policy there. Rejects comma-containing binds on runtimes without verified CSV support. |
| 2 | P1 | [Redact sidecar logs and report the applied policy](openspec/changes/sidecar-policy-hardening/proposal.md) | Ready now (parallel with 1) | Independent, small change. Stops `%ru` leaking URL userinfo/query strings into raw Squid logs and surfaces the existing `reload_fingerprint` in `status` and apply output. |
| 3 | P1 | [Mount the CLI firewall policy per session](openspec/changes/mount-session-firewall/proposal.md) | After 1 | Replaces templated CLI `init-firewall.sh` with one static helper reading a privately mounted JSON policy (folding in Colima's `sandbox-firewall` switch) and rejects legacy images via OCI label. Unlocks 4 and 5. |
| 4 | P1 | [Narrow firewall destination and port rules](openspec/changes/scope-firewall-allowlist/proposal.md) | After 3 | Applies agent-scoped provider hosts, TCP-443 defaults and public-only DNS filtering through step 3's JSON policy and Python resolver. |
| 5 | P1 | [Supply private build assets and verify prebuilt images](openspec/changes/private-build-context/proposal.md) | After 3 (parallel with 4) + Apple `container` check | After 3, the compatibility fingerprint excludes per-session firewall policy. Prefer inline heredocs in a private Dockerfile (or `--build-context` if verified on Apple `container`). The `--no-build` OCI label check has no runtime blocker and can land first if private whole-project contexts hit an Apple `container` limit. |

## Open decisions

### Decisions for proposals 4 and 5

Proposals **1** and **2** can start now. Proposal **3** depends on the mount target checks in **1**.

| Blocks | Decision | Simplest default / notes |
| --- | --- | --- |
| Proposal 4 (`scope-firewall-allowlist`) | Resolved; see the [design](openspec/changes/scope-firewall-allowlist/design.md). | Provider flags select public TCP 443 access; Claude, Codex and Copilot automatically select their respective providers. Custom public TCP ports use `--allow-destination HOST:PORT`. Private access remains limited to existing dedicated endpoint paths. GitHub and Copilot, including GHE.com tenant hosts, use TCP 443; no dedicated SSH migration is needed. |
| Proposal 5 (`private-build-context`) | On Apple `container`, Docker and Podman, verify out-of-context `-f <private-dockerfile>` plus inline heredoc `COPY <<'EOF'` vs `--build-context`, and confirm Apple `container image inspect` exposes OCI `LABEL`s. | The `--no-build` compatibility-check scope and limitations are decided and documented in the [design](openspec/changes/private-build-context/design.md). Inline heredocs avoid extra context flags and `.dockerignore` interactions if all three runtimes support them. If Apple `container` blocks private whole-project contexts, `--no-build` label verification can ship independently. |

### Deferred / follow-up decisions (not blocking #1–#5)

| Priority / Area | Decision |
| --- | --- |
| P2 state and history | Move all default-managed logs, generated build inputs and bookkeeping outside the project into private state storage; preserve explicitly user-selected output paths. There are no live legacy sessions to accommodate. Add an explicit Claude history-persistence flag for both interactive and headless sessions; without it, prior persisted Claude history is unavailable and new history is not persisted. These are future changes, not current behavior. |
| P2 sidecar operations | Detect a changed `egress.toml` before a CLI edit is written; abort without overwriting and ask the user to retry. External editors do not participate in the lock, so detection alone cannot eliminate every race. Revocation that must end existing tunnels can use a sidecar and session restart; immediate tunnel termination is not required. Target private, owner-accessible shared sidecar logs retained until user removal across runtimes; assess expiry or a purge command as a follow-up. |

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
