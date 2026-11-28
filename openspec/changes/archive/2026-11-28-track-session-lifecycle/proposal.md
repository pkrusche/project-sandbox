# Track the full session lifecycle

## Why

The launcher currently registers sessions after workspace and image
preparation. It closes a normal record before workspace finalization and summary
publication. Clients need to observe a run during preparation and distinguish
agent completion from a finalized workspace.

## What Changes

- Allocate an ID and publish `preparing` before expensive preparation, then
  update the same record through execution, shutdown and finalization.
- Report execution outcome, actual exit information and finalization results.
  Publish a terminal record after applicable cleanup and summary publication
  attempts finish.
- Preserve the legacy `status` vocabulary and CLI exit behavior. Continue to
  support launcher-exit monitoring by scheduler v0.2.

## Capabilities

### New Capabilities

- `session-lifecycle` defines the observable phases, execution outcome and
  terminal publication semantics of direct sessions.

### Modified Capabilities

None.

## Impact

Suggested priority P0. Builds on
[advertise-session-artifacts](../2026-11-28-advertise-session-artifacts/proposal.md).
Implementation spans launcher resource scopes, timeout and signal handling,
Git/jj workspace finalization, the registry and final summary.
