# Advertise native session artifacts and workspace identity

## Why

The TUI, scheduler and swarm can discover direct runs with
`project-sandbox sessions list --json`. The registry omits the branch or
bookmark and the locations of the native log, readable transcript and final
summary. Clients have to choose output paths themselves or infer them.

## What Changes

- Publish the canonical project and workspace paths and the selected Git branch
  or Jujutsu bookmark in the existing session record.
- Advertise configured native artifact paths, including default logs and
  agent-dependent transcripts. Preserve `--log FILE` and both file and stdout
  forms of `--json-summary`.
- Document when paths become available, how to tail a native log, and which
  files a session record cleanup may remove.

## Capabilities

### New Capabilities

- `session-artifact-discovery` exposes workspace identity and native output
  destinations through the local session registry.

### Modified Capabilities

None.

## Impact

Suggested priority P0 and first in the observability series. Applies to direct
local sessions observed by the same user through the host filesystem.
Implementation touches the launcher, registry, native log and transcript
helpers, and [usage documentation](../../../../docs/usage.md).

All five proposals are optional upstream work. Scheduler v0.2 continues to use
explicit job output paths, launcher PID matching, launcher exit, and its own
durable recovery and runtime inspection. The runtime owns session state,
native output, isolation and workspace finalization. The scheduler retains
queue state, admission, concurrency limits and job history. The TUI and swarm
retain their orchestration semantics.
