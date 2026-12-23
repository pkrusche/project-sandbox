from __future__ import annotations

import functools
import hashlib
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import generated_files, host_locks, host_tools, vcs_pointers
from .observability import CaptureResult
from .workspace_lease import WorkspaceLease


@dataclass(slots=True)
class JjWorkspace:
    path: Path
    bookmark: str
    # Whether *this* session created the bookmark / workspace, as opposed to
    # reusing pre-existing ones. The build-failure cleanup (``remove``) uses these
    # to avoid destroying a prior session's work: a reused bookmark or a kept
    # workspace must survive a failed build, just as a git branch/worktree does.
    created_bookmark: bool = False
    created_workspace: bool = False
    # Monotonic creation time, or None when reused; see worktree.PODMAN_CACHE_WINDOW.
    created_at: float | None = None
    lease: WorkspaceLease | None = field(default=None, repr=False, compare=False)


def setup(
    repo: Path,
    bookmark: str,
    start_at: str | None = None,
    workspace_dir: Path | None = None,
) -> JjWorkspace:
    repo = repo.resolve()
    # `jj workspace add` mutates shared repository state and concurrent calls
    # can corrupt the invoking working copy (jj#9314). Keep all observations
    # used to decide how to add the workspace under the same repository lock.
    lease = WorkspaceLease(
        "jj", repo, bookmark, path_for(repo, bookmark, workspace_dir=workspace_dir)
    )
    try:
        with _workspace_lock(repo):
            ws = _setup_locked(repo, bookmark, start_at, workspace_dir)
            ws.lease = lease
            return ws
    except (ValueError, OSError) as exc:
        lease.close()
        raise SystemExit(str(exc)) from exc
    except BaseException:
        lease.close()
        raise


def _setup_locked(
    repo: Path,
    bookmark: str,
    start_at: str | None,
    workspace_dir: Path | None,
) -> JjWorkspace:
    ws_path = path_for(repo, bookmark, workspace_dir=workspace_dir)

    # Check a kept workspace and the shared backend before invoking jj.
    _backend_source(repo)
    bookmark_exists = _bookmark_exists(repo, bookmark)

    # --branch-start-at pins the starting point for a NEW bookmark only; reusing
    # an existing bookmark with an explicit start point is ambiguous, so reject.
    if start_at is not None and bookmark_exists:
        raise SystemExit(
            f"bookmark '{bookmark}' already exists; delete or merge it first, or "
            f"omit --branch-start-at to reuse it."
        )

    # lexists: a broken symlink at the path must not reach jj workspace add.
    if os.path.lexists(ws_path):
        existing = _list_workspaces(repo)
        if str(ws_path) in existing or str(ws_path.resolve()) in existing:
            if _is_colocated(ws_path):
                # Kept from a jj >= 0.46 session before --no-colocate was used.
                # Its work may be unsnapshotted, so never repair it in place.
                raise SystemExit(
                    f"workspace is colocated with a Git worktree, which cannot "
                    f"be opened inside the container: {ws_path}\n"
                    f"  Keep its work on the bookmark, then recreate it:\n"
                    f"    jj -R {shlex.quote(str(ws_path))} bookmark set "
                    f"{shlex.quote(bookmark)} -r @\n"
                    f"    jj workspace forget {shlex.quote(ws_path.name)}\n"
                    f"  Remove the directory and retry."
                )
            repo_store_mount(repo, ws_path)
            # Reusing a kept workspace and its bookmark; created nothing.
            return JjWorkspace(path=ws_path, bookmark=bookmark)
        raise SystemExit(
            f"workspace directory already exists but is not registered: {ws_path}\n"
            f"  Remove or rename it, then retry."
        )

    ws_path.parent.mkdir(parents=True, exist_ok=True)
    add_args = ["workspace", "add"]
    if start_at:
        add_args += ["-r", start_at]
    elif bookmark_exists:
        # Reuse: start the workspace at the bookmark's commit so the agent
        # continues from where the last session left off (the bookmark is then
        # advanced to @ at teardown), rather than off the default workspace's @.
        add_args += ["-r", bookmark]
    elif not _is_empty(repo):
        add_args += ["-r", "@"]
    else:
        # Name the parents explicitly: newer jj defaults `workspace add` to
        # `revsets.workspace-add` (the closest immutable ancestor), which
        # would start the workspace below the user's unpushed work.
        add_args += ["-r", "@-"]
    if _supports_no_colocate():
        # jj >= 0.46 gives a workspace added from a colocated repo its own Git
        # worktree, whose `.git` file holds a gitdir path relative to the host
        # layout. Mounted at /workspace that path cannot resolve, so every
        # in-container jj command fails to open the repository. The session
        # only needs jj, so keep the workspace non-colocated.
        add_args.append("--no-colocate")
    add_args.append(str(ws_path))
    _jj(repo, add_args)
    if _is_colocated(ws_path):
        # The flag probe missed a jj that colocates; the fresh workspace holds
        # no work yet, so drop it rather than hand the container a broken one.
        try:
            _jj(repo, ["workspace", "forget", ws_path.name])
        except subprocess.CalledProcessError:
            pass
        shutil.rmtree(ws_path, ignore_errors=True)
        raise SystemExit(
            f"jj created a colocated workspace at {ws_path}, which cannot be "
            f"opened inside the container; upgrade jj to one that supports "
            f"`jj workspace add --no-colocate`."
        )

    # Point the bookmark at this workspace's working-copy commit. When reusing an
    # existing bookmark, @ was created on top of it (above), so leave it where it
    # is until teardown advances it.
    if not bookmark_exists:
        _jj(ws_path, ["bookmark", "create", bookmark])

    return JjWorkspace(
        path=ws_path,
        bookmark=bookmark,
        created_bookmark=not bookmark_exists,
        created_workspace=True,
        created_at=time.monotonic(),
    )


