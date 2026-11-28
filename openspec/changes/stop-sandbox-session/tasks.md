# Tasks

## 1. Establish safe runtime behavior

- [ ] 1.1 Exercise existing SIGTERM and timeout handling with deterministic Bash sessions across relevant supported runtime/host combinations. Record which combinations can verify targets, request graceful shutdown and confirm termination.
- [x] 1.2 Add the stop entry point and verified targeting. Where supported, route through graceful launcher cleanup or runtime-owned orphan cleanup. Preserve existing direct signal behavior and make any forced cleanup explicit.
- [x] 1.3 Document command outcomes, exit statuses, wait behavior, runtime support, unresolved state and workspace retention in `docs/usage.md`.

## 2. Verify shutdown and recovery

- [x] 2.1 Test PID reuse, identity change between lookup and action, unrelated containers, stale records and unavailable runtimes without signalling unrelated processes or containers.
- [x] 2.2 Test repeated and concurrent requests, stop during preparation and execution, orphaned live containers, failure to confirm termination, and partial workspace preservation.
- [ ] 2.3 Run supported runtime integration checks with deterministic Bash commands and no LLM calls.

Local tests used real Bash subprocesses and controlled runtime stand-ins.
The live host/runtime matrix remains open. This workspace lacks container
runtimes and cannot create chroot namespaces.
