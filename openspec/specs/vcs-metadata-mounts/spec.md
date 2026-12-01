# vcs-metadata-mounts Specification

## Purpose
Defines how sessions in the full and read-only VCS access modes derive the Git and jj metadata mounts they add, so that no pointer file an agent can write chooses a mount source or target.

## Requirements

### Requirement: Branch-session metadata mounts come from host-known paths
For `--branch` sessions, every Git or jj metadata mount SHALL have a source and target computed from the main repository's path and the session workspace's path. No source or target SHALL be read from a file inside the workspace or the repository's metadata. Derived targets SHALL be checked against protected container system paths.

#### Scenario: Planted jj workspace pointer
- **WHEN** a jj `--branch` workspace's `.jj/repo` file was changed to `/usr/local/bin` and a new session for that bookmark starts
- **THEN** the launch is refused before a container starts, naming the file, and no mount targets `/usr/local/bin`

#### Scenario: Planted gitfile in a read-only branch session
- **WHEN** a kept Git `--branch` worktree's `.git` file was changed to name another directory, and a `read-only` session for that branch starts
- **THEN** the launch is refused before a container starts, naming the file, and that directory is not mounted

#### Scenario: Unchanged layout
- **WHEN** a jj or Git `--branch` session starts on a layout the host created and nothing changed it
- **THEN** the session gets the same metadata mounts as before this change

#### Scenario: Derived mount overlaps a container system path
- **WHEN** the branch layout would mount a jj store at `/opt/.jj/repo`
- **THEN** the launch is refused naming the target

#### Scenario: Hidden session does not mount external stores
- **WHEN** a `hidden` `--branch` session's layout would place a jj store at `/opt/.jj/repo`
- **THEN** the launch proceeds, because hidden sessions mount no external store, and the host pointers are still checked

### Requirement: The jj Git backend must be the repository's own
A jj store's `git_target` SHALL resolve to the main repository's own `.git` directory or name the internal `git` directory relative to `.jj/repo/store`. Other values SHALL refuse the launch before a container starts.

#### Scenario: Planted absolute git_target
- **WHEN** the main repository's `.jj/repo/store/git_target` names a host directory outside the repository, and a jj `--branch` session starts
- **THEN** the launch is refused naming `git_target`, and that directory is not mounted

#### Scenario: Default colocated repository
- **WHEN** `git_target` holds the relative path jj writes for a colocated repository
- **THEN** the session starts and mounts the repository's `.git`

#### Scenario: Non-colocated repository
- **WHEN** `git_target` holds the relative `git` path from `jj git init --no-colocate`
- **THEN** the session uses the existing `.jj/repo` mount for the backend

### Requirement: In-place metadata mounts are limited to VCS metadata
In `read-only` sessions without `--branch`, a pointer-derived mount source SHALL be a Git directory or a jj store and SHALL NOT overlap protected host locations. Relative pointers SHALL resolve from the corresponding metadata location inside the container. Absolute pointers outside `/workspace` SHALL match their host source paths. Targets SHALL NOT overlap protected container system paths.

#### Scenario: Gitfile pointing at a credential directory
- **WHEN** the project's `.git` file names `~/.ssh` and a `read-only` session starts
- **THEN** the launch is refused naming the `.git` file, and nothing is mounted from `~/.ssh`

#### Scenario: Linked worktree of another repository
- **WHEN** the project is a Git worktree whose `.git` file names that repository's `.git/worktrees/<name>`
- **THEN** a `read-only` session mounts it read-only as before

#### Scenario: Relative workspace metadata pointer
- **WHEN** jj or Git writes a relative pointer to a shared store or a registered worktree entry outside the checkout
- **THEN** a `read-only` session mounts the validated metadata where that relative pointer resolves inside the container

#### Scenario: Target under a system path
- **WHEN** a pointer resolves to a valid jj store but would place it at a target under `/usr`
- **THEN** the launch is refused naming the target
