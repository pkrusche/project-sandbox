## MODIFIED Requirements

### Requirement: Mounts cannot overlap private launch storage

The workspace, build context and user bind sources SHALL exclude private mount storage, session inputs, host locks, the sidecar policy file and sidecar state in every egress mode. A bind specified inside the workspace SHALL resolve inside it.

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

## ADDED Requirements

### Requirement: User mounts preserve privileged setup and masks

The launcher SHALL reject a user mount that covers the workspace root, a launcher-managed mask or a path used for privileged startup, or that places files inside such a mask or startup directory.

#### Scenario: A mount covers a startup helper

- **WHEN** a user targets the helper, its containing system directory or a child of the protected directory
- **THEN** validation identifies the conflicting target before launch

### Requirement: Rendered mounts preserve the checked paths

CLI and devcontainer mounts SHALL encode the checked source and destination for the target runtime. Values that cannot be represented unambiguously SHALL fail validation.

#### Scenario: Project path contains a comma

- **WHEN** a supported runtime parses the generated mount for a project with a comma in its name
- **THEN** it receives one source field containing the complete path
