# Egress sidecar (`--egress sidecar`)

`--egress sidecar` sends all of a sandbox's Internet traffic through the
runtime's **global** [Squid](https://www.squid-cache.org/) sidecar. The sidecar
filters by **hostname**, not by IP address. The default `--egress firewall` mode
resolves each allowed domain once at start-up and pins the addresses. That
breaks when CDNs rotate addresses, admits unrelated hosts that share an IP, and
cannot express wildcards. Sidecar mode avoids those problems:

- Every request is checked against a hostname allowlist, with `*.example.com`
  wildcards, and names are resolved per request.
- For HTTPS, the TLS SNI must match the CONNECT host, and non-TLS bytes in a
  tunnel are dropped.
- IP-literal destinations and ports other than 443 (HTTPS) and 80 (HTTP) are
  refused.
- In direct mode, hosts that resolve to private, loopback, link-local or cloud
  metadata addresses are refused, and so are hosts that resolve into
  `203.0.113.0/24`, the range of Apple `container`'s localhost alias.
- GitHub repository access is blocked. The Copilot CLI still works through a
  narrow Copilot profile.
- An existing corporate proxy can sit behind the sidecar as its parent.

The mode is opt-in. Firewall mode is unchanged and remains the default.

- [Choosing an egress mode](#choosing-an-egress-mode) · [How it works](#how-it-works)
- [Linux hosts](#linux-hosts) · [Colima](#colima)
- [Policy](#policy) · [Extra mount validation](#extra-mount-validation) · [Managing the sidecar](#managing-the-sidecar)
- [GitHub repository access is blocked](#github-repository-access-is-blocked) · [Copilot profile](#copilot-profile)
- [Local services](#local-services) · [Parent proxy](#parent-proxy)
- [Troubleshooting denials](#troubleshooting-denials) · [Verification](#verification)

```bash
project-sandbox-egress allow add pypi.org      # once, for every sidecar sandbox
project-sandbox --agent claude --egress sidecar .
```

Sidecar mode works on Apple `container` (1.4.1 or later), Docker Desktop,
Podman machine, Docker Engine (rootful) and rootless Podman on a Linux host.
Rootless Docker is rejected before any container work:

```
--egress sidecar does not support rootless Docker: its network namespace cannot
reach a sidecar on host loopback, and the setup is untested. Sidecar mode works
on Apple container, Docker Desktop, Docker Engine (rootful), Podman machine and
rootless Podman; use --egress firewall here.
```

## Choosing an egress mode

| | Firewall (default) | Sidecar (`--egress sidecar`) | Your own proxy (`--internet-proxy`) |
|---|---|---|---|
| Policy | Domains pinned to IPs at start | Hostnames per request, wildcards | Whatever the proxy enforces |
| Where policy lives | Flags per launch (`--extra-domain`) | One global `egress.toml` | The proxy |
| Live changes | Relaunch | `project-sandbox-egress allow add` | The proxy's own tooling |
| Lifecycle | None | One sidecar per runtime, managed by `project-sandbox-egress` | Managed by you |
| Combine with a corporate proxy | — | `[egress.upstream] url` | It is the proxy |
| GitHub | `--allow-github` | Blocked (Copilot profile only) | The proxy |

Use firewall mode when a session needs only a few fixed domains or GitHub. Use
the sidecar for one hostname policy that many sandboxes share. Use
`--internet-proxy` when an existing filtering proxy should decide on its own
(see [Internet proxy](internet-proxy.md)). The sidecar can also put a local
allowlist in front of such a proxy ([Parent proxy](#parent-proxy)).

## How it works

```
 sandbox (default network)                      host                       sidecar (default network)
 HTTP(S)_PROXY=http://host.docker.internal:3129
 firewall: DROP, admit the sidecar endpoint ──▶ 127.0.0.1:3129 ──publish──▶ squid :3128 ──▶ Internet / parent
           + this session's local services  ──▶ 127.0.0.1:8787, :11434 (agent proxy, Ollama)
```

Each runtime has **one** sidecar container, `project-sandbox-egress`. It
publishes Squid's port on exactly one host address, on `[egress.sidecar] port`
(default `3129`; 3128 is often taken by a host Squid). On most runtimes that
address is host loopback; on Docker Engine it is the default bridge's gateway
(see [Linux hosts](#linux-hosts)).

A sidecar-mode sandbox is a firewall-mode sandbox with an Internet proxy: it is
launched exactly as with `--internet-proxy http://127.0.0.1:3129`.

- **Firewall.** The sandbox's firewall drops everything except TCP to the
  sidecar endpoint and to the local services this session uses. It admits no
  DNS and fails closed when it cannot enforce IPv6. This is the same
  `internet-proxy` firewall policy as firewall mode with `--internet-proxy`.
- **Proxy variables.** `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy` and
  `https_proxy` are `http://host.docker.internal:3129`. `NO_PROXY` keeps the
  same local-service entries as in firewall mode.
- **Reaching the sidecar.** The sandbox reaches the published port through the
  runtime's local-service forwarding: the
  [localhost alias](apple-container-dns.md) on Apple `container`, and the
  `host.docker.internal` host alias on Docker Desktop and Podman machine. On
  Linux hosts see [Linux hosts](#linux-hosts). Concurrent sandboxes share the
  one published port.
- **Started on demand.** A sidecar-mode launch starts the sidecar if it is not
  running and ready, replacing a stopped one (for example after a reboot), and
  reuses it otherwise. Concurrent launches serialize on a lock, so only one
  starts it. Before the sandbox starts, the launch checks that the endpoint
  answers from the host. The sidecar keeps running when sessions end; stop it
  with `project-sandbox-egress down`.
- **Live changes.** Allowlist edits apply to the running sidecar without a
  restart (`squid -k reconfigure`; established tunnels survive). A launch also
  applies hand edits of the allowlist.
- **Restart-only changes.** The upstream, the Copilot profile, the port, the
  resource limits and a newer sidecar image need a restart. A launch warns and
  names each field, then keeps using the running sidecar, because an implicit
  restart would break every other sandbox. The port is the exception: the
  sandbox's firewall is built for the configured port, so a launch fails until
  you run `project-sandbox-egress restart`.
- **Limits.** The sidecar runs with `--memory` and `--cpus` from
  `[egress.sidecar]` (default `256M` and 1). On Docker and Podman its runtime
  log is capped at 10 MB.

Host state lives in `$XDG_STATE_HOME/project-sandbox/egress/<runtime>/` (mode
0700). It holds:

- the rendered Squid config and the CA under `sidecar/`;
- a `state.json` cache;
- the lock, pid, port and log of the Apple relay or the Docker Engine parent
  forwarder;
- each running session's sandbox inputs under `sessions/<id>/`.

Sidecar mode cannot be combined with `--no-firewall` or `--runtime chroot`.

The first sidecar start builds a small Alpine/Squid image
(`project-sandbox-egress-sidecar:<hash>`). Switching a project between
`--egress firewall` and `--egress sidecar` rebuilds the sandbox image once,
because the firewall and entrypoint scripts differ between the modes.

## Linux hosts

| Runtime | Sidecar network | Published on | Sandbox reaches it via | Local services |
|---|---|---|---|---|
| Docker Engine (rootful) | default `bridge` | `<docker0 gateway>:3129`, e.g. `172.17.0.1:3129` | `host.docker.internal` → gateway (`--add-host`), no listener | `linux-bridge-forwarder` |
| Rootless Podman, pasta | pasta, private address `198.18.0.2` | `127.0.0.1:3129` | pasta `-T,3129:3129`, `host.docker.internal` → `127.0.0.1` | pasta `-T` |
| Rootless Podman, slirp4netns | default | `127.0.0.1:3129` | `host.docker.internal:host-gateway` (Podman 5.0+) | same |
| Rootless Docker | — | — | rejected | — |

- **Docker Engine.** The sidecar publishes on the gateway of Docker's default
  bridge (`docker network inspect bridge`), not on loopback: it does not answer
  on `127.0.0.1:3129`. Every sandbox maps `host.docker.internal` to the gateway,
  and the firewall admits `<gateway>:3129` only. No bridge forwarder listens
  for the sidecar port, so concurrent sandboxes share it. Ollama and a loopback
  `--agent-proxy` use firewall mode's shared bridge forwarder on the gateway,
  which concurrent sessions also share.
  `up` checks that `<gateway>:<port>` is free. The gateway is recorded in
  `state.json` as a restart input: when it changes, `status` reports drift
  (`published address (Docker's default bridge gateway)`) and a launch fails
  until `project-sandbox-egress restart`. `status` and `doctor` show the
  endpoint as `172.17.0.1:3129 (Docker's default bridge gateway)`.
- **Rootless Podman with pasta.** The sidecar runs on the same pasta network
  argument as firewall-mode builds and sessions
  (`pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1`) and publishes `127.0.0.1:3129`.
  Each sandbox's pasta network forwards exactly the sidecar port and this
  session's local-service ports to host loopback (`-4,-T,3129:3129,…`).
- **Host firewalls.** On Docker Engine, a host firewall such as ufw that drops
  traffic from containers to the host blocks the gateway. The sandbox's
  firewall then reports the sidecar as unreachable, with a hint naming ufw.
  This case is untested.

## Colima

On `--runtime colima` the sidecar and sandboxes share the Colima VM and Squid is
reached over a private Docker network (`egress:3128`), not a published port;
`[egress.sidecar] port` does not apply. The sandbox network gives the VM no
address, so it reaches only the sidecar (Docker Engine 28 or later in the VM).
See [Runtimes](runtimes.md#egress).

Apple `container` keeps the published endpoint. Its `--internal` networks are
host-only: a sandbox on one still reaches every Mac service that listens on all
interfaces, and every Mac loopback service through the `host.docker.internal`
alias (`203.0.113.113`). The sandbox firewall therefore stays the containment
boundary there.

### Containment by runtime

| Runtime | Containment enforced by | Sandbox firewall | Sandboxes reach one another |
|---|---|---|---|
| Apple `container` | the sandbox firewall | always on | no: each firewall drops new connections both ways |
| Colima | the network (`psbx-sandbox`, no VM address); the firewall is optional defense in depth | off by default (containment verified); `--sandbox-firewall` turns it on | yes, while their firewalls are off; and every declared service |
| Docker Desktop | the sandbox firewall | always on | no |
| Podman machine | the sandbox firewall | always on | no |
| Docker Engine | the sandbox firewall | always on | no |
| rootless Podman | the sandbox firewall | always on | no |

Apple `container` stays firewall-level because a sandbox on its internal network
still reaches the Mac (above). Closing that needs packet-filter rules on the Mac.

### Sandbox firewall

On Colima, sidecar-mode containment comes from the network: a sandbox on
`psbx-sandbox` has no route to the Internet, the Mac, the VM or the metadata
address, with or without its own firewall. The firewall adds defense in depth:
default-deny, admitting only the sidecar's address on port 3128 and on each
declared service port.

```bash
project-sandbox --runtime colima --egress sidecar --sandbox-firewall ...
project-sandbox --runtime colima --egress sidecar --no-sandbox-firewall ...
```

- **Default.** Off: Colima's containment is verified by the isolated check of
  `scripts/e2e-colima.py`, which every run of that suite repeats.
  `--sandbox-firewall` turns the firewall on for a session. A runtime whose
  containment isn't verified keeps the firewall on, says so at launch, and
  refuses `--no-sandbox-firewall`.
- **Off.** The sandbox gets no `NET_ADMIN` or `NET_RAW`. The firewall step
  still runs: it installs nothing, but revokes its one-shot `sudo` rule before
  the agent starts, so the agent can never run it, or anything else, as root.
- **Who decides.** The host writes the decision and the service ports into the
  read-only per-session mount (`/project-sandbox-firewall/policy.json`). The
  firewall step reads only that file, never the environment, and aborts on a
  missing or malformed one.
- **No rebuild.** Both settings and every `service add` use the same image:
  service ports reach the firewall through the session input.
- The flags are accepted only with `--runtime colima --egress sidecar`. Every
  other sidecar runtime always runs the sandbox firewall.

## Policy

The policy is `$XDG_CONFIG_HOME/project-sandbox/egress.toml` (usually
`~/.config/project-sandbox/egress.toml`). It is the **only** policy: there is no
per-launch policy flag. In sidecar mode these flags are rejected, each with the
command or key to use instead: `--extra-domain`, `--internet-proxy`,
`--ca-cert`, `--allow-github` and `--copilot-host`. Without the file, built-in
defaults apply.

```toml
[egress]
allow = ["pypi.org", "files.pythonhosted.org", "*.npmjs.org"]

[egress.copilot]
enabled = false            # required for --agent copilot

[egress.upstream]          # optional parent proxy
url = "https://proxy.corp.example:8443"
ca_cert = ["~/corp-root-ca.pem"]   # relative paths: next to egress.toml

[egress.ca]
lifetime_days = 7          # 1 to 30

[egress.sidecar]
port = 3129                # published on 127.0.0.1 only; 1024 to 65535
memory = "256M"
cpus = 1

[egress.services]          # Colima only: Mac loopback HTTP services
ollama = { port = 11434 }  # name: lowercase, digits, inner hyphens
agent-proxy = { port = 4000 }   # 1024 to 65535, unique, not 3128
```

- **Effective allowlist:** `allow`, plus the provider hosts of every supported
  agent (Anthropic, OpenAI), which are always allowed, plus the Copilot profile
  when it is enabled. `project-sandbox-egress allow list` shows it. The sidecar
  is shared, so these provider hosts are available to every session using it,
  regardless of agent. For different policies, users can manage separate
  [internet-proxy-locally](https://github.com/pkrusche/internet-proxy-locally)
  instances and use [Internet proxy mode](internet-proxy.md).
- **Out of the sandbox's reach:** `egress.toml` and the state directory (which
  holds the CA key) must lie outside the project, the worktree, `.git`/`.jj`
  and every `--mount` source. This is checked after resolving symlinks.
  Mounting `~/.config` or `~/.local/state` into a sidecar sandbox is rejected,
  as is mounting any individual file or subdirectory within the sidecar state
  tree. Read-only mounts are subject to the same exclusion.
- **Strict validation:** hostnames are validated strictly. IP literals, bare
  `*`, and wildcards over a single label such as `*.com` are rejected. Unknown
  keys are an error.
- **Wildcard scope:** `*.example.com` matches `example.com` itself as well as
  its subdomains. Validation does not consult a public suffix list, so a
  multi-label public suffix such as `*.co.uk` is accepted and can allow a very
  broad set of unrelated hosts. Choose wildcard entries accordingly.
- **`--dry-run`** prints the policy, the effective allowlist, the CA plan and
  the published endpoint. A read-only `inspect` shows whether the sidecar would
  be started or reused and what differs. It writes no file, generates no key
  and creates nothing:

```bash
project-sandbox --dry-run --no-build --runtime docker --agent bash \
  --egress sidecar . python:3.12-slim
```

## Extra mount validation

Every extra `--mount` must have a host bind source that the launcher can check.
Adding options such as `bind-propagation=rprivate` or `consistency=cached` does
not bypass policy or CA-key isolation. These options are preserved for the
runtime after their sources pass validation. Supported additional options are
`bind-propagation`, `bind-recursive`, `bind-nonrecursive`, and `consistency`;
acceptance by the selected runtime still depends on that runtime's support.

Mount fields use CSV quoting, matching the
[Docker CLI parser](https://github.com/docker/cli/blob/master/opts/mount.go).
Aliases (`src`, `dst`, `destination`, `ro`) and option-name casing are normalized.
For a comma in a path, quote the entire field, including `source=`:

```bash
project-sandbox --egress sidecar --agent bash \
  --mount 'type=bind,"source=/host/cache,shared",target=/cache,bind-propagation=rprivate' \
  ./project python:3.12-slim
```

Duplicate fields (including aliases), malformed quoting, empty paths, unsupported
options, and non-bind types such as named volumes are rejected. In particular,
volume drivers and `volume-opt=device=...` cannot smuggle a host path past the
check. Fully modeled source/target shorthand without `type` is rendered as an
explicit bind mount; mounts with additional passthrough options must specify
`type=bind` so the runtime cannot interpret them as volumes. These checks also
run during dry-runs, before sidecar inspection or generation.

## Managing the sidecar

`project-sandbox-egress` manages the sidecar of one runtime. Every subcommand
takes `--runtime` (default: the runtime `project-sandbox` would select).

```bash
project-sandbox-egress up                      # start it now (launches do this too)
project-sandbox-egress status                  # state, endpoint, drift, CA, relay
project-sandbox-egress status --json
project-sandbox-egress allow list              # effective allowlist, providers marked
project-sandbox-egress allow add pypi.org '*.npmjs.org'
project-sandbox-egress allow remove pypi.org
project-sandbox-egress service list            # declared services (Colima)
project-sandbox-egress service add ollama 11434
project-sandbox-egress service remove ollama
project-sandbox-egress reload                  # apply a hand-edited egress.toml
project-sandbox-egress log --denied --since 10m
project-sandbox-egress log --denied --since 2026-11-06T10:42:13
project-sandbox-egress log --follow
project-sandbox-egress restart                 # apply restart-only changes
project-sandbox-egress restart --new-ca        # also rotate the CA
project-sandbox-egress down                    # stop it and delete its CA
```

- `allow add|remove` and `service add|remove` edit `egress.toml` and keep
  comments and other keys. They re-validate the whole file before replacing
  it, and apply the change to a running sidecar without a restart. An invalid
  edit leaves the file unchanged.
- `up` fails before creating anything when the configured port is taken on
  the host, and names `[egress.sidecar] port`.
- `down` and `restart` do not check for users. Running sidecar-mode sandboxes
  lose their connections; after a `restart` to a new port, relaunch them.
- Exit codes: 0 success, 1 operational failure, 2 usage error.

`project-sandbox doctor` shows a read-only status line per runtime (see
[doctor](doctor.md)).

### Concurrent policy changes

Policy edits lock the canonical `egress.toml` path across runtimes for the whole
read, validation, edit, and atomic replacement. Concurrent additions and removals
therefore preserve each other's changes. Editing through a symlink preserves
the link and updates its target; relative CA paths resolve beside that target.

Launches, `up`, `reload`, and `restart` acquire the policy lock before the runtime
lock and reread the current file. Both locks stay held until application finishes.
A launch delayed by an image build cannot restore a revoked host from its earlier
snapshot. A file created or removed since preflight is also reflected; an invalid
current file aborts before sidecar mutation. Status and dry-runs remain read-only.

An edit applies to the selected runtime. Other running runtimes pick it up at
their next launch or explicit reload. Sidecar startup or reload can delay edits
for all runtimes. If a reload fails, or the command exits after saving but before
applying, the saved policy remains; retry `reload` and check its exit status.
Hand edits do not acquire these advisory locks: avoid overlapping them with CLI
edits and run `reload` afterward.

When revocation must end existing tunnels, restart the sidecar and affected
sessions rather than relying on an immediate cutoff of open connections. A
sidecar restart can interrupt other sessions that share it.

## Plain HTTP

An ordinary allowlisted host may receive plain HTTP on port 80 without a
separate HTTP exception, subject to the sidecar's other destination checks.
The intercepted Copilot token-exchange host is an exception: plain HTTP to it
is denied. Plain HTTP does not encrypt requests or responses, so credentials
and other contents can be observed or changed in transit. Use HTTPS when the
service supports it.

## GitHub repository access is blocked

Sidecar mode does not admit GitHub repository hosts: `github.com`,
`api.github.com`, `uploads.github.com`, `codeload.github.com`,
`gist.github.com`, and the `raw`, `gist`, `media`, `objects`, `github-cloud`
and `release-assets` hosts under `githubusercontent.com`.

- They cannot be added through `allow` or `project-sandbox-egress allow add`,
  including by a covering wildcard such as `*.githubusercontent.com`.
- `--allow-github` and an `[egress.github]` table are rejected.
- `git clone`/`fetch`/`push` against GitHub, `gh`, archive downloads and REST
  calls fail inside the sandbox. That is the intended behaviour.

If a session needs GitHub, use firewall mode with `--allow-github`.
Per-repository read/write access for sidecar mode is not yet implemented; see
[ROADMAP.md](../ROADMAP.md) for current egress sidecar follow-ups.

This is a host-based blocklist, not a guarantee that every possible GitHub
endpoint or route is covered. As an additional control against repository
writes, use the recommended fine-grained GitHub token with only the **Copilot
Requests** permission; see [Copilot token setup](usage.md#github-copilot).

## Copilot profile

`[egress.copilot] enabled = true` admits only what the Copilot CLI needs.
`--agent copilot` requires it. When the policy or the running sidecar lacks it,
the launch fails before the sandbox starts and names the key. The profile was
measured with the `copilot-egress` e2e suite (see below):

- `api.individual.githubcopilot.com`, plus the `business` and `enterprise`
  counterparts. These are spliced, so Copilot's model traffic is never
  intercepted.
- `api.github.com`, **intercepted**. Only `/copilot_internal/…` (the
  entitlement check) passes; every other path gets a
  `project-sandbox-egress: path-not-allowed` 403. The CLI fails without this
  host, so it cannot simply be left out.

The Copilot path rule covers the whole `/copilot_internal/` prefix, not just
the paths observed in captures, and does not restrict HTTP methods. Requests
under that prefix can therefore reach GitHub beyond the captured entitlement
checks, subject to the existing ambiguous-path checks and GitHub's own
authorization. This preserves compatibility with Copilot changes but does not
provide a strict allowlist of individual operations.

For spliced HTTPS, the sidecar checks the CONNECT hostname and TLS SNI but does
not inspect encrypted HTTP hosts, paths, or methods. It cannot rule out domain
fronting where the destination server accepts a different encrypted HTTP host;
what happens after the TLS connection is established also depends on the
destination's own enforcement.

The CLI's update check (`/repos/github/copilot-cli/releases`), its telemetry
(`telemetry.<plan>.githubcopilot.com`) and its experiment assignments
(`exp.<plan>.githubcopilot.com`) are blocked on purpose. Copilot works without
them. `--copilot-host` tenants (`<tenant>.ghe.com`) are not supported
in sidecar mode.

### The sidecar CA

Interception needs a CA. It belongs to the sidecar, not to a session:

- EC P-256, `pathlen:0`, named `project-sandbox egress <runtime>`, valid for
  `[egress.ca] lifetime_days` (default 7, at most 30).
- Name-constrained to `github.com` and its subdomains. Squid mimics GitHub's
  `*.github.com` certificate names, so the constraint cannot be narrower.
- Reused across sidecar restarts while it has at least 2 days left and its
  constraints match the Copilot setting; otherwise `up` and `restart` generate
  a new one. `restart --new-ca` always does.
- The private key stays in
  `$XDG_STATE_HOME/project-sandbox/egress/<runtime>/sidecar/` (mode 0600). It
  is mounted read-only into the sidecar only, and deleted by
  `project-sandbox-egress down`.
- Only the public certificate is mounted into the sandbox, at
  `/project-sandbox-egress/ca.pem`. The firewall step adds it to the system
  trust store at start-up, and the entrypoint exports `SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE` and `NODE_USE_SYSTEM_CA=1`. It is never baked into an
  image, so rotating the CA does not rebuild the sandbox image.
- While interception is active, a launch warns when the CA expires within 2
  days (run `project-sandbox-egress restart`) and refuses to start a sandbox
  once it has expired.

Without the Copilot profile nothing is intercepted. The CA is then constrained
to the reserved name `invalid` and is not mounted into the sandbox at all.

**Clients with their own trust store** only matter for `api.github.com`, and in
sidecar mode only the Copilot CLI talks to that host. If you point another
client at it:

- **Java:** import `/project-sandbox-egress/ca.pem` into the keystore (`keytool
  -importcert -cacerts`).
- **Python with a pinned `certifi`** (some virtualenvs): set
  `REQUESTS_CA_BUNDLE`/`SSL_CERT_FILE` (already exported), or use
  `pip-system-certs`.
- **Chromium/NSS:** add the certificate with `certutil` to `~/.pki/nssdb`.

## Local services

On every runtime except Colima, local services work as in firewall mode, and
the sidecar is not involved:

- A loopback `--agent-proxy` and Ollama (`--agent pi --pi-ollama`) are forwarded
  into the sandbox with the runtime's local-service strategy, at
  `host.docker.internal:<port>`. A service that listens only on the host's
  `127.0.0.1` works.
- A remote `--agent-proxy` is admitted as in firewall mode with
  `--internet-proxy`: a direct, port-scoped firewall destination. Model traffic
  does not pass through the sidecar.

### Colima: services through the sidecar

A Colima sandbox has no path to the Mac, so the sidecar serves the Mac's
loopback HTTP services. Declare each one once, in `[egress.services]`:

```bash
project-sandbox-egress service add ollama 11434 --runtime colima
project-sandbox-egress service list --runtime colima
```

- **Routing.** The sidecar listens on `egress:<port>` on the internal network
  and relays every request on that port to the same port on the Mac, through
  `host.lima.internal`. It is a Squid reverse proxy for that one service:
  - plain HTTP only;
  - `CONNECT` is refused, and an absolute URI is served by the service, never
    forwarded elsewhere;
  - responses stream (model tokens, server-sent events) and are never cached;
  - the service sees `Host: localhost`.

  Proxy-aware clients reach it directly too, because `NO_PROXY` lists `egress`.
  The forward proxy (`egress:3128`) still denies the Mac's address.
- **Live changes.** `service add` and `service remove` reload a running
  sidecar without a restart. After a removal, requests already in flight may
  complete.
- **Shared by every sandbox.** Every Colima sidecar-mode sandbox on the profile
  reaches every declared service, whichever launch needed it.
- **The Mac sees `127.0.0.1`.** Every relayed request arrives from the Mac's
  own loopback, so a service can't tell sandboxes, or other clients in the VM,
  apart. It must rely on its own authentication.
- **Ollama has no authentication.** Once `ollama` is declared, any sidecar
  sandbox on the profile can use the Mac's models.
- **Per-session access.** Use `--egress firewall` (or another runtime) when a
  session must reach a service that other sandboxes must not.
- **Health.** `project-sandbox-egress status` and `project-sandbox doctor`
  probe each service from inside the sidecar, and name any whose Mac port
  doesn't answer.
- **The Mac's address** (`host.lima.internal`, usually `192.168.5.2`) is read
  when the sidecar starts. If it changes, `status` reports it as needing
  `project-sandbox-egress restart`.

On other runtimes, `[egress.services]` is accepted and ignored:
`service list --runtime docker` says the services apply only in Colima sidecar
mode.

## Parent proxy

With `[egress.upstream] url`, the sidecar sends every allowed request to that
proxy (Squid `cache_peer` with `never_direct`) and never goes direct. The
sidecar enforces the local allowlist in front of it. Changing the upstream
needs `project-sandbox-egress restart`.

```toml
[egress.upstream]
url = "https://proxy.corp.example:8443"
ca_cert = ["~/corp-root-ca.pem"]
```

- **Trust:** the sidecar uses `ca_cert` for an HTTPS parent and for
  re-originated `api.github.com` traffic. The file is also installed into each
  sandbox's system trust at container start, so spliced traffic that the
  corporate proxy intercepts validates. It is never baked into an image.
- **Hostname-only policy:** in parent mode the sidecar does not resolve names
  itself, because corporate networks often resolve external names only at the
  proxy. The private and metadata address checks are therefore skipped;
  IP-literal and port denials still apply. **The parent may reach intranet
  hosts, and the hostname allowlist is then the only thing between the agent
  and them.** The parent must enforce any desired address restrictions; the
  sidecar cannot verify the address it resolves. Keep the allowlist tight.
- **Reaching the parent:** a parent on host loopback is reached at
  `host.docker.internal` on every runtime, and never becomes reachable from
  sandboxes. Docker Desktop, Podman machine and the Linux runtimes dial a
  remote parent directly. On Apple `container`, a remote parent is reached
  through a host-loopback relay that uses the host's VPN routes and DNS.
- **Loopback parent on rootless Podman:** the sidecar's pasta network also
  forwards the parent's port (`-T,3128:3128` for `http://127.0.0.1:3128`), and
  `host.docker.internal` maps to `127.0.0.1` in the sidecar. Sandboxes do not
  get this port, so `host.docker.internal:3128` is refused there.
- **Loopback parent on Docker Engine: the parent forwarder.** A detached host
  process owned by the sidecar (`egress_relay --forward`) listens on
  `<gateway>:<free port>`, accepts a connection only from the sidecar's address
  on the default bridge (for example `172.17.0.2`, read with `docker inspect`
  after the sidecar starts), and connects to `127.0.0.1:<parent port>`. Any
  other peer is closed before anything is connected (`refused peer <ip>` in
  `relay.log`). The sidecar maps `host.docker.internal` to the gateway, and
  Squid's parent is `host.docker.internal:<forwarder port>`. Sandboxes have no
  firewall rule for that port. Every cold start restarts the forwarder,
  because the sidecar's address may change; a launch restarts a forwarder that
  died, and a forwarder that had to move to another port is followed with a
  reload. `status` shows `Parent forwarder: 172.17.0.1:<port>, accepts only the
  sidecar at 172.17.0.2`.
- **The Apple relay** is a detached host process owned by the sidecar, so it
  outlives the session that started it. It starts with the sidecar and stops
  with `down`. A launch restarts a relay that died. If its port was taken
  meanwhile, the relay moves to a free port and the sidecar follows without a
  restart.
- **Not supported:** proxy authentication. A 407 from the parent fails the
  request.

## Troubleshooting denials

Denied CONNECTs are **reset**: the client sees "connection reset" or "TLS
handshake failed", not an HTTP error. Squid would otherwise answer `200` and
then fail inside TLS. Plain-HTTP and intercepted requests get a 403 page that
reads `project-sandbox-egress: <cause>`.

At the end of each session, the CLI prints how many requests the sidecar
denied during the session, with the command that lists them. The count covers
**all** sandboxes and other clients of the sidecar (measured on the sidecar's
clock), not only this one:

```
Egress: the sidecar denied 3 requests during this session (all sandboxes on this sidecar).
  List them: project-sandbox-egress log --denied --since 2026-11-06T10:42:13
```

Squid access records contain the destination host, HTTP method and result, SNI
and TLS handling, error and denial cause, upstream peer, and client address.
URL user information, request paths and queries, and request headers are
omitted. `project-sandbox-egress log` also redacts the URI field when reading
older records. Existing runtime logs retain what their previous configuration
recorded.

`status` and `status --json` report `configured_revision` for the reloadable
configuration rendered from `egress.toml`, and `applied_revision` for the last
configuration confirmed ready on the running sidecar. When running, the
configured revision uses the active values of restart-only settings. Versions
without recorded state report the applied revision as unavailable.
`reload`, `allow`, and live `service` updates report the applied revision
after success. A successful reload can leave restart-only drift outstanding.
A failed reload leaves the last confirmed revision in place.

`log --denied` prints each denial with its time, target, cause and attribution
(local policy or upstream proxy). Its `client` address is the runtime's port
forwarder, not a sandbox, so denials cannot be attributed to individual
sandboxes; that is on the [roadmap](../ROADMAP.md).

| Cause | Meaning | Remedy |
|---|---|---|
| `host-not-allowed` | Not on the allowlist | `project-sandbox-egress allow add <host>` |
| `ip-literal` | Destination given as an IP address | Use a hostname |
| `port-not-allowed` | CONNECT to a port other than 443, or plain HTTP to a port other than 80 | — |
| `private-address` | Allowed name resolves to a private or metadata address (direct mode) | — |
| `sni-mismatch` | TLS SNI missing or different from the CONNECT host | Fix the client |
| `non-tls-tunnel` | Non-TLS bytes inside a CONNECT tunnel | — |
| `path-not-allowed` | Path outside the Copilot profile on `api.github.com` | Expected for repository APIs |
| `plain-http-intercepted` | `http://api.github.com` | Use HTTPS |
| `HTTP 403`/`407` (upstream proxy) | The parent proxy refused the request | Change the parent's policy |

**Known limitation:** an allowlisted name that resolves to a private address
(direct mode) gets `200` before the TLS failure, because that check waits for
DNS. No upstream connection is made, and the denial is logged as
`private-address`.

Other problems:

- **The port is taken.** `up` or the first launch fails and names
  `[egress.sidecar] port`. Stop the other listener or choose another port.
- **The launch says the sidecar publishes another port.** `egress.toml` sets a
  different port than the running sidecar uses. Run
  `project-sandbox-egress restart`.
- **The sidecar is not ready within 30 s.** The error includes the last 20 lines
  of the sidecar's log. Check that the image built, and on Podman that the
  machine is running.
- **The firewall reports the Internet proxy as unreachable on Apple
  `container`.** Set up the [localhost alias](apple-container-dns.md).
- **The firewall reports the sidecar as unreachable on Docker Engine.** A host
  firewall (ufw, firewalld) may drop container traffic to the `docker0`
  gateway; allow TCP from Docker's bridges to `<gateway>:3129`.
- **`--egress sidecar` fails with "does not support rootless Docker".** Use the
  rootful Docker daemon, rootless Podman, or `--egress firewall`.
- **A launch warns about restart-only differences.** `egress.toml` or the
  installed version changed something the running sidecar picks up only on a
  restart. Run `project-sandbox-egress restart` when no sandbox needs it.

## Verification

Two opt-in e2e suites cover this mode. See the
[development guide](development.md).

- `scripts/run-e2e-tests.sh --only egress-sidecar` (not billable) runs real
  sessions and checks each policy probe both from inside the sandbox and in the
  sidecar log. A CONNECT denial passes only on zero bytes followed by a close
  or reset; a timeout or an unreachable sidecar fails. A second session turns
  the Copilot profile on and probes the intercepted `api.github.com`: an
  allowed path reaches GitHub, a denied path and plain HTTP get labelled 403
  pages, and a foreign or missing SNI and raw tunnels fail. The suite also
  covers parent chaining through an intercepting fixture
  proxy, a local service that listens only on host loopback, and the shared
  sidecar: two concurrent sandboxes, reuse across launches, a live `allow add`,
  and `down`.
- `scripts/run-e2e-tests.sh --only copilot-egress` (billable) captures the
  Copilot CLI's hosts and paths, verifies the Copilot profile, and checks that
  GitHub repository access stays blocked. It then runs a Copilot session and
  the same repository probes through the real sidecar with the Copilot profile
  on.
