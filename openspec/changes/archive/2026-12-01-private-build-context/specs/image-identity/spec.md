## MODIFIED Requirements

### Requirement: Launch holds a unique verified alias

Under the image lock, the launcher SHALL verify a unique alias and retain it through teardown. Docker, Colima, and Podman SHALL launch by full local image ID and Apple container by alias. An explicit `--no-build` launch SHALL require matching image metadata for the requested generated build inputs and image-affecting settings. Lookup, compatibility or pinning failure SHALL stop launch.

User-facing documentation SHALL describe this metadata comparison as a compatibility check rather than an image integrity or provenance guarantee. It SHALL identify the included generated assets and settings, including the base image reference, installed agents, host UID/GID and CA contents. It SHALL explain that arbitrary user Dockerfile and whole-project context contents, changes behind mutable base image tags, and altered or forged labels are not verified.

#### Scenario: Another build moves the requested tag

- **WHEN** another build moves the requested tag after selection
- **THEN** the session still launches the verified image held by its alias

#### Scenario: Build is skipped explicitly

- **WHEN** the user requests `--no-build` and the image metadata matches the requested inputs
- **THEN** the launcher selects and pins that image without rebuilding

#### Scenario: Incompatible or missing prebuilt image

- **WHEN** the image is missing, predates compatibility metadata or has different generated assets or settings
- **THEN** the launcher refuses `--no-build` before starting the container and explains how to rebuild
