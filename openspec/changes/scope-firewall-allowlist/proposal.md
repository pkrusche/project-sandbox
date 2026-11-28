## Why

An ordinary provider or extra-domain DNS pin admits every protocol and port at the resolved address, accepts private DNS answers, and gives every agent every provider's hosts.

## What Changes

Scope direct firewall rules by selected agent/provider, destination and TCP port (defaulting ordinary pins to TCP 443 and public addresses), requiring explicit authorization for other ports or private endpoints.

## Non-goals

- Sidecar allowlist rules (managed separately via `egress.toml`).
- Per-hostname isolation on shared CDN IP addresses (inherent limit of IP-level firewalls).
- Changing dedicated proxy or Ollama endpoint rules.

## Capabilities

### New Capabilities

- `firewall-egress-policy` defines ordinary provider and extra-domain pins in firewall mode.
