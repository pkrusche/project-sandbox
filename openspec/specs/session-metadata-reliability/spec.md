# session-metadata-reliability Specification

## Purpose
Define caller correlation, host launcher identity, and reliable publication of session records and summaries.

## Requirements

### Requirement: Direct sessions accept optional opaque caller correlation

Accepted direct invocations SHALL accept `--caller-id ID` and persist the
validated value in the record and any requested summary. The CLI SHALL
document and enforce encoding and length limits. The value SHALL NOT be used
as a path, command input, authorization credential or uniqueness key.

#### Scenario: Concurrent jobs select their own correlation values

- **WHEN** two runs use the same project and pass different valid caller IDs
- **THEN** each record and its summary echo the matching value

#### Scenario: Duplicate and invalid values

- **WHEN** two accepted runs share a valid caller ID
- **THEN** each has its own session ID and can execute independently
- **AND** an invocation with an invalid caller ID is rejected before launch

### Requirement: Discovery distinguishes verified launchers from reused PIDs

The registry SHALL retain the launcher PID and record host process-start
identity and a boot identifier where available. Discovery SHALL distinguish
verified, gone and unknown launcher identity using platform-appropriate
checks. A stored PID alone SHALL NOT authorize signalling. Legacy records and
unavailable process information SHALL remain readable.

#### Scenario: Launcher PID is reused

- **WHEN** the stored PID exists but its available start or boot identity differs from the recorded identity
- **THEN** discovery reports the recorded launcher gone and retains its last persisted phase

#### Scenario: Launcher identity is unavailable

- **WHEN** a live PID is recorded but its identity cannot be proved on this host
- **THEN** discovery reports uncertain launcher identity and the PID cannot authorize signalling

### Requirement: JSON publication is atomic and additive

The runtime SHALL publish record and file summary updates using a temporary
file in the destination directory followed by atomic replacement. New payloads
SHALL provide a documented schema version, UTC timestamps and explicit nulls
for unavailable values. Existing keys, list shape, status meanings and CLI
result behavior SHALL be preserved. Readers SHALL tolerate legacy records,
unknown fields and absent optional fields.

#### Scenario: Readers poll throughout publication

- **WHEN** readers repeatedly open a session record as the launcher updates it and read a summary destination while it is replaced
- **THEN** every published file they observe parses as a complete JSON object

#### Scenario: Legacy and current records coexist

- **WHEN** discovery encounters an unversioned record alongside a versioned record with extra fields
- **THEN** both can be read through the established JSON listing interface

### Requirement: Publication failures are visible and discovery excludes sensitive payloads

Publication failures SHALL emit a sanitized launcher diagnostic identifying the
affected output. A failed JSON write SHALL preserve existing
execution behavior and any previous complete destination. When writable, the
record SHALL report summary publication failure independently of agent and
launcher status. Discovery and publication diagnostics SHALL exclude
credentials, environment dumps and prompts.

#### Scenario: Registry becomes unwritable

- **WHEN** a session cannot create or replace its registry record
- **THEN** the launcher emits a clear stderr diagnostic and preserves otherwise applicable execution behavior

#### Scenario: Summary publication fails after agent success

- **WHEN** replacement at the configured file destination fails after a successful agent run
- **THEN** the launcher reports the failure to stderr and the writable terminal record reports failed summary publication
- **AND** the previous complete summary, if any, is preserved

#### Scenario: Discovery with sensitive launch inputs

- **WHEN** the launcher uses a configured credential and prompt
- **THEN** the generated discovery snapshot and publication diagnostics contain neither value
