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

The workspace, build context, and user-supplied mount sources SHALL be
checked for overlap with private implicit mount storage, CLI session inputs,
and host locks. With sidecar egress the launcher SHALL also protect the
active egress policy and sidecar state tree.

#### Scenario: Read-only bind contains protected storage

- **WHEN** a user asks to bind an ancestor of the sidecar state tree read-only in sidecar mode
- **THEN** the launcher rejects the launch before starting the sidecar or sandbox

#### Scenario: Bind source is redirected into private storage

- **WHEN** a user bind's resolved source lies inside private launcher storage
- **THEN** the launcher refuses the mount

#### Scenario: Dry-run validates explicit mounts

- **WHEN** a user previews a sidecar launch with an invalid mount
- **THEN** validation fails before sidecar inspection or generation