@contextmanager
def _workspace_lock(repo: Path) -> Generator[None, None, None]:
    """Serialize all host-side workspace mutations for one jj repository.

    Creation, finalization, and build-failure cleanup all update the shared jj
    store.  They must use the same lock: separate setup/teardown locks still
    permit ``workspace add`` to race with bookmark deletion or
    ``workspace forget``.
    """
    with host_locks.path_lock("jj-workspace", repo):
        yield


def path_for(
    repo: Path,
    bookmark: str,
    workspace_dir: Path | None = None,
) -> Path:
    repo = repo.resolve()
    ws_root = workspace_dir or (repo.parent / f"{repo.name}-workspaces")
    safe = bookmark.replace("/", "-")
    if "/" in bookmark:
        suffix = hashlib.sha256(bookmark.encode()).hexdigest()[:6]
        safe = f"{safe}-{suffix}"
    return ws_root / safe


def change_id(repo: Path, bookmark: str) -> str | None:
    """Return the bookmark tip's stable jj change ID, if it can be resolved."""
    # --ignore-working-copy keeps this a pure read: it runs outside the setup/
    # teardown locks, so it must not snapshot the caller's working copy while a
    # concurrent session mutates the shared store.
    try:
        value = _jj(
            repo,
            [
                "log",
                "--ignore-working-copy",
                "--no-graph",
                "-r",
                bookmark,
                "-T",
                "change_id",
            ],
            capture=True,
        )
    except subprocess.CalledProcessError:
        return None
    return value.strip() or None


def repo_store_mount(
    repo: Path, ws_path: Path, *, preview: bool = False
) -> tuple[Path, str]:
    """Use only the main repository's own store, even for a kept workspace."""
    source = repo.resolve() / ".jj" / "repo"
    workspace = ws_path.parent.resolve() / ws_path.name
    metadata = workspace / ".jj"
    absolute = False
    generated_files.validate_dir(source)
    if not preview or os.path.lexists(workspace):
        absolute = vcs_pointers.check(
            metadata / "repo",
            source,
            recovery=(
                f"Review the workspace and run jj -R {shlex.quote(str(repo))} "
                f"workspace forget {shlex.quote(workspace.name)}, then move the "
                "workspace directory aside and retry."
            ),
        )
    return source, vcs_pointers.target(source, metadata, "/workspace/.jj", absolute)


def git_backend_mount(
    repo: Path, ws_path: Path, *, preview: bool = False
) -> tuple[Path, str] | None:
    """Mount the main checkout's .git only when it is the proven Git backend."""
    repo = repo.resolve()
    store_source, store_target = repo_store_mount(repo, ws_path, preview=preview)
    backend = _backend_source(repo)
    if backend is None:
        return None
    source, absolute = backend
    return source, vcs_pointers.target(
        source, store_source / "store", f"{store_target}/store", absolute
    )


