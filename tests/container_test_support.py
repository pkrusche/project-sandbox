"""Shared helpers for the opt-in real-container tests."""

import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def container_temp_dir(prefix: str) -> tempfile.TemporaryDirectory[str]:
    """Return a temporary directory that container runtimes can bind-mount.

    Runtimes that use a VM see only the host paths it shares, which need not
    include the macOS per-user ``$TMPDIR``. Like the e2e scripts, keep the
    files under the checkout's gitignored ``.project-sandbox/e2e``.
    """
    base = REPO_ROOT / ".project-sandbox" / "e2e"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The private state root refuses group-writable ancestors.
    base.chmod(0o700)
    return tempfile.TemporaryDirectory(prefix=prefix, dir=base)
