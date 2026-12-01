# TODO

Longer-term work and runtime verification notes are in the [roadmap](ROADMAP.md).

## Open runtime verification

- [ ] Run the `config-protection` e2e suite on Linux Docker and Podman, and on
  Colima's QEMU driver (only VZ with virtiofs has been verified).
- [ ] Verify the hooks of a non-colocated jj backend
  (`.jj/repo/store/git/hooks/`) in a container runtime. A live chroot session
  on 2026-11-30 showed them read-only and the backend `config` restored and
  reported.
- [ ] Mount session firewall policy: verify concurrent sessions with different
  policies on one image under Colima, in both Colima modes.
- [ ] Scope firewall destinations: run the IPv6 sysctl fallback (needs an image
  or kernel without `ip6tables`) and verify IPv6 on Colima.
- [ ] Mount validation: Docker and rootless Podman refuse comma paths;
  accepting them needs a positive roundtrip test first.

## Open test coverage

- [ ] Add a CLI test asserting that `Host-executed config changes` is printed
  after the egress-denial summary. This needs a mocked `--egress sidecar`
  launch; the order is currently fixed only by the teardown code in `cli.py`.

## Deferred follow-up decisions

| Priority / Area | Decision |
| --- | --- |
| P2 state and history | Move all default-managed logs, generated build inputs and bookkeeping outside the project into private state storage; preserve explicitly user-selected output paths. There are no live legacy sessions to accommodate. Claude history now requires `--persist-agent-history`. |
| P2 sidecar operations | Detect a changed `egress.toml` before a CLI edit is written; abort without overwriting and ask the user to retry. External editors do not participate in the lock, so detection alone cannot eliminate every race. Revocation that must end existing tunnels can use a sidecar and session restart; immediate tunnel termination is not required. Target private, owner-accessible shared sidecar logs retained until user removal across runtimes; assess expiry or a purge command as a follow-up. |

Squid 6 implements `%rp` from the request path, which can contain query text.
The sidecar logs the host and cause and omits the path until a query-free value
can be produced before emission.
[Squid format implementation](https://github.com/squid-cache/squid/blob/v6/src/format/Format.cc)

## Agentgateway trace grouping

Consider an opt-in per-session `traceparent` to group all requests in one
Jaeger trace, and record its trace ID in the sandbox session record.
Agentgateway v1.7.0 uses the incoming trace ID. Jaeger shows a missing-parent
warning when the client supplies a synthetic parent ID without exporting its
span.

## Session observability runtime verification

Run deterministic Bash sessions across the supported Linux and macOS
host/runtime combinations without LLM calls.

- [ ] Verify live artifact discovery, existing launch flags and list JSON
  consumers, and retention of explicit output when a registry entry is removed.
- [ ] Verify caller correlation and launcher identity through existing and
  versioned monitoring paths, including the scheduler v0.2 fallback.
- [ ] Verify SIGTERM, timeouts, and abrupt launcher death with isolated state.
  Check terminal capture evidence and legacy status and exit-code handling.
- [ ] Verify target ownership, graceful stop, and evidence of termination on
  supported runtimes. Record which combinations can confirm termination.
