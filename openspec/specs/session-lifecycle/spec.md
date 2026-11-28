# session-lifecycle Specification

## Purpose
Expose the phases, execution outcomes, and finalization results of direct sandbox sessions.

## Requirements

### Requirement: Accepted sessions are discoverable during preparation

The launcher SHALL allocate one session ID after initial validation of an
accepted direct invocation. It SHALL attempt to publish a `preparing` record
before expensive credential, image or workspace preparation, and SHALL update
that same record when identities and artifact destinations become known. Dry
runs, build-only invocations and devcontainer generation SHALL create no session
record.

#### Scenario: Preparation blocks before the agent starts

- **WHEN** an accepted direct run waits for image preparation and its registry is writable
- **THEN** discovery returns the session with phase `preparing` and a null exit code
- **AND** the same session ID is visible in phase `executing` after a successful start

#### Scenario: Dry run previews an agent invocation

- **WHEN** the user requests a dry run
- **THEN** session discovery has no new record and no output files or runtime resources are created

### Requirement: Phase and outcome are independently observable

The registry SHALL expose the applicable `preparing`, `executing`,
`stopping`, `finalizing` and `finished` phases with UTC timestamps. It SHALL
distinguish preparation failure, agent failure, timeout, interruption and rate
limit, retaining the legacy status values and effective CLI exit behavior.
Unavailable exit values SHALL be null. A discovery-time orphan finding SHALL
preserve the last observed phase and SHALL NOT claim that the runtime stopped.

#### Scenario: Timeout is distinguishable from an ordinary exit code

- **WHEN** one headless command exits 124 and another is stopped by the timeout handler
- **THEN** both retain effective exit code 124 and only the timed-out run reports a timeout outcome and passes through `stopping`

#### Scenario: Launcher receives SIGTERM during execution

- **WHEN** an active launcher handles SIGTERM
- **THEN** it reports `stopping` and an interruption outcome, and attempts applicable finalization before publishing `finished`

#### Scenario: Launcher dies abruptly

- **WHEN** the launcher disappears before finalization
- **THEN** readers can report the orphan finding while the last persisted phase and available evidence remain intact

### Requirement: Terminal records reflect completed finalization attempts

The launcher SHALL attempt applicable workspace capture, cleanup and configured
summary publication before writing a terminal record. It SHALL report
finalization and summary publication results independently of the execution
outcome and exit code. The configured summary SHALL include available
finalization status, capture evidence and sanitized cleanup errors alongside
existing result fields. A captured revision SHALL be reported only when
verified for that run.

#### Scenario: Workspace capture succeeds after the agent exits

- **WHEN** a successful deterministic command changes a Git or jj workspace and finalization is held open
- **THEN** the session remains `finalizing`
- **AND** after capture and summary publication, the `finished` record reports the verified captured revision

#### Scenario: Workspace capture fails after agent success

- **WHEN** the agent exits zero but workspace capture fails
- **THEN** the terminal record preserves the execution result, reports capture failure and leaves the captured revision null

#### Scenario: Preparation fails before execution

- **WHEN** preparation fails after the initial record was published
- **THEN** the launcher attempts applicable cleanup and the requested summary
- **AND** the terminal record indicates preparation failure and has no agent exit code
