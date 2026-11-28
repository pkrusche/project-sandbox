# Generated devcontainer environment

## Purpose

Describe the Docker-compatible development environment generated for IDE users.

## Requirements

### Requirement: Firewall-compatible container flows generate devcontainer configuration

The CLI SHALL generate `.devcontainer/devcontainer.json` in container flows
that support devcontainer generation, including ordinary firewall-mode launch
and generation-only invocations. Chroot and sidecar egress SHALL skip generation.

#### Scenario: Generate a regular devcontainer

- **WHEN** a user runs project-sandbox without a session command in the ordinary container flow
- **THEN** it generates a Docker-compatible devcontainer configuration for the project with `/workspace` as the working folder and `agent` as the remote user

#### Scenario: Sidecar or chroot

- **WHEN** a user selects sidecar egress or chroot
- **THEN** the CLI does not render a devcontainer for that invocation

### Requirement: Devcontainer setup validates host inputs and provisions the container

The generated configuration SHALL run a host initialization helper to validate
implicit mount sources. Its post-start command SHALL initialize the firewall
when enabled and provision the agent environment. On an initialized
firewall-enabled devcontainer, users SHALL recreate the container to run
initialization again.

#### Scenario: IDE creates a firewall-enabled devcontainer

- **WHEN** an IDE opens the generated configuration and creates a new container
- **THEN** the host helper validates the mount sources and the container's startup command completes firewall initialization before agent provisioning

#### Scenario: Existing devcontainer is restarted

- **WHEN** the same firewall-enabled container is restarted and the post-start command is invoked again
- **THEN** the one-shot firewall guard refuses the second initialization
