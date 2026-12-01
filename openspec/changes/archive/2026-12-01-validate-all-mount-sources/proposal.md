## Why

A firewall-mode launch can expose sidecar state through a bind. An extra mount can also cover files the image uses during privileged startup. Simple CLI binds already use CSV encoding, but mounts with runtime-specific options are passed through as supplied.

## What Changes

Protect the launcher's entire private state tree and sidecar policy file in every egress mode. Protect the workspace root, managed masks, and privileged startup targets from user mounts. Reject bind sources inside the workspace that resolve outside it. Pass the checked paths to the runtime and reject ambiguous encodings.

## Non-goals

- Refusing user-authorized binds of host credential directories (tracked separately in `TODO.md`).
- Relaxing existing project and worktree path restrictions or accepting comma-containing bind paths on runtimes without verified CSV support.

## Capabilities

### Modified Capabilities

- `mount-validation` extends bind source, target and encoding checks.
