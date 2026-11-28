# session-artifact-discovery Specification

## Purpose
Expose the project, workspace, and native output destinations for direct sandbox sessions.

## Requirements

### Requirement: Session records expose project and workspace identity

The existing registry SHALL expose each direct session's ID, canonical project
path, absolute workspace path and nullable selected Git branch or jj bookmark.
The workspace identity SHALL remain available after teardown. Existing session
identity fields and JSON list output SHALL continue to be usable.

#### Scenario: Concurrent sessions select different bookmarks

- **WHEN** two sessions run for the same project with different jj bookmarks
- **THEN** their records report the same canonical project path and distinct session IDs, workspace paths and bookmarks

#### Scenario: Session uses the project directly

- **WHEN** a direct run uses the project without a selected branch or bookmark
- **THEN** the record identifies that workspace and has a null bookmark

### Requirement: Session records advertise native artifact destinations

The registry SHALL expose absolute host paths for the configured native agent
log, supported readable transcript and file summary as they become known.
Unavailable or disabled artifacts SHALL have null paths. A configured path MAY
appear before the file exists. The registry SHALL distinguish a stdout summary
from an unconfigured summary. Existing explicit destinations and the existing
native output layout SHALL remain supported.

#### Scenario: Headless log is available during execution

- **WHEN** a deterministic headless Bash run emits a complete line and then waits
- **THEN** the line can be read before completion at the native log path advertised by the registry

#### Scenario: Explicit paths and a supported transcript

- **WHEN** a headless run uses custom file destinations and produces a readable transcript
- **THEN** the advertised log, transcript and summary paths identify the files actually written

#### Scenario: Unavailable files and stdout summary

- **WHEN** a session runs without native logging or a readable transcript and requests `--json-summary -`
- **THEN** the log, transcript and file summary paths are null and the summary destination identifies stdout

### Requirement: Registry cleanup preserves user-selected output

Project-sandbox SHALL document native log buffering, agent formats, sidecar
conventions and retention. Removing a registry record SHALL leave user-selected
native output files and their sidecars in place.

#### Scenario: Registry entry is removed

- **WHEN** registry maintenance removes a record whose log and summary paths were supplied by the user
- **THEN** the log, its readable sidecar and the summary are still present
