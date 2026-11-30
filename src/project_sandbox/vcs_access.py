"""Plan runtime protection of existing Git and Jujutsu metadata.

No VCS commands are used to discover paths. Tracked files such as
.gitattributes deliberately remain outside this policy.
"""

import os
import posixpath
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import implicit_mounts, mount_storage, vcs_pointers
from .container_cli import (
    APPLE_CONTAINER,
    MountSpec,
    Runtime,
    _mount_arg,
    parse_mount,
)

MODES = ("full", "read-only", "hidden")
NAMES = (".git", ".jj")
_SYSTEM_TARGETS = tuple(
    map(
        Path,
        (
            "/usr",
            "/etc",
            "/bin",
            "/lib",
            "/lib64",
            "/sbin",
            "/opt",
            "/run",
            "/proc",
            "/sys",
            "/dev",
            "/home/agent",
        ),
    )
)
_CREDENTIAL_PATHS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".config/gcloud",
    ".docker",
    ".claude",
    ".codex",
    ".pi",
    ".copilot",
    ".local/share/opencode",
    ".password-store",
)


def check_target(target: str) -> None:
    path = Path(posixpath.normpath(target))
    if path.anchor == "//":
        path = Path("/", *path.parts[1:])
    if (
        not path.is_absolute()
        or path == Path("/")
        or any(
            path.is_relative_to(system) or system.is_relative_to(path)
            for system in _SYSTEM_TARGETS
        )
    ):
        raise ValueError(f"Protected VCS metadata mount target: {target}")


def check_pointer_source(
    workspace: Path, path: Path, source: Path, target: str, *, relative: bool = False
) -> None:
    check_target(target)
    # An absolute pointer may spell the source through a host alias such as
    # macOS /tmp -> /private/tmp; the guest sees the pointer's own spelling.
    if (
        not relative
        and not Path(target).is_relative_to("/workspace")
        and target != str(source)
        and Path(os.path.realpath(target)) != source
    ):
        raise ValueError(f"Invalid VCS metadata mount target {target} from {path}")
    home = Path.home().resolve()
    protected = [(home / relative).resolve() for relative in _CREDENTIAL_PATHS]
    if home.is_relative_to(source) or any(
        p.is_relative_to(source) or source.is_relative_to(p) for p in protected
    ):
        raise ValueError(
            f"VCS pointer {path} reaches a protected host location: {source}"
        )
    try:
        implicit_mounts.validate_sources(workspace, sources=[source])
    except ValueError as exc:
        raise ValueError(f"Unsafe VCS pointer {path}: {exc}") from exc


def _git_directory(path: Path) -> bool:
    return (path / "HEAD").is_file() and (path / "objects").is_dir()


def _walk_error(error: OSError) -> None:
    raise error


@dataclass(frozen=True)
class Layout:
    workspace: Path
    roots: tuple[Path, ...]
    mounts: tuple[MountSpec, ...]
    files: frozenset[Path] = frozenset()

    def check_roots(self) -> None:
        """Reject newly introduced metadata before host-side finalization.

        This covers changed root metadata and ``.git``/``.jj`` entries the
        session created below the workspace root.
        """
        expected = set(self.roots)
        for name in NAMES:
            path = self.workspace / name
            if os.path.lexists(path) != (path in expected) or path.is_symlink():
                raise ValueError(
                    f"VCS metadata layout changed at {path}; leaving the workspace "
                    "for manual inspection without automatic capture."
                )
            if path in expected and (
                path.is_file() != (path in self.files)
                or not (path.is_file() or path.is_dir())
            ):
                raise ValueError(
                    f"VCS metadata type changed at {path}; leaving the workspace for manual inspection"
                )
        if (found := nested_metadata(self.workspace)) is not None:
            raise ValueError(
                f"Nested repository metadata appeared at {found}; leaving the "
                "workspace for manual inspection without automatic capture."
            )


def nested_metadata(workspace: Path) -> Path | None:
    """Return the first ``.git``/``.jj`` entry below the workspace root.

    The walk does not follow symlinks; a symlink named ``.git`` or ``.jj`` is
    reported as well. The root's own metadata and ``.project-sandbox`` are
    skipped.
    """
    for parent, dirs, files in os.walk(
        workspace, followlinks=False, onerror=_walk_error
    ):
        if Path(parent) != workspace:
            for name in NAMES:
                if name in dirs or name in files:
                    return Path(parent) / name
        dirs[:] = [
            name
            for name in dirs
            if name not in NAMES
            and not (Path(parent) == workspace and name == ".project-sandbox")
        ]
    return None


