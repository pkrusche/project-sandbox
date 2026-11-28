# Design

## Preconditions

Test existing signal handling on the supported runtime/host combinations
before selecting stop mechanisms. Use the exact local registry identity and
the recorded runtime instance or context. A recorded container name is
useful for inspection. Targeting a container requires verified ownership and
an identity that will still identify that container at the side effect, such
as an immutable runtime ID with session ownership evidence.

A launcher shutdown request likewise requires a verified process target and
a mechanism that prevents a PID reuse race between the check and the
request. Support varies by host and runtime. Treat legacy records, missing
identity evidence, identity changes and inaccessible runtime instances as
unresolved when the target cannot be verified. A caller ID never authorizes
termination.

## Request and reconciliation

Ask the verified launcher to perform graceful shutdown and allow its normal
workspace finalization to run. Preserve partial work according to existing
workspace safeguards. Keep the existing behavior of signals sent directly
to the launcher. Where existing stop or signal handling can escalate
automatically, the new command needs a graceful-only path or must report
that it cannot safely make the request. Any forced cleanup through the new
command requires an explicit request and the same identity checks.

Wait for a bounded interval or report progress. Confirm whether the verified
runtime resource stopped or is absent and whether the launcher can still
start it. Use equivalent evidence for subprocess-only sessions. Report
confirmed stop, in-progress shutdown or unresolved state with documented
command exit statuses. Missing runtime access or failed probes leave
termination unconfirmed. Report finalization separately through the
session's lifecycle metadata.

For an orphan, inspect the recorded runtime target and, if still running
and verified, request graceful cleanup through the corresponding adapter.
Preserve the execution phase and capture evidence from before launcher
death. A stop command can report that a resource stopped while workspace
capture remains unknown. Do not claim an execution outcome from
reconciliation. Repeated or concurrent requests must converge on the same
target and report progress or a confirmed stopped state without retargeting.
