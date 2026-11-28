# Design

## Context

At the reviewed baseline, both the registry and file summary already call
`generated_files.write_text()`, which writes a temporary file in the
destination directory and replaces the destination with `os.replace()`.
The writers are best-effort. Some failures print warnings, and a failure
reading back a record during finalization can be silently skipped. Discovery
currently probes PID existence with signal zero. [Registry](../../../../src/project_sandbox/observability.py) ·
[File writer](../../../../src/project_sandbox/generated_files.py) ·
[Summary writer](../../../../src/project_sandbox/cli.py)

## Caller correlation and process identity

Validate the caller ID at CLI input. The proposed contract accepts 1–256
UTF-8 bytes and rejects control characters and invalid Unicode. Preserve the
value exactly in both outputs and allow duplicate values. Treat it as local
metadata. Keep it out of commands, filenames, authorization, uniqueness and
deduplication decisions.

Capture and compare a host process-start token and, where available, a boot
token for the recorded launcher on supported Linux and macOS hosts. The
tokens are opaque to clients and describe the host launcher even for a runtime
in a VM. Document which checks each platform supports. Use a read-only
`launcher_state` of `verified`, `gone`, or `unknown` in discovery results.
A confirmed start-token or boot-token mismatch means the recorded launcher is
gone, even if its numeric PID is in use. Missing or inaccessible identity
evidence yields unknown unless the process is known absent. For legacy records,
preserve the existing orphan indication where a PID is demonstrably gone, with
PID existence alone insufficient to verify a live launcher. Preserve the last
persisted phase and treat container liveness independently.

## File contract and errors

Publish `schema_version: 2` on new records and summaries. Treat unversioned
files as legacy. Use additive fields, documented UTC timestamps and explicit
nulls for unavailable values. Preserve the JSON list array, existing result
fields and legacy status meanings. Document each field, including nullable
launcher and agent exit codes, verified Git/jj capture, cleanup errors and
publication state. Readers should accept unknown fields and missing optional
fields. Keep registry files private and limit discovery payloads and
diagnostics to sanitized metadata. Exclude credentials, environment dumps,
command arguments and prompt content.

Continue same-directory atomic replacement with private temporary files.
Concurrent readers see the last complete snapshot or the new one. A failed
replacement leaves the prior snapshot intact, and an initial write failure can
leave no record. Preserve the execution and CLI exit behavior on observability
write failures. Emit a clear launcher diagnostic on stderr identifying the
failed operation and destination without including payload contents. A
successful record update can report a failed summary write. Readers match
summaries by session ID and account for a previous result still present at a
reused destination. Stdout summaries preserve the existing line-based
interface.

## Example session record

```json
{
  "schema_version": 2,
  "session_id": "20261128T135000-a1b2c3d4e5f6",
  "caller_id": "scheduler-job-001",
  "project_path": "/home/user/projects/parser",
  "workspace_path": "/home/user/workspaces/parser-worker-01",
  "bookmark": "parser-worker-01",
  "agent": "bash",
  "runtime": "docker",
  "container_name": "project-sandbox-20261128t135000-a1b2c3d4e5f6",
  "pid": 12345,
  "process_identity": {"boot_id": "opaque-boot-id", "start_token": "opaque-start-token"},
  "status": "running",
  "phase": "executing",
  "outcome": null,
  "started_at": "2026-11-28T13:50:00Z",
  "updated_at": "2026-11-28T13:50:03Z",
  "ended_at": null,
  "exit_code": null,
  "rate_limited": false,
  "artifacts": {
    "agent_log": "/home/user/jobs/001/agent.log",
    "transcript": null,
    "summary": "/home/user/jobs/001/summary.json",
    "summary_destination": "file"
  }
}
```

## Rollout

Maintain existing state locations and read legacy records without migrating
them in place. Recheck writer behavior and supported host identity APIs on
the implementation revision. A strict observability mode and guarantees after
host power loss would require separate contracts.
