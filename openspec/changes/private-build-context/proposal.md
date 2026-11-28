## Why

Whole-project builds read generated inputs from `.project-sandbox` inside the checkout or `--docker-context`. The launcher pins the selected image, but `--no-build` can still pin an image built with different settings or CAs.

## What Changes

Supply generated CLI build assets from private host storage outside the checkout/context, record a compatibility fingerprint as an OCI label on built images, and verify it on `--no-build`.

## Non-goals

- Hashing arbitrary user source files inside whole-project contexts on `--no-build`.
- Changing devcontainer `.devcontainer/` / `.project-sandbox/` generation or moving persistent logs (tracked in `TODO.md`).

## Capabilities

### Modified Capabilities

- `host-state-storage` covers generated CLI build inputs.
- `image-identity` adds input verification to the existing pinning contract.
