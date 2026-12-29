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
    ".agents",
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
# Larger trees get one metadata fingerprint instead of per-entry reporting.
MAX_SUMMARY_ENTRIES = 100_000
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


def _walk_error(error: OSError) -> None:
    raise error


def _summary(parent: int, name: str) -> Fingerprint:
    """Fingerprint a tree too large to report entry by entry.

    Change times cannot be set from inside a session, so any content or
    metadata change below the root alters the digest without reading files.
    An empty digest means the tree could not be verified.
    """
    digest = hashlib.sha256()
    count = 0
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
    try:
        root = os.fstat(fd)
        digest.update(f"{root.st_mode} {root.st_ctime_ns}\n".encode())
        for path, dirs, files, directory in os.fwalk(
            ".", dir_fd=fd, follow_symlinks=False, onerror=_walk_error
        ):
            dirs.sort()
            for child in sorted(dirs + files):
                info = os.stat(child, dir_fd=directory, follow_symlinks=False)
                count += 1
                if count > MAX_SUMMARY_ENTRIES:
                    return "not enumerated", 0, ""
                digest.update(os.fsencode(f"{path}/{child}") + b"\0")
                digest.update(
                    f"{info.st_mode} {info.st_size} {info.st_ino} "
                    f"{info.st_mtime_ns} {info.st_ctime_ns}\n".encode()
                )
    finally:
        os.close(fd)
    return "not enumerated", count, digest.hexdigest()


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
                # For example, a regular file replacing the .claude directory.
                entries[relative] = ("non-directory ancestor", 0, "")
                return
            parent = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent
            )
            stack.callback(os.close, parent)
        try:
            _scan(parent, parts[-1], relative, entries)
        except EnumerationLimit:
            entries.clear()
            entries[relative] = _summary(parent, parts[-1])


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


_COLLAPSED = ("not enumerated", "unreadable")


def difference(before: Manifest, after: Manifest) -> list[Change]:
    # A watched root that one side could not enumerate replaces its whole
    # subtree. Report the root once instead of every child as added/removed.
    collapsed = {
        path
        for manifest in (before, after)
        for path, item in manifest.items()
        if item[0] in _COLLAPSED
    }
    changes: list[Change] = []
    for path in sorted(before.keys() | after.keys()):
        if any(path.startswith(f"{root}/") for root in collapsed):
            continue
        old, new = before.get(path), after.get(path)
        unverified = new is not None and new[0] == "not enumerated" and not new[2]
        if old == new and not unverified:
            continue
        if any(item and item[0] == "not enumerated" for item in (old, new)):
            kind = "changed (not enumerated)"
        elif any(item and item[0] == "unreadable" for item in (old, new)):
            kind = "changed (unreadable)"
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
