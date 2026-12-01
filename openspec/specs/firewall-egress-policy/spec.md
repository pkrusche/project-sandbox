# firewall-egress-policy Specification

## Purpose
Defines which destinations, ports and providers the direct (non-sidecar) firewall admits for a session, and how the user authorizes destinations beyond the defaults.

## Requirements

### Requirement: Ordinary firewall pins are scoped to the requested service

Claude, Codex, and Copilot SHALL select Anthropic, OpenAI, and GitHub respectively. OpenCode, Pi, and Bash SHALL select no provider by default. The CLI SHALL offer combinable `--allow-anthropic`, `--allow-openai`, and `--allow-github` flags uniformly across agents. When no provider is selected and there is no agent proxy, the CLI SHALL warn and proceed.

#### Scenario: A named agent uses one provider

- **WHEN** a Codex session requests its default provider with no extra domains
- **THEN** the launcher adds only that provider family's pins, each on TCP 443

#### Scenario: A multi-provider agent selects providers

- **WHEN** an OpenCode session in firewall mode specifies `--allow-anthropic --allow-openai`
- **THEN** both provider families are selected

#### Scenario: No provider is selected

- **WHEN** a Bash session in firewall mode has no provider opt-in and no agent proxy
- **THEN** the launcher warns and allows the session to proceed without implicit provider pins

### Requirement: Ordinary egress accepts public TCP endpoints

Provider and `--extra-domain` pins SHALL admit only public addresses on TCP 443. A repeatable `--allow-destination HOST:PORT` option SHALL admit public addresses on the specified TCP port. Dedicated Ollama, agent proxy, Internet proxy, and sidecar endpoints SHALL continue to use their own rules.

#### Scenario: A hostname has mixed public and private answers

- **WHEN** an ordinary extra domain resolves to both public and private addresses
- **THEN** only public addresses are admitted on the requested port, and the launcher reports the excluded addresses

#### Scenario: An explicit public destination uses a custom port

- **WHEN** `--allow-destination example.com:8443` is specified
- **THEN** public addresses resolved for that host are admitted on TCP 8443, and non-public answers are excluded and reported

#### Scenario: GitHub and Copilot defaults are limited to HTTPS

- **WHEN** a firewall session selects GitHub or runs Copilot with a GHE.com tenant
- **THEN** its GitHub and applicable tenant pins admit only public TCP 443 by default and do not automatically admit SSH
