# egress-sidecar Specification

## Purpose

The opt-in `--egress sidecar` mode routes a sandbox's Internet traffic through one global Squid sidecar per runtime that filters by hostname and TLS SNI instead of pinned IP addresses. It blocks GitHub repository access, admits Copilot through a narrow profile, and can chain to an upstream parent proxy.

## Requirements

### Requirement: Sidecar egress is an explicit opt-in mode
The CLI SHALL accept `--egress firewall|sidecar`, defaulting to `firewall`. With `firewall`, egress behaviour SHALL be unchanged. Sidecar mode SHALL be supported on Apple `container`, Docker Desktop, Podman machine, Docker Engine and rootless Podman on a Linux host; on rootless Docker it SHALL be rejected before any container work, naming the supported runtimes.

#### Scenario: Default mode is unchanged
- **WHEN** the user omits `--egress`
- **THEN** the rendered firewall, run argv, and environment are identical to those produced before this change

#### Scenario: Sidecar mode is selected
- **WHEN** the user runs with `--egress sidecar --runtime docker`
- **THEN** the CLI plans the sandbox behind the runtime's global sidecar, starting that sidecar first if it is not running

#### Scenario: Linux runtime
- **WHEN** `--egress sidecar` is used on Docker Engine or rootless Podman on a Linux host
- **THEN** the CLI plans the sandbox behind that runtime's global sidecar, using the runtime's published endpoint, instead of rejecting the runtime

#### Scenario: Rootless Docker
- **WHEN** `--egress sidecar` is used with a rootless Docker daemon
- **THEN** the CLI exits with an error naming the supported runtimes, and performs no container work

### Requirement: Sidecar mode rejects conflicting options
The CLI SHALL reject `--egress sidecar` before any network, key generation, or container work when combined with `--no-firewall`, `--runtime chroot`, `--extra-domain`, `--internet-proxy`, `--ca-cert`, `--allow-github` or `--copilot-host`. Each rejection SHALL name the `egress.toml` key, `project-sandbox-egress` command or egress mode to use instead.

#### Scenario: Unsupported combination
- **WHEN** `--egress sidecar` is combined with `--no-firewall` or `--runtime chroot`
- **THEN** the CLI exits with an error naming the conflict and performs no network, key, or container work

#### Scenario: Per-launch policy flags are rejected
- **WHEN** `--egress sidecar` is combined with `--extra-domain pypi.org`, `--internet-proxy URL` or `--ca-cert PATH`
- **THEN** the CLI exits with an error naming `project-sandbox-egress allow add` or the `egress.toml` upstream keys, and performs no network, key, or container work

### Requirement: The sidecar's proxy endpoint is published on the host
The global sidecar SHALL publish its proxy port on the port set by `[egress.sidecar] port` in `egress.toml` (default 3129, range 1024–65535), and on exactly one host address: the gateway address of Docker's default bridge on Docker Engine, and the host's loopback address on every other runtime. The Colima runtime is the exception and publishes no port (see "On Colima the sidecar is reached over a private network").

#### Scenario: Default endpoint
- **WHEN** the sidecar starts on Docker Desktop and `egress.toml` sets no port
- **THEN** the proxy answers on `127.0.0.1:3129` on the host and on no other host address

#### Scenario: Docker Engine endpoint
- **WHEN** the sidecar starts on Docker Engine, whose default bridge gateway is `172.17.0.1`
- **THEN** the proxy answers on `172.17.0.1:3129`, does not answer on `127.0.0.1:3129`, and two concurrent sidecar-mode sandboxes both reach it without any per-session listener for that port

#### Scenario: Rootless Podman endpoint
- **WHEN** the sidecar starts on rootless Podman with pasta
- **THEN** the proxy answers on `127.0.0.1:3129`, and each sidecar-mode sandbox reaches it through its pasta network, which forwards only the sidecar port and this session's local-service ports to host loopback

#### Scenario: Colima publishes nothing
- **WHEN** the sidecar starts on the Colima runtime
- **THEN** no host or VM port is published, and no host port availability check is made

### Requirement: Endpoint conflicts fail before use
Starting the sidecar SHALL fail before the container is created when its address and port are not free, naming `[egress.sidecar] port`; the Colima runtime publishes no port and makes no such check. A sidecar-mode launch SHALL fail before the sandbox starts when the running sidecar publishes a different address or port than the configuration and runtime require, naming `project-sandbox-egress restart`.

#### Scenario: Port taken
- **WHEN** another process listens on the sidecar's publish address and port and the sidecar is started
- **THEN** startup fails before any container is created and names `[egress.sidecar] port`

#### Scenario: Port changed while running
- **WHEN** `egress.toml` sets `port = 3140` while the running sidecar publishes 3129, and a sidecar-mode sandbox is launched
- **THEN** the launch fails before the sandbox starts and names `project-sandbox-egress restart`

### Requirement: The sandbox reaches the Internet only through the sidecar
On every runtime except Colima, a sidecar-mode sandbox SHALL be run like a firewall-mode sandbox with an Internet proxy whose endpoint is the sidecar's published endpoint. Its firewall SHALL default-deny, SHALL admit new TCP connections only to the sidecar endpoint and to each local service or remote agent proxy this session uses, and SHALL admit no DNS. It SHALL fail closed when the required IPv6 policy cannot be enforced.

#### Scenario: Direct egress is blocked
- **WHEN** a process in the sandbox connects directly to a public address or resolves a name through DNS, ignoring proxy variables
- **THEN** the connection or lookup fails

