#!/usr/bin/env python3
"""Refuse an e2e run when another runtime's egress sidecar holds the shared port.

Every container runtime publishes its global egress sidecar on the same host
port (127.0.0.1:3129 by default). ``--replace-existing`` only replaces the
sidecar of the runtime under test, so a sidecar left running on another
runtime makes the egress-sidecar, copilot-egress and security suites of every
other runtime fail with "already in use". The sidecar may belong to real
sessions, so this never stops it: it names the runtime and the command to run.

Usage: e2e-sidecar-preflight.py --runtime NAME [--runtime NAME ...]

``--runtime`` lists the runtimes whose sidecar suites will run. Exits 0 when
they can all publish the port, 1 on a conflict.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence

from project_sandbox import container_cli, egress_policy, egress_sidecar

RUNTIMES = (container_cli.APPLE_CONTAINER, container_cli.DOCKER, container_cli.PODMAN)
PORT = egress_policy.DEFAULT_PORT
ADDRESS = egress_sidecar.PUBLISH_ADDRESS
QUERY_TIMEOUT = 30.0

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]


def default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=QUERY_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(list(argv), 1, "", str(exc))


def port_holders(
    runner: Runner = default_runner,
    which: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Names of the runtimes running a sidecar published on ``ADDRESS:PORT``."""
    holders = []
    for runtime in RUNTIMES:
        if which(runtime.binary) is None:
            continue
        info = egress_sidecar.inspect(runtime, runner)
        if info is None or not info.running:
            continue
        # Colima's sidecar publishes nothing; it carries no port label.
        if info.port == PORT and info.address == ADDRESS:
            holders.append(runtime.name)
    return holders


def check(
    selected: Sequence[str],
    holders: Sequence[str],
    port_free: bool,
) -> list[str]:
    """Error lines for the run, empty when every selected runtime can publish."""
    endpoint = f"{ADDRESS}:{PORT}"
    blocked = [name for name in holders if set(selected) - {name}]
    if blocked:
        lines = []
        for name in blocked:
            others = ", ".join(rt for rt in selected if rt != name)
            lines += [
                (
                    f"the {name} egress sidecar holds {endpoint}; the sidecar suites"
                    f" of {others} cannot publish it."
                ),
                "  Stop it (sidecar-mode sandboxes on that runtime lose egress) with:",
                f"    uv run project-sandbox-egress down --runtime {name}",
            ]
        return lines
    if not port_free and not holders:
        return [
            (
                f"something other than an egress sidecar listens on {endpoint};"
                " the sidecar suites cannot publish it."
            ),
            f"  Find it with: lsof -nP -iTCP:{PORT} -sTCP:LISTEN",
        ]
    return []


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--runtime",
        action="append",
        required=True,
        choices=[rt.name for rt in RUNTIMES],
        help="a runtime whose sidecar suites will run (repeatable)",
    )
    args = parser.parse_args(argv)
    holders = port_holders()
    errors = check(args.runtime, holders, egress_sidecar.port_free(PORT, ADDRESS))
    if errors:
        print("  FAIL  egress sidecar port:", file=sys.stderr)
        for line in errors:
            print(f"          {line}", file=sys.stderr)
        return 1
    owner = (
        f" (held by the {holders[0]} sidecar, replaced by its run)" if holders else ""
    )
    print(f"  OK    egress sidecar port {ADDRESS}:{PORT} is usable{owner}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
