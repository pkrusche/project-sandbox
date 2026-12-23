import hashlib
import os
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import generated_files, host_locks, host_tools, vcs_pointers
from .observability import CaptureResult
from .workspace_lease import WorkspaceLease

# VM-backed container runtimes (every runtime on macOS) reach the host
# filesystem through a share whose metadata cache serves stale directory
# entries for about a second. That matters here because git deletes
# ``.git/worktrees`` itself once the repo's last worktree is removed: the next
# ``git worktree add`` recreates the directory with a new inode, and a
# container started inside the cache window mounts the *deleted* one. The new
# worktree's gitdir is then invisible in the container, and because a ``.git``
# file pointing at a missing gitdir is fatal to git, every in-container git
# command — including the entrypoint's ``git config --global`` provisioning —
# dies with "fatal: not a git repository: <gitdir>" before the agent starts.
# Measured staleness is ~1.0s and expires on time alone (re-reading does not
# refresh it), so wait it out with a little margin.
METADATA_CACHE_WINDOW = 1.5
# A Podman machine (libkrun) keeps stale entries for about 5s, and for any
# deleted path, not just ``.git/worktrees``: reusing a removed workspace's path
# fails with "statfs ...: no such file or directory" until they expire.
PODMAN_CACHE_WINDOW = 6.0


class GitIndexLockedError(RuntimeError):
    """An external index transaction needs manual inspection before reuse."""


@dataclass(slots=True)
class Worktree:
    path: Path
    branch: str
    # Monotonic timestamp of the moment this process created the repo's
    # ``.git/worktrees`` directory, or None when the directory already existed
    # (nothing was recreated, so no cache entry can be stale). Consumed by
    # wait_for_metadata_visibility() before a container mounts the metadata.
    metadata_created_at: float | None = None
    # Monotonic timestamp of the moment this process added the worktree, or
    # None when it was reused. An earlier worktree may have used the same path.
    created_at: float | None = None
    lease: WorkspaceLease | None = field(default=None, repr=False, compare=False)
    entry: Path | None = None


def setup(
    repo: Path,
    branch: str,
    start_at: str | None = None,
    worktree_dir: Path | None = None,
) -> Worktree:
    repo = repo.resolve()
    lease = WorkspaceLease(
        "git", repo, branch, path_for(repo, branch, worktree_dir=worktree_dir)
    )
    try:
        with _workspace_lock(repo):
            wt = _setup_locked(repo, branch, start_at, worktree_dir)
            wt.lease = lease
            return wt
    except (GitIndexLockedError, ValueError) as exc:
        lease.close()
        raise SystemExit(str(exc)) from exc
    except BaseException:
        lease.close()
        raise


def _setup_locked(
    repo: Path, branch: str, start_at: str | None, worktree_dir: Path | None
) -> Worktree:
    wt_path = path_for(repo, branch, worktree_dir=worktree_dir)

    generated_files.validate_dir(repo / ".git")

    # --branch-start-at pins the starting point for a NEW branch only; reusing an
    # existing branch with an explicit start point is ambiguous, so reject it.
    if start_at is not None and _branch_exists(repo, branch):
        raise SystemExit(
            f"branch '{branch}' already exists; delete or merge it first, or omit "
            f"--branch-start-at to reuse it."
        )

    if os.path.lexists(wt_path):
        _git(repo, ["worktree", "prune"])
        existing = _list_worktrees(repo)
        # git reports resolved absolute paths; wt_path may still contain symlinks
        # (e.g. /tmp -> /private/tmp on macOS), so compare both forms.
        if str(wt_path) in existing or str(wt_path.resolve()) in existing:
            entry, _, _ = metadata_paths(repo, wt_path)
            _check_index_lock(wt_path)
            return Worktree(path=wt_path, branch=branch, entry=entry)
        raise SystemExit(
            f"worktree directory already exists but is not registered: {wt_path}\n"
            f"  Remove or rename it, then retry."
        )

    # git removes .git/worktrees when the last worktree goes away, so the add
    # below may recreate it; see METADATA_CACHE_WINDOW.
    metadata_dir_existed = _metadata_dir(repo).is_dir()

    if _branch_exists(repo, branch):
        _git(repo, ["worktree", "add", str(wt_path), branch])
    else:
        base_ref = start_at or "HEAD"
        _git(repo, ["worktree", "add", "-b", branch, str(wt_path), base_ref])

    created_at = time.monotonic()
    entry, _, _ = metadata_paths(repo, wt_path)
    return Worktree(
        path=wt_path,
        entry=entry,
        branch=branch,
        metadata_created_at=None if metadata_dir_existed else created_at,
        created_at=created_at,
    )


