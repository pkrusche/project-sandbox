# Spec Delta

## MODIFIED Requirements

### Requirement: Implicit history and masks use private mount storage

The launcher SHALL place history and empty workspace masks under
`$XDG_STATE_HOME/project-sandbox/mounts`, keyed by the canonical project path
where persistence is required. It SHALL verify ownership, permissions, and
directory type and mount only authorized leaves. Empty masks SHALL be read-only.

#### Scenario: Interactive and headless history

- **WHEN** an interactive CLI session starts
- **THEN** it receives a writable shell history mount
- **AND** interactive and headless sessions receive the writable Claude project history mount only with `--persist-agent-history`
- **AND** headless sessions receive no shell history mount

#### Scenario: Legacy repository paths

- **WHEN** a repository supplies `.project-sandbox/history` or `.project-sandbox/workspace-mask`
- **THEN** the launcher sources those mounts from private host mount storage

#### Scenario: Concurrent sessions mask the same checkout

- **WHEN** two sessions mount the same workspace
- **THEN** each covers `/workspace/.project-sandbox` with its own empty read-only directory
- **AND** normal teardown removes only the ending session's mask
