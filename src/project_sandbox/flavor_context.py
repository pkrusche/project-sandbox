"""Stage project inputs separately from launcher assets in a private context."""

import os
import posixpath
import shutil
import stat
from collections.abc import Sequence
from pathlib import Path

from . import dockerfile, generated_files

PROJECT_DIR = "project"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_GLOB_CHARS = "*?[]\\"


def stage(
    project: Path,
    context: Path,
    *,
    files: Sequence[Path] | None = None,
    prefer_containerignore: bool = False,
) -> None:
    """Stage a whole source tree or the specific files a flavor will copy."""
    ignore_names = (
        (".containerignore", ".dockerignore")
        if prefer_containerignore
        else (".dockerignore",)
    )
    for name in ignore_names:
        path = project / name
        try:
            source = _project_path(project, path)
            body = generated_files.read_text(source, errors="surrogateescape")
        except FileNotFoundError:
            continue
        patterns = _ignore_patterns(body.removeprefix("\ufeff"))
        break
    else:
        patterns = dockerfile.DEFAULT_IGNORE_PATTERNS

    # Give the original ordered patterns to the builder, scoped to the staged
    # project so wildcards and exceptions cannot affect launcher assets.
    generated_files.write_bytes(
        context / ".dockerignore",
        "".join(f"{_scope_pattern(pattern)}\n" for pattern in patterns).encode(
            errors="surrogateescape"
        ),
    )
    destination = context / PROJECT_DIR
    destination.mkdir()
    if files is None:
        ignored_paths, ignored_names = _prunable_paths(patterns)
        with generated_files.directory(project) as source_fd:
            _copy_tree(
                project, source_fd, destination, Path(), ignored_paths, ignored_names
            )
    else:
        for relative in files:
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(
                    f"Build input must be relative to the project: {relative}"
                )
            source = _project_path(project, project / relative)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with generated_files.directory(source.parent) as parent_fd:
                _copy_file(parent_fd, source.name, target)


def stage_cargo_manifests(
    project: Path, context: Path, workspace_members: Sequence[str]
) -> None:
    """Stage member manifests at the neutral paths the Cargo Dockerfile copies.

    These are declared build inputs that cargo needs to resolve the workspace,
    so they are copied outside the ignore-scoped project tree.
    """
    for member, staged in dockerfile.cargo_member_manifests(list(workspace_members)):
        source = _project_path(project, project / member / "Cargo.toml")
        target = context / staged
        target.parent.mkdir(parents=True)
        with generated_files.directory(source.parent) as parent_fd:
            _copy_file(parent_fd, source.name, target)


def _ignore_patterns(content: str) -> tuple[str, ...]:
    patterns = []
    for line in content.split("\n"):
        if line.startswith("#") or not (pattern := line.strip()):
            continue
        negated = pattern.startswith("!")
        if negated:
            pattern = pattern[1:].strip()
        if not pattern:
            raise ValueError("Invalid empty negation in project build ignore file")
        pattern = posixpath.normpath(pattern).lstrip("/")
        if pattern and pattern not in (".", "..") and not pattern.startswith("../"):
            patterns.append(f"!{pattern}" if negated else pattern)
    return tuple(patterns)


def _scope_pattern(pattern: str) -> str:
    negation = "!" if pattern.startswith("!") else ""
    pattern = pattern.removeprefix("!")
    # A leading ** followed by a literal is a suffix match in Moby. Keep
    # matching at any depth and after any basename prefix once scoped.
    suffix = pattern.removeprefix("**")
    if (
        suffix
        and suffix != pattern
        and not suffix.startswith("/")
        and not any(char in suffix for char in _GLOB_CHARS)
    ):
        pattern = f"**/*{suffix}"
    return f"{negation}{PROJECT_DIR}/{pattern}"


def _prunable_paths(patterns: Sequence[str]) -> tuple[set[str], set[str]]:
    # Skip obvious exclusions such as .venv or **/node_modules while copying.
    # With any negation, let the builder apply the full ordered rules.
    if any(pattern.startswith("!") for pattern in patterns):
        return set(), set()
    paths = set()
    names = set()
    for pattern in patterns:
        suffix = pattern.removeprefix("**/")
        if not any(char in suffix for char in _GLOB_CHARS):
            if suffix == pattern:
                paths.add(pattern)
            elif "/" not in suffix:
                names.add(suffix)
    return paths, names


def _project_path(project: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(project) or resolved.is_relative_to(
        project / ".project-sandbox"
    ):
        raise ValueError(f"Build input points outside the project sources: {path}")
    return resolved


def _copy_tree(
    project: Path,
    source_fd: int,
    destination: Path,
    parent: Path,
    ignored_paths: set[str],
    ignored_names: set[str],
) -> None:
    with os.scandir(source_fd) as entries:
        for entry in entries:
            relative = parent / entry.name
            if (
                relative.parts[0] == ".project-sandbox"
                or relative.as_posix() in ignored_paths
                or entry.name in ignored_names
            ):
                continue
            target = destination / entry.name
            if entry.is_symlink():
                # Store only an in-tree target. Rebase absolute in-tree links
                # and collapse chains so traversal cannot reach context siblings.
                try:
                    link = _project_path(project, project / relative)
                except (ValueError, RuntimeError):
                    continue
                target.symlink_to(os.path.relpath(link, project / parent))
            elif entry.is_dir(follow_symlinks=False):
                target.mkdir()
                child_fd = os.open(entry.name, _DIR_FLAGS, dir_fd=source_fd)
                try:
                    _copy_tree(
                        project,
                        child_fd,
                        target,
                        relative,
                        ignored_paths,
                        ignored_names,
                    )
                    _copy_metadata(os.fstat(child_fd), target)
                finally:
                    os.close(child_fd)
            elif entry.is_file(follow_symlinks=False):
                _copy_file(source_fd, entry.name, target)


def _copy_file(parent_fd: int, name: str, destination: Path) -> None:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"Build input is not a regular file: {name}")
        with destination.open("xb") as target:
            shutil.copyfileobj(source, target)
    _copy_metadata(metadata, destination)


def _copy_metadata(metadata: os.stat_result, destination: Path) -> None:
    destination.chmod(metadata.st_mode & 0o777)
    os.utime(destination, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
