# session-history Specification

## Purpose
Defines which history from earlier sessions a sandbox can see, which history a session may persist for later sessions, and how the user opts in to persisted agent history.

## Requirements

### Requirement: Agent history is neither exposed nor persisted by default
Without `--persist-agent-history`, no session, interactive or headless and whatever the agent, SHALL mount the project's persisted Claude history (`~/.claude/projects`: transcripts and memory). The agent SHALL still be able to write history inside the session, and those writes SHALL NOT persist after the container is removed.

#### Scenario: Interactive session without the flag
- **WHEN** an interactive Claude session starts without `--persist-agent-history` in a project with persisted history
- **THEN** none of the persisted transcripts or memory files are visible in the sandbox, and the session start output says that history is not kept and names the flag

#### Scenario: Headless session without the flag
- **WHEN** a headless Claude session starts without `--persist-agent-history`
- **THEN** no persisted history is mounted

#### Scenario: Writes during the session
- **WHEN** Claude writes a transcript or memory file during a session without `--persist-agent-history`
- **THEN** the write succeeds inside the session, and after the session ends the persisted history on the host is byte-identical to its state before the session

### Requirement: Persisted agent history is an explicit opt-in
With `--persist-agent-history`, interactive and headless sessions SHALL mount the project's persisted Claude history read-write, and changes SHALL persist for later sessions that also pass the flag. `--dry-run` SHALL state whether agent history is persisted. Existing persisted history SHALL be kept on the host when sessions run without the flag.

#### Scenario: Opt-in session
- **WHEN** a session runs with `--persist-agent-history` and Claude writes a memory file
- **THEN** the file is present in the persisted history after the session, and the next session with the flag sees it

#### Scenario: Earlier history returns with the flag
- **WHEN** sessions ran without the flag after history was persisted, and a later session passes `--persist-agent-history`
- **THEN** the earlier persisted history is visible unchanged

#### Scenario: Dry-run reports the mode
- **WHEN** `--dry-run` is used, with or without `--persist-agent-history`
- **THEN** the output states whether agent history is persisted, and no history directory is created

### Requirement: Shell history persists for interactive sessions only
Interactive sessions SHALL persist bash history, read-write, in private host storage, independent of `--persist-agent-history`. Headless sessions SHALL NOT mount shell history.

#### Scenario: Interactive shell history
- **WHEN** a user runs commands in an interactive session and starts another interactive session later
- **THEN** the earlier commands are in the new session's bash history

#### Scenario: Headless session
- **WHEN** a headless session runs
- **THEN** no shell history is mounted
