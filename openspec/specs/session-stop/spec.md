# session-stop Specification

## Purpose
Request graceful shutdown of a verified sandbox session and report evidence of runtime termination.

## Requirements

### Requirement: Session stop targets only a verified session resource

`project-sandbox sessions stop SESSION_ID` SHALL request graceful shutdown
through a verified launcher or native runtime target. The command SHALL
verify the identity at the side effect and SHALL NOT signal a process based
solely on a stored PID or stop a container based solely on a stored name.
Forced cleanup SHALL require an explicit request. Existing SIGTERM behavior
and applicable workspace capture and retention safeguards SHALL remain
available.

#### Scenario: Recorded launcher PID has been reused

- **WHEN** the session's launcher PID now belongs to an unrelated process and no runtime target can be verified
- **THEN** the command reports unresolved identity without signalling the process or stopping any container

#### Scenario: The verified launcher receives a graceful shutdown request

- **WHEN** a matching live session is stopped through its verified launcher
- **THEN** the launcher enters shutdown and attempts its applicable workspace finalization

### Requirement: Stop reconciles runtime state and tolerates repeated requests

The command SHALL confirm the runtime resource stopped or is absent before
reporting successful termination. A missing launcher alone SHALL NOT
establish termination. The command SHALL report progress or an unresolved
state if termination cannot be confirmed and SHALL leave execution and
capture evidence intact. Repeated requests SHALL be safe.

#### Scenario: Orphan with a verified live container

- **WHEN** the launcher is gone and the matching runtime identifies a verified live container
- **THEN** stop requests graceful cleanup of that container
- **AND** it confirms termination only once the runtime provides the evidence

#### Scenario: Runtime cannot confirm an orphan stopped

- **WHEN** the launcher is gone and the recorded runtime is inaccessible
- **THEN** stop reports unresolved termination and leaves the last known execution and workspace information intact

#### Scenario: Stop is repeated during or after cleanup

- **WHEN** the same session receives another stop request
- **THEN** the caller learns whether shutdown remains in progress or termination is confirmed without targeting another resource
