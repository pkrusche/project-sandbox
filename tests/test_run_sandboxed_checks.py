"""scripts/run-sandboxed-checks.sh: check order, pytest arguments and summary."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run-sandboxed-checks.sh"

# Fake uv: logs `uv run ARGS` and exits with $FAKE_UV_FAIL_EXIT when the tool
# (the word after `run`) equals $FAKE_UV_FAIL.
FAKE_UV = f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_UV_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
tool = args[1] if args[:1] == ["run"] and len(args) > 1 else ""
if tool and tool == os.environ.get("FAKE_UV_FAIL"):
    sys.exit(int(os.environ.get("FAKE_UV_FAIL_EXIT", "1")))
"""


class RunSandboxedChecksTests(unittest.TestCase):
    def _run(
        self, *args: str, **env: str
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            uv = bindir / "uv"
            uv.write_text(FAKE_UV)
            uv.chmod(0o755)
            log = Path(tmp) / "uv.log"
            result = subprocess.run(
                ["bash", str(SCRIPT), *args],
                env={
                    **os.environ,
                    "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_UV_LOG": str(log),
                    **env,
                },
                capture_output=True,
                text=True,
                check=False,
            )
            calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def test_runs_format_lint_types_and_tests(self) -> None:
        result, calls = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                "run ruff format --check .",
                "run ruff check .",
                "run ty check",
                "run pytest -q",
            ],
        )
        for name in ("ruff format", "ruff lint", "ty", "pytest"):
            self.assertIn(f"  PASS {name}\n", result.stdout)

    def test_arguments_go_to_pytest(self) -> None:
        result, calls = self._run("-n", "auto", "-k", "merge")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], "run pytest -n auto -k merge")

    def test_failure_still_runs_later_checks_and_fails_overall(self) -> None:
        result, calls = self._run(FAKE_UV_FAIL="ty", FAKE_UV_FAIL_EXIT="2")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 4)
        self.assertIn("  FAIL ty  (exit 2)\n", result.stdout)
        self.assertIn("  PASS pytest\n", result.stdout)


if __name__ == "__main__":
    unittest.main()
