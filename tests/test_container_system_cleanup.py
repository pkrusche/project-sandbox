"""scripts/container-system-cleanup.sh against fake runtime binaries."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "container-system-cleanup.sh"

# Logs every call. `info` fails when $FAKE_<NAME>_DOWN is set; a cleanup command
# fails when $FAKE_<NAME>_FAIL is set.
FAKE_ENGINE = """#!/usr/bin/env bash
echo "{name} $*" >>"$FAKE_LOG"
if [ "$1" = info ] && [ -n "${{FAKE_{var}_DOWN:-}}" ]; then exit 1; fi
if [ "$1" = system ] && [ "$2" = prune ] && [ -n "${{FAKE_{var}_FAIL:-}}" ]; then exit 2; fi
exit 0
"""

# Apple container: the builder table has a row unless $FAKE_NO_BUILDER is set.
FAKE_CONTAINER = """#!/usr/bin/env bash
echo "container $*" >>"$FAKE_LOG"
if [ "$1 $2" = "builder status" ]; then
  echo "ID        IMAGE    STATE"
  [ -n "${FAKE_NO_BUILDER:-}" ] || echo "buildkit  builder  running"
fi
exit 0
"""


class ContainerSystemCleanupTests(unittest.TestCase):
    def run_script(
        self, *args: str, binaries=("container", "docker", "podman"), stdin=None, **env
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            for name in binaries:
                text = (
                    FAKE_CONTAINER
                    if name == "container"
                    else FAKE_ENGINE.format(name=name, var=name.upper())
                )
                path = bindir / name
                path.write_text(text)
                path.chmod(0o755)
            for tool in ("awk", "grep", "df", "sed", "bash"):
                # Keep the script's own tools; hide real runtimes on PATH.
                real = subprocess.run(
                    ["/usr/bin/which", tool],
                    check=False,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                if real:
                    (bindir / tool).symlink_to(real)
            log = Path(tmp) / "calls.log"
            result = subprocess.run(
                ["/bin/bash", str(SCRIPT), *args],
                env={"PATH": str(bindir), "HOME": tmp, "FAKE_LOG": str(log), **env},
                input=stdin,
                capture_output=True,
                text=True,
                check=False,
            )
            calls = log.read_text().splitlines() if log.exists() else []
        return result, [c for c in calls if "prune" in c or "delete" in c]

    def test_cleans_every_available_runtime(self):
        result, calls = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            calls,
            [
                "container builder delete --force",
                "docker system prune --all --force",
                "podman system prune --all --force",
            ],
        )

    def test_volumes_are_opt_in(self):
        _, calls = self.run_script("--yes", "--volumes", "--runtimes", "docker,podman")
        self.assertEqual(
            calls,
            [
                "docker system prune --all --force --volumes",
                "podman system prune --all --force --volumes",
            ],
        )

    def test_unavailable_runtimes_are_skipped(self):
        result, calls = self.run_script(
            "--yes",
            binaries=("container", "docker"),
            FAKE_DOCKER_DOWN="1",
            FAKE_NO_BUILDER="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        self.assertIn("SKIP  apple-container: no builder", result.stdout)
        self.assertIn("SKIP  docker: docker engine not reachable", result.stdout)
        self.assertIn("SKIP  podman: podman not on PATH", result.stdout)
        self.assertIn("Nothing to clean.", result.stdout)

    def test_dry_run_changes_nothing(self):
        result, calls = self.run_script("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        self.assertIn("docker: docker system prune --all --force", result.stdout)
        self.assertIn("Dry run: nothing executed.", result.stdout)

    def test_requires_confirmation(self):
        # Without a terminal, --yes is required.
        result, calls = self.run_script(stdin="y\n")
        self.assertEqual(result.returncode, 64)
        self.assertIn("pass --yes", result.stderr)
        self.assertEqual(calls, [])

    def test_a_failed_cleanup_fails_but_the_others_still_run(self):
        result, calls = self.run_script("--yes", FAKE_DOCKER_FAIL="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL  docker (exit 2)", result.stdout)
        self.assertIn("podman system prune --all --force", calls)

    def test_rejects_unknown_runtimes(self):
        result, _ = self.run_script("--runtimes", "chroot")
        self.assertEqual(result.returncode, 64)
        self.assertIn("unknown runtime 'chroot'", result.stderr)


if __name__ == "__main__":
    unittest.main()
