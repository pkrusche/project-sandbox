# VCS session modes

## Purpose

Control the sandbox's runtime access to existing Git and Jujutsu metadata while
allowing the agent to edit project files.

## Requirements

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

### Requirement: Restricted mounts require a supported layout

The CLI SHALL reject restricted modes when the runtime cannot protect the
metadata layout, when existing metadata uses unsupported links or nested
repositories, or when an extra mount can defeat the restriction.

#### Scenario: Git worktree on Apple container

- **WHEN** a restricted Apple container session would require a bind mount of a Git pointer file
- **THEN** the launcher rejects the layout before starting the sandbox

#### Scenario: Extra mount exposes protected metadata

- **WHEN** a user mount overlaps the workspace or exposes or overrides a protected metadata path in a restricted session
- **THEN** the launcher rejects the mount

### Requirement: Branch sessions own their workspaces through capture

A `--branch` session SHALL hold an exclusive lease for the branch or bookmark
and resolved workspace through finalization. The host SHALL capture edits to
the branch or bookmark without merging them into the original working copy.
Restricted sessions SHALL refuse automatic capture when the initial root VCS
metadata layout has changed, or when a `.git` or `.jj` entry exists below the
workspace root.

#### Scenario: Workspace or bookmark is already in use

- **WHEN** another session tries to use the same branch, bookmark, or resolved workspace while its lease is held
- **THEN** the launch reports that it is already in use

#### Scenario: Metadata layout changed

- **WHEN** a restricted branch session ends with added, removed, or type-changed root metadata
- **THEN** the host leaves the workspace for inspection and skips automatic capture

#### Scenario: Restricted session leaves a nested repository

- **WHEN** a `read-only` or `hidden` branch session ends with a `.git` or `.jj` directory, file, or symlink below the workspace root
- **THEN** the host names that path, leaves the workspace for inspection, and skips automatic capture

#### Scenario: A Git index lock is present

- **WHEN** the host detects an existing Git index lock during worktree setup or capture
- **THEN** it reports the lock path and preserves the lock and worktree

### Requirement: Host Git finalization disables fsmonitor

Git calls made by the host worktree implementation SHALL disable
`core.fsmonitor` and repository hooks, and host commits SHALL skip commit
verification hooks, as the host command execution specification requires.
Filter and diff drivers and signing programs remain governed by the
repository and host configuration.

#### Scenario: The repository configures fsmonitor

- **WHEN** the host captures changes from a Git branch session
- **THEN** the capture's Git commands do not execute the configured fsmonitor program