#### Scenario: Host services are not reachable
- **WHEN** a process in the sandbox connects to a host address on a port that is neither the sidecar's nor an enabled local service's
- **THEN** the sandbox firewall drops the connection

#### Scenario: Two sandboxes share the sidecar
- **WHEN** two sidecar-mode sandboxes run at the same time on one runtime
- **THEN** both reach the Internet through the same sidecar, and neither launch fails because the other holds a host port

#### Scenario: Colima defines its own containment
- **WHEN** a sidecar-mode sandbox runs on Colima
- **THEN** its containment is the one defined by "A Colima sandbox has no route out except the sidecar", not this requirement's firewall rules

### Requirement: Sidecar-mode proxy environment
Proxy environment variables SHALL point at the sidecar, and `NO_PROXY`/`no_proxy` SHALL keep the local-service bypass entries used in firewall mode.

#### Scenario: Proxy environment targets the sidecar
- **WHEN** a sidecar-mode session starts with the default port on Docker Desktop
- **THEN** `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy`, and `https_proxy` are `http://host.docker.internal:3129`, and `NO_PROXY`/`no_proxy` keep the local-service bypass entries used in firewall mode

### Requirement: Local services reach sidecar-mode sandboxes as in firewall mode
On every runtime except Colima, the agent proxy and Ollama SHALL be forwarded into the sandbox with the same per-runtime local-service strategy as in firewall mode, and the sidecar SHALL NOT forward them. A remote `--agent-proxy` SHALL be admitted as in firewall mode with an Internet proxy: as a direct, port-scoped firewall destination. On Colima, host-loopback services reach the sandbox only through the sidecar, as defined by `sidecar-local-services`.

#### Scenario: Loopback-only Ollama
- **WHEN** a sidecar-mode session with Ollama enabled starts on Docker Desktop and Ollama listens only on the host's `127.0.0.1:11434`
- **THEN** the sandbox reaches it at `host.docker.internal:11434` without going through the sidecar

#### Scenario: Remote agent proxy
- **WHEN** a sidecar-mode session starts on Docker Desktop with `--agent-proxy https://gateway.corp.example:8443`
- **THEN** the sandbox firewall admits that gateway's resolved addresses on port 8443, and the agent's model traffic does not pass through the sidecar

#### Scenario: Colima uses the sidecar
- **WHEN** a sidecar-mode session with Ollama enabled starts on Colima and `ollama` is declared on port 11434
- **THEN** no host alias is mapped into the sandbox, and it reaches Ollama at `egress:11434` through the sidecar

### Requirement: Destinations are filtered by hostname with SNI verification
The sidecar SHALL deny every request unless its destination hostname matches the effective allowlist (exact or `*.`-wildcard). For allowed CONNECTs, the sidecar SHALL peek at the TLS ClientHello and SHALL terminate the connection when the SNI is missing, is not allowlisted, or differs from the CONNECT host, or when the tunnel does not carry TLS.

#### Scenario: Unlisted host
- **WHEN** a client sends `CONNECT example.org:443` and `example.org` is not allowlisted
- **THEN** the sidecar closes the connection without responding `200 Connection established`, opens no upstream connection, and logs the cause `host-not-allowed`

#### Scenario: Wildcard host
- **WHEN** the allowlist contains `*.npmjs.org` and a client connects to `registry.npmjs.org`
- **THEN** the connection is allowed and spliced

#### Scenario: Wildcard includes its apex
- **WHEN** the allowlist contains `*.example.com` and a client connects to `example.com`
- **THEN** the wildcard also matches the apex, subject to the other destination checks

#### Scenario: Multi-label public suffix wildcard
- **WHEN** a policy supplies a wildcard over a multi-label public suffix, such as `*.co.uk`
- **THEN** hostname validation does not reject it solely because it is a public suffix

#### Scenario: SNI mismatch
- **WHEN** a client sends `CONNECT pypi.org:443` and then a ClientHello with SNI `evil.example`
- **THEN** the sidecar terminates the connection

#### Scenario: Raw tunnel
- **WHEN** a client opens an allowed CONNECT tunnel and sends non-TLS bytes
- **THEN** the sidecar terminates the connection

### Requirement: Allowlisted hosts accept plain HTTP
Ordinary allowlisted hosts SHALL continue to permit plain HTTP on port 80 without a separate HTTP exception, subject to the other destination checks; plain HTTP to an intercepted host SHALL be denied. Documentation SHALL explain that HTTP does not protect request or response contents in transit.

#### Scenario: Plain HTTP to an ordinary host
- **WHEN** the allowlist contains `example.com` and a client sends `GET http://example.com/`
- **THEN** the request is allowed on port 80, subject to the other destination checks

#### Scenario: Plain HTTP to an intercepted host
- **WHEN** a client sends a plain HTTP request to a host the sidecar intercepts
- **THEN** the request is denied

### Requirement: Unsafe destinations are denied before any upstream connection
The sidecar SHALL deny CONNECT to ports other than 443, IP-literal destinations, and (when no parent proxy is set) cloud-metadata, private, loopback and link-local resolved addresses, and resolved addresses in `203.0.113.0/24`, the range of Apple `container`'s localhost alias. All of these denials SHALL be issued before any upstream connection is made, and the sidecar SHALL record the denial cause in its access log.

