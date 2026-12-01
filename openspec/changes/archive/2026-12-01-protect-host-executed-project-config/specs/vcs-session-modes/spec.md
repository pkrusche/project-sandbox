# Spec Delta

## MODIFIED Requirements

### Requirement: The caller selects the metadata access mode

The CLI SHALL accept `--vcs-access full|read-only|hidden`, defaulting to
`full`. The setting SHALL govern access to VCS metadata in direct sandbox sessions.

#### Scenario: Full mode

- **WHEN** the flag is omitted or set to `full`
- **THEN** the sandbox can read and write repository metadata, except that `.git/hooks/` and `.git/info/` are read-only, the metadata directories cannot be renamed, and repository config is locked or restored as the host-executed config protection specification requires

#### Scenario: Read-only mode

- **WHEN** the caller selects `read-only` for a supported repository layout
- **THEN** the sandbox can read existing VCS metadata, including any external metadata the launcher mounts, while those mounts reject writes
- **AND** project files remain writable

#### Scenario: Hidden mode

- **WHEN** the caller selects `hidden` for a supported layout
- **THEN** existing root metadata is covered by empty read-only mounts and external VCS metadata is omitted from the session's mounts