def metadata_paths(
    repo: Path, workspace: Path, *, entry: Path | None = None, preview: bool = False
) -> tuple[Path, str, str]:
    """Derive the expected entry from the workspace name and checked backrefs."""
    original_repo = repo
    repo = repo.resolve()
    workspace = workspace.parent.resolve() / workspace.name
    common = repo / ".git"
    gitfile = workspace / ".git"
    recovery = vcs_pointers.git_recovery(repo, workspace)
    if preview and not os.path.lexists(workspace):
        entry = common / "worktrees" / workspace.name
        return entry, str(entry), str(common)

    if entry is None:
        candidates = []
        try:
            for candidate in (common / "worktrees").iterdir():
                # On name collisions Git appends a decimal suffix.
                if not candidate.name.startswith(workspace.name):
                    continue
                suffix = candidate.name[len(workspace.name) :]
                if suffix and not suffix.isdecimal():
                    continue
                backref = candidate / "gitdir"
                try:
                    if vcs_pointers.matches(
                        backref, vcs_pointers.read(backref), gitfile
                    ):
                        candidates.append(candidate)
                except (OSError, ValueError, RuntimeError):
                    continue
        except FileNotFoundError:
            pass
        if len(candidates) != 1:
            raise ValueError(
                f"Unexpected Git worktree layout at {gitfile}; expected one registered "
                f"entry under {common / 'worktrees'} for {workspace.name}. {recovery}"
            )
        entry = candidates[0]
    elif entry.is_relative_to(original_repo):
        entry = repo / entry.relative_to(original_repo)

    absolute = vcs_pointers.check(gitfile, entry, recovery=recovery, gitfile=True)
    vcs_pointers.check(entry / "gitdir", gitfile, recovery=recovery)
    common_absolute = vcs_pointers.check(entry / "commondir", common, recovery=recovery)
    target = vcs_pointers.target(entry, workspace, "/workspace", absolute)
    common_target = vcs_pointers.target(common, entry, target, common_absolute)
    return entry, target, common_target


def wait_for_metadata_visibility(wt: Worktree) -> float:
    """Block until a VM-backed runtime can see this worktree's gitdir.

    Returns the seconds actually spent waiting, which is 0.0 whenever nothing
    was recreated or enough time has already passed — the timestamp is taken
    when the directory is created, so image builds and other setup work count
    against the window rather than adding to it. Callers on a native
    filesystem (Linux containers, chroot) should skip this entirely.
    """
    return wait_out_cache(wt.metadata_created_at, METADATA_CACHE_WINDOW)


def wait_out_cache(created_at: float | None, window: float) -> float:
    """Sleep until ``window`` seconds after ``created_at``; return the wait."""
    if created_at is None:
        return 0.0
    remaining = window - (time.monotonic() - created_at)
    if remaining <= 0:
        return 0.0
    time.sleep(remaining)
    return remaining


def _metadata_dir(repo: Path) -> Path:
    common_dir = _git(
        repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"], capture=True
    ).strip()
    return Path(common_dir) / "worktrees"


def _branch_exists(repo: Path, branch: str) -> bool:
    branches = _git(repo, ["branch", "--list", branch], capture=True)
    return branch.strip() in branches


def path_for(repo: Path, branch: str, worktree_dir: Path | None = None) -> Path:
    repo = repo.resolve()
    wt_root = worktree_dir or (repo.parent / f"{repo.name}-worktrees")
    safe = branch.replace("/", "-")
    if "/" in branch:
        suffix = hashlib.sha256(branch.encode()).hexdigest()[:6]
        safe = f"{safe}-{suffix}"
    return wt_root / safe


@contextmanager
def _workspace_lock(repo: Path) -> Generator[None, None, None]:
    """Serialize host setup and finalization mutations for one repository."""
    # Keep the old lock name to coordinate with older running finalizers too.
    with host_locks.path_lock("git-teardown", repo):
        yield


