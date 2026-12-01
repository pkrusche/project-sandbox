# Extra mount validation

## Purpose

Keep private launcher and sidecar state outside user-configured bind mounts.

## Requirements

### Requirement: Protected launch paths require inspectable bind mounts

When validating a user mount against private host storage, the CLI SHALL
require a parseable host bind source. It SHALL reject duplicate fields,
unsupported options, and non-bind mounts. It SHALL preserve recognized bind
options subject to the runtime's support.

#### Scenario: Inspectable bind uses CSV quoting

- **WHEN** a user supplies a bind with a quoted source field containing a comma and a supported option
- **THEN** validation considers the whole source path and preserves the supported option

#### Scenario: A volume obscures the underlying path

- **WHEN** a mount uses a named volume or supplies volume-driver options
- **THEN** it is rejected when checking protected storage

#### Scenario: The project path contains a comma

- **WHEN** the resolved project or planned branch workspace path contains a comma
- **THEN** the CLI rejects that path before generating assets, including during dry-run

### Requirement: Mounts cannot overlap private launch storage

The workspace, build context and user bind sources SHALL exclude the launcher's private state tree (including mount storage, session inputs, host locks and sidecar state) and the sidecar policy file in every egress mode. A bind specified inside the workspace SHALL resolve inside it.

#### Scenario: Read-only bind contains protected storage

- **WHEN** a firewall or sidecar launch would expose the sidecar state directory, a parent, or one of its children
- **THEN** validation refuses the launch, including in dry-run, before generation or sidecar inspection

#### Scenario: Bind source is redirected into private storage

- **WHEN** a user bind resolves inside private launcher storage
- **THEN** the launcher refuses the mount

#### Scenario: Dry-run validates explicit mounts

- **WHEN** a user previews a launch with an invalid mount
- **THEN** validation fails before inspecting the sidecar or generating files

#### Scenario: A project-relative source points outside the workspace

- **WHEN** a bind names a path inside the workspace that resolves into another host directory
- **THEN** the launcher rejects it before rendering the mount

### Requirement: User mounts preserve privileged setup and masks

The launcher SHALL reject a user mount that covers the workspace root, a launcher-managed mask or a path used for privileged startup, or that places files inside such a mask or startup directory.

#### Scenario: A mount covers a startup helper

- **WHEN** a user targets the helper, its containing system directory or a child of the protected directory
- **THEN** validation identifies the conflicting target before launch

### Requirement: Rendered mounts preserve the checked paths

CLI bind mounts SHALL pass the validated source and destination to the runtime using the shared CSV encoder, preserving supported bind options. Values containing control characters or characters the runtime cannot represent unambiguously SHALL fail validation.

#### Scenario: An extra bind source contains a comma

- **WHEN** a Docker or Podman CLI launch renders an extra bind whose source contains a comma
- **THEN** the rendered mount quotes the field so the runtime receives the complete path

#### Scenario: Runtime lacks verified comma quoting

- **WHEN** an Apple `container` launch requests an extra bind with a comma in its source
- **THEN** the CLI rejects the mount before launch
