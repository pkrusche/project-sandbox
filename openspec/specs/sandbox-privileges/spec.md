# Sandbox firewall privileges

## Purpose

Limit the firewall helper's privileged execution to container initialization.

## Requirements

### Requirement: Firewall initialization is a one-shot operation

The root-owned firewall helper SHALL use a fixed system path, run from `/`,
and execute its Python helpers in isolated mode. It SHALL use an atomic
container-local guard to refuse concurrent or repeated attempts and retain
the guard if setup fails.

#### Scenario: Two initialization attempts

- **WHEN** two callers attempt to initialize the firewall in one container
- **THEN** at most one proceeds with installation

#### Scenario: A failed initialization is retried

- **WHEN** firewall setup fails after taking the initialization guard
- **THEN** subsequent attempts in that container fail and the sandbox workload does not start from the failed initialization

### Requirement: Successful setup removes the firewall sudo rule

The firewall helper SHALL remove its dedicated passwordless sudo rule before
reporting successful initialization. The supported way to reinitialize it is to
create a fresh container.

#### Scenario: Agent attempts to initialize the firewall again

- **WHEN** a workload tries to call the helper through sudo after successful setup
- **THEN** the firewall's setup-specific sudo authorization is unavailable

#### Scenario: Colima skips the sandbox firewall

- **WHEN** the Colima sidecar launch uses the firewall-off decision provided by the host
- **THEN** the startup step still revokes its dedicated sudo rule

### Requirement: Direct containers apply the current session's firewall policy

For an enabled firewall, the launcher SHALL supply a private, read-only session policy. Setup SHALL stop before the workload runs if policy is missing, invalid or unsupported by the image. A change only to runtime firewall rules SHALL take effect without an image rebuild.

#### Scenario: Two runs reuse one compatible image

- **WHEN** the runs specify different extra domains with `--no-build`
- **THEN** each run applies only its own policy, even when they overlap in time

#### Scenario: A required policy is unavailable

- **WHEN** a firewall-enabled session has no usable policy or selects an image expecting baked-in rules
- **THEN** startup fails before the session command runs, with a rebuild hint for an incompatible image
