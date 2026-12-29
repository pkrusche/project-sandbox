"""Forward only the active Antigravity CLI OAuth login into a private session."""

import base64
import json
import subprocess
import sys
from pathlib import Path

from . import generated_files, host_tools

_TOKEN = "antigravity-oauth-token"
_FILE_MARKER = "antigravity-oauth-token-unified-session"


def _keyring_login(account: str) -> str | None:
    if sys.platform == "darwin":
        command = [
            "security",
            "find-generic-password",
            "-s",
            "gemini",
            "-a",
            account,
            "-w",
        ]
    elif sys.platform == "linux":
        command = ["secret-tool", "lookup", "service", "gemini", "username", account]
    else:
        return None
    try:
        result = host_tools.run(command, capture_output=True, timeout=5)
        if result.returncode:
            return None
        value = result.stdout.strip()
        # go-keyring encodes macOS generic passwords before invoking security.
        if value.startswith(b"go-keyring-base64:"):
            value = base64.b64decode(value.split(b":", 1)[1], validate=True)
        elif value.startswith(b"go-keyring-encoded:"):
            value = bytes.fromhex(value.split(b":", 1)[1].decode("ascii"))
        return value.decode("utf-8") or None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def stage_login(home: Path, destination: Path) -> tuple[str, ...]:
    """Stage one token and return the secrets to redact from headless output.

    agy uses different unified-session markers for native and file storage.
    Never fall back to a different account if the selected slot is empty.
    """
    gemini = home / ".gemini"
    source = gemini / "antigravity-cli"
    file_mode = (source / _FILE_MARKER).is_file()
    unified = file_mode or (gemini / "antigravity-unified-session").is_file()
    suffix = "-unified" if unified else ""
    filename = _TOKEN + suffix
    raw = None
    if not file_mode and source.is_dir():
        raw = _keyring_login("antigravity" + suffix)
    if not raw:
        try:
            raw = generated_files.read_text(source / filename, single_link=True)
        except FileNotFoundError:
            return ()
        except (OSError, ValueError):
            raise SystemExit(
                f"Cannot safely read Antigravity login at {source / filename}"
            ) from None
    try:
        login = json.loads(raw)
    except ValueError:
        login = None
    token = login.get("token") if isinstance(login, dict) else None
    if not isinstance(token, dict):
        raise SystemExit(
            "Invalid Antigravity OAuth login. Run 'agy login' on the host."
        )
    secrets = tuple(
        value
        for key in ("access_token", "refresh_token", "id_token")
        if isinstance(value := token.get(key), str) and value
    )
    if not secrets:
        return ()
    with generated_files.directory(destination, create=True, mode=0o700) as directory:
        generated_files.write_bytes_at(directory, filename, raw.encode(), mode=0o600)
        if unified:
            generated_files.write_bytes_at(directory, _FILE_MARKER, b"", mode=0o600)
    return secrets
