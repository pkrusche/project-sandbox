## Why

Squid's access-log format logs `%ru`, which can emit URL userinfo and query strings. Operators also cannot see the applied policy digest in `status` or apply output after an edit.

## What Changes

Redact request details in Squid's log format before writing events, and surface the existing applied policy fingerprint through `project-sandbox-egress`.

## Non-goals

- Changing sidecar allowlist, plain HTTP, wildcard, Copilot, or GitHub rules (tracked in `TODO.md`).
- Adding new locks, revision files, hand-edit conflict detection, tunnel revocation, or log retention rules.

## Capabilities

### Modified Capabilities

- `egress-sidecar` limits sensitive fields in access logs.
- `egress-sidecar-management` identifies the applied and on-disk policies.
