# TODO

## Security proposals in implementation order

The eleven open drafts on the pre-reconciliation `sec-fixing-claude` revision (`b12e8cfb`) were reviewed against the current [specifications](openspec/specs/). Five changes cover the next implementation steps. P0 closes a host access boundary, P1 addresses policy or image correctness, and P2 covers deferred follow-ups.

| Order | Priority | Change | Dependency or reason for placement |
| --- | --- | --- | --- |
| 1 | P0 | [Validate mount sources and targets](openspec/changes/validate-all-mount-sources/proposal.md) across egress modes and in devcontainers. | Independent. Protect the destination of privileged inputs before adding a new mount there. |
| 2 | P1 | [Redact sidecar logs and report the applied policy](openspec/changes/sidecar-policy-hardening/proposal.md). | Independent. Query strings can reach raw runtime logs today. CLI policy edits already share a lock. |
| 3 | P1 | [Mount the CLI firewall policy per session](openspec/changes/mount-session-firewall/proposal.md). | After 1. Verify legacy image handling before switching the startup path. |
| 4 | P1 | [Narrow firewall destination and port rules](openspec/changes/scope-firewall-allowlist/proposal.md). | Apply the new rules through 3. Confirm provider and login traffic before removing defaults. |
| 5 | P1 | [Supply private build assets and verify prebuilt images](openspec/changes/private-build-context/proposal.md). | After 3, the compatibility fingerprint can exclude session-only policy. Deliver private assets first, then check the same inputs on reuse. Can proceed alongside 4. |

## Open decisions

| When | Decision |
| --- | --- |
| Before extending 1 to credential directories | The older draft refused explicit binds of known credential stores, even read-only. The current [credential contract](openspec/specs/agent-credential-forwarding/spec.md) permits user-authorized binds. Decide whether to adopt the breaking refusal, and for which stores. Sidecar state and startup-path protection can ship independently. |
| Before 3 changes the image format | How will generated devcontainers receive policy across IDE restarts? Choose a durable, validated IDE input or retain separate IDE image behavior. Both paths must preserve one-shot privileged initialization. |
| Before 4 changes CLI defaults | Which providers should Bash and multi-provider agents receive? Choose syntax for extra ports and private destinations. Decide the migration for `--allow-github`, Copilot firewall use and GHE.com tenants, which lack a sidecar profile. |
| Before 5 ships on all runtimes | Verify a private asset source for Apple container as well as Docker and Podman. Decide what `--no-build` can verify for a user Dockerfile or whole-project context and how to describe any project inputs outside that guarantee. |
| P1 follow-up to 2 | Should plain HTTP require an explicit exception? Should wildcards exclude the apex and public suffixes? Decide the shared provider defaults, Copilot methods and paths from captures, and which GitHub repository hosts to block. Document the limits of TLS splicing and upstream enforcement with those rules. |
| P1 VCS design | Decide whether to offer isolated Git/jj capture as an opt-in or change the writable default, how to return work, and whether users need a report of agent/IDE config edits. The old `protect-host-executed-project-config` watcher and restore plan assumed a shared-mode lease absent from the current CLI. The [VCS roadmap](ROADMAP.md#vcs-defaults-and-isolated-host-capture) tracks private stores and trusted import. |
| P2 state and history | Decide which default log and generated paths to migrate, how to handle live legacy sessions, and whether devcontainer generation becomes explicit. For `read-only-agent-history`, decide whether headless Claude should ever see prior history and how interactive users opt in to persistence. |
| P2 sidecar operations | Decide how hand edits should conflict with CLI edits, whether immediate revocation may interrupt other sessions' tunnels, and the log retention/access policy on each runtime. |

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
