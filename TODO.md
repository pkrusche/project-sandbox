# TODO - outstanding items for next release

Unimplemented items from before 2026-11-17 are in [ROADMAP.md](ROADMAP.md).

## Agentgateway trace grouping

Consider an opt-in per-session `traceparent` to group all requests in one
Jaeger trace, and record its trace ID in the sandbox session record.
Agentgateway v1.7.0 uses the incoming trace ID. Jaeger shows a missing-parent
warning when the client supplies a synthetic parent ID without exporting its
span.
