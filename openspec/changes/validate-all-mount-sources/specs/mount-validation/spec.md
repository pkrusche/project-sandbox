## MODIFIED Requirements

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

## ADDED Requirements

### Requirement: User mounts preserve privileged setup and masks

The launcher SHALL reject a user mount that covers the workspace root, a launcher-managed mask or a path used for privileged startup, or that places files inside such a mask or startup directory.

#### Scenario: A mount covers a startup helper

- **WHEN** a user targets the helper, its containing system directory or a child of the protected directory
- **THEN** validation identifies the conflicting target before launch

### Requirement: Rendered mounts preserve the checked paths

CLI and literal devcontainer mounts SHALL encode the checked source and destination through the shared CSV encoder. Values containing characters the target runtime or devcontainer template cannot represent unambiguously SHALL fail validation.

#### Scenario: Project path contains a comma

- **WHEN** a Docker or Podman CLI launch renders a mount whose path contains a comma
- **THEN** the rendered mount quotes the field so the runtime receives the complete path
- **AND** a runtime or devcontainer template without verified comma quoting fails validation closed