#### Scenario: Metadata address
- **WHEN** a client requests `169.254.169.254` by IP, or by an allowlisted name resolving to it in direct mode
- **THEN** the sidecar denies the request without opening an upstream connection; the IP-literal request is closed without `200`

#### Scenario: Localhost alias range
- **WHEN** an allowlisted name resolves to `203.0.113.113` in direct mode on Apple `container`, where the administrator-managed alias redirects that address to the Mac's loopback
- **THEN** the sidecar denies the request without opening an upstream connection

### Requirement: Denied CONNECTs are not answered as established
Port, IP-literal and allowlist denials SHALL close the client connection without responding `200 Connection established`. A resolved-address denial (which needs a DNS lookup) MAY answer `200` before the client's TLS handshake fails, but SHALL NOT open the upstream connection.

#### Scenario: IP-literal CONNECT
- **WHEN** a sandbox sends `CONNECT 192.0.2.10:443`
- **THEN** the sidecar closes the connection without responding `200 Connection established`

#### Scenario: Private address found by lookup
- **WHEN** an allowlisted hostname resolves to a private address in direct mode
- **THEN** no upstream connection is opened, even if `200` was sent before the client's TLS handshake failed

### Requirement: TLS interception is minimal and uses a name-constrained sidecar CA
The system SHALL intercept TLS at most for `api.github.com`, and only when the Copilot profile is enabled. It SHALL splice all other allowed hosts. When interception is active, the sidecar CA's public certificate SHALL be installed into each sandbox's system trust at container start, not in the image. Under `--dry-run`, the system SHALL NOT generate a sidecar CA key.

#### Scenario: Spliced hosts are untouched
- **WHEN** a client connects to an allowed host other than an intercepted one
- **THEN** the client receives the origin's (or upstream proxy's) certificate, not one minted by the sidecar CA

#### Scenario: Image cache is unaffected
- **WHEN** the sidecar's CA is replaced between two sessions
- **THEN** the sandbox image checksum is the same for both

### Requirement: The sidecar CA is name-constrained and short-lived
The system SHALL generate the sidecar's CA on the host with `BasicConstraints(ca=True, pathlen=0)` and critical name constraints permitting the intercepted hosts' registrable domain, or only the reserved name `invalid` when nothing is intercepted. Its lifetime SHALL come from `egress.toml` (default 7 days, at most 30). The private key SHALL be stored mode 0600, mounted read-only only into the sidecar, and deleted when the sidecar is brought down or the CA is replaced.

#### Scenario: Nothing intercepted means no trusted CA
- **WHEN** the sidecar intercepts no host
- **THEN** the CA is constrained to `invalid`, no CA certificate is mounted into the sandbox, and every allowed host is spliced

#### Scenario: CA is constrained
- **WHEN** `api.github.com` is intercepted for the Copilot token exchange
- **THEN** the generated CA certificate carries a critical name constraint permitting only `github.com` and its subdomains

#### Scenario: Key stays out of the sandbox
- **WHEN** a sandbox starts while interception is active
- **THEN** the sandbox run argv contains a mount for the public certificate only, and the private key is mounted only into the sidecar

#### Scenario: Lifetime is capped
- **WHEN** `egress.toml` sets `[egress.ca] lifetime_days = 90`
- **THEN** the policy is rejected with an error stating the 30-day maximum

### Requirement: GitHub repository access is blocked in sidecar mode
The sidecar SHALL NOT admit GitHub repository hosts (`github.com`, `api.github.com`, `uploads.github.com`, `codeload.github.com`, `gist.github.com`, `raw.githubusercontent.com`, `gist.githubusercontent.com`, `media.githubusercontent.com`, `objects.githubusercontent.com`, `github-cloud.githubusercontent.com`, `release-assets.githubusercontent.com`), except `api.github.com` restricted to the Copilot token-exchange paths.

#### Scenario: Clone is denied
- **WHEN** the agent runs `git clone https://github.com/acme/tool` in a sidecar session
- **THEN** the connection is denied and the denial is logged with its cause

#### Scenario: Repository API is denied with Copilot enabled
- **WHEN** the Copilot profile intercepts `api.github.com` and the agent requests `https://api.github.com/repos/acme/tool`
- **THEN** the request is denied with a labelled 403

### Requirement: The GitHub blocklist's limits are documented
Documentation SHALL explain that the retained host blocklist does not guarantee coverage of every GitHub endpoint or route, and recommend a Copilot-scoped token as an additional control against repository writes.

#### Scenario: Documentation states the limit
- **WHEN** a user reads the sidecar documentation on GitHub access
- **THEN** it says the blocklist may not cover every GitHub endpoint and recommends a Copilot-scoped token

### Requirement: GitHub repository hosts cannot be re-admitted
The system SHALL reject the GitHub repository hosts in the policy file's `allow` and in `project-sandbox-egress allow add`, including through a covering wildcard. It SHALL reject `--allow-github` and an `[egress.github]` policy table in sidecar mode, pointing to firewall mode and the roadmap.

#### Scenario: Wildcard cannot re-admit GitHub
- **WHEN** the policy file allows `*.githubusercontent.com`, or the user runs `project-sandbox-egress allow add github.com`
- **THEN** the system exits with an error naming the GitHub repository hosts it would admit

#### Scenario: --allow-github in sidecar mode
- **WHEN** `--egress sidecar` is combined with `--allow-github`
- **THEN** the CLI exits with an error before any network, key, or container work

