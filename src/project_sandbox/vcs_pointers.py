"""Validate metadata pointers before using host-derived VCS paths."""

import os
import posixpath
import shlex
from pathlib import Path

from . import generated_files


def read(path: Path, *, gitfile: bool = False) -> str:
    value = generated_files.read_text(path, single_link=True).strip()
    if gitfile:
        if not value.startswith("gitdir: "):
            raise ValueError(f"Invalid Git worktree pointer: {path}")
        value = value.removeprefix("gitdir: ")
    if not value or any(char in value for char in "\n\r\0"):
        raise ValueError(f"Invalid VCS pointer: {path}")
    return value


def matches(path: Path, value: str, expected: Path) -> bool:
    actual = path.parent / value
    return Path(os.path.normpath(actual)) == expected and actual.resolve() == expected


def check(path: Path, expected: Path, *, recovery: str, gitfile: bool = False) -> bool:
    """Check the expected host path and return whether the spelling is absolute."""
    try:
        value = read(path, gitfile=gitfile)
        if matches(path, value, expected):
            return Path(value).is_absolute()
    except (ValueError, OSError, RuntimeError):
        pass
    raise ValueError(f"Unexpected VCS pointer {path}; expected {expected}. {recovery}")


def target(source: Path, host_parent: Path, guest_parent: str, absolute: bool) -> str:
    if absolute:
        return str(source)
    return posixpath.normpath(
        posixpath.join(guest_parent, os.path.relpath(source, host_parent))
    )


def git_recovery(repo: Path, workspace: Path) -> str:
    return f"Review the metadata and run git -C {shlex.quote(str(repo))} worktree repair {shlex.quote(str(workspace))}."
