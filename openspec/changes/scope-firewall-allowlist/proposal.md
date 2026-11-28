## Why

An ordinary provider or extra-domain DNS pin can admit every port at the resolved address. A provider needed by one agent can also become reachable by another.

## What Changes

Scope direct firewall rules by selected provider, destination and TCP port. Require explicit authorization for private endpoints.

## Capabilities

### New Capabilities

- `firewall-egress-policy` defines ordinary provider and extra-domain pins in firewall mode.
