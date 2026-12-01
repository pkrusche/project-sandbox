"""Protect full-session VCS config with a shared, private recovery baseline."""

import base64
import contextlib
import ctypes
import json
import os
import posixpath
import stat
import sys
import uuid
from collections.abc import Callable, Generator
from pathlib import Path

from . import config_watch, generated_files, host_locks, mount_storage, vcs_pointers
from .container_cli import MountSpec, Runtime, parse_mount

_STATE_LOCK = "repo-config"
_LEASE_LOCK = "repo-config-session"


def _state_root() -> Path:
    return mount_storage.storage_root().parent / "repo-config"


def _state_path(project: Path) -> Path:
    return mount_storage.project_dir(project, root=_state_root()) / "baseline.json"


def _read_state(path: Path) -> dict:
    try:
        with mount_storage.directory(path.parent, root=_state_root()):
            return json.loads(generated_files.read_text(path, single_link=True))
    except FileNotFoundError:
        return {"sessions": [], "files": {}, "flags": {}}


def _save(path: Path, state: dict) -> None:
    with mount_storage.directory(
        path.parent, root=_state_root(), create=True
    ) as parent:
        generated_files.write_bytes_at(
            parent, path.name, json.dumps(state).encode(), mode=0o600
        )


def _is_git_dir(path: Path) -> bool:
    """Match a checkout's .git and the internal backend of a non-colocated jj store."""
    return path.name == ".git" or (
        path.name == "git"
        and path.parent.name == "store"
        and path.parent.parent.name == "repo"
    )


def _internal_backend(repo: Path) -> Path | None:
    """Return the bare Git backend that ``jj git init --no-colocate`` keeps in the store.

    Host ``jj git`` commands run Git against it, so its config and hooks are
    host-executed even though the directory is already inside ``.jj/repo``.
    """
    store = repo / "store"
    backend = store / "git"
    for path in (store, backend):
        if path.is_symlink():
            raise ValueError(f"Symlinked VCS metadata directory: {path}")
    if not backend.is_dir():
        return None
    with generated_files.directory(backend):
        pass
    return backend


def _repo_dirs(project: Path, workspace: Path) -> list[Path]:
    paths = dict.fromkeys(
        (
            project / ".git",
            project / ".jj",
            project / ".jj/repo",
            workspace / ".jj",
        )
    )
    if workspace != project:
        paths[workspace / ".git"] = None
    result = []
    for path in paths:
        # The .jj/repo pointer of a secondary workspace and Git gitfiles
        # are handled by the VCS layout checks.
        if path.is_symlink():
            raise ValueError(f"Symlinked VCS metadata directory: {path}")
        if path.is_dir():
            with generated_files.directory(path):
                pass
            result.append(path)
            if path == project / ".jj/repo" and (backend := _internal_backend(path)):
                result.append(backend)
    return result


def _git_files(directory: Path, prefix: str = "") -> dict[Path, tuple[str, str]]:
    """List the config files Git reads from one Git directory."""
    files = {
        directory / name: ("git", f"{prefix}{name}")
        for name in ("config", "config.worktree")
    }
    worktrees = directory / "worktrees"
    try:
        with (
            generated_files.directory(worktrees) as parent,
            os.scandir(parent) as children,
        ):
            for entry in children:
                if entry.is_dir(follow_symlinks=False):
                    path = f"worktrees/{entry.name}/config.worktree"
                    files[directory / path] = ("git", f"{prefix}{path}")
    except FileNotFoundError:
        pass
    return files


def _files(project: Path, workspace: Path) -> dict[Path, tuple[str, str]]:
    files = {}
    for directory in _repo_dirs(project, workspace):
        if _is_git_dir(directory):
            files.update(
                _git_files(
                    directory, "" if directory.name == ".git" else "repo/store/git/"
                )
            )
        elif directory.name == ".jj":
            files[directory / "workspace-config-id"] = ("jj", "workspace-config-id")
        else:
            for name in ("config-id", "config.toml"):
                files[directory / name] = ("jj", f"repo/{name}")
    return files


# jj 0.3x+ keeps repo config in ~/.config/jj/repos/<config-id>/ and leaves
# this compatibility symlink to it. It is the only config entry that may be a link.
_LEGACY_JJ_CONFIG = "repo/config.toml"


