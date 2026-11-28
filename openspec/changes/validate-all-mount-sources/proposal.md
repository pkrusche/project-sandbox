## Why

A firewall-mode launch can expose sidecar state through a bind. An extra mount can also cover files the image uses during privileged startup.

## What Changes

Apply the existing source checks to sidecar storage in every egress mode. Protect startup paths and workspace masks from user mounts. Use the same checked paths when generating devcontainers.

## Capabilities

### Modified Capabilities

- `mount-validation` extends bind source, target and encoding checks.
