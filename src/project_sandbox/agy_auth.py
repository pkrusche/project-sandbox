"""Forward one Antigravity OAuth login or Gemini API key into a private session."""

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Literal, NamedTuple

from . import generated_files, host_tools

_TOKEN = "antigravity-oauth-token"
_FILE_MARKER = "antigravity-oauth-token-unified-session"
PASS_ENTRY = "gemini-api-key"


class Login(NamedTuple):
    """The active host login, held in memory until a session stages it."""

    raw: str
    kind: Literal["oauth", "unified", "gemini"]
    secrets: tuple[str, ...]  # redacted from headless output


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


def read_login(home: Path) -> Login | None:
    """Read the active login from the host, or return None when logged out.

    agy uses different unified-session markers for native and file storage.
    Never fall back to a different account if the selected slot is empty.
    """
    # The home directory or ~/.gemini may be a symlink (ostree systems, dotfile
    # managers). Only the token file itself must not be a link.
    gemini = (home / ".gemini").resolve()
    source = (gemini / "antigravity-cli").resolve()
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
            return None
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
    return Login(raw, "unified" if unified else "oauth", secrets) if secrets else None


def read_pass_key(entry: str = PASS_ENTRY) -> Login | None:
    """Read just the first line of the optional host password-store entry."""
    try:
        result = host_tools.run(
            ["pass", "show", entry],
            capture_output=True,
            text=True,
            timeout=120,  # Allow time for GPG pinentry.
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None
    if result.returncode or not result.stdout:
        return None
    key = result.stdout.splitlines()[0].strip()
    if not key:
        return None
    if "\x00" in key or any(ch.isspace() for ch in key):
        raise SystemExit(f"Invalid Gemini API key in pass entry {entry!r}.")
    return Login(key, "gemini", (key,))


def stage_login(login: Login, destination: Path) -> None:
    """Stage one credential for the entrypoint in a private directory."""
    filename = {
        "oauth": _TOKEN,
        "unified": _TOKEN + "-unified",
        "gemini": "gemini-api-key",
    }[login.kind]
    with generated_files.directory(destination, create=True, mode=0o700) as directory:
        generated_files.write_bytes_at(
            directory, filename, login.raw.encode(), mode=0o600
        )
        if login.kind == "unified":
            generated_files.write_bytes_at(directory, _FILE_MARKER, b"", mode=0o600)
