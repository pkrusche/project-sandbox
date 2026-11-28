## Why

Most CLI firewall rules are baked into the image. Reusing that image with different network options can apply an earlier session's rules.

## What Changes

Mount the current CLI policy read-only from private session storage. Keep privileged initialization in the image. Reject an incompatible prebuilt image before it can run the workload.

## Capabilities

### Modified Capabilities

- `sandbox-privileges` defines how direct container launches supply firewall policy.
