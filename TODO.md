# TODO

Longer-term work and runtime verification notes are in the [roadmap](ROADMAP.md).

## Open runtime verification

- [ ] Run the `config-protection` e2e suite on Linux Docker and Podman
  (`./scripts/run-e2e-tests.sh --only config-protection --runtime docker`, then
  `--runtime podman`; `jj` must be on the host `PATH`). This also covers the
  `noncolocated` part, which passed on Apple `container` on 2026-12-01.

## Session observability runtime verification

Run deterministic Bash sessions across the supported Linux and macOS
host/runtime combinations without LLM calls.

- [ ] Verify SIGTERM, timeouts, and abrupt launcher death with isolated state.
  Check terminal capture evidence and legacy status and exit-code handling.
- [ ] Verify target ownership, graceful stop, and evidence of termination on
  supported runtimes. Record which combinations can confirm termination.
