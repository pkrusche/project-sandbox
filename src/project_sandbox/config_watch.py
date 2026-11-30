"""Compare project config without traversing symlinks."""

import hashlib
import os
import stat
import subprocess
from contextlib import ExitStack
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NotRequired, TypedDict

from . import generated_files, host_tools

WATCHED_PATHS = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".mcp.json",
    ".codex",
    ".pi",
    ".opencode",
    "opencode.json",
    "opencode.jsonc",
    ".vscode/tasks.json",
    ".vscode/settings.json",
    ".vscode/launch.json",
    ".idea/runConfigurations",
    ".run",
    ".devcontainer",
)
MAX_ENTRIES = 2000
EXEC_KEYS = (
    "core.hookspath",
    "core.fsmonitor",
    "core.sshcommand",
    "core.pager",
    "core.editor",
    "core.askpass",
    "core.gitproxy",
    "core.attributesfile",
    "filter.*",
    "diff.*.textconv",
    "diff.*.command",
    "diff.external",
    "merge.*.driver",
    "gpg.program",
    "gpg.*.program",
    "credential.helper",
    "credential.*.helper",
    "include.path",
    "includeif.*.path",
    "sequence.editor",
    "pager.*",
    "interactive.difffilter",
    "remote.*.uploadpack",
    "remote.*.receivepack",
    "remote.*.vcs",
    "url.*.insteadof",
    "protocol.allow",
    "protocol.*.allow",
    "uploadpack.packobjectshook",
    "init.templatedir",
    "*.cmd",
    "web.browser",
)


class Change(TypedDict):
    path: str
    tree: str
    kind: str
    quarantine: NotRequired[str]
    exec_keys: NotRequired[list[str]]


Fingerprint = tuple[str, int, str]
Manifest = dict[str, Fingerprint]


def git_config(data: bytes) -> dict[str, list[str]]:
    try:
        result = host_tools.git(
            None,
            ["config", "--file", "-", "--no-includes", "--list", "--null"],
            input=data,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode:
        return {}
    entries: dict[str, list[str]] = {}
    for field in result.stdout.decode(errors="replace").split("\0"):
        if field:
            key, _, value = field.partition("\n")
            entries.setdefault(key, []).append(value)
    return entries


def executable_keys(config: dict[str, list[str]]) -> list[str]:
    return sorted(
        key
        for key, values in config.items()
        if any(fnmatchcase(key.lower(), pattern) for pattern in EXEC_KEYS)
        or (key.lower().startswith("alias.") and any(v.startswith("!") for v in values))
    )


def watched_paths(workspace: Path, config: bytes | None) -> tuple[str, ...]:
    hooks_paths = git_config(config).get("core.hookspath", []) if config else []
    if not hooks_paths or not hooks_paths[-1]:
        return WATCHED_PATHS
    try:
        workspace = Path(os.path.normpath(workspace.absolute()))
        resolved_workspace = workspace.resolve()
        candidate = workspace / Path(hooks_paths[-1]).expanduser()
        candidate.resolve().relative_to(resolved_workspace)
        lexical = Path(os.path.normpath(candidate))
        base = workspace if lexical.is_relative_to(workspace) else resolved_workspace
        relative = lexical.relative_to(base)
    except (ValueError, OSError, RuntimeError):
        return WATCHED_PATHS
    if relative == Path(".") or relative.parts[0] in (".git", ".jj"):
        return WATCHED_PATHS
    return tuple(dict.fromkeys((*WATCHED_PATHS, str(relative))))


class EnumerationLimit(Exception):
    pass


def _link_fingerprint(parent: int, name: str, kind: str) -> Fingerprint:
    target = os.fsencode(os.readlink(name, dir_fd=parent))
    return kind, len(target), hashlib.sha256(target).hexdigest()


def _scan(parent: int, name: str, path: str, entries: Manifest) -> None:
    if len(entries) >= MAX_ENTRIES:
        raise EnumerationLimit
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    kind = stat.S_IFMT(info.st_mode)
    if kind == stat.S_IFDIR:
        entries[path] = ("directory", 0, "")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
        try:
            with os.scandir(fd) as directory:
                for child in directory:
                    _scan(fd, child.name, f"{path}/{child.name}", entries)
        finally:
            os.close(fd)
    elif kind == stat.S_IFREG:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as handle:
            observed = os.fstat(handle.fileno())
            if not stat.S_ISREG(observed.st_mode):
                raise OSError(f"Watched file changed type while opening {path}")
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        entries[path] = ("file", observed.st_size, digest)
    elif kind == stat.S_IFLNK:
        entries[path] = _link_fingerprint(parent, name, "symlink")
    else:
        entries[path] = (f"special {kind}", 0, "")


def _scan_watched(workspace: Path, relative: str, entries: Manifest) -> None:
    parts = Path(relative).parts
    with ExitStack() as stack:
        parent = stack.enter_context(generated_files.directory(workspace))
        for name in parts[:-1]:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                entries[relative] = _link_fingerprint(
                    parent, name, "symlinked ancestor"
                )
                return
            if not stat.S_ISDIR(info.st_mode):
                return
            parent = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent
            )
            stack.callback(os.close, parent)
        _scan(parent, parts[-1], relative, entries)


def manifest(workspace: Path, paths: tuple[str, ...]) -> Manifest:
    result: Manifest = {}
    for relative in paths:
        entries: Manifest = {}
        try:
            _scan_watched(workspace, relative, entries)
        except FileNotFoundError:
            pass
        except (EnumerationLimit, RecursionError):
            entries = {relative: ("not enumerated", 0, "")}
        except OSError:
            entries = {relative: ("unreadable", 0, "")}
        result.update(entries)
    return result


def difference(before: Manifest, after: Manifest) -> list[Change]:
    changes: list[Change] = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if any(item and item[0] == "not enumerated" for item in (old, new)):
            kind = "changed (not enumerated)"
        elif old is None:
            kind = "added"
        elif new is None:
            kind = "removed"
        elif new[0] != old[0]:
            kind = "changed type"
        elif new != old:
            kind = "modified"
        else:
            continue
        changes.append({"path": path, "tree": "workspace", "kind": kind})
    return changes


def print_changes(changes: list[Change]) -> None:
    if changes:
        print("Host-executed config changes")
    for change in changes:
        # Quote names, which can contain control characters.
        print(f"  {change['tree']} {change['path']!r} {change['kind']}")
        if quarantine := change.get("quarantine"):
            print(f"    Saved session version at {quarantine!r}")
        if keys := change.get("exec_keys"):
            print(f"    Exec-capable Git keys {', '.join(repr(key) for key in keys)}")
