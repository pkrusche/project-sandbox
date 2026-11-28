## ADDED Requirements

### Requirement: Generated CLI build assets have a private source

CLI builds SHALL obtain generated assets from host-controlled storage outside the project and any user-supplied context. They SHALL build without writing generated assets into either location.

#### Scenario: A project supplies a custom build context

- **WHEN** the CLI builds with `--docker-context` and a stale `.project-sandbox` directory exists in the context
- **THEN** the build uses the launcher's private generated assets and leaves the stale directory untouched
