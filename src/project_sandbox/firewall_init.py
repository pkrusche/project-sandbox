#!/usr/bin/python3 -I
"""Root-owned, one-shot container firewall. This file is copied into the image."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

POLICY_PATH = Path("/project-sandbox-firewall/policy.json")
GUARD = Path("/run/project-sandbox-firewall-init")
SUDO_RULE = Path("/etc/sudoers.d/agent-firewall")
VERSION = 1
HOSTNAME = re.compile(
    r"(?=.{1,253}\.?$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(?:\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?"
)
NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
LOCAL_NAT64 = ipaddress.IPv6Network("64:ff9b:1::/48")
IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")
DOCUMENTATION_V6 = ipaddress.IPv6Network("3fff::/20")
if TYPE_CHECKING:
    Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def host_name(value: str) -> str:
    if isinstance(value, str) and "%" not in value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            if HOSTNAME.fullmatch(value):
                return value.lower()
    raise ValueError("expected an IP address or hostname")


def port_number(value: int) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError("expected a TCP port from 1 through 65535")
    return value


@dataclass(frozen=True)
class Destination:
    hostname: str
    port: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "hostname", host_name(self.hostname))
        port_number(self.port)


@dataclass(frozen=True)
class Endpoint(Destination):
    label: str
    scheme: str
    path: str
    local: bool

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.label not in ("Internet proxy", "Agent proxy", "Ollama"):
            raise ValueError("unknown dedicated endpoint")
        if self.scheme not in ("http", "https") or type(self.local) is not bool:
            raise ValueError("invalid dedicated endpoint protocol or scope")
        if (
            not isinstance(self.path, str)
            or (self.path and not self.path.startswith("/"))
            or any(ord(c) <= 32 or ord(c) >= 127 or c in "?#" for c in self.path)
        ):
            raise ValueError("invalid dedicated endpoint path")

    @property
    def url(self) -> str:
        authority = f"[{self.hostname}]" if ":" in self.hostname else self.hostname
        return f"{self.scheme}://{authority}:{self.port}{self.path}"


@dataclass(frozen=True)
class Policy:
    version: int
    mode: str
    sidecar: bool
    public: tuple[Destination, ...]
    endpoints: tuple[Endpoint, ...]
    service_ports: tuple[int, ...]

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != VERSION:
            raise ValueError("unsupported firewall policy version")
        if self.mode not in ("on", "off") or type(self.sidecar) is not bool:
            raise ValueError("invalid firewall mode")
        proxy = self.internet_proxy
        if self.sidecar and proxy is None:
            raise ValueError("sidecar mode requires its endpoint")
        if proxy and self.public:
            raise ValueError("proxy mode does not admit direct public destinations")
        if self.mode == "off" or self.service_ports:
            if not self.sidecar or proxy is None:
                raise ValueError(
                    "sidecar service ports or firewall-off mode require a private sidecar"
                )
            for port in self.service_ports:
                if port_number(port) < 1024 or port == proxy.port:
                    raise ValueError("invalid sidecar service port")
            if any(
                ep != proxy
                and (ep.hostname != proxy.hostname or ep.port not in self.service_ports)
                for ep in self.endpoints
            ):
                raise ValueError(
                    "dedicated sidecar endpoints must use declared service ports"
                )

    @property
    def internet_proxy(self) -> Endpoint | None:
        return next((ep for ep in self.endpoints if ep.label == "Internet proxy"), None)


def read_policy(path: Path) -> Policy:
    if path.is_symlink() or not path.is_file():
        raise ValueError("firewall policy must be a regular file")
    with path.open() as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise TypeError("invalid firewall policy")
    for key in ("public", "endpoints", "service_ports"):
        if not isinstance(raw.get(key), list):
            raise TypeError(f"invalid firewall policy field {key}")
    raw["public"] = tuple(Destination(**item) for item in raw["public"])
    raw["endpoints"] = tuple(Endpoint(**item) for item in raw["endpoints"])
    raw["service_ports"] = tuple(raw["service_ports"])
    return Policy(**raw)


def public_address(address: Address) -> Address | None:
    """Reject non-public address space, including embedded non-public IPv4."""
    if isinstance(address, ipaddress.IPv6Address):
        if getattr(address, "scope_id", None):
            return None
        if address.ipv4_mapped:
            return public_address(address.ipv4_mapped)
        if (
            address in LOCAL_NAT64
            or address in IPV4_COMPATIBLE
            or address in DOCUMENTATION_V6
        ):
            return None
        # The well-known NAT64 prefix is marked reserved by older ipaddress
        # versions. Its public reachability depends on the embedded IPv4.
        if address in NAT64:
            embedded = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
            return address if public_address(embedded) is not None else None
        # ISATAP embeds an IPv4 address in the low 32 bits.
        embeds_ipv4 = (int(address) >> 32) & 0xFFFFFFFF in (0x00005EFE, 0x02005EFE)
        if (
            embeds_ipv4
            and public_address(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)) is None
        ):
            return None
        if address.sixtofour and public_address(address.sixtofour) is None:
            return None
        if address.teredo and any(
            public_address(part) is None for part in address.teredo
        ):
            return None
    if not address.is_global or address.is_multicast or address.is_reserved:
        return None
    return address


def command(*argv: str, **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, check=True, text=True, **kwargs)


def dns_answers(hostname: str, ipv6: bool) -> list[str]:
    try:
        return [str(ipaddress.ip_address(hostname))]
    except ValueError:
        pass
    answers = []
    for record_type in ("A", "AAAA") if ipv6 else ("A",):
        try:
            output = command(
                "dig",
                "-r",
                "+noall",
                "+answer",
                "+time=3",
                "+tries=1",
                record_type,
                hostname.rstrip(".") + ".",
                capture_output=True,
                timeout=5,
            ).stdout
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue
        for line in output.splitlines():
            fields = line.split()
            if len(fields) == 5 and fields[3] == record_type:
                answers.append(fields[4])
    return answers


def resolve_public(hostname: str, ipv6: bool) -> list[Address]:
    addresses = []
    for value in dict.fromkeys(dns_answers(hostname, ipv6)):
        address = public_address(ipaddress.ip_address(value))
        if address is None:
            print(
                f"Excluded non-public address for {hostname}: {value}", file=sys.stderr
            )
        elif address.version == 4 or ipv6:
            addresses.append(address)
    return list(dict.fromkeys(addresses))


def resolve_endpoint(endpoint: Endpoint, ipv6: bool) -> list[Address]:
    try:
        answers = socket.getaddrinfo(endpoint.hostname, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(
            f"Endpoint DNS resolution failed: {endpoint.hostname}"
        ) from exc
    addresses = []
    for answer in answers:
        raw = ipaddress.ip_address(answer[4][0])
        address = getattr(raw, "ipv4_mapped", None) or raw
        if (
            getattr(raw, "scope_id", None)
            or address.is_unspecified
            or address.is_multicast
            or (address.is_loopback and not endpoint.local)
        ):
            raise ValueError(f"Prohibited endpoint address for {endpoint.hostname}")
        if address.version == 4 or ipv6:
            addresses.append(address)
    if not addresses:
        raise ValueError(
            f"No enforceable address family for endpoint {endpoint.hostname}"
        )
    return list(dict.fromkeys(addresses))


def pin_hosts(pins: dict[str, list[Address]]) -> None:
    path = Path("/etc/hosts")
    # Runtimes can bind-mount this file, so keep its inode.
    lines = []
    names = {host.rstrip(".") for host in pins}
    for line in path.read_text().splitlines():
        entry = line.split("#", 1)[0].split()
        if len(entry) > 1 and any(
            name.lower().rstrip(".") in names for name in entry[1:]
        ):
            aliases = [
                name for name in entry[1:] if name.lower().rstrip(".") not in names
            ]
            if aliases:
                lines.append(entry[0] + "\t" + " ".join(aliases))
        else:
            lines.append(line)
    for hostname, addresses in pins.items():
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            canonical = hostname.rstrip(".")
            aliases = canonical if hostname == canonical else f"{canonical} {hostname}"
            for address in addresses:
                lines.append(f"{address}\t{aliases} # project-sandbox-dns-pin")
    path.write_text("\n".join(lines) + "\n")


def enable_ipv6(required: bool) -> bool:
    try:
        command("ip6tables", "-L", capture_output=True)
    except subprocess.CalledProcessError:
        if required:
            raise ValueError(
                "Internet proxy mode requires enforceable IPv6 firewall policy"
            )
        command(
            "sysctl",
            "-w",
            "net.ipv6.conf.all.disable_ipv6=1",
            "net.ipv6.conf.default.disable_ipv6=1",
            "net.ipv6.conf.lo.disable_ipv6=1",
            capture_output=True,
        )
        if Path("/proc/sys/net/ipv6/conf/all/disable_ipv6").read_text().strip() != "1":
            raise ValueError("IPv6 firewall and sysctl fallback unavailable")
        return False
    return True


def reset_tables(tool: str, resolvers: list[str]) -> None:
    # Preserve runtime-provided resolver redirects (e.g. Docker's stub).
    rules = []
    try:
        saved = command(tool + "-save", "-t", "nat", capture_output=True).stdout
        rules = [
            line
            for line in saved.splitlines()
            if line.startswith("-A ") and any(dns in line for dns in resolvers)
        ]
    except subprocess.CalledProcessError:
        pass
    for table in ("filter", "nat", "mangle"):
        for operation in ("-F", "-X"):
            try:
                command(tool, "-t", table, operation, capture_output=True)
            except subprocess.CalledProcessError:
                if (tool, table) != ("ip6tables", "nat"):
                    raise
    if rules:
        try:
            command(
                tool + "-restore",
                "--noflush",
                input="*nat\n" + "\n".join(rules) + "\nCOMMIT\n",
                capture_output=True,
            )
        except subprocess.CalledProcessError:
            pass
    for chain in ("INPUT", "FORWARD", "OUTPUT"):
        command(tool, "-P", chain, "DROP")
    command(tool, "-A", "INPUT", "-i", "lo", "-j", "ACCEPT")
    command(tool, "-A", "OUTPUT", "-o", "lo", "-j", "ACCEPT")
    for chain in ("INPUT", "OUTPUT"):
        command(
            tool,
            "-A",
            chain,
            "-m",
            "state",
            "--state",
            "ESTABLISHED,RELATED",
            "-j",
            "ACCEPT",
        )
    if tool == "ip6tables":
        for kind in ("1", "2", "3", "4"):
            for chain in ("INPUT", "OUTPUT"):
                command(
                    tool,
                    "-A",
                    chain,
                    "-p",
                    "ipv6-icmp",
                    "--icmpv6-type",
                    kind,
                    "-j",
                    "ACCEPT",
                )
        for kind in ("133", "134", "135", "136", "137"):
            for scope in ("fe80::/10", "ff02::/16"):
                for chain, selector in (("INPUT", "-s"), ("OUTPUT", "-d")):
                    command(
                        tool,
                        "-A",
                        chain,
                        "-p",
                        "ipv6-icmp",
                        "--icmpv6-type",
                        kind,
                        selector,
                        scope,
                        "-j",
                        "ACCEPT",
                    )


def apply(policy: Policy) -> None:
    ipv6 = enable_ipv6(required=policy.internet_proxy is not None)
    public = {
        host: resolve_public(host, ipv6)
        for host in dict.fromkeys(destination.hostname for destination in policy.public)
    }
    dedicated = {
        endpoint: resolve_endpoint(endpoint, ipv6) for endpoint in policy.endpoints
    }
    endpoint_pins = {}
    for endpoint, addresses in dedicated.items():
        endpoint_pins.setdefault(endpoint.hostname, []).extend(addresses)
    pin_hosts({**public, **endpoint_pins})

    resolvers = [
        fields[1]
        for line in Path("/etc/resolv.conf").read_text().splitlines()
        if len(fields := line.split()) >= 2 and fields[0] == "nameserver"
    ]
    families = {4: ("iptables", "inet")}
    if ipv6:
        families[6] = ("ip6tables", "inet6")
    for version, (tool, family) in families.items():
        reset_tables(tool, resolvers + (["127.0.0.11"] if version == 4 else []))
        allow_set = f"allowed-ipv{version}"
        if policy.internet_proxy is None:
            command("ipset", "create", allow_set, "hash:net", "family", family)
        for destination in policy.public:
            for address in public[destination.hostname]:
                if address.version != version:
                    continue
                if destination.port == 443:
                    command("ipset", "-exist", "add", allow_set, str(address))
                else:
                    allow_pair(tool, address, destination.port)
        for endpoint, addresses in dedicated.items():
            ports = (endpoint.port,)
            if policy.sidecar and endpoint == policy.internet_proxy:
                ports += policy.service_ports
            for address in addresses:
                if address.version == version:
                    for port in ports:
                        allow_pair(tool, address, port)
        for protocol in ("udp", "tcp"):
            command(tool, "-A", "OUTPUT", "-p", protocol, "--dport", "53", "-j", "DROP")
        if policy.internet_proxy is None:
            command(
                tool,
                "-A",
                "OUTPUT",
                "-p",
                "tcp",
                "--dport",
                "443",
                "-m",
                "set",
                "--match-set",
                allow_set,
                "dst",
                "-j",
                "ACCEPT",
            )
        reject = "icmp-admin-prohibited" if version == 4 else "icmp6-adm-prohibited"
        for chain in ("OUTPUT", "INPUT"):
            command(tool, "-A", chain, "-j", "REJECT", "--reject-with", reject)


def allow_pair(tool: str, address: Address, port: int) -> None:
    command(
        tool,
        "-A",
        "OUTPUT",
        "-d",
        str(address),
        "-p",
        "tcp",
        "--dport",
        str(port),
        "-j",
        "ACCEPT",
    )


def preflight(endpoint: Endpoint) -> None:
    try:
        if endpoint.label == "Internet proxy":
            with socket.create_connection(
                (endpoint.hostname, endpoint.port), timeout=3
            ) as conn:
                if endpoint.scheme == "https":
                    ssl.create_default_context().wrap_socket(
                        conn, server_hostname=endpoint.hostname
                    ).close()
        else:
            options = ["--fail"] if endpoint.label == "Ollama" else []
            command(
                "curl",
                "--globoff",
                "--silent",
                "--show-error",
                "--connect-timeout",
                "3",
                "--max-time",
                "5",
                "--noproxy",
                "*",
                "--output",
                "/dev/null",
                *options,
                endpoint.url,
                timeout=6,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            f"{endpoint.label} is unreachable from inside the sandbox at "
            f"{endpoint.hostname}:{endpoint.port}: {exc}"
        ) from exc


def install_sidecar_cas() -> None:
    changed = False
    for name, target in (("ca", "egress"), ("upstream-ca", "egress-upstream")):
        source = Path(f"/project-sandbox-egress/{name}.pem")
        if source.is_file():
            target = name.replace("ca", "egress").replace(
                "upstream-egress", "egress-upstream"
            )
            command(
                "install",
                "-m",
                "0644",
                str(source),
                f"/usr/local/share/ca-certificates/project-sandbox-{target}.crt",
            )
            changed = True
    if changed:
        command("update-ca-certificates", capture_output=True)


def main(*, quiet: bool = False) -> int:
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.chdir("/")
    os.umask(0o077)
    try:
        GUARD.mkdir(mode=0o700)
    except FileExistsError:
        print(
            "ERROR: Firewall initialization already attempted; create a fresh container.",
            file=sys.stderr,
        )
        return 1
    try:
        policy = read_policy(POLICY_PATH)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(
            f"ERROR: Missing or invalid session firewall policy: {exc}", file=sys.stderr
        )
        return 1
    try:
        if policy.sidecar:
            install_sidecar_cas()
        if policy.mode == "on":
            apply(policy)
            for endpoint in policy.endpoints:
                preflight(endpoint)
        SUDO_RULE.unlink()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: Firewall initialization failed: {exc}", file=sys.stderr)
        if any(
            endpoint.local and endpoint.hostname == "host.docker.internal"
            for endpoint in policy.endpoints
        ):
            print(
                "On Apple container, check the configured host.docker.internal localhost domain.",
                file=sys.stderr,
            )
        return 1
    if not quiet:
        print(
            "Firewall initialized."
            if policy.mode == "on"
            else "Sandbox firewall off; privilege revoked."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(quiet=sys.argv[1:] == ["--quiet"]))