def inspect(workspace: Path) -> Layout:
    workspace = workspace.resolve()
    roots = []
    mounts: dict[str, MountSpec] = {}

    def add(source: Path, target: str) -> None:
        if source.is_symlink():
            raise ValueError(
                f"Restricted VCS access does not support symlinked metadata: {source}"
            )
        source = source.resolve(strict=True)
        if source.is_file() and source.stat().st_nlink > 1:
            raise ValueError(
                f"Restricted VCS access does not support hard-linked metadata: {source}"
            )
        if source == workspace or source in workspace.parents:
            raise ValueError(f"Metadata points at a workspace ancestor: {source}")
        target = posixpath.normpath(target)
        if not target.startswith("/") or target == "/":
            raise ValueError(f"Invalid VCS metadata mount target: {target}")
        if target == "/workspace" or (
            target.startswith("/workspace/")
            and not any(
                target == f"/workspace/{name}"
                or target.startswith(f"/workspace/{name}/")
                for name in NAMES
            )
        ):
            raise ValueError(f"Metadata mount would cover source files: {target}")
        previous = mounts.get(target)
        if previous is not None and previous.source != source:
            raise ValueError(f"Conflicting VCS metadata mounts at {target}")
        mounts[target] = MountSpec(source, target, True)

    def pointer(path: Path, guest_parent: str, *, gitfile=False) -> tuple[Path, str]:
        try:
            raw = vcs_pointers.read(path, gitfile=gitfile)
        except OSError as exc:
            raise ValueError(
                f"Invalid VCS pointer {path}: {exc.strerror or exc}"
            ) from exc
        relative = not Path(raw).is_absolute()
        host_path = path.parent / raw
        try:
            source = host_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Invalid VCS pointer {path}: {exc}") from exc
        if relative and Path(os.path.normpath(host_path)) != source:
            raise ValueError(f"Relative VCS pointer {path} resolves through a symlink")
        target = posixpath.normpath("/" + posixpath.join(guest_parent, raw).lstrip("/"))
        check_pointer_source(workspace, path, source, target, relative=relative)
        return source, target

    def git_store(source: Path, target: str, *, origin: Path | None = None) -> None:
        common = source / "commondir"
        if os.path.lexists(common):
            common_source, common_target = pointer(common, target)
            backref = source / "gitdir"
            if (
                source.parent != common_source / "worktrees"
                or not _git_directory(common_source)
                or not (source / "HEAD").is_file()
            ):
                raise ValueError(
                    f"Invalid Git common directory for {common}: {common_source}"
                )
            vcs_pointers.check(
                backref,
                workspace / ".git",
                recovery="Review the Git worktree and run git worktree repair from the main checkout.",
            )
            add(common_source, common_target)
        elif origin is not None and not _git_directory(source):
            raise ValueError(
                f"VCS pointer {origin} does not name a Git directory: {source}"
            )
        add(source, target)

    for name in NAMES:
        path = workspace / name
        if not os.path.lexists(path):
            continue
        roots.append(path)
        add(path, f"/workspace/{name}")
        if name == ".git":
            if path.is_file():
                source, target = pointer(path, "/workspace", gitfile=True)
                git_store(source, target, origin=path)
            elif path.is_dir():
                git_store(path, "/workspace/.git")
            else:
                raise ValueError(f"Unsupported Git metadata type: {path}")
        else:
            if not path.is_dir():
                raise ValueError(f"Unsupported jj metadata type: {path}")
            repo = path / "repo"
            repo_target = "/workspace/.jj/repo"
            if repo.is_file():
                store, repo_target = pointer(repo, "/workspace/.jj")
                if not (
                    (store / "store/type").is_file() or (store / "op_store").is_dir()
                ):
                    raise ValueError(
                        f"VCS pointer {repo} does not name a jj store: {store}"
                    )
                repo = store
                add(repo, repo_target)
            elif repo.is_symlink():
                raise ValueError(f"Symlinked jj repository is unsupported: {repo}")
            backend = repo / "store" / "git_target"
            if os.path.lexists(backend):
                source, target = pointer(backend, repo_target + "/store")
                if source.is_relative_to(repo.resolve()):
                    # A non-colocated backend is already inside the store mount.
                    if not _git_directory(source):
                        raise ValueError(
                            f"VCS pointer {backend} does not name a Git directory: {source}"
                        )
                else:
                    git_store(source, target, origin=backend)

    check_metadata(workspace, tuple(mounts.values()))
    # Do not let a runtime create a missing root metadata mountpoint on the
    # writable host checkout while mounting an external store at that path.
    for mount in mounts.values():
        if mount.target.startswith("/workspace/"):
            root_name = mount.target.split("/")[2]
            if workspace / root_name not in roots:
                raise ValueError(
                    f"External metadata collides with an absent workspace path: {mount.target}"
                )
    return Layout(
        workspace,
        tuple(roots),
        tuple(mounts.values()),
        frozenset(p for p in roots if p.is_file()),
    )


