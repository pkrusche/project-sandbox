## ADDED Requirements

### Requirement: Operators can identify policy revisions

After an apply, the management CLI SHALL identify the revision in use. Read-only status, including JSON, SHALL distinguish applied configuration from current file contents and identify unapplied changes.

#### Scenario: A reload fails after the file was edited

- **WHEN** a running sidecar retains its previous configuration
- **THEN** status still identifies the last applied revision and reports the on-disk change or validation error
