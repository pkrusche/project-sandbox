# Tasks

## 1. Record and document native output

- [x] 1.1 Recheck direct-session inputs, path handling and sidecar behavior on the target revision.
- [x] 1.2 Add canonical project/workspace identity and the Git branch or jj bookmark to the registry. Test concurrent sessions, ordinary project runs and retained identity after teardown.
- [x] 1.3 Share the actual writer destinations with the registry. Cover default and explicit logs, structured-agent sidecars, missing transcripts, interactive runs, and file and stdout summaries.
- [x] 1.4 Document the registry, live file availability, buffering, incomplete lines, sidecar conventions and retention in `docs/usage.md`.

## 2. Verify compatibility

- [x] 2.1 Run focused CLI and observability tests. Read a deterministic Bash marker from the advertised native file while the command is still running.
- [ ] 2.2 Exercise supported host/runtime combinations without LLM calls. Confirm existing flags and list JSON consumers continue to work and record cleanup preserves explicitly selected output.

Local tests used real Bash subprocesses and controlled runtime stand-ins.
The live host/runtime matrix remains open. This workspace lacks container
runtimes and cannot create chroot namespaces.
