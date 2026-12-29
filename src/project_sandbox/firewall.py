import ipaddress
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from . import firewall_init, generated_files, mount_options, templating
from .proxy_endpoint import ProxyEndpoint

# Strict hostname: dot-separated labels of letters/digits/hyphens (no leading or
# trailing hyphen per label), with an optional trailing dot. Anything else (command
# substitutions, backticks, quotes, whitespace, newlines, ...) is rejected so a
# malicious --extra-domain cannot execute when the firewall script runs as root.
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}\.?$)"
    r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(?:\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*"
    r"\.?$"
)


@dataclass(frozen=True)
class TcpDestination:
    label: str
    hostname: str
    port: int
    scheme: str = "http"
    path: str = ""
    local: bool = True

    @classmethod
    def from_endpoint(cls, label: str, endpoint: ProxyEndpoint) -> "TcpDestination":
        return cls(
            label,
            endpoint.sandbox_host,
            endpoint.port,
            endpoint.scheme,
            endpoint.path,
            endpoint.local,
        )

    @property
    def url(self) -> str:
        host = f"[{self.hostname}]" if ":" in self.hostname else self.hostname
        return f"{self.scheme}://{host}:{self.port}{self.path}"


# Compatibility for integrations using the original local-only renderer input.
LocalTcpDestination = TcpDestination


NORMAL = "normal"
INTERNET_PROXY = "internet-proxy"
# --egress sidecar: per-session CA inputs, mounted read-only into the sandbox;
# mirrors egress_sidecar.SANDBOX_MOUNT.
SIDECAR_INPUT_DIR = "/project-sandbox-egress"


def _validate_domains(extra_domains: list[str]) -> None:
    for domain in extra_domains:
        if not _HOSTNAME_RE.fullmatch(domain):
            raise ValueError(
                f"Invalid --extra-domain {domain!r}: expected a hostname of "
                "letters, digits, hyphens, and dots."
            )


def render(
    context_dir: Path,
    *,
    extra_domains: list[str],
    allow_github: bool = False,
    pi_ollama: bool = False,
    ollama_hostname: str = "host.docker.internal",
    agent_proxy_port: int | None = None,
    agent_proxy_hostname: str = "host.docker.internal",
    agent_proxy_url: str | None = None,
    policy: str = NORMAL,
    local_destinations: list[LocalTcpDestination] | None = None,
    copilot_tenant_hosts: Sequence[str] = (),
    egress_sidecar: bool = False,
    sandbox_firewall_switch: bool = False,
) -> Path:
    """Render the sandbox firewall script.

    ``egress_sidecar`` (``--egress sidecar``, Internet-proxy policy only) adds a
    block that installs the sidecar's CA and the upstream proxy's CA from the
    per-session mount at container start.

    ``sandbox_firewall_switch`` (Colima sidecar mode, isolated-sidecar-network
    design.md D5) makes the script follow the session input: with ``off`` it
    revokes its one-shot privilege and installs nothing; with ``on`` it also
    admits each declared service port on the Internet proxy's (the sidecar's)
    address. Service ports are never baked in, so declaring one needs no
    rebuild.

    ``copilot_tenant_hosts`` are DNS-pinned GHE.com tenant hosts for
    ``--agent copilot --copilot-host <tenant>.ghe.com``.
    """
    _validate_domains(extra_domains)
    tenant_hosts = list(copilot_tenant_hosts)
    for host in tenant_hosts:
        if not _HOSTNAME_RE.fullmatch(host):
            raise ValueError(f"Invalid Copilot tenant host {host!r}")
    if policy not in (NORMAL, INTERNET_PROXY):
        raise ValueError(f"Unknown firewall policy: {policy}")
    if egress_sidecar and policy != INTERNET_PROXY:
        raise ValueError("--egress sidecar uses the Internet-proxy firewall policy")
    destinations = list(local_destinations or [])
    sidecar = next((d for d in destinations if d.label == "Internet proxy"), None)
    if sandbox_firewall_switch and (not egress_sidecar or sidecar is None):
        raise ValueError("the sandbox firewall switch needs the sidecar destination")
    if not destinations and agent_proxy_port is not None:
        destinations.append(
            LocalTcpDestination("Agent proxy", agent_proxy_hostname, agent_proxy_port)
        )
    agent_proxy_url = (
        agent_proxy_url or f"http://{agent_proxy_hostname}:{agent_proxy_port}/"
    )
    tmpl = templating.get_template("init-firewall.sh.j2")
    out = context_dir / "init-firewall.sh"
    generated_files.write_text(
        out,
        tmpl.render(
            extra_domains=extra_domains,
            allow_github=allow_github,
            pi_ollama=pi_ollama,
            ollama_hostname=ollama_hostname,
            agent_proxy_port=agent_proxy_port,
            agent_proxy_hostname=agent_proxy_hostname,
            agent_proxy_url=agent_proxy_url,
            agent_proxy_local=any(
                d.label == "Agent proxy" and d.local for d in destinations
            ),
            policy=policy,
            local_destinations=destinations,
            endpoint_hosts=list(dict.fromkeys(d.hostname for d in destinations)),
            copilot_tenant_hosts=tenant_hosts,
            egress_sidecar=egress_sidecar,
            egress_input_dir=SIDECAR_INPUT_DIR,
            sandbox_firewall_switch=sandbox_firewall_switch,
            sidecar_hostname=sidecar.hostname if sidecar else None,
            sidecar_port=sidecar.port if sidecar else None,
        )
        + "\n",
        mode=0o755,
    )
    return out