### Requirement: Copilot access is a separate host profile
The policy SHALL offer a Copilot profile, enabled only by `[egress.copilot] enabled = true` in `egress.toml`, that admits the GitHub Copilot service hosts without granting repository access. The Copilot service hosts SHALL be spliced. The profile SHALL admit `api.github.com` only through interception with an allowlist of Copilot token-exchange paths, and SHALL NOT admit Copilot telemetry hosts.

#### Scenario: Copilot without repositories
- **WHEN** the Copilot profile is enabled
- **THEN** a Copilot CLI session succeeds and `git clone https://github.com/acme/tool` is denied

#### Scenario: Copilot telemetry is blocked
- **WHEN** the Copilot CLI posts telemetry to `telemetry.individual.githubcopilot.com` in a sidecar session
- **THEN** the connection is denied and the Copilot session still succeeds

### Requirement: The Copilot internal path prefix is admitted
The existing intercepted path rule SHALL continue to admit the `/copilot_internal/` prefix, subject to ambiguous-path checks, without an HTTP-method restriction. Documentation SHALL state that this admits more than the individually observed paths and relies on GitHub's authorization for operations within the prefix.

#### Scenario: Request under the prefix
- **WHEN** the Copilot profile intercepts `api.github.com` and a client requests a path under `/copilot_internal/` with any HTTP method
- **THEN** the request is admitted unless the path is ambiguous

### Requirement: Copilot sessions require the profile
A sidecar-mode launch with `--agent copilot` SHALL fail before the sandbox starts when the running or configured sidecar does not have the Copilot profile enabled, naming the key to set.

#### Scenario: Copilot agent without the profile
- **WHEN** `--agent copilot --egress sidecar` is launched and `egress.toml` does not enable the Copilot profile
- **THEN** the launch fails before the sandbox starts and names `[egress.copilot] enabled = true`

### Requirement: The Copilot profile is verified by a capture suite
The repository SHALL provide an opt-in, billable `copilot-egress` e2e suite that records the Copilot CLI's hosts and paths and verifies the profile.

#### Scenario: Profile verification
- **WHEN** the `copilot-egress` suite runs
- **THEN** it reports the hosts and paths Copilot used, whether the profile works without `api.github.com`, and that every GitHub repository probe was denied

### Requirement: Policy lives on the host outside the sandbox's reach
The system SHALL read sidecar policy only from `$XDG_CONFIG_HOME/project-sandbox/egress.toml`; there SHALL be no per-launch policy flag. It SHALL reject unknown keys and invalid hostnames. A sidecar-mode launch SHALL be rejected when the policy file or the sidecar state directory resolves inside the project, the worktree, the main repository's `.git`, or any other directory mounted into the sandbox. Rendered sidecar config SHALL be written to the sidecar state directory, not to the project.

#### Scenario: Policy inside the project
- **WHEN** a sidecar-mode launch mounts a directory that contains `egress.toml` or the sidecar state directory
- **THEN** the CLI exits with an error explaining that the agent could modify the policy or read the CA key

#### Scenario: Unknown key
- **WHEN** the policy file contains an unrecognized key
- **THEN** the CLI exits with an error naming the key

### Requirement: Implicit provider hosts are shared across sessions
The sidecar's implicit provider hosts SHALL remain shared across its sessions rather than selected per agent. Documentation SHALL explain the shared scope and point users needing different policies to separately managed Internet proxy instances.

#### Scenario: Two agents share the provider hosts
- **WHEN** a Claude session and a Codex session use the same sidecar
- **THEN** both sessions may reach the provider hosts of either agent, and the documentation says so

### Requirement: The effective allowlist adds agent provider hosts
The effective allowlist SHALL be the policy's `allow` entries plus the provider hosts of every supported agent.

#### Scenario: Provider hosts are always allowed
- **WHEN** `egress.toml` allows only `pypi.org`
- **THEN** the sidecar admits `pypi.org` and the provider hosts of every supported agent

#### Scenario: Effective policy preview
- **WHEN** the user runs with `--egress sidecar --dry-run`
- **THEN** the output shows the policy path, the effective allowlist, the Copilot profile, intercepted hosts, CA constraints, the published endpoint and whether the sidecar would be started or reused, and no file, key, or container is created

### Requirement: The sidecar can chain to an upstream parent proxy
`[egress.upstream] url` in `egress.toml` SHALL configure the sidecar to forward all traffic through that proxy as its only parent, never going direct. Its `ca_cert` files SHALL be trusted by the sidecar for upstream TLS and installed into each sandbox's system trust at container start. In parent mode, local policy SHALL be hostname-based and SHALL NOT require local DNS resolution of destinations. Upstream proxy authentication is not supported, and HTTP 407 SHALL fail the request.

#### Scenario: Corporate parent on Docker
- **WHEN** `egress.toml` sets `[egress.upstream] url = "https://proxy.corp.example"` and `ca_cert = ["corp.pem"]` and a sidecar starts with `--runtime docker`
- **THEN** the rendered Squid config declares that proxy as the sole parent with TLS verified against system trust plus `corp.pem`, and contains no rule permitting direct forwarding

#### Scenario: Corporate interception of a spliced host
- **WHEN** the parent intercepts TLS for an allowed, spliced host
- **THEN** the sandbox client validates the parent-minted certificate through the `ca_cert` trust installed at container start

#### Scenario: Denial attribution
- **WHEN** a request is denied by the parent proxy rather than local policy
- **THEN** `project-sandbox-egress log --denied` attributes the denial to the upstream proxy