def _entry(parent: int, name: str) -> tuple[str, bytes | None, int]:
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return "missing", None, 0
    if stat.S_ISLNK(info.st_mode):
        return "link", os.fsencode(os.readlink(name, dir_fd=parent)), 0
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return "other", None, 0
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return "other", None, 0
        data = handle.read()
    return "file", data, stat.S_IMODE(info.st_mode)


def _snapshot(path: Path, tree: str, label: str) -> dict:
    with generated_files.directory(path.parent) as parent:
        kind, data, mode = _entry(parent, path.name)
    if kind == "other" or (kind == "link" and label != _LEGACY_JJ_CONFIG):
        raise ValueError(
            f"Repository config must be a regular, single-link file: {path}"
        )
    record = {
        "tree": tree,
        "label": label,
        "data": base64.b64encode(data).decode() if data is not None else None,
        "mode": mode,
    }
    if kind == "link":
        record["link"] = True
    return record


def _kind(record: dict) -> str:
    if record["data"] is None:
        return "missing"
    return "link" if record.get("link") else "file"


def _data(record: dict) -> bytes | None:
    encoded = record["data"]
    return base64.b64decode(encoded) if encoded is not None else None


def _changes(
    project: Path, state: dict, session: str, *, restore: bool
) -> list[config_watch.Change]:
    known: dict[str, dict] = dict(state["files"])
    # Include config.worktree files in entries created during the session.
    for path, (tree, label) in _files(project, project).items():
        known.setdefault(
            str(path), {"tree": tree, "label": label, "data": None, "mode": 0}
        )
    changes = []
    for pathname, record in known.items():
        path = Path(pathname)
        data = _data(record)
        try:
            with generated_files.directory(path.parent) as parent:
                kind, current, mode = _entry(parent, path.name)
                if kind == _kind(record) and data == current and mode == record["mode"]:
                    continue
                if kind != "file":
                    current = None  # A link target is not config text.
                change: config_watch.Change = {
                    "path": record["label"],
                    "tree": record["tree"],
                    "kind": (
                        "added"
                        if data is None
                        else "removed"
                        if kind == "missing"
                        else "changed type"
                        if kind != _kind(record)
                        else "modified"
                    ),
                }
                if restore and kind != "missing":
                    name = f"{path.name}.project-sandbox-{session}"
                    try:
                        os.stat(name, dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        name += f"-{uuid.uuid4().hex}"
                    os.rename(path.name, name, src_dir_fd=parent, dst_dir_fd=parent)
                    change["quarantine"] = str(path.parent / name)
                    if record["tree"] == "git":
                        moved, current, _ = _entry(parent, name)
                        if moved != "file":
                            current = None
                if restore and data is not None:
                    if record.get("link"):
                        os.symlink(data, path.name, dir_fd=parent)
                    else:
                        generated_files.write_bytes_at(
                            parent, path.name, data, mode=record["mode"]
                        )
        except FileNotFoundError:
            if data is None:
                continue
            if restore:
                raise ValueError(
                    f"Cannot restore repository config: parent of {path} disappeared"
                ) from None
            change = {
                "path": record["label"],
                "tree": record["tree"],
                "kind": "removed",
            }
            current = None
        if current is not None and record["tree"] == "git":
            keys = _changed_exec_keys(data, current)
            if keys:
                change["exec_keys"] = keys
        changes.append(change)
    return changes


def _changed_exec_keys(baseline: bytes | None, current: bytes) -> list[str]:
    """Report exec-capable keys the session added or changed, not pre-existing ones."""
    config = config_watch.git_config(current)
    before = config_watch.git_config(baseline) if baseline else {}
    return [
        key
        for key in config_watch.executable_keys(config)
        if config[key] != before.get(key)
    ]


def _fchflags(fd: int, flags: int) -> None:
    call = ctypes.CDLL(None, use_errno=True).fchflags
    call.argtypes = (ctypes.c_int, ctypes.c_uint)
    call.restype = ctypes.c_int
    if call(fd, flags) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


@contextlib.contextmanager
def _flag_file(path: Path):
    with generated_files.directory(path.parent) as parent:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Unsafe config file for immutable flag: {path}")
            yield fd, info
        finally:
            os.close(fd)


def _set_flags(state_path: Path, state: dict, paths: list[Path]) -> bool:
    """Lock all paths or none: a partial failure rolls back this call's flags."""
    added: dict[str, list[int]] = {}
    try:
        for path in paths:
            with _flag_file(path) as (fd, info):
                if info.st_flags & stat.UF_IMMUTABLE:
                    continue  # Preserve a flag the user set independently.
                # Record before setting so that recovery can clear it after a crash.
                added[str(path)] = state["flags"][str(path)] = [
                    info.st_dev,
                    info.st_ino,
                ]
                _save(state_path, state)
                _fchflags(fd, info.st_flags | stat.UF_IMMUTABLE)
    except (OSError, AttributeError):
        _rollback_flags(state_path, state, added)
        return False
    return True


def _rollback_flags(state_path: Path, state: dict, added: dict[str, list[int]]) -> None:
    for name, identity in added.items():
        try:
            _clear_flags({name: identity})
        except (OSError, AttributeError, ValueError):
            continue  # Keep the record so that recovery retries the clear.
        state["flags"].pop(name, None)
    if added:
        try:
            _save(state_path, state)
        except (OSError, ValueError):
            pass


def _clear_flags(flags: dict[str, list[int]]) -> None:
    for pathname, identity in flags.items():
        path = Path(pathname)
        try:
            with generated_files.directory(path.parent) as parent:
                current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if [
                current.st_dev,
                current.st_ino,
            ] != identity or not getattr(current, "st_flags", 0) & stat.UF_IMMUTABLE:
                continue
            with _flag_file(path) as (fd, info):
                if [
                    info.st_dev,
                    info.st_ino,
                ] == identity and info.st_flags & stat.UF_IMMUTABLE:
                    _fchflags(fd, info.st_flags & ~stat.UF_IMMUTABLE)
        except FileNotFoundError:
            pass


def _reap(project: Path, state_path: Path, state: dict) -> list[config_watch.Change]:
    running = []
    previous = state["sessions"]
    for session in previous:
        try:
            with host_locks.path_lock(
                _LEASE_LOCK, state_path.parent / session, blocking=False
            ):
                pass
        except BlockingIOError:
            running.append(session)
    if running:
        if running != previous:
            state["sessions"] = running
            _save(state_path, state)
        return []
    _clear_flags(state["flags"])
    changes = _changes(
        project, state, previous[-1] if previous else "recovery", restore=True
    )
    generated_files.remove(state_path)
    return changes


def recover(project: Path, *, for_capture: bool = False) -> list[config_watch.Change]:
    state_path = _state_path(project)
    if not os.path.lexists(state_path):
        return []
    with host_locks.path_lock(_STATE_LOCK, project):
        return _recover(project, state_path, for_capture=for_capture)


def _recover(
    project: Path, state_path: Path, *, for_capture: bool
) -> list[config_watch.Change]:
    state = _read_state(state_path)
    if not state["sessions"]:
        return []
    changes = _reap(project, state_path, state)
    if (
        for_capture
        and os.path.lexists(state_path)
        and _changes(project, state, "active", restore=False)
    ):
        raise ValueError(
            "Another full-access session changed repository config. Wait for it to finish before using host Git or jj."
        )
    return changes


def _adopt_entry(project: Path, state_path: Path, entry: Path) -> None:
    """Baseline config files Git created in this process's new worktree entry.

    Without this, a session starting while another full session runs treats
    every new ``worktrees/*/config.worktree`` as session-created and
    quarantines a file Git itself wrote during ``git worktree add``.
    """
    state = _read_state(state_path)
    if not state["sessions"]:
        return  # Protection.start() takes a normal snapshot.
    entry = entry.resolve()
    added = False
    for path, (tree, label) in _git_files(project / ".git").items():
        if str(path) not in state["files"] and path.parent.resolve() == entry:
            state["files"][str(path)] = _snapshot(path, tree, label)
            added = True
    if added:
        _save(state_path, state)


def _no_adopt(entry: Path) -> None:
    raise ValueError("Cannot adopt a worktree entry while removing a workspace")


@contextlib.contextmanager
def branch_operation(
    project: Path,
    *,
    removing_workspace: Path | None = None,
    removing_entry: Path | None = None,
) -> Generator[Callable[[Path], None], None, None]:
    """Serialize host branch operations with repository config recovery.

    The yielded callable records a worktree entry this operation created.
    """
    state_path = _state_path(project)
    with host_locks.path_lock(_STATE_LOCK, project):
        config_watch.print_changes(_recover(project, state_path, for_capture=True))
        if removing_workspace is None:
            yield lambda entry: _adopt_entry(project, state_path, entry)
            return
        state = _read_state(state_path)
        if not state["sessions"]:
            yield _no_adopt
            return
        roots = (
            (removing_workspace,)
            if removing_entry is None
            else (removing_workspace, removing_entry)
        )
        flags = {
            name: identity
            for name, identity in state["flags"].items()
            if any(Path(name).is_relative_to(root) for root in roots)
        }
        try:
            _clear_flags(flags)
            yield _no_adopt
        finally:
            removed = [root for root in roots if not os.path.lexists(root)]
            retired = [
                name
                for name in state["files"]
                if any(Path(name).is_relative_to(root) for root in removed)
            ]
            for name in retired:
                del state["files"][name]
                state["flags"].pop(name, None)
            if retired:
                _save(state_path, state)
            # A failed removal can leave the workspace in use by the shared
            # repository. Restore the flags we temporarily lifted on its files.
            if not _set_flags(
                state_path,
                state,
                [Path(name) for name in flags if name in state["flags"]],
            ):
                print(
                    "[W] Could not restore immutable flags on retained workspace config."
                )


def supports_file_binds(runtime: Runtime, platform: str | None = None) -> bool:
    """Native Linux Docker and Podman can bind single config files read-only."""
    return (platform or sys.platform).startswith("linux") and runtime.name in {
        "docker",
        "podman",
    }


def supports_file_flags(runtime: Runtime, platform: str | None = None) -> bool:
    """macOS hosts lock config with the user immutable flag on every runtime.

    The host enforces the flag on writes arriving through any VM file sharing,
    verified live on Apple ``container``, Docker Desktop, Podman machine and
    Colima (VZ, virtiofs) by ``scripts/e2e-config-protection.py``.
    """
    del runtime
    return (platform or sys.platform) == "darwin"


class Protection:
    def __init__(self, project: Path, workspace: Path, session: str, runtime: Runtime):
        self.project = project
        self.workspace = workspace
        self.session = session
        self.state_path = _state_path(project)
        self.lease = contextlib.ExitStack()
        self.bind_files = supports_file_binds(runtime)
        self.lock_files = supports_file_flags(runtime)
        self.active = False
        self.git_config: bytes | None = None

    def start(self) -> None:
        try:
            with host_locks.path_lock(_STATE_LOCK, self.project):
                files = _files(self.project, self.workspace)
                if not files:
                    return
                self.lease.enter_context(
                    host_locks.path_lock(
                        _LEASE_LOCK,
                        self.state_path.parent / self.session,
                        blocking=False,
                    )
                )
                state = _read_state(self.state_path)
                if state["sessions"]:
                    config_watch.print_changes(
                        _reap(self.project, self.state_path, state)
                    )
                    state = _read_state(self.state_path)
                for path, (tree, label) in files.items():
                    if str(path) not in state["files"]:
                        # New worktrees may add new paths. Never re-snapshot a
                        # pre-existing config already covered by this baseline.
                        baseline = _snapshot(path, tree, label)
                        if (
                            state["sessions"]
                            and tree == "git"
                            and label.startswith("worktrees/")
                        ):
                            baseline.update(data=None, mode=0)
                        state["files"][str(path)] = baseline
                self.git_config = self._effective_git_config(state)
                state["sessions"].append(self.session)
                _save(self.state_path, state)
                self.active = True
                if self.lock_files:
                    self.lock_files = _set_flags(
                        self.state_path,
                        state,
                        [
                            path
                            for path in files
                            if _kind(state["files"][str(path)]) == "file"
                        ],
                    )
                if not self.bind_files and not self.lock_files:
                    print(
                        "[W] Repository config is restored after the session. It can be changed while this session runs."
                    )
        except BaseException:
            if not self.active:
                self.lease.close()
            raise

    def _worktree_config(self) -> Path | None:
        """Locate the config.worktree Git applies to this session's checkout."""
        common = self.project / ".git"
        if self.workspace == self.project:
            return common / "config.worktree"
        gitfile = self.workspace / ".git"
        try:
            entry = gitfile.parent / vcs_pointers.read(gitfile, gitfile=True)
            expected = common / "worktrees" / entry.name
            if entry.resolve() != expected.resolve():
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        return expected / "config.worktree"

    def _effective_git_config(self, state: dict) -> bytes | None:
        """Return the baseline config Git uses for hooks, including config.worktree."""
        record = state["files"].get(str(self.project / ".git/config"))
        config = _data(record) if record is not None else None
        if config is None:
            return None
        enabled = config_watch.git_config(config).get("extensions.worktreeconfig")
        if not enabled or enabled[-1].lower() not in ("", "true", "yes", "on", "1"):
            return config
        path = self._worktree_config()
        record = state["files"].get(str(path)) if path is not None else None
        extra = _data(record) if record is not None else None
        return config if extra is None else config + b"\n" + extra

    def finish(self) -> tuple[list[config_watch.Change], bool]:
        if not self.active:
            return [], True
        try:
            with host_locks.path_lock(_STATE_LOCK, self.project):
                state = _read_state(self.state_path)
                _reap(self.project, self.state_path, state)
                state["sessions"].remove(self.session)
                if state["sessions"]:
                    changes = _changes(self.project, state, self.session, restore=False)
                    _save(self.state_path, state)
                    return changes, not changes
                _clear_flags(state["flags"])
                changes = _changes(self.project, state, self.session, restore=True)
                generated_files.remove(self.state_path)
                return changes, True
        finally:
            self.active = False
            self.lease.close()


def read_git_config(project: Path) -> bytes | None:
    try:
        with generated_files.directory(project / ".git") as parent:
            kind, data, _ = _entry(parent, "config")
            return data if kind == "file" else None
    except (FileNotFoundError, NotADirectoryError):
        return None


def _regular_config(path: Path, *, allow_link: bool = False) -> bool:
    """Return whether ``path`` is a regular config file to bind read-only.

    An allowed link is not bound: it is snapshotted and restored instead.
    """
    try:
        with generated_files.directory(path.parent) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if allow_link and stat.S_ISLNK(info.st_mode):
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Unsafe repository config bind source: {path}")
    return True


def mounts(
    workspace: Path,
    external: tuple[MountSpec, ...],
    *,
    bind_files: bool,
    create: bool,
    user_mounts: list[str],
) -> list[MountSpec]:
    """Anchor each metadata parent before mounting directories and files inside it."""
    metadata = {
        path: f"/workspace/{path.relative_to(workspace)}"
        for path in _repo_dirs(workspace, workspace)
    }
    for mount in external:
        if mount.source.is_dir():
            metadata[mount.source] = mount.target
            if (
                mount.source.name == "repo"
                and mount.source.parent.name == ".jj"
                and (backend := _internal_backend(mount.source))
            ):
                metadata[backend] = f"{mount.target}/store/git"
    anchored = {m.target for m in external}
    result = {}
    for path, target in metadata.items():
        if target not in anchored:
            if path.name == "git" and _is_git_dir(path):
                # Anchor .jj/repo/store so the backend cannot be renamed away.
                store = posixpath.dirname(target)
                result[store] = MountSpec(path.parent, store)
            result[target] = MountSpec(path, target)
        if _is_git_dir(path):
            for name in ("hooks", "info"):
                leaf = path / name
                if create:
                    with generated_files.directory(leaf, create=True, mode=0o755):
                        pass
                else:
                    generated_files.validate_dir(leaf)
                result[f"{target}/{name}"] = MountSpec(leaf, f"{target}/{name}", True)
            for leaf in _git_files(path):
                if not leaf.is_relative_to(path) or not _regular_config(leaf):
                    continue
                relative = leaf.relative_to(path)
                parents = list(relative.parents)[:-1]
                for parent in reversed(parents):
                    point = f"{target}/{parent}"
                    result[point] = MountSpec(path / parent, point)
                if bind_files:
                    point = f"{target}/{relative}"
                    result[point] = MountSpec(leaf, point, True)
        elif (
            bind_files
            and path.parent.name == "worktrees"
            and path.parent.parent.name == ".git"
        ):
            if _regular_config(path / "config.worktree"):
                point = f"{target}/config.worktree"
                result[point] = MountSpec(path / "config.worktree", point, True)
        elif bind_files:
            names = (
                ("workspace-config-id",)
                if path.name == ".jj"
                else ("config-id", "config.toml")
            )
            for name in names:
                leaf = path / name
                if _regular_config(leaf, allow_link=name == "config.toml"):
                    point = f"{target}/{name}"
                    result[point] = MountSpec(leaf, point, True)

    if result:
        for value in user_mounts:
            bind = parse_mount(value)
            for source, target in metadata.items():
                guest = Path(bind.target)
                protected = Path(target)
                if (
                    bind.source.is_relative_to(source)
                    or source.is_relative_to(bind.source)
                    or guest.is_relative_to(protected)
                    or protected.is_relative_to(guest)
                ):
                    raise ValueError(
                        f"--mount overlaps protected repository config: {value}"
                    )
    return list(result.values())
