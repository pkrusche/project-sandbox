"""Regression: e2e scratch directories stay owner-only whatever the umask."""

import os
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase

HELPER = Path(__file__).resolve().parents[1] / "scripts" / "e2e-scratch.sh"
DIRS = (".project-sandbox", ".project-sandbox/e2e", ".project-sandbox/verify-timeout")


def _prepare(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            "-c",
            'umask 002; . "$1" && prepare_e2e_scratch "$2"',
            "_",
            HELPER,
            root,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


class E2eScratchTests(TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_creates_directories_without_group_or_world_write(self) -> None:
        self.assertEqual(_prepare(self.root).returncode, 0)
        for name in DIRS:
            self.assertEqual((self.root / name).stat().st_mode & 0o022, 0, name)

    def test_tightens_directories_an_earlier_suite_left_group_writable(self) -> None:
        (self.root / ".project-sandbox/e2e").mkdir(parents=True)
        for name in DIRS[:2]:
            os.chmod(self.root / name, 0o775)
        self.assertEqual(_prepare(self.root).returncode, 0)
        for name in DIRS:
            self.assertEqual((self.root / name).stat().st_mode & 0o022, 0, name)

    def test_refuses_symlinked_scratch_directory(self) -> None:
        outside = self.root / "outside"
        outside.mkdir(mode=0o775)
        os.chmod(outside, 0o775)
        (self.root / ".project-sandbox").symlink_to(outside)
        result = _prepare(self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(outside.stat().st_mode & 0o777, 0o775)
        self.assertEqual(list(outside.iterdir()), [])

    def test_host_locks_suite_tightens_scratch_before_use(self) -> None:
        # host-locks is the suite whose private state root refuses a
        # group-writable ancestor left behind by earlier suites.
        script = (HELPER.parent / "e2e-host-locks.sh").read_text()
        self.assertLess(
            script.index('prepare_e2e_scratch "$ROOT"'),
            script.index('RUN_DIR="$(mktemp -d "$TMP_BASE/'),
        )