### Requirement: The parent proxy is reachable only by the sidecar
A parent on host loopback SHALL be reachable from the sidecar on every supported runtime, and SHALL NOT become reachable from sandboxes. On Apple `container`, the sidecar SHALL reach a remote parent through a host relay that the sidecar owns.

#### Scenario: Corporate parent on Apple container
- **WHEN** the same configuration is used with `--runtime apple-container`
- **THEN** the sidecar's parent is the sidecar-owned host relay on `host.docker.internal`, and concurrent sandboxes all reach the parent through it

#### Scenario: Loopback parent on rootless Podman
- **WHEN** `egress.toml` sets `[egress.upstream] url = "http://127.0.0.1:3128"` and the sidecar starts on rootless Podman with pasta
- **THEN** the sidecar reaches the parent on host loopback, and a sandbox connecting to `host.docker.internal:3128` is refused

#### Scenario: Loopback parent on Docker Engine
- **WHEN** the same configuration is used on Docker Engine
- **THEN** the sidecar reaches the parent through the sidecar-owned parent forwarder, and a sidecar-mode sandbox has no firewall rule for the forwarder's port

### Requirement: One global sidecar per runtime is started on demand
Each runtime SHALL have at most one egress sidecar. A sidecar-mode launch SHALL reuse the sidecar when it is running and answers its readiness probe. Otherwise the launch SHALL start it from `egress.toml`, replacing a stopped or unready container, and SHALL wait within a bounded timeout. Concurrent launches SHALL serialize so that only one starts the sidecar. A session's end SHALL NOT stop the sidecar.

#### Scenario: First launch starts the sidecar
- **WHEN** no sidecar exists and a sidecar-mode sandbox is launched
- **THEN** the sidecar is started and becomes ready before the sandbox starts

#### Scenario: Later launches reuse it
- **WHEN** the sidecar is running and ready and a second sandbox is launched
- **THEN** no sidecar is created, and the sandbox uses the running sidecar

#### Scenario: Concurrent first launches
- **WHEN** two sidecar-mode launches start at the same time and no sidecar exists
- **THEN** exactly one sidecar is created and both sandboxes use it

#### Scenario: Sidecar fails to become ready
- **WHEN** the sidecar does not answer within the readiness timeout
- **THEN** the sandbox is not started and the CLI reports the sidecar log tail

#### Scenario: Normal exit
- **WHEN** a sidecar-mode sandbox exits
- **THEN** the sidecar keeps running, and the session's own sandbox inputs are removed

#### Scenario: Stopped sidecar after a reboot
- **WHEN** the sidecar container exists but is stopped
- **THEN** the next sidecar-mode launch replaces it and the sandbox starts

### Requirement: Launches reconcile configuration drift
Before starting a sandbox, a sidecar-mode launch SHALL compare `egress.toml` and the sidecar image with what the running sidecar uses. Allowlist differences SHALL be applied to the running sidecar without a restart.

#### Scenario: Hand-edited allowlist
- **WHEN** the user added a host to `egress.toml` by hand while the sidecar was running
- **THEN** the next sidecar-mode launch applies it to the running sidecar without restarting it

### Requirement: Restart-only differences are reported, not applied
Differences that need a restart (the upstream, the Copilot profile, the port, the resource limits and the image) SHALL produce a warning naming each field and `project-sandbox-egress restart`, and the launch SHALL continue on the running sidecar, except for the published port (see "Endpoint conflicts fail before use").

#### Scenario: Upgraded image
- **WHEN** the running sidecar uses an older sidecar image than the installed version would build
- **THEN** the launch warns that the sidecar is stale and names `project-sandbox-egress restart`

### Requirement: Reconciliation applies the latest locked policy

Launches, `up`, `reload`, and `restart` SHALL reload the policy while holding
its canonical-path lock and retain the lock through application under the
runtime lock. An invalid current policy SHALL stop reconciliation before
sidecar mutation. Status and dry-run SHALL remain read-only.

#### Scenario: Host is revoked during a build

- **WHEN** one CLI process removes a host after another launch has read policy for preflight
- **THEN** reconciliation after the build reads the latest policy and does not reintroduce the revoked host

#### Scenario: File becomes invalid before apply

- **WHEN** the latest policy fails validation after preflight
- **THEN** the operation stops without applying the earlier snapshot or mutating the running sidecar

### Requirement: Launches warn about an expiring CA
When interception is active, a sidecar-mode launch SHALL warn when the sidecar's CA expires within 2 days, naming `project-sandbox-egress restart`. It SHALL refuse to start the sandbox when the CA has expired. When nothing is intercepted, launches SHALL NOT warn about CA expiry.

#### Scenario: CA close to expiry
- **WHEN** interception is active and the CA expires in 30 hours
- **THEN** the launch prints a warning naming `project-sandbox-egress restart` and starts the sandbox

#### Scenario: CA expired
- **WHEN** interception is active and the CA has expired
- **THEN** the launch exits with an error before starting the sandbox

### Requirement: The host relay is supervised by the sidecar
When the configured upstream needs a host relay (Apple `container` with a remote parent), the relay SHALL be a host process owned by the sidecar, not by any sandbox's CLI. It SHALL outlive the launching CLI and stop with `project-sandbox-egress down`. A launch SHALL restart a relay that is no longer running. If the old port is taken, the relay SHALL move to a new port and the sidecar SHALL follow without a restart.

