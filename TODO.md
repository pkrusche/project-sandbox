# TODO

Longer-term work and runtime verification notes are in the [roadmap](ROADMAP.md).

## Open runtime verification

- [ ] Run the `config-protection` e2e suite on Linux Docker and Podman
  (`./scripts/run-e2e-tests.sh --only config-protection --runtime docker`, then
  `--runtime podman`; `jj` must be on the host `PATH`). This also covers the
  `noncolocated` part, which passed on Apple `container` on 2026-12-01.

- [ ] Run the `sessions` e2e suite on Linux Docker and Podman
  (`./scripts/run-e2e-tests.sh --only sessions --runtime docker`, then
  `--runtime podman`). On macOS (2026-12-01) it passed on Apple `container`,
  Docker Desktop, Colima and Podman machine. `sessions stop` confirmed
  termination on Docker Desktop and Colima and reported it unresolved on Apple
  `container` and Podman, as documented. Expected on Linux: confirmed on Docker
  Engine, unresolved on Podman.