def check_metadata(workspace: Path, mounts: tuple[MountSpec, ...]) -> None:
    # Nested mountpoints need ancestor protection too. Reject these layouts
    # until we can protect them against renaming/replacing their parent dirs.
    if (nested := nested_metadata(workspace)) is not None:
        raise ValueError(
            f"Restricted VCS access does not support nested repositories: {nested}"
        )
    # A read-only directory mount does not protect a symlink's target. Reject
    # metadata trees that could redirect config/index/object writes back into
    # the writable checkout or another mount. Explicit Git/jj pointer files
    # above are handled separately with their own read-only mounts.
    sources = {m.source for m in mounts if m.source.is_dir()}
    for source in sources:
        if any(parent in sources for parent in source.parents):
            continue
        for parent, dirs, files in os.walk(
            source, followlinks=False, onerror=_walk_error
        ):
            for name in dirs + files:
                path = Path(parent) / name
                if path.is_symlink():
                    raise ValueError(
                        f"Restricted VCS access does not support symlinks inside metadata: {path}"
                    )
                if path.is_file() and path.stat().st_nlink > 1:
                    raise ValueError(
                        f"Restricted VCS access does not support hard-linked metadata: {path}"
                    )


def validate(
    layout: Layout, mode: str, runtime: Runtime, extra_mounts: list[str]
) -> None:
    if mode not in MODES:
        raise ValueError(f"Unknown VCS access mode: {mode}")
    if mode == "full":
        return
    if not runtime.is_container:
        raise ValueError(
            "Restricted VCS access requires a container runtime; chroot is unsupported"
        )
    if runtime == APPLE_CONTAINER and layout.files:
        raise ValueError(
            "Restricted VCS access for a .git pointer file requires Docker or Podman; "
            "Apple container does not support the required file bind mount"
        )
    protected = [layout.workspace, *(m.source for m in layout.mounts)]
    for value in extra_mounts:
        mount = parse_mount(value)
        if mount.raw is not None:
            raise ValueError(
                "Restricted VCS access requires fully understood bind --mount options"
            )
        target = Path(mount.target)
        if (
            target == Path("/")
            or target == Path("/workspace")
            or Path("/workspace") in target.parents
        ):
            raise ValueError(
                "Restricted VCS access rejects extra mounts at or inside /workspace"
            )
        if any(
            mount.source == p or mount.source in p.parents or p in mount.source.parents
            for p in protected
        ):
            raise ValueError(
                f"Extra mount exposes protected workspace/VCS paths: {mount.source}"
            )
        if any(
            target == Path(m.target)
            or target in Path(m.target).parents
            or Path(m.target) in target.parents
            for m in layout.mounts
        ):
            raise ValueError(
                f"Extra mount overlaps protected VCS target: {mount.target}"
            )
    for mount in layout.mounts:
        text = str(mount.source) + mount.target
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
            raise ValueError("Restricted VCS mounts cannot encode control characters")
        # Docker and Podman parse --mount as CSV, so a quoted comma round-trips
        # (security e2e test_mount_roundtrip). Apple container is unverified.
        if "," in text and runtime == APPLE_CONTAINER:
            raise ValueError(
                "Restricted VCS mounts cannot encode commas on Apple container"
            )
        # Fail closed unless the rendered argument parses back to this mount.
        for spec in (mount, MountSpec(mount.source, mount.target, readonly=True)):
            try:
                parsed = parse_mount(_mount_arg(spec))
            except SystemExit as exc:
                raise ValueError(str(exc)) from None
            if (parsed.raw, parsed.source, parsed.target) != (
                None,
                spec.source.resolve(strict=False),
                spec.target,
            ):
                raise ValueError(
                    f"Restricted VCS mount does not round-trip: {mount.source}"
                )


def colima_mask_parent() -> Path:
    """Where Colima's mask directories live: under the state root, not ``$TMPDIR``.

    The state root (``.../project-sandbox``), not ``observability.state_dir()``,
    which is the host-only session-records directory a hardened profile does not
    export.
    """
    from . import observability

    return observability.state_dir().parent / "vcs-masks"


def new_mask_dir(parent: Path | None = None) -> Path:
    """Private, non-repository-controlled sources for hidden metadata mounts.

    ``parent`` replaces the system temporary directory for runtimes whose VM
    cannot see it (Colima exports the home directory only).
    """
    if parent is not None:
        # Create missing components 0700 regardless of the umask, and refuse a
        # pre-existing parent that is a symlink, not ours or not private: the
        # masks are mount sources and must not be swappable by another user.
        with mount_storage.directory(parent, root=parent, create=True):
            pass
    path = Path(tempfile.mkdtemp(prefix="project-sandbox-vcs-", dir=parent))
    (path / "directory").mkdir(mode=0o755)
    (path / "file").touch(mode=0o644)
    return path


def mounts(layout: Layout, mode: str, mask_dir: Path | None = None) -> list[MountSpec]:
    if mode == "full":
        return []
    if mode == "read-only":
        return list(layout.mounts)
    if mode != "hidden" or mask_dir is None:
        raise ValueError("Hidden VCS access requires private mask sources")
    return [
        MountSpec(
            mask_dir / ("file" if path in layout.files else "directory"),
            f"/workspace/{path.name}",
            True,
        )
        for path in layout.roots
    ]