#### Scenario: Relay outlives the first session
- **WHEN** the session that started the sidecar exits while another sandbox is running
- **THEN** the other sandbox still reaches the upstream proxy

#### Scenario: Relay died
- **WHEN** the relay process was killed and a sidecar-mode sandbox is launched
- **THEN** the launch restarts the relay before starting the sandbox

### Requirement: Denials are observable
Local denials SHALL be labelled distinctly per cause, as a labelled response page for plain HTTP and intercepted requests and as an access-log cause annotation for CONNECT-level and TLS-level denials: not allowlisted, SNI mismatch, non-TLS tunnel, IP literal, port, private or metadata address, and path not allowed on an intercepted host.

#### Scenario: Cause is labelled
- **WHEN** a plain-HTTP request and a CONNECT to an unlisted host are denied
- **THEN** the HTTP response page and the CONNECT's access-log entry both name the not-allowlisted cause

### Requirement: Sessions report the sidecar's denials
At session end, the CLI SHALL print the number of requests the sidecar denied between the session's start and end, across all of its clients, with the `project-sandbox-egress log` command that lists them.

#### Scenario: Blocked host summary
- **WHEN** the sidecar denied three requests while a session ran
- **THEN** the session-end output reports 3 denials during the session across all sandboxes and prints `project-sandbox-egress log --denied --since <session start>`

#### Scenario: No denials
- **WHEN** the sidecar denied nothing during the session
- **THEN** the session-end output prints no denial summary

### Requirement: The sidecar runs with resource limits
The sidecar container SHALL run with the memory and CPU limits from `[egress.sidecar]` in `egress.toml`, with defaults when they are not set. On Docker and Podman, its runtime log SHALL be size-capped.

#### Scenario: Default limits
- **WHEN** `egress.toml` sets no sidecar limits
- **THEN** the sidecar run argv contains the default `--memory` and `--cpus` values

#### Scenario: Configured limits
- **WHEN** `egress.toml` sets `[egress.sidecar] memory = "512M"` and `cpus = 2`
- **THEN** the sidecar run argv contains `--memory 512M` and `--cpus 2`

### Requirement: Sidecar mode is verifiable end to end
The repository SHALL provide an opt-in `egress-sidecar` e2e suite. It SHALL cover direct-egress denial, unlisted host, SNI mismatch, raw tunnel, metadata, allowed splice, GitHub repository access denied, parent-proxy chaining with an intercepting fixture proxy, and a local service listening only on host loopback. Unit tests SHALL NOT require a container runtime.

#### Scenario: Suite is opt-in
- **WHEN** `scripts/run-e2e-tests.sh` runs without selecting the suite
- **THEN** the `egress-sidecar` suite is skipped

### Requirement: The e2e suite covers the shared sidecar on every runtime
The `egress-sidecar` suite SHALL also cover two concurrent sandboxes on one sidecar, reuse across launches, a live `allow add`, and `down` while a sandbox runs. It SHALL run on Apple `container`, Docker Desktop, Podman machine, Docker Engine and rootless Podman with pasta; on the Linux runtimes it SHALL also cover a parent proxy listening only on host loopback.

#### Scenario: Shared sidecar coverage
- **WHEN** the `egress-sidecar` suite runs
- **THEN** it starts two sandboxes concurrently, verifies that both use one sidecar, that an `allow add` reaches both without a restart, and that `down` makes both lose egress

#### Scenario: Linux run
- **WHEN** the `egress-sidecar` suite runs on a Linux host with Docker Engine or rootless Podman
- **THEN** it reports the policy probes, the shared-sidecar scenarios, the loopback-only local-service probe and the loopback parent probe for that runtime

### Requirement: The Docker Engine parent forwarder accepts only the sidecar
On Docker Engine with a parent proxy on host loopback, the sidecar-owned parent forwarder SHALL listen only on the default bridge's gateway address, SHALL close every connection whose peer address is not the sidecar's, and SHALL connect only to host loopback on the parent's port. It SHALL start with the sidecar, stop with `project-sandbox-egress down`, and be restarted by a sidecar-mode launch when it is no longer running; `status` SHALL report it.

#### Scenario: Wrong peer
- **WHEN** a container other than the sidecar connects to the parent forwarder
- **THEN** the forwarder closes the connection without connecting to the parent

#### Scenario: Forwarder died
- **WHEN** the forwarder process was killed and a sidecar-mode sandbox is launched on Docker Engine
- **THEN** the launch restarts it before starting the sandbox, and the sidecar reaches the parent again without a restart

### Requirement: On Colima the sidecar is reached over a private network
On the Colima runtime, the sidecar SHALL be attached to two labelled, project-owned networks inside the profile's VM: an outbound bridge used only by the sidecar, and an `--internal` bridge carrying the alias `egress`. The internal bridge SHALL be created with `com.docker.network.bridge.gateway_mode_ipv4=isolated`, so the VM has no address on it. Sidecar-mode sandboxes SHALL be attached to the internal bridge only and reach the proxy at `egress` on port 3128.

#### Scenario: Sandbox reaches the proxy privately
- **WHEN** a sidecar-mode sandbox starts on Colima
- **THEN** it is attached to the internal network only, `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy` and `https_proxy` are `http://egress:3128`, and an allowed request succeeds through the sidecar

#### Scenario: Networks are owned
- **WHEN** a network named like a project network exists without the project's ownership label
- **THEN** the CLI refuses to use or remove it and names the network

