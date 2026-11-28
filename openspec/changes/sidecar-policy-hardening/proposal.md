## Why

Squid's access-log format includes the request URL. Operators also need to tell which policy the running sidecar has actually applied after an edit.

## What Changes

Redact request details at the source and expose the applied policy revision through the existing management commands.

## Capabilities

### Modified Capabilities

- `egress-sidecar` limits sensitive fields in access logs.
- `egress-sidecar-management` identifies the applied and on-disk policies.