ANTHROPIC_HOSTS = (
    "api.anthropic.com",
    "claude.ai",
    "code.claude.com",
    "platform.claude.com",
)

OPENAI_HOSTS = (
    "api.openai.com",
    "auth.openai.com",
    "chatgpt.com",
)

# Google account sign-in, license discovery and global Antigravity inference.
ANTIGRAVITY_HOSTS = (
    "accounts.google.com",
    "oauth2.googleapis.com",
    "antigravity.google",
    "cloudcode-pa.googleapis.com",
    "daily-cloudcode-pa.googleapis.com",
    "aicode.googleapis.com",
    "businessaicode.googleapis.com",
)
GEMINI_API_HOSTS = ("generativelanguage.googleapis.com",)

GITHUB_HOSTS = (
    "github.com",
    "api.github.com",
    "uploads.github.com",
    "codeload.github.com",
    "lfs.github.com",
    "ghcr.io",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-cloud.githubusercontent.com",
    "api.githubcopilot.com",
    "api.individual.githubcopilot.com",
    "api.business.githubcopilot.com",
    "api.enterprise.githubcopilot.com",
    "copilot-proxy.githubusercontent.com",
    "origin-tracker.githubusercontent.com",
    "copilot-telemetry.githubusercontent.com",
    "collector.github.com",
    "default.exp-tas.com",
)


POLICY_LABEL = "org.project-sandbox.firewall-policy"
POLICY_TARGET = str(firewall_init.POLICY_PATH.parent)


def parse_public_destination(value: str) -> firewall_init.Destination:
    host, separator, port = value.rpartition(":")
    if not separator or not port.isascii() or not port.isdecimal() or len(port) > 5:
        raise ValueError(f"Invalid --allow-destination {value!r}: expected HOST:PORT")
    if host.startswith("[") and host.endswith("]") and ":" in host:
        host = host[1:-1]
    elif ":" in host:
        raise ValueError("IPv6 addresses in --allow-destination must be bracketed")
    destination = firewall_init.Destination(host, int(port))
    try:
        address = ipaddress.ip_address(destination.hostname)
    except ValueError:
        return destination
    if firewall_init.public_address(address) is None:
        raise ValueError("--allow-destination requires a public address")
    return destination


def render_helper(context_dir: Path) -> Path:
    path = context_dir / "init-firewall.sh"
    generated_files.write_bytes(
        path, Path(firewall_init.__file__).read_bytes(), mode=0o755
    )
    return path


def session_mount(inputs_dir: Path, policy: firewall_init.Policy | None = None) -> str:
    directory = inputs_dir / "firewall"
    if policy is not None:
        directory.mkdir(mode=0o700)
        generated_files.write_text(
            directory / firewall_init.POLICY_PATH.name,
            json.dumps(asdict(policy)) + "\n",
            mode=0o600,
        )
    # Apple container supports only directory bind mounts.
    return mount_options.encode(
        [
            "type=bind",
            f"source={directory}",
            f"target={POLICY_TARGET}",
            "readonly",
        ]
    )
