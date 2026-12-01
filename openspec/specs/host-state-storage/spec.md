# Host state storage

## Purpose

Keep session secrets and implicit mount sources in private host storage, and
protect host writes to generated files from links in the checkout.

## Requirements

### Requirement: CLI inputs have private per-session storage

The CLI SHALL stage each session's agent configuration, forwarded credential
files, and headless prompt under its own directory in
`$XDG_STATE_HOME/project-sandbox/session-inputs`, with `~/.local/state` as
the default state directory. It SHALL use private directories and secret
files, mount session inputs read-only, and remove its own directory
on normal exit, startup failure, or handled interrupt.

#### Scenario: Two launches share one checkout

- **WHEN** the same project has two active CLI sessions
- **THEN** each session uses distinct input files and cannot replace the other's inputs through its mounts
- **AND** ending one session removes only its own input directory

#### Scenario: The host launcher is killed

- **WHEN** the launcher terminates without running its cleanup
- **THEN** its input files may remain on the host

#### Scenario: A caller supplies API keys for a container run

- **WHEN** a run uses `--no-forward-credentials --api-key-env NAME`
- **THEN** Apple `container` reads the key from a mode-0600 environment file in the private session directory
- **AND** on Docker, Colima, and Podman the runtime inherits the value from the launcher and its command line contains only the variable name

### Requirement: Generated writes are link-safe

The launcher SHALL open managed parent directories without following symlinks
and write generated files through those open directories. It SHALL atomically
replace output files and set their mode before publication. Managed generation
in `.project-sandbox` SHALL apply these checks. On macOS,
the launcher can canonicalize the system `/tmp`, `/var`, and `/etc` aliases.

#### Scenario: Directory symlink

- **WHEN** a managed subdirectory of the checkout points outside the checkout
- **THEN** the CLI rejects generation without writing through that link

#### Scenario: Output leaf link

- **WHEN** a generated output file is a symlink or hard link
- **THEN** the new output replaces the directory entry without modifying the previous link target

### Requirement: Generation prepares CLI assets without starting a session

On a non-dry-run container invocation without an agent, prompt, or `--build-only`,
the CLI SHALL generate the Dockerfile, entrypoint, firewall script, and non-secret
agent configuration under `.project-sandbox`. It SHALL skip credential staging,
image builds, and sandbox startup.

#### Scenario: Prepare a fresh checkout

- **WHEN** the user runs `project-sandbox PROJECT BASE_IMAGE`
- **THEN** the generated files are ready for a later CLI build and the launcher prints the available agent commands
- **AND** session discovery has no new record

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

### Requirement: Session records and logs preserve their respective locations

The CLI SHALL put its default headless run logs under the project's
`.project-sandbox/sessions` directory. It SHALL honor explicit `--log` and
`--json-summary` paths. The per-session discovery record SHALL use the user's
`$XDG_STATE_HOME/project-sandbox/sessions` directory and advertise the configured
output destinations as specified in [session artifact discovery](../session-artifact-discovery/spec.md).

#### Scenario: Launcher supplies explicit output paths

- **WHEN** a headless launch supplies `--log` and `--json-summary`
- **THEN** the native log and file summary go to the requested locations and the session record identifies their absolute paths

### Requirement: Dry runs leave host state untouched

A CLI dry-run SHALL describe planned inputs and mounts without generating files,
copying credentials, or creating implicit mount sources.

#### Scenario: Fresh state directory

- **WHEN** a user previews a run before private storage has been initialized
- **THEN** the preview leaves both the project and the private storage directories unchanged

### Requirement: Generated default and built-in flavor assets have a private source

Default and built-in flavor image builds SHALL obtain generated assets from a fresh build context in host-controlled private storage outside the project. Built-in flavor builds SHALL stage the project inputs used by the flavor with their relative paths and with the same effective ignore rules. The launcher SHALL keep staged project files separate from its generated assets and SHALL leave the project untouched by build asset generation.

#### Scenario: A built-in flavor has stale generated files in its checkout

- **WHEN** the CLI builds a built-in flavor image and a stale `.project-sandbox` directory exists in the project or selected worktree
- **THEN** the build uses fresh launcher assets from the private context and leaves the stale directory untouched

### Requirement: Custom Dockerfile builds use the selected project context

Builds using `--dockerfile` SHALL preserve the caller's context layout and ignore-file behavior. The launcher SHALL supply its generated build assets from the project's `.project-sandbox` directory within that context.

#### Scenario: A project supplies a custom Dockerfile

- **WHEN** the CLI builds with `--dockerfile`
- **THEN** it uses the project root or the selected `--docker-context` as the build context and supplies launcher-generated assets through `.project-sandbox`
