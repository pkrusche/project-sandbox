# Host state storage

## Purpose

Keep session secrets and implicit mount sources in private host storage, and
protect host writes to generated files from links in the checkout.

## Requirements

### Requirement: CLI inputs have private per-session storage

The CLI SHALL stage each session's agent configuration, forwarded credentials,
API environment, and prompt under its own directory in
`$XDG_STATE_HOME/project-sandbox/session-inputs`, with `~/.local/state` as
the default state directory. It SHALL use private directories and secret
files, mount only the required inputs read-only, and remove its own directory
on normal exit, startup failure, or handled interrupt.

#### Scenario: Two launches share one checkout

- **WHEN** the same project has two active CLI sessions
- **THEN** each session uses distinct input files and cannot replace the other's inputs through its mounts
- **AND** ending one session removes only its own input directory

#### Scenario: The host launcher is killed

- **WHEN** the launcher terminates without running its cleanup
- **THEN** its input files may remain on the host

### Requirement: Generated writes are link-safe

The launcher SHALL open managed parent directories without following symlinks
and write generated files through those open directories. It SHALL atomically
replace output files and set their mode before publication. Managed generation
in `.project-sandbox` and `.devcontainer` SHALL apply these checks. On macOS,
the launcher can canonicalize the system `/tmp`, `/var`, and `/etc` aliases.

#### Scenario: Directory symlink

- **WHEN** a managed subdirectory of the checkout points outside the checkout
- **THEN** the CLI rejects generation without writing through that link

#### Scenario: Output leaf link

- **WHEN** a generated output file is a symlink or hard link
- **THEN** the new output replaces the directory entry without modifying the previous link target

### Requirement: Implicit history and masks use private mount storage

The launcher SHALL place history and empty workspace masks under
`$XDG_STATE_HOME/project-sandbox/mounts`, keyed by the canonical project path
where persistence is required. It SHALL verify ownership, permissions, and
directory type and mount only authorized leaves. Empty masks SHALL be read-only.

#### Scenario: Interactive and headless history

- **WHEN** an interactive CLI session starts
- **THEN** it receives writable shell and Claude project history mounts
- **AND** headless sessions receive neither history mount

#### Scenario: Legacy repository paths

- **WHEN** a repository supplies `.project-sandbox/history` or `.project-sandbox/workspace-mask`
- **THEN** the launcher sources those mounts from private host mount storage

#### Scenario: Devcontainer reopen

- **WHEN** an IDE creates a devcontainer from generated configuration
- **THEN** the host initialization helper revalidates the sources and recreates missing authorized history or empty masks before container creation

### Requirement: Session records and logs preserve their respective locations

The CLI SHALL put its default headless run logs under the project's
`.project-sandbox/sessions` directory. It SHALL honor explicit `--log` and
`--json-summary` paths. The per-session discovery record SHALL use the user's
`$XDG_STATE_HOME/project-sandbox/sessions` directory.

#### Scenario: Launcher supplies explicit output paths

- **WHEN** a headless launch supplies `--log` and `--json-summary`
- **THEN** the run outputs go to the requested locations and session discovery uses the state-directory record

### Requirement: Dry runs leave host state untouched

A CLI dry-run SHALL describe planned inputs and mounts without generating files,
copying credentials, or creating implicit mount sources.

#### Scenario: Fresh state directory

- **WHEN** a user previews a run before private storage has been initialized
- **THEN** the preview leaves both the project and the private storage directories unchanged
