## Why

A firewall-mode launch can expose sidecar state through a bind. An extra mount can also cover files the image uses during privileged startup, and devcontainer mount strings bypass the shared CSV encoder.

## What Changes

Protect the launcher's entire private state tree and sidecar policy file in every egress mode. Protect the workspace root, managed masks, and privileged startup targets from user mounts. Reject workspace-relative bind sources that resolve outside the workspace. Encode literal devcontainer mounts with the shared CSV encoder and fail closed when a runtime or template cannot represent a path unambiguously.

## Non-goals

- Refusing user-authorized binds of host credential directories (tracked separately in `TODO.md`).
- Adding comma-quoting support to runtimes or devcontainer templates that do not verify it (fail closed instead).

## Capabilities

### Modified Capabilities

- `mount-validation` extends bind source, target and encoding checks.
