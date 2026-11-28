## Why

Most CLI firewall rules are baked into the image. Reusing that image with different network options can apply an earlier session's rules, and changing runtime domains forces a rebuild.

## What Changes

Bake one static privileged firewall helper into CLI images and mount each session's firewall policy read-only from private session storage. Reject legacy images lacking mounted-policy support before launch.

## Non-goals

- Narrowing provider/port/private-IP rules (handled next in `scope-firewall-allowlist`).
- Redesigning devcontainer IDE policy delivery (devcontainers retain their separate `init-firewall-devcontainer.sh` unless changed later).

## Capabilities

### Modified Capabilities

- `sandbox-privileges` defines how direct container launches supply firewall policy.