def _backend_source(repo: Path) -> tuple[Path, bool] | None:
    store = repo / ".jj" / "repo" / "store"
    pointer = store / "git_target"
    generated_files.validate_dir(store)
    if not os.path.lexists(pointer):
        if (repo / ".git").is_dir() and (store / "type").is_file():
            raise ValueError(
                f"Missing VCS pointer {pointer}; expected {repo / '.git'}. "
                "Review or restore the original jj repository metadata."
            )
        return None

    source = repo / ".git"
    internal = store / "git"
    try:
        value = vcs_pointers.read(pointer)
        if os.path.normpath(value) == "git" and vcs_pointers.matches(
            pointer, value, internal
        ):
            with generated_files.directory(internal):
                pass
            return None  # The store mount already exposes the internal backend.
        if vcs_pointers.matches(pointer, value, source):
            with generated_files.directory(source):
                pass
            return source, Path(value).is_absolute()
    except (OSError, ValueError, RuntimeError):
        pass
    raise ValueError(
        f"Unexpected VCS pointer {pointer}; expected {source} or the internal "
        "backend via the relative git target. Review or restore the original jj repository metadata."
    )


def finalize(
    repo: Path,
    ws: JjWorkspace,
    *,
    keep_workspace: bool,
    session_failed: bool,
    message: str,
) -> CaptureResult:
    """Capture the session's work on the bookmark, then remove the workspace.

    The single after-session action never integrates into the default
    workspace: it snapshots the working copy and advances the bookmark to the
    session's tip. Unless the session failed or the caller asked to keep it, the
    workspace is then forgotten and removed. The bookmark retains the work for
    the user to rebase or push manually.

    The tip is @ when it holds changes (described with ``message`` if it has no
    message of its own). When @ is empty — the agent committed and left an empty
    working copy, or made no changes at all — the bookmark is advanced to @-
    instead, so any committed work is still captured without leaving an empty
    commit as the bookmark tip.

    Runs from ``main()``'s ``finally`` block, so any jj failure is caught and
    reported rather than propagated (which would mask the session's exit code):
    the workspace is left in place so no work is lost.
    """
    if ws.lease is None or not ws.lease.active:
        print(f"workspace lease is not active — workspace left in place at {ws.path}")
        return CaptureResult("failed")
    with ws.lease, _workspace_lock(repo):
        ws_name = ws.path.name

        try:
            # A no-op jj command forces a working-copy snapshot of the session's
            # edits, then point the bookmark at the session tip.
            _jj(ws.path, ["status"], capture=True)
            if _is_empty(ws.path, "@"):
                target = "@-"
            else:
                target = "@"
                if not _description(ws.path, target):
                    _jj(ws.path, ["describe", "-r", target, "-m", message])
            tip = _revision_ids(ws.path, target)
            if tip is None:
                print(
                    f"could not capture a single session tip — workspace left in place at {ws.path}"
                )
                return CaptureResult("failed")
            _jj(
                ws.path,
                ["bookmark", "set", "--allow-backwards", ws.bookmark, "-r", tip[0]],
            )
            if _revision_ids(ws.path, ws.bookmark) != tip:
                print(
                    f"could not verify capture — workspace left in place at {ws.path}"
                )
                return CaptureResult("failed")
        except (OSError, subprocess.CalledProcessError):
            print(
                f"could not capture session changes — workspace left in place at {ws.path}"
            )
            return CaptureResult("failed")

        result = CaptureResult("captured", jj_commit_id=tip[0], jj_change_id=tip[1])
        if session_failed:
            print(f"session failed — workspace left in place at {ws.path}")
            return result
        if keep_workspace:
            print(f"workspace kept at {ws.path} (bookmark '{ws.bookmark}')")
            return result

        try:
            _jj(repo, ["workspace", "forget", ws_name])
            shutil.rmtree(ws.path)
        except FileNotFoundError:
            pass
        except (OSError, subprocess.CalledProcessError):
            print(
                f"could not forget workspace {ws_name}; workspace left in place at {ws.path}"
            )
            return CaptureResult(
                "captured",
                jj_commit_id=tip[0],
                jj_change_id=tip[1],
                cleanup_error="remove jj workspace",
            )
        return result