def finalize(
    repo: Path,
    wt: Worktree,
    *,
    keep_workspace: bool,
    session_failed: bool,
    message: str,
) -> CaptureResult:
    """Capture the session's work on the branch, then remove the worktree.

    The single after-session action never integrates into the main checkout: it
    commits any uncommitted work onto ``wt.branch`` (so ``worktree remove
    --force`` cannot discard it) and, unless the session failed or the caller
    asked to keep it, removes the worktree. The branch retains the commits for
    the user to merge or open a PR from manually.

    Runs from ``main()``'s ``finally`` block, so any git failure is caught and
    reported rather than propagated (which would mask the session's exit code):
    the worktree is left in place so no work is lost.
    """
    if wt.lease is None or not wt.lease.active:
        print(f"workspace lease is not active — worktree left in place at {wt.path}")
        return CaptureResult("failed")
    with wt.lease, _workspace_lock(repo):
        try:
            _check_index_lock(wt.path)
            branch_ref = f"refs/heads/{wt.branch}"
            if (
                _git(wt.path, ["symbolic-ref", "HEAD"], capture=True).strip()
                != branch_ref
            ):
                print(
                    f"worktree changed branches — worktree left in place at {wt.path}"
                )
                return CaptureResult("failed")
            if _is_dirty(wt):
                _git(wt.path, ["add", "-A"])
                _git(wt.path, ["commit", "--no-verify", "-m", message])
            commit = _git(
                wt.path, ["rev-parse", "--verify", "HEAD"], capture=True
            ).strip()
            branch_tip = _git(
                wt.path, ["rev-parse", "--verify", branch_ref], capture=True
            ).strip()
            if not commit or commit != branch_tip or _is_dirty(wt):
                print(f"could not verify capture — worktree left in place at {wt.path}")
                return CaptureResult("failed")
        except GitIndexLockedError as exc:
            print(str(exc))
            return CaptureResult("failed")
        except subprocess.CalledProcessError:
            print(
                f"could not commit session changes — worktree left in place at {wt.path}"
            )
            return CaptureResult("failed")

        result = CaptureResult("captured", git_commit_id=commit)
        if session_failed:
            print(f"session failed — worktree left in place at {wt.path}")
            return result
        if keep_workspace:
            print(f"worktree kept at {wt.path} (branch '{wt.branch}')")
            return result

        try:
            _check_index_lock(wt.path)
            _git(repo, ["worktree", "remove", "--force", str(wt.path)])
        except GitIndexLockedError as exc:
            print(str(exc))
            return CaptureResult(
                "captured", git_commit_id=commit, cleanup_error="remove Git worktree"
            )
        except (OSError, subprocess.CalledProcessError):
            print(
                f"could not remove worktree at {wt.path}; remove it manually with "
                f"`git worktree remove --force`."
            )
            return CaptureResult(
                "captured", git_commit_id=commit, cleanup_error="remove Git worktree"
            )
        return result


def _is_dirty(wt: Worktree) -> bool:
    return bool(_git(wt.path, ["status", "--porcelain"], capture=True).strip())


def _git(repo: Path, args: list[str], capture: bool = False) -> str:
    result = host_tools.git(
        repo,
        args,
        capture_output=capture,
        text=True,
        check=True,
    )
    return result.stdout if capture else ""


_WORKTREE_PREFIX = "worktree "


def _list_worktrees(repo: Path) -> list[str]:
    out = _git(repo, ["worktree", "list", "--porcelain"], capture=True)
    # Porcelain lines look like "worktree <path>"; the path may contain spaces, so
    # strip the fixed prefix rather than splitting on whitespace.
    return [
        line[len(_WORKTREE_PREFIX) :]
        for line in out.splitlines()
        if line.startswith(_WORKTREE_PREFIX)
    ]


def _check_index_lock(path: Path) -> None:
    # Worktree metadata names can differ from directory basenames. Ask Git for
    # its actual index path, including relocated metadata and custom indexes.
    index = _git(
        path,
        ["rev-parse", "--path-format=absolute", "--git-path", "index"],
        capture=True,
    ).strip()
    lock = Path(f"{index}.lock")
    if os.path.lexists(lock):
        raise GitIndexLockedError(
            f"Git index lock exists at {lock}; worktree left in place at {path}.\n"
            "  Stop any Git process, editor, or container using this worktree. "
            "Only after verifying the lock is stale, remove it manually and retry."
        )
