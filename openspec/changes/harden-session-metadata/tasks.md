# Tasks

## 1. Add correlation and identity

- [x] 1.1 Validate and persist `--caller-id` in registries and summaries. Test concurrent runs, duplicates, invalid encoding and length boundaries.
- [x] 1.2 Capture and verify process identity on Linux and macOS, including the boot token where available. Test matching identity, PID reuse, reboot, absent identity, denied probes and abrupt launcher death.

## 2. Specify and verify publication

- [x] 2.1 Recheck and reuse the existing atomic writer. Document versions, fields, nullable values, UTC timestamps, legacy consumer behavior and the stdout summary form.
- [x] 2.2 Test concurrent polling, failed replacements, stale summaries, unwritable state and summary destinations, sanitized diagnostics, and legacy records with missing or additional fields.
- [ ] 2.3 Verify a deterministic Bash run through existing and new monitoring paths on relevant supported host/runtime combinations. Keep the scheduler v0.2 fallback workflow usable.

Local tests used real Bash subprocesses and controlled runtime stand-ins.
The live host/runtime matrix remains open. This workspace lacks container
runtimes and cannot create chroot namespaces.