def _revision_ids(repo: Path, revision: str) -> tuple[str, str] | None:
    lines = _jj(
        repo,
        [
            "log",
            "--ignore-working-copy",
            "--no-graph",
            "-r",
            revision,
            "-T",
            'commit_id ++ " " ++ change_id ++ "\n"',
        ],
        capture=True,
    ).splitlines()
    if len(lines) == 1:
        fields = lines[0].split()
        if len(fields) == 2:
            return fields[0], fields[1]
    return None


def remove(repo: Path, ws: JjWorkspace) -> list[str]:
    """Drop artifacts this session created, for the build-failure path (agent
    never ran). Only freshly-created artifacts are removed: a reused bookmark or
    a kept, reused workspace is left in place so a prior session's work is never
    destroyed by a failed build — matching how a git branch/worktree survives.
    """
    if ws.lease is None or not ws.lease.active:
        print(f"workspace lease is not active — workspace left in place at {ws.path}")
        return ["release unused jj workspace"]
    errors = []
    with ws.lease, _workspace_lock(repo):
        if ws.created_bookmark:
            try:
                _jj(repo, ["bookmark", "delete", ws.bookmark])
            except (OSError, subprocess.CalledProcessError):
                errors.append("delete unused jj bookmark")
        if ws.created_workspace:
            try:
                _jj(repo, ["workspace", "forget", ws.path.name])
            except (OSError, subprocess.CalledProcessError):
                errors.append("forget unused jj workspace")
            try:
                shutil.rmtree(ws.path)
            except FileNotFoundError:
                pass
            except OSError:
                errors.append("remove unused jj workspace")
    return errors


@functools.cache
def _supports_no_colocate() -> bool:
    """Whether the host jj accepts ``workspace add --no-colocate`` (jj >= 0.46)."""
    try:
        result = host_tools.jj(
            None,
            ["workspace", "add", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return "--no-colocate" in result.stdout


def _is_colocated(ws_path: Path) -> bool:
    """Whether the workspace has its own Git worktree (a ``.git`` file or dir)."""
    return os.path.lexists(ws_path / ".git")


def _bookmark_exists(repo: Path, bookmark: str) -> bool:
    try:
        out = _jj(
            repo, ["bookmark", "list", "--template", 'name ++ "\n"'], capture=True
        )
        return bookmark in out.splitlines()
    except subprocess.CalledProcessError:
        return False


def _jj(repo: Path, args: list[str], capture: bool = False) -> str:
    result = host_tools.jj(
        repo,
        args,
        capture_output=capture,
        text=True,
        check=True,
    )
    return result.stdout if capture else ""


def _is_empty(repo: Path, rev: str = "@") -> bool:
    out = _jj(
        repo,
        ["log", "-r", rev, "--no-graph", "--template", 'empty ++ "\n"'],
        capture=True,
    )
    return out.strip() == "true"


def _description(ws_path: Path, rev: str = "@") -> str:
    out = _jj(
        ws_path,
        ["log", "-r", rev, "--no-graph", "--template", "description"],
        capture=True,
    )
    return out.strip()


def _list_workspaces(repo: Path) -> list[str]:
    """Return the absolute root path of every workspace registered on ``repo``.

    ``--template 'root ++ "\\n"'`` renders exactly one line per workspace with
    nothing but the path, so a successful call is unambiguous: every line
    *is* a path, whatever characters (including ``:``) it happens to
    contain. Only when the template call itself fails outright — e.g. a jj
    version too old to know the ``root`` keyword for ``workspace list`` — do
    we fall back to parsing the human-readable ``<name>: ...`` format. Which
    branch ran is decided by whether the subprocess call raised, never by
    scanning the output for incidental characters like ``:``.
    """
    try:
        out = _jj(
            repo,
            ["workspace", "list", "--template", 'root ++ "\n"'],
            capture=True,
        )
    except subprocess.CalledProcessError:
        out = _jj(repo, ["workspace", "list"], capture=True)
        # Older/default human output may include paths after "<name>: ". Fall
        # back to parsing that format since templating is unavailable.
        paths = []
        for line in out.splitlines():
            if ": " in line:
                _, _, rest = line.partition(": ")
                # Path may be followed by " (<change-id>)" — strip anything after " ("
                path = rest.split(" (")[0].strip()
                paths.append(path)
        return paths

    return [line.strip() for line in out.splitlines() if line.strip()]
