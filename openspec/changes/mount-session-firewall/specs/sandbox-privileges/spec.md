## ADDED Requirements

### Requirement: Direct containers apply the current session's firewall policy

For an enabled firewall, the launcher SHALL supply a private, read-only session policy. Setup SHALL stop before the workload runs if policy is missing, invalid or unsupported by the image. A change only to runtime firewall rules SHALL take effect without an image rebuild.

#### Scenario: Two runs reuse one compatible image

- **WHEN** the runs specify different extra domains with `--no-build`
- **THEN** each run applies only its own policy, even when they overlap in time

#### Scenario: A required policy is unavailable

- **WHEN** a firewall-enabled session has no usable policy or selects an image expecting baked-in rules
- **THEN** startup fails before the session command runs, with a rebuild hint for an incompatible image
