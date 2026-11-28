# Inspect a sandbox session by ID

## Why

Orchestration clients already holding a session ID have to enumerate and
filter the registry to retrieve one record.

## What Changes

- Add `project-sandbox sessions show SESSION_ID --json` for direct local
  lookup and preserve `sessions list --json` for discovery.
- Return one JSON object on success and document nonzero exit codes and
  stderr diagnostics for lookup failure.

## Capabilities

### New Capabilities

- `session-inspection` provides a machine-readable lookup by session ID.

### Modified Capabilities

None.

## Impact

Suggested priority P1. Builds on
[harden-session-metadata](../2026-11-28-harden-session-metadata/proposal.md).
The launcher and registry share one read path for decoding records and
evaluating launcher liveness. Scheduler v0.2 can continue using list discovery.