#### Scenario: The VM has no address on the internal network
- **WHEN** the internal network is created
- **THEN** it carries `com.docker.network.bridge.gateway_mode_ipv4=isolated`, and the VM's bridge interface has no IPv4 address

#### Scenario: Engine without the gateway mode
- **WHEN** the profile's Docker Engine rejects `com.docker.network.bridge.gateway_mode_ipv4`
- **THEN** network creation fails before the sidecar starts, naming the option, Docker Engine 28 as the minimum and the Colima upgrade

### Requirement: Colima networks are created on demand and kept
The Colima sidecar networks SHALL be created on demand and reused. A session's end SHALL NOT remove them.

#### Scenario: Concurrent sandboxes
- **WHEN** two sidecar-mode sandboxes run at the same time on Colima
- **THEN** both reach the Internet through the same sidecar, and neither launch creates or removes a network

### Requirement: A Colima internal network without the gateway mode is replaced
Network validation SHALL require `com.docker.network.bridge.gateway_mode_ipv4=isolated` on the internal bridge. An internal bridge without `com.docker.network.bridge.gateway_mode_ipv4=isolated` SHALL be replaced by `up`, `restart` or a sidecar-mode launch when no container is attached to it. Otherwise these SHALL fail before any container work, naming the attached sandboxes and `project-sandbox-egress restart`.

#### Scenario: Legacy network is replaced
- **WHEN** `psbx-sandbox` exists without the gateway-mode option and no container is attached, and `project-sandbox-egress up` runs
- **THEN** the network is removed and created again with the option before the sidecar is attached

#### Scenario: Legacy network in use
- **WHEN** `psbx-sandbox` lacks the option and a sandbox is still attached, and a sidecar-mode launch starts
- **THEN** the launch fails before any container work, naming the attached sandbox and `project-sandbox-egress restart`

### Requirement: A Colima sandbox has no route out except the sidecar
A Colima sidecar-mode sandbox SHALL NOT be attached to the outbound bridge, and SHALL have no route to the Internet, the Mac (`host.lima.internal`), the VM itself, the VM's bridge gateways, the metadata address or the sidecar's outbound address. This SHALL hold with the sandbox firewall off and the sandbox holding no network capabilities. The sidecar SHALL NOT forward IP traffic between its networks.

#### Scenario: Direct access fails regardless of proxy variables
- **WHEN** a process in a Colima sidecar-mode sandbox without the sandbox firewall connects by TCP or UDP to a public IPv4 or IPv6 address, or resolves a public name through any resolver
- **THEN** the connection or lookup fails

#### Scenario: The Mac and the VM are unreachable
- **WHEN** a process in the sandbox connects to `192.168.5.2` on any port, or to the VM's sshd or any port another container publishes on the VM's interfaces
- **THEN** the connection is refused or times out

#### Scenario: No other network path
- **WHEN** a process in the sandbox connects to the VM's default bridge gateway, the sidecar's address on the outbound bridge or `169.254.169.254`
- **THEN** the connection is refused or times out

#### Scenario: Sidecar does not route
- **WHEN** a sandbox process with root and `NET_ADMIN` inside its container sets the sidecar as its default route
- **THEN** no packet reaches the outbound network, the Mac or the Internet

### Requirement: The Colima sandbox admits only the sidecar and uses no DNS
In Colima sidecar mode, the sandbox SHALL admit no DNS: it SHALL resolve `egress` from an entry pinned at launch, not from a DNS server. A launch SHALL fail before the sandbox starts when the sidecar's address on the internal network can't be determined. The sandbox firewall is governed by "The Colima sandbox firewall is opt-in". When installed, it SHALL default-deny and admit new TCP connections only to the sidecar's internal address on port 3128 and the declared service ports.

#### Scenario: Pinned proxy name
- **WHEN** a Colima sidecar-mode sandbox starts
- **THEN** `egress` resolves to the sidecar's address on the internal network from the sandbox's hosts file

#### Scenario: Opt-in firewall admits only the sidecar
- **WHEN** a Colima sidecar-mode sandbox starts with `--sandbox-firewall`
- **THEN** the firewall allows only the sidecar's internal address on port 3128 and the declared service ports

#### Scenario: Sidecar address is unavailable
- **WHEN** the sidecar is not attached to the internal network at launch
- **THEN** the launch fails before the sandbox starts and names `project-sandbox-egress restart`

### Requirement: The Colima proxy port is fixed
On the Colima runtime the sidecar's proxy port is not configurable. A Colima sidecar-mode launch, and `project-sandbox-egress up`, SHALL fail naming `[egress.sidecar] port` when it is set to a value other than the default. The setting SHALL keep its meaning on every other runtime.

#### Scenario: Non-default port
- **WHEN** `egress.toml` sets `[egress.sidecar] port = 3140` and a sidecar-mode launch uses `--runtime colima`
- **THEN** the launch fails before any container work and names the key

#### Scenario: Other runtimes are unchanged
- **WHEN** the same configuration is used with `--runtime docker`
- **THEN** the sidecar publishes port 3140 as before

### Requirement: Colima sidecar state is scoped by profile
Each Colima profile SHALL have its own sidecar, networks, state, CA and locks, so that a launch on one profile neither reads nor changes another profile's sidecar. `project-sandbox-egress` commands SHALL act on the profile selected by `--runtime colima` and `--colima-profile`.

#### Scenario: Two profiles
- **WHEN** sidecar-mode sandboxes run on profile `a` and profile `b`
- **THEN** each profile has its own sidecar and networks, and `project-sandbox-egress down` on `a` leaves `b` running

