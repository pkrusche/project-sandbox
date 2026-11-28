# Stop and reconcile a native sandbox session

## Why

Callers can signal a launcher and query its runtime, but must coordinate these
operations themselves. A positive PID probe or a missing launcher cannot
establish that the session's runtime resources have stopped.

## What Changes

- Add `project-sandbox sessions stop SESSION_ID` as an optional lifecycle
  capability with verified targeting and graceful shutdown.
- Confirm runtime termination where possible and report in-progress or
  unresolved state explicitly. Repeated requests are safe.
- Preserve existing SIGTERM behavior and applicable workspace capture with
  partial work retention. Require explicit authorization for forced cleanup.

## Capabilities

### New Capabilities

- `session-stop` defines verified stop requests and orphan reconciliation.

### Modified Capabilities

None.

## Impact

Suggested priority P2, independently optional after
[harden-session-metadata](../2026-11-28-harden-session-metadata/proposal.md) and
[inspect-sandbox-session](../2026-11-28-inspect-sandbox-session/proposal.md).
Implementation spans native runtime adapters, launcher shutdown and session
inspection. Scheduler v0.2 can continue to signal its verified launcher and
reconcile through existing runtime mechanisms.
