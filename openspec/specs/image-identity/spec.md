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

Under the image lock, the launcher SHALL tag the selected image with a unique
session alias, verify the alias, and retain it until teardown. Docker, Colima,
and Podman SHALL launch by full local image ID. Apple container SHALL launch by
the session alias. Failure to inspect or pin the image SHALL abort launch.

#### Scenario: Another build moves the requested tag

- **WHEN** another CLI invocation changes the original tag after image selection
- **THEN** the first session still refers to its own selected image, which the unique alias keeps available

#### Scenario: Build is skipped explicitly

- **WHEN** a user requests `--no-build`
- **THEN** a missing image stops the launch, and a present image is selected and pinned without comparing the new launch's build inputs against it
