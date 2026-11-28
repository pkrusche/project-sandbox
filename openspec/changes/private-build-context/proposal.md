## Why

Whole-project builds read generated inputs from the checkout. The launcher already pins the selected image, but `--no-build` can pin an image built with different settings.

## What Changes

Give CLI builds a private source for generated assets. Record their fingerprint on the image and verify it on explicit reuse.

## Capabilities

### Modified Capabilities

- `host-state-storage` covers generated CLI build inputs.
- `image-identity` adds input verification to the existing pinning contract.
