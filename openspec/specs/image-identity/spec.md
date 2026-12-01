# Build cache and launch image identity

## Purpose

Coordinate builds from concurrent launcher processes and keep the selected
image available through launch and teardown.

## Requirements

### Requirement: Context and image selection are serialized

The CLI SHALL lock the generated context from rendering through image
selection. A runtime-wide image-store lock SHALL serialize inspection,
building, and pinning between CLI invocations using the same runtime key.
For Colima the key SHALL include the selected profile.

#### Scenario: Two projects choose aliases for one tag

- **WHEN** concurrent invocations on one runtime use equivalent tag spellings
- **THEN** they serialize image selection under the same runtime lock

#### Scenario: Preview

- **WHEN** an invocation runs with `--dry-run`
- **THEN** it acquires neither lock and does not inspect or pin an image

### Requirement: Cache hits require the recorded image and build inputs

The cache SHALL require matching generated inputs, runtime, build identity,
tag, and current image identity. Whole-project contexts SHALL still invoke
the runtime build and may reuse its layer cache.

#### Scenario: The tag points to a different image

- **WHEN** the input fingerprint matches but the image identity differs from the cache record
- **THEN** the CLI rebuilds the image

### Requirement: Launch holds a unique verified alias

Under the image lock, the launcher SHALL verify a unique alias and retain it through teardown. Docker, Colima, and Podman SHALL launch by full local image ID and Apple container by alias. An explicit `--no-build` launch SHALL require matching image metadata for the requested generated build inputs and image-affecting settings. Lookup, compatibility or pinning failure SHALL stop launch.

#### Scenario: Another build moves the requested tag

- **WHEN** another build moves the requested tag after selection
- **THEN** the session still launches the verified image held by its alias

#### Scenario: Build is skipped explicitly

- **WHEN** the user requests `--no-build` and the image metadata matches the requested inputs
- **THEN** the launcher selects and pins that image without rebuilding

#### Scenario: Incompatible or missing prebuilt image

- **WHEN** the image is missing, predates compatibility metadata or has different generated assets or settings
- **THEN** the launcher refuses `--no-build` before starting the container and explains how to rebuild

### Requirement: Documentation states the limits of the compatibility check

User-facing documentation SHALL describe the `--no-build` metadata comparison as a compatibility check rather than an image integrity or provenance guarantee. It SHALL identify the included generated assets and settings, including the base image reference, installed agents, host UID/GID and CA contents. It SHALL explain that arbitrary user Dockerfile and whole-project context contents, changes behind mutable base image tags, and altered or forged labels are not verified.

#### Scenario: A user reads about `--no-build`

- **WHEN** a user reads the `--no-build` documentation
- **THEN** it names the compared inputs and states which changes the label does not detect