#### Scenario: Restart drift
- **WHEN** a Colima sidecar is recreated, for example after a restart-affecting setting changes
- **THEN** the new sidecar is attached to both networks before it is reported ready, and sandboxes already running keep failing closed rather than gaining a route

### Requirement: A Colima sidecar launch binds nothing on the host
A Colima sidecar-mode launch SHALL NOT bind a listening port, relay or forwarder on the macOS host, and SHALL NOT depend on a host port being free. Concurrent launches on one profile SHALL therefore never contend for a host port.

#### Scenario: Concurrent launches
- **WHEN** two sidecar-mode launches start at the same time on one Colima profile
- **THEN** both succeed, share one sidecar, and neither reports an address already in use

#### Scenario: Unreachable sidecar directory
- **WHEN** the sidecar's state directory is not visible in the VM, for example under the macOS temporary directory
- **THEN** the start fails before the container is created, naming the path and the Colima mount to add

### Requirement: The Colima sandbox firewall is opt-in
In Colima sidecar mode, the sandbox SHALL run without network capabilities and without installing its firewall, unless the launch passes `--sandbox-firewall` or the firewall default is on ("The Colima firewall default follows verified containment"). When installed, the firewall follows "The Colima sandbox admits only the sidecar and uses no DNS". Changing the declared services SHALL NOT require an image rebuild.

#### Scenario: Default launch on a verified runtime
- **WHEN** a Colima sidecar-mode sandbox starts without either flag and Colima's containment is verified
- **THEN** the run argv adds no `NET_ADMIN` or `NET_RAW`, and no firewall rules are installed

#### Scenario: Opt-in firewall
- **WHEN** the launch passes `--sandbox-firewall`
- **THEN** the firewall is installed and admits only the sidecar's internal address on port 3128 and the declared service ports

#### Scenario: Service added after the image was built
- **WHEN** a service is declared after the image was built and an opt-in firewall launch starts with `--no-build`
- **THEN** the firewall admits the new service port

### Requirement: The sandbox firewall flags apply only to Colima sidecar mode
`--sandbox-firewall` and `--no-sandbox-firewall` SHALL be mutually exclusive, and SHALL be accepted only in Colima sidecar mode. Otherwise the CLI SHALL exit before any container work and explain where the flags apply.

#### Scenario: Flag on another runtime
- **WHEN** `--sandbox-firewall` or `--no-sandbox-firewall` is used on any runtime other than Colima, or outside sidecar mode
- **THEN** the CLI exits before any container work, explaining that the flag applies only to Colima sidecar mode

#### Scenario: Both flags
- **WHEN** a launch passes both `--sandbox-firewall` and `--no-sandbox-firewall`
- **THEN** the CLI exits before any container work, naming the conflict

### Requirement: The one-shot privilege is revoked when the firewall is skipped
When the sandbox firewall isn't installed, the sandbox SHALL still revoke its one-shot firewall privilege before the session command runs. The session command SHALL NOT be able to run the firewall helper or any other privileged helper afterwards. The decision to skip the firewall SHALL come from a root-owned session input written by the host, not from the environment or arguments.

#### Scenario: Helper unavailable to the agent
- **WHEN** a Colima sandbox without the firewall has started and the session user runs the firewall helper through `sudo -n`
- **THEN** the command is refused

#### Scenario: Environment cannot select the mode
- **WHEN** the session environment sets a variable naming the firewall mode
- **THEN** the helper still follows the session input

### Requirement: The Colima firewall default follows verified containment
Colima's sandbox firewall SHALL default to off only after its containment has been verified: the internal network without a VM address has shipped, and the end-to-end containment checks pass. Until then it SHALL default to on. `--sandbox-firewall` SHALL always install it, and `--no-sandbox-firewall` SHALL turn it off only where containment is verified.

#### Scenario: Unverified runtime
- **WHEN** Colima's containment is not yet verified and a sidecar-mode launch starts
- **THEN** the sandbox firewall is installed, and the launch says why

#### Scenario: Turning it off where unverified
- **WHEN** `--no-sandbox-firewall` is used while Colima's containment is not verified
- **THEN** the CLI exits before any container work and names the reason

### Requirement: Sidecar containment is documented per runtime
The documentation SHALL include a containment matrix for sidecar mode. For each supported runtime it SHALL show whether containment is enforced by the network or by the sandbox firewall, whether the sandbox firewall is on by default, and whether sandboxes can reach one another. It SHALL state why Apple `container` stays firewall-level, and that Colima sandboxes on the internal network can reach one another and every declared service.

#### Scenario: Matrix present
- **WHEN** a user reads the egress sidecar documentation
- **THEN** it lists Apple `container`, Colima, Docker Desktop, Podman machine, Docker Engine and rootless Podman with those three properties

#### Scenario: Lateral reachability is stated
- **WHEN** a user reads the security documentation for Colima sidecar mode
- **THEN** it states that sandboxes on the internal network can reach one another and every declared service

### Requirement: Access logs exclude credentials and query strings

The sidecar SHALL omit URL user information, query strings and request header values from access logs, including plain HTTP and intercepted requests. Denial records SHALL still identify the destination host and cause.

#### Scenario: A denied request contains a query token

- **WHEN** the sidecar logs a denied request with a synthetic token in the query or authorization header
- **THEN** the raw runtime log and CLI denial output identify the host and cause without including the token
