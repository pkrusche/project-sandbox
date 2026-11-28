# Tasks

## 1. Instrument the direct invocation

- [x] 1.1 Recheck the target revision's resource scopes and register accepted direct sessions before expensive preparation. Test blocked preparation, progressively known paths, and side-effect-free dry runs.
- [x] 1.2 Publish phase and outcome from observed start, timeout and signal events. Test preparation, launch and agent failures, ordinary exit 124, actual timeout, rate limiting and SIGTERM.
- [x] 1.3 Move terminal publication past applicable resource cleanup and summary attempts. Return explicit Git/jj capture results and test cleanup failures, retained work and non-applicable capture.
- [x] 1.4 Document phase timing, exit values, finalization and the orphan finding for orchestrators.

## 2. Verify end-to-end ordering

- [x] 2.1 With a deterministic Bash run, observe preparation, execution and delayed finalization from a separate reader. Check that the summary is attempted before `finished` on success and failure.
- [ ] 2.2 Exercise interruption and abrupt launcher death with isolated state on relevant supported runtime/host combinations. Verify terminal success requires evidence and that legacy status and exit-code handling still works.

Local tests used real Bash subprocesses and controlled runtime stand-ins.
The live host/runtime matrix remains open. This workspace lacks container
runtimes and cannot create chroot namespaces.
