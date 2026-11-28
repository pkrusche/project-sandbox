# Design

## Context

The workspace baseline at `1617ce6f3bcd15b5f8521aa33e4ab46125b673bc` already has
a per-user XDG session registry, JSON listing, native logs, JSON summaries,
timeouts, signal cleanup and PID-based orphan detection. The record contains
the session ID, launcher PID, container name, paths, agent, runtime, status,
timestamps and exit code. The launcher computes the log and knows the
branch/bookmark before registration but does not pass them to the registry.
The file summary already includes `bookmark` and `jj_change_id`.
[Registry](../../../../src/project_sandbox/observability.py) ·
[Launcher](../../../../src/project_sandbox/cli.py) ·
[Native logging](../../../../src/project_sandbox/session.py)

This is a source review. Recheck the implementation revision and validate the
contract with deterministic Bash sessions on supported hosts and runtimes
before release.

## Decisions

Keep the registry and native files at their existing locations. `project_path`
identifies the resolved project/repository selected by the launcher.
`workspace_path` identifies the workspace actually used for the session.
`bookmark` contains the selected Git branch or jj bookmark, and is null for a
session without a named branch or bookmark. Keep the workspace path as
historical identity after teardown.

Resolve artifact destinations once using the same choices that the writers use.
Use absolute host paths, with null for disabled, unavailable or still-unknown
destinations. `artifacts.agent_log` is the native headless log.
`artifacts.transcript` is the readable file when the agent supports one.
`artifacts.summary` is the file destination. An additive
`artifacts.summary_destination` value of `file`, `stdout`, or null
distinguishes the existing `-` behavior from a disabled summary. Preserve
relative-argument handling and file validation. The record's parent directory
contains registry entries for many sessions. This proposal adds no per-session
directory.

Publish known destinations before their files exist. A planned transcript can
become unavailable when rendering fails or yields no output. The native log is
flushed per received line in headless runs, subject to buffering in the agent
or runtime. Live Markdown on the terminal and the rendered transcript have
different availability. Clients tail the native path, tolerate file creation
delays and incomplete trailing lines, and handle each agent's log format. A
reused explicit path may still contain output from an earlier run. Correlate
summaries by `session_id` and use publication state from the lifecycle proposal
when available.

Registry maintenance and output retention are independent. Document what
project-sandbox creates, retains and deletes. A record cleanup must leave
user-selected logs, related sidecars and summaries in place.

## Rollout and scheduler compatibility

Early publication and terminal artifact states are defined in
[track-session-lifecycle](../2026-11-28-track-session-lifecycle/proposal.md). The proposed
order then adds [metadata reliability](../2026-11-28-harden-session-metadata/proposal.md)
and [single-session inspection](../2026-11-28-inspect-sandbox-session/proposal.md).
[Native stop](../2026-11-28-stop-sandbox-session/proposal.md) is an optional follow-on
after testing existing signal handling.

| Concern | Scheduler v0.2 path | Optional future path |
| --- | --- | --- |
| Live output | Allocate a job directory and pass `--log` | Tail advertised native files |
| Final result | Pass `--json-summary` and read the result | Discover the result path from the registry |
| Correlation | Match a live child launcher PID with registry entries | Use the caller ID and verified launcher identity |
| Completion | Observe launcher exit and finalization | Read lifecycle and capture state |
| Timeout and cancellation | Use `--timeout` and signal a verified launcher when cancelling | Observe the shutdown phase or request native stop |
| Recovery | Consult durable runner records and inspect the runtime | Use native launcher identity and phase evidence |

The proposals use same-user local file access, polling and native logs.
Remote access, an HTTP API, a log streaming endpoint, a broker and an external
database are outside this scope.
