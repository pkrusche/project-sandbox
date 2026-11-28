# Design

## Context

At the reviewed baseline, workspace setup and the image build can both run
before `start_record()`. `finish_record()` on the normal path precedes the
launcher's cleanup scopes. The summary is attempted only if the execution path
was reached, and its existing `jj_change_id` lookup resolves a bookmark that
could already exist. Use explicit capture evidence to report a finalization
result. [Launcher](../../../../src/project_sandbox/cli.py) ·
[jj workspace finalization](../../../../src/project_sandbox/jj_workspace.py) ·
[Git worktree finalization](../../../../src/project_sandbox/worktree.py)

## Lifecycle

| Phase | Meaning |
| --- | --- |
| `preparing` | Accepted direct invocation. Runtime, image, credentials or workspace preparation is underway. |
| `executing` | Agent or command has started. |
| `stopping` | Graceful shutdown or timeout cleanup is underway. |
| `finalizing` | Execution ended or could not start. Applicable capture, cleanup and result publication are underway. |
| `finished` | All applicable finalization steps and summary publication have completed or had their failures recorded. |

Register after initial argument and mode validation and before required
workspace, credential or image work. Keep fields nullable until established,
including workspace and runtime container identity. A reserved container name
can be known before the runtime creates it. Use `started_at` for registration
in the new record, `updated_at` for the last persisted change, and
`ended_at` for the terminal transition. In summaries, preserve the existing
timing boundaries of execution start and result generation. Build-only,
generated devcontainers and dry runs create no record.

Use an additive `phase` and preserve the documented legacy statuses. Active
phases retain `running`; ordinary completion retains `completed`, including a
known nonzero outcome such as timeout. Keep `rate_limited` and `interrupted`
for the existing cases. Covered preparation failures get an explicit failure
stage. A discovery-time `orphaned` finding preserves the last persisted phase
and is evidence about the launcher only.

Use an additive `outcome` with `success`, `failure`, `timeout`,
`interrupted`, `rate_limited` or `unknown` once known, and record a failure
stage for preparation or launch failure. Treat this outcome as the
invocation's execution result. Report finalization independently so clients
can require both a successful execution and successful applicable capture.
Keep the legacy effective `exit_code` when known, add separately named
launcher and agent exit values where observable, and use null when evidence is
missing. Record timeout from the actual timeout event, since an agent or
command can independently return 124. Preserve the effective rate-limit
classification and legacy CLI codes.

## Finalization and publication

Use a finalization scope that covers the whole invocation, including workspace
setup, cleanup and outer resource scopes. Record a capture result
(`not_applicable`, `captured`, `failed` or `unknown`), verified revision
identifiers where available, a finalization status and sanitized cleanup
failures. A pre-existing Git ref or jj bookmark alone does not establish that
changes were captured. Existing result fields such as `jj_change_id` remain
available with their documented meaning.

Attempt the configured summary after capture and cleanup, including accepted
runs with preparation failure. Add the execution outcome, capture and
finalization results, and available exit values to that summary. Preserve
the stdout summary form. In the registry, distinguish summary publication
success, failure and an unconfigured destination, then publish `finished`
last. Define success at each file independently. A crash between writes can
leave a valid summary and the prior `finalizing` snapshot. An abrupt launcher
death may also leave a workspace or container running. Readers retain the
last known state and treat unverified results as unknown.
