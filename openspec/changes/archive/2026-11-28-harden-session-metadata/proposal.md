# Harden session metadata and process identity

## Why

Local orchestration clients need to match a job to its session, recover after
restart, and interpret records written by different runtime versions. A
launcher PID can be reused, and a failed publication can leave an older record
or summary at the expected destination.

## What Changes

- Accept an optional opaque `--caller-id ID` and echo it in session records and
  requested summaries.
- Supplement the launcher PID with host process-start identity and a boot
  identifier where supported. Report uncertainty when a process cannot be
  verified.
- Specify versioned, additive JSON contracts, preserve atomic replacement for
  both file outputs, and report publication failures without obscuring the
  execution result.

## Capabilities

### New Capabilities

- `session-metadata-reliability` defines correlation, launcher identity and
  compatible JSON publication.

### Modified Capabilities

None.

## Impact

Suggested priority P1. Builds on
[track-session-lifecycle](../2026-11-28-track-session-lifecycle/proposal.md).
Implementation touches the CLI, host process identity providers, registry,
summary writer and usage docs. Scheduler v0.2 can continue using matched PIDs
for its own live children and existing result files.
