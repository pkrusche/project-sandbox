# session-inspection Specification

## Purpose
Provide read-only lookup of a single local sandbox session by its registry ID.

## Requirements

### Requirement: A known session can be inspected directly as JSON

`project-sandbox sessions show SESSION_ID --json` SHALL look up the exact ID
in the local registry without enumerating sessions. It SHALL return one JSON
object using the same record and liveness semantics as list. Inspection SHALL
leave persisted state untouched. `sessions list --json` SHALL remain available.

#### Scenario: Inspect a known session

- **WHEN** a client requests a known ID with `--json`
- **THEN** stdout contains exactly the corresponding session object and the command exits 0

### Requirement: Lookup failures have clean JSON-mode diagnostics

An unknown ID or unreadable or invalid record SHALL cause exit 1. An invalid
ID argument SHALL cause exit 2. Both failures SHALL leave stdout empty and
write a diagnostic to stderr. Lookup SHALL remain confined to the registry
and reject unsafe file targets.

#### Scenario: Session ID is unknown

- **WHEN** the requested valid ID has no record
- **THEN** stdout is empty and stderr explains the missing session with exit 1

#### Scenario: The ID contains a directory traversal

- **WHEN** a caller supplies a path traversal as a session ID
- **THEN** the CLI rejects the argument with exit 2 without reading outside the registry
