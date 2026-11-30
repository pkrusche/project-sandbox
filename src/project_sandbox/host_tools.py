"""Find and run host tools without trusting the project or the caller's cwd.

A launch runs several tools on the host: ``jj``, ``git``, the container runtime,
agent CLIs for token refresh, ``pass``, ``gh`` and ``security``. A repository
an agent can write must not choose which program runs, nor what it reads from
its working directory:

- :func:`resolve` looks a tool up only through absolute ``PATH`` entries that
  lie outside the project and every session directory (the *untrusted roots*).
  An empty or relative entry would make the caller's directory, usually the
  project, a lookup location. A tool found only through a skipped entry is
  missing.
- :func:`run` executes the resolved path from :func:`neutral_dir`, a private
  empty directory, so a tool that loads per-directory settings (Claude's
  ``.claude/settings.json``, Codex's ``.codex/``) finds none.
- :func:`restricted_path` narrows the process ``PATH`` to the trusted entries
  for the duration of a launch, for the call sites that run the container
  runtime by name.
"""

from __future__ import annotations

import atexit
import contextlib
import errno
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

_untrusted_roots: tuple[Path, ...] = ()
_restricting = False
_original_path: str | None = None
_neutral: Path | None = None


def _real(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


def _is_within(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def untrusted_roots() -> tuple[Path, ...]:
    return _untrusted_roots


def add_untrusted_roots(*roots: Path) -> None:
    """Never find tools under these directories (the project, session dirs).

    When :func:`restricted_path` is active, the process ``PATH`` is narrowed
    again to drop entries under the new roots.
    """
    global _untrusted_roots
    added = tuple(_real(Path(root)) for root in roots if root is not None)
    _untrusted_roots = tuple(dict.fromkeys(_untrusted_roots + added))
    if _restricting:
        os.environ["PATH"] = os.pathsep.join(trusted_path_entries())


def _main_repository(root: Path) -> Path | None:
    """The main checkout behind a linked Git worktree or secondary jj workspace."""
    try:
        jj_repo = root / ".jj" / "repo"
        if jj_repo.is_file():
            store = (jj_repo.parent / _pointer(jj_repo)).resolve()
            if store.parts[-2:] == (".jj", "repo"):
                return store.parent.parent
        gitfile = root / ".git"
        if gitfile.is_file():
            value = _pointer(gitfile)
            if not value.startswith("gitdir: "):
                return None
            entry = (root / value.removeprefix("gitdir: ")).resolve()
            common = entry.parent.parent
            if (common.name, entry.parent.name) == (".git", "worktrees"):
                return common.parent
    except (OSError, RuntimeError, UnicodeDecodeError):
        pass
    return None


def _pointer(path: Path) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read(4096).strip()


def add_caller_project() -> None:
    """Distrust the caller's project, its main repository, or a plain cwd.

    Without VCS metadata, the cwd itself is distrusted unless it is the home
    directory or one of its ancestors, whose tool directories stay usable.
    """
    cwd = Path.cwd()
    root = next(
        (
            path
            for path in (cwd, *cwd.parents)
            if (path / ".git").exists() or (path / ".jj").exists()
        ),
        None,
    )
    if root is None:
        if not _real(Path.home()).is_relative_to(_real(cwd)):
            add_untrusted_roots(cwd)
        return
    add_untrusted_roots(root)
    if (main := _main_repository(root)) is not None:
        add_untrusted_roots(main)


def reset() -> None:
    """Forget the untrusted roots (tests, new launches)."""
    global _untrusted_roots
    _untrusted_roots = ()


def _entry_skip_reason(entry: str) -> str | None:
    if not entry:
        return "empty"
    if not os.path.isabs(entry):
        return "relative"
    directory = Path(os.path.normpath(entry))
    if any(
        _is_within(path, _untrusted_roots) for path in (directory, _real(directory))
    ):
        return "inside the project or a session directory"
    return None


def _raw_path() -> str:
    if _restricting:
        return _original_path or ""
    return os.environ.get("PATH", os.defpath)


def trusted_path_entries() -> list[str]:
    """The ``PATH`` entries a host tool may be found through, in order."""
    return [
        entry
        for entry in _raw_path().split(os.pathsep)
        if _entry_skip_reason(entry) is None
    ]


def resolve(name: str) -> str | None:
    """Absolute path of host tool ``name``, or None when it is missing.

    An absolute ``name`` is accepted as given unless it lies under an
    untrusted root. A candidate whose real path (after symlinks) lies under an
    untrusted root is skipped too.
    """
    found: str | None = None
    if os.path.isabs(name):
        if (
            Path(name).is_file()
            and os.access(name, os.X_OK)
            and not any(
                _is_within(path, _untrusted_roots)
                for path in (Path(os.path.normpath(name)), _real(Path(name)))
            )
        ):
            found = name
    elif os.sep not in name:
        for entry in trusted_path_entries():
            candidate = shutil.which(name, path=entry)
            if candidate is None:
                continue
            if _is_within(_real(Path(candidate)), _untrusted_roots):
                continue
            found = candidate
            break
    return found


def skipped_matches(name: str) -> list[str]:
    """``PATH`` entries holding ``name`` that :func:`resolve` ignored, with why.

    Used to explain a missing tool, e.g. ``". (relative)"``.
    """
    if os.path.isabs(name):
        # shutil.which ignores ``path`` for an absolute name: report it once.
        if (
            Path(name).is_file()
            and os.access(name, os.X_OK)
            and any(
                _is_within(path, _untrusted_roots)
                for path in (Path(os.path.normpath(name)), _real(Path(name)))
            )
        ):
            return [f"{name} (inside the project or a session directory)"]
        return []
    reasons = []
    for entry in _raw_path().split(os.pathsep):
        reason = _entry_skip_reason(entry)
        candidate = shutil.which(name, path=entry or os.curdir)
        if (
            candidate
            and reason is None
            and _is_within(_real(Path(candidate)), _untrusted_roots)
        ):
            reason = "executable points inside the project or a session directory"
        if candidate and reason is not None:
            reasons.append(f"{entry or '(empty)'} ({reason})")
    return reasons


def missing_message(name: str) -> str:
    """``"<name> not found on PATH"``, naming any ignored entry that holds it."""
    skipped = skipped_matches(name)
    if not skipped:
        return f"{name} not found on PATH"
    return f"{name} not found on PATH (ignored: {', '.join(skipped)})"


def neutral_dir() -> Path:
    """A private (0700), empty directory outside every project: the cwd for tools.

    Created once per process and removed at exit.
    """
    global _neutral
    if (
        _neutral is None
        or not _neutral.is_dir()
        or _is_within(_neutral.resolve(), _untrusted_roots)
    ):
        for base in (Path("/tmp"), Path.home()):
            if base.is_dir() and not _is_within(base.resolve(), _untrusted_roots):
                _neutral = Path(
                    tempfile.mkdtemp(prefix="project-sandbox-cwd-", dir=base)
                )
                break
        else:
            raise OSError(
                "No neutral working directory outside the project and session roots"
            )
        atexit.register(shutil.rmtree, _neutral, ignore_errors=True)
    return _neutral


def argv_for(argv: Sequence[str]) -> list[str]:
    """``argv`` with its program resolved; FileNotFoundError when it is missing."""
    program = resolve(argv[0])
    if program is None:
        raise FileNotFoundError(errno.ENOENT, missing_message(argv[0]), argv[0])
    return [program, *argv[1:]]


def run(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """``subprocess.run`` with argv[0] resolved and cwd defaulting to :func:`neutral_dir`.

    Raises FileNotFoundError, like ``subprocess.run``, when the tool is missing.
    """
    kwargs.setdefault("check", False)
    env = dict(os.environ if kwargs.get("env") is None else kwargs["env"])
    env["PATH"] = os.pathsep.join(trusted_path_entries())
    kwargs["env"] = env
    return subprocess.run(  # noqa: PLW1510 - check is set above
        argv_for(argv), cwd=neutral_dir() if cwd is None else cwd, **kwargs
    )


@contextlib.contextmanager
def restricted_path() -> Generator[None, None, None]:
    """Narrow ``os.environ["PATH"]`` to trusted entries; restore it afterwards.

    Covers the subprocesses that run tools by name (the container runtime and
    what it spawns). Roots added inside the block narrow it again.
    """
    global _restricting, _original_path
    previous = os.environ.get("PATH")
    previous_restricting = _restricting
    previous_original = _original_path
    if not _restricting:
        _original_path = os.environ.get("PATH", os.defpath)
    _restricting = True
    os.environ["PATH"] = os.pathsep.join(trusted_path_entries())
    try:
        yield
    finally:
        _restricting = previous_restricting
        _original_path = previous_original
        if previous is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = previous


@contextlib.contextmanager
def launch_scope() -> Generator[None, None, None]:
    """One launch: fresh untrusted roots and a restricted ``PATH``, undone after."""
    global _untrusted_roots
    previous = _untrusted_roots
    reset()
    try:
        with restricted_path():
            yield
    finally:
        _untrusted_roots = previous


def git(
    repo: Path | None, args: Sequence[str], **kwargs: Any
) -> subprocess.CompletedProcess:
    location = ["-C", str(repo.absolute())] if repo is not None else []
    return run(
        [
            "git",
            *location,
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            *args,
        ],
        **kwargs,
    )


def jj(
    repo: Path | None, args: Sequence[str], **kwargs: Any
) -> subprocess.CompletedProcess:
    location = ["-R", str(repo.absolute())] if repo is not None else []
    git_path = resolve("git") or str(neutral_dir() / "git-unavailable")
    return run(
        [
            "jj",
            *location,
            "--color=never",
            "--config=signing.behavior=drop",
            "--config=fsmonitor.backend=none",
            "--config=ui.paginate=never",
            f"--config=git.executable-path={json.dumps(git_path)}",
            *args,
        ],
        **kwargs,
    )
