## ADDED Requirements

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
