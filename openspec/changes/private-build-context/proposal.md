## Why

Built-in flavor builds currently read generated inputs from `.project-sandbox` inside the checkout. The launcher pins the selected image, but `--no-build` can still pin an image built with different settings or CAs.

## What Changes

Build default and built-in flavor images in private host storage outside the checkout, stage the project inputs needed by each flavor, and document the existing custom Dockerfile context layout. Record a compatibility fingerprint as an OCI label on built images and verify it on `--no-build`.

## Non-goals

- Moving custom Dockerfile builds to a different context layout.
- Hashing arbitrary user source files inside whole-project contexts on `--no-build`.
- Moving persistent session logs (tracked in `TODO.md`).

## Capabilities

### Modified Capabilities

- `host-state-storage` covers generated CLI build inputs.
- `image-identity` adds input verification to the existing pinning contract.
