## ADDED Requirements

### Requirement: Ordinary firewall pins are scoped to the requested service

For a named agent, the firewall SHALL limit implicit provider pins to its selected provider families. Ordinary provider and extra-domain pins SHALL admit TCP 443 by default. A different port or a non-public destination SHALL require an explicit, port-scoped rule.

#### Scenario: A named agent uses one provider

- **WHEN** a Codex session requests its default provider with no extra domains
- **THEN** the launcher adds only that provider family's pins, each on TCP 443

#### Scenario: A hostname has mixed public and private answers

- **WHEN** an ordinary extra domain resolves to both public and private addresses
- **THEN** only public addresses are admitted on the requested port, and the launcher reports the excluded addresses
