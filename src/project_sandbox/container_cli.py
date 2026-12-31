import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import config_agents, copilot_auth, host_tools, mount_options, session
from .git_identity import GitIdentity
from .paths import WORKSPACE_NODE_MODULES_TARGET

# CPUs a sandbox asks for unless --cpus says otherwise; capped to what a Docker
# engine has (see available_cpus).
DEFAULT_CPUS = 4

RUNTIME_CHOICES = ("auto", "apple-container", "docker", "podman", "colima", "chroot")
COLIMA_NAME = "colima"
COLIMA_DEFAULT_PROFILE = "project-sandbox"
# Colima profile names are directory and context names; keep them to a safe set.
_COLIMA_PROFILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")


@dataclass(frozen=True)
class Runtime:
    name: str
    binary: str = field(compare=False)
    # False for runtimes (like chroot) that neither build nor run an image;
    # lets callers branch on capability instead of comparing runtime identity.
    is_container: bool = True
    # Docker context that every invocation targets explicitly (Colima). None
    # means the CLI's ambient default, as for every other runtime.
    context: str | None = None
    # Colima profile, which scopes sidecar state, networks and locks.
    profile: str | None = None

    def argv(self, *args: str) -> list[str]:
        """The command line for ``args``, qualified by this runtime's context."""
        if self.context is None:
            return [self.binary, *args]
        return [self.binary, "--context", self.context, *args]

    @property
    def key(self) -> str:
        """The stable per-runtime key for state directories and image identity."""
        return f"{self.name}-{self.profile}" if self.profile else self.name


@dataclass(frozen=True)
class MountSpec:
    source: Path
    target: str
    readonly: bool = False
    # Set for a --mount value we don't model structurally (a non-bind type, or
    # one missing source/target even after alias lookup); passed through to
    # the runtime unchanged instead of being reconstructed from fields.
    raw: str | None = None


APPLE_CONTAINER = Runtime("apple-container", "container")
DOCKER = Runtime("docker", "docker")
PODMAN = Runtime("podman", "podman")
CHROOT = Runtime("chroot", "unshare", is_container=False)


def colima_context_name(profile: str) -> str:
    """The Docker context Colima creates for ``profile`` (``colima`` for default)."""
    return "colima" if profile == "default" else f"colima-{profile}"


def colima_runtime(profile: str = COLIMA_DEFAULT_PROFILE) -> Runtime:
    """Docker CLI bound to one Colima profile's context, never the ambient one."""
    if not _COLIMA_PROFILE_RE.fullmatch(profile):
        raise SystemExit(f"Invalid Colima profile name: {profile!r}")
    return Runtime(
        COLIMA_NAME, "docker", context=colima_context_name(profile), profile=profile
    )


def colima_start_hint(runtime: Runtime) -> str:
    return f"colima start --profile {runtime.profile}"


def is_colima_socket(path: Path, profile: str) -> bool:
    return (
        path.name == "docker.sock"
        and path.parent.name == profile
        and "colima" in {part.lower().lstrip(".") for part in path.parts}
    )


def verify_colima_profile(
    runtime: Runtime,
    *,
    run: Callable[..., subprocess.CompletedProcess] = host_tools.run,
) -> None:
    """Fail unless ``runtime``'s context is a running Colima profile's engine.

    Read-only: it never creates, starts, stops or reconfigures a VM. Every
    Docker call names the context, so the ambient context and ``DOCKER_HOST``
    are never consulted.
    """
    assert runtime.context is not None and runtime.profile is not None

    def docker(*args: str) -> subprocess.CompletedProcess:
        try:
            return run(
                [runtime.binary, *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SystemExit(f"Could not run {runtime.binary}: {exc}") from None

    inspected = docker(
        "context", "inspect", runtime.context, "--format", "{{.Endpoints.docker.Host}}"
    )
    if inspected.returncode != 0:
        raise SystemExit(
            f"Docker context {runtime.context!r} does not exist, so Colima profile "
            f"{runtime.profile!r} has not been started. Run: {colima_start_hint(runtime)}"
        )
    endpoint = inspected.stdout.strip()
    sock = (
        Path(endpoint.removeprefix("unix://"))
        if endpoint.startswith("unix://")
        else None
    )
    if sock is None or not is_colima_socket(sock, runtime.profile):
        raise SystemExit(
            f"Docker context {runtime.context!r} points at {endpoint or 'nothing'}, "
            f"which is not Colima profile {runtime.profile!r}'s Docker socket; "
            "refusing to use it."
        )
    answered = docker("--context", runtime.context, "info", "--format", "{{.ID}}")
    if answered.returncode != 0:
        raise SystemExit(
            f"Colima profile {runtime.profile!r} is not running (its Docker engine "
            f"did not answer). Run: {colima_start_hint(runtime)}"
        )


def available_cpus(
    runtime: Runtime,
    *,
    run: Callable[..., subprocess.CompletedProcess] = host_tools.run,
) -> int | None:
    """The CPUs a Docker engine can give a container, or None when unknown.

    Docker refuses a ``--cpus`` limit above the engine's CPU count, which on
    macOS is the VM's (Colima, Docker Desktop), not the host's. Only Docker
    engines are probed; other runtimes return None.
    """
    if runtime.name not in (DOCKER.name, COLIMA_NAME):
        return None
    try:
        probe = run(
            runtime.argv("info", "--format", "{{.NCPU}}"),
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0:
        return None
    try:
        cpus = int(probe.stdout.strip())
    except ValueError:
        return None
    return cpus if cpus > 0 else None


_RUNTIMES = {
    APPLE_CONTAINER.name: APPLE_CONTAINER,
    DOCKER.name: DOCKER,
    PODMAN.name: PODMAN,
    CHROOT.name: CHROOT,
}


def host_build_identity(runtime: Runtime) -> tuple[int, int] | None:
    """Return the host identity that Docker/Podman images must build for."""
    if not sys.platform.startswith("linux") or runtime.name not in (
        DOCKER.name,
        PODMAN.name,
    ):
        return None
    uid, gid = os.getuid(), os.getgid()
    # UID 0 cannot be assigned to the non-root agent user. A root caller can
    # already access and clean up files owned by the image's default UID 1000.
    # GID 0 is valid for a non-root user and must still be matched: otherwise a
    # host with that primary group would retain the same bind-mount mismatch.
    return (uid, gid) if uid != 0 else None


def select_runtime(
    requested: str,
    *,
    dry_run: bool = False,
    colima_profile: str | None = None,
) -> Runtime:
    if requested not in RUNTIME_CHOICES:
        raise SystemExit(f"Unsupported runtime: {requested}")
    if colima_profile is not None and requested != "colima":
        raise SystemExit("--colima-profile requires --runtime colima")

    if requested == "colima":
        runtime = colima_runtime(colima_profile or COLIMA_DEFAULT_PROFILE)
        return runtime if dry_run else _resolve_runtime(runtime)

    if requested != "auto":
        runtime = _RUNTIMES[requested]
        if runtime == CHROOT and not sys.platform.startswith("linux"):
            raise SystemExit("The chroot runtime is supported on Linux only")
        if dry_run:
            return runtime
        resolved = _resolve_runtime(runtime)
        if runtime == PODMAN:
            require_rootless_podman()
        return resolved

    if dry_run:
        return APPLE_CONTAINER if sys.platform == "darwin" else DOCKER

    candidates = (
        (APPLE_CONTAINER, DOCKER, PODMAN)
        if sys.platform == "darwin"
        else (DOCKER, PODMAN)
    )
    for runtime in candidates:
        if binary := host_tools.resolve(runtime.binary):
            if runtime == PODMAN:
                require_rootless_podman()
            return replace(runtime, binary=binary)

    names = ", ".join(runtime.name for runtime in candidates)
    missing = "; ".join(
        host_tools.missing_message(runtime.binary) for runtime in candidates
    )
    raise SystemExit(
        f"No supported container runtime found on PATH for {sys.platform}; "
        f"install one of: {names}, or pass --runtime explicitly. {missing}"
    )


def _resolve_runtime(runtime: Runtime) -> Runtime:
    binary = host_tools.resolve(runtime.binary)
    if binary is None:
        raise SystemExit(host_tools.missing_message(runtime.binary))
    return replace(runtime, binary=binary)


def podman_rootless() -> bool | None:
    """Whether podman runs rootless, or None when ``podman info`` cannot say.

    Asks podman rather than inspecting the caller: a root caller, or a podman
    machine or connection set to rootful, all report ``false`` here.
    """
    try:
        proc = host_tools.run(
            [PODMAN.binary, "info", "--format", "{{.Host.Security.Rootless}}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = proc.stdout.strip().lower() if proc.returncode == 0 else ""
    return {"true": True, "false": False}.get(answer)


def require_rootless_podman() -> None:
    """Refuse rootful podman, which project-sandbox does not support."""
    rootless = podman_rootless()
    if rootless is True:
        return
    if rootless is False:
        raise SystemExit(
            "podman is running rootful, which project-sandbox does not support. "
            "Run project-sandbox as a normal user with rootless podman"
            + (
                ", or switch the machine with: podman machine set --rootful=false"
                if sys.platform == "darwin"
                else "."
            )
        )
    raise SystemExit(
        "Could not determine whether podman runs rootless; check `podman info`. "
        "project-sandbox supports rootless podman only."
    )


def parse_mount(value: str, *, resolve_source: bool = True) -> MountSpec:
    try:
        fields = mount_options.parse(value)
        source, target = fields.get("source"), fields.get("target")
        if target is not None:
            mount_options.validate_target(target)
        path = Path(source) if source else Path(".")
        if source and resolve_source:
            path = path.resolve(strict=False)
        if not mount_options.simple_bind(fields):
            # Runtime-specific options are retained verbatim. Security checks
            # independently require a bounded bind source, even for raw mounts.
            return MountSpec(
                path,
                target or "",
                readonly=fields.get("readonly") == "true",
                raw=value,
            )
        assert source is not None and target is not None
        return MountSpec(path, target, fields.get("readonly") == "true")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def build_mount_specs(
    *,
    project_abs: Path,
    claude_cfg: Path,
    claude_credentials_dir: Path | None,
    codex_cfg: Path,
    codex_credentials_dir: Path | None,
    opencode_credentials_dir: Path | None,
    pi_credentials_dir: Path | None = None,
    pi_cfg: Path | None = None,
    agy_credentials_dir: Path | None = None,
    agy_cfg: Path | None = None,
    copilot_credentials_dir: Path | None = None,
    copilot_cfg: Path | None = None,
    extra_mounts: Sequence[str] = (),
    resolve_extra_mount_sources: bool = True,
    forward_credentials: bool = True,
    agent: str,
) -> list[MountSpec]:
    mounts = [
        MountSpec(project_abs.resolve(strict=False), "/workspace"),
        MountSpec(
            claude_cfg.parent.resolve(strict=False),
            "/project-sandbox-config/claude",
            True,
        ),
        MountSpec(
            codex_cfg.parent.resolve(strict=False),
            "/project-sandbox-config/codex",
            True,
        ),
    ]
    if pi_cfg is not None:
        mounts.append(
            MountSpec(
                pi_cfg.parent.resolve(strict=False),
                "/project-sandbox-config/pi",
                True,
            )
        )
    if agy_cfg is not None:
        mounts.append(
            MountSpec(
                agy_cfg.parent.resolve(strict=False),
                "/project-sandbox-config/agy",
                True,
            )
        )
    if copilot_cfg is not None:
        mounts.append(
            MountSpec(
                copilot_cfg.parent.resolve(strict=False),
                copilot_auth.CONFIG_TARGET,
                True,
            )
        )
    allowed_credentials = config_agents.allowed_credential_agents(agent)
    if forward_credentials:
        if "claude" in allowed_credentials and claude_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    claude_credentials_dir.resolve(strict=False),
                    "/project-sandbox-secrets/claude",
                    True,
                )
            )
        if "codex" in allowed_credentials and codex_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    codex_credentials_dir.resolve(strict=False),
                    "/project-sandbox-secrets/codex",
                    True,
                )
            )
        if "opencode" in allowed_credentials and opencode_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    opencode_credentials_dir.resolve(strict=False),
                    "/project-sandbox-secrets/opencode",
                    True,
                )
            )
        if "pi" in allowed_credentials and pi_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    pi_credentials_dir.resolve(strict=False),
                    "/project-sandbox-secrets/pi",
                    True,
                )
            )
        if "agy" in allowed_credentials and agy_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    agy_credentials_dir.resolve(strict=False),
                    "/project-sandbox-secrets/agy",
                    True,
                )
            )
        # The Copilot token is a GitHub token: config_agents never authorizes
        # it for bash, so only a copilot/copilot-headless run mounts it.
        if "copilot" in allowed_credentials and copilot_credentials_dir is not None:
            mounts.append(
                MountSpec(
                    copilot_credentials_dir.resolve(strict=False),
                    copilot_auth.SECRETS_TARGET,
                    True,
                )
            )
    mounts.extend(
        parse_mount(item, resolve_source=resolve_extra_mount_sources)
        for item in extra_mounts
    )
    return mounts


def _mount_arg(mount: MountSpec) -> str:
    if mount.raw is not None:
        return mount.raw
    fields = ["type=bind", f"source={mount.source}", f"target={mount.target}"]
    if mount.readonly:
        fields.append("readonly")
    return mount_options.encode(fields)


def node_modules_tmpfs_arg(runtime: Runtime) -> str:
    """Return the --tmpfs value that backs /workspace/node_modules at runtime.

    Docker and Podman mount --tmpfs noexec and root-owned by default, which
    would break node_modules/.bin scripts and native addons and keep the
    entrypoint (running as the agent) from populating it. Apple container
    uses a bare path; Docker and Apple container end-to-end checks were
    confirmed passing by the user (see add-node-npm-flavor change notes).
    """
    if runtime.name == APPLE_CONTAINER.name:
        return WORKSPACE_NODE_MODULES_TARGET
    if runtime.name == PODMAN.name:
        # Podman copies the bind-mounted host directory's contents into a new
        # tmpfs by default, which would leak host dependencies into the sandbox.
        return f"{WORKSPACE_NODE_MODULES_TARGET}:rw,exec,mode=1777,notmpcopyup"
    return f"{WORKSPACE_NODE_MODULES_TARGET}:rw,exec,mode=1777"


def identity_env(identity: GitIdentity) -> list[str]:
    env: list[str] = []
    if identity.name:
        env += [
            f"PROJECT_SANDBOX_USER_NAME={identity.name}",
            f"GIT_AUTHOR_NAME={identity.name}",
            f"GIT_COMMITTER_NAME={identity.name}",
        ]
    if identity.email:
        env += [
            f"PROJECT_SANDBOX_USER_EMAIL={identity.email}",
            f"GIT_AUTHOR_EMAIL={identity.email}",
            f"GIT_COMMITTER_EMAIL={identity.email}",
        ]
    return env


def build_chroot_argv(
    *,
    script: Path,
    jail_root: Path,
    mounts: Sequence[MountSpec],
    identity: GitIdentity | None = None,
    agent: str = "bash",
    extra_env: Sequence[str] = (),
) -> list[str]:
    identity = identity or GitIdentity(None, None)
    argv = [
        CHROOT.binary,
        "--map-root-user",
        "--mount",
        "--",
        str(script),
        str(jail_root),
    ]
    for mount in mounts:
        if mount.raw is not None:
            raise ValueError(f"chroot runtime only supports bind mounts: {mount.raw}")
        target = Path(mount.target)
        if not target.is_absolute() or ".." in target.parts:
            raise ValueError(
                f"Chroot mount target must be an absolute jail path: {mount.target}"
            )
        argv.extend((str(mount.source), mount.target, "ro" if mount.readonly else "rw"))
    argv.extend(("--", agent, *identity_env(identity), *extra_env))
    return argv


def build_run_argv(
    *,
    runtime: Runtime = APPLE_CONTAINER,
    image: str,
    project_abs: Path,
    claude_cfg: Path,
    claude_credentials_dir: Path | None = None,
    codex_cfg: Path,
    codex_credentials_dir: Path | None,
    identity: GitIdentity,
    memory: str,
    cpus: int,
    extra_mounts: list[str],
    agent: str,
    firewall_enabled: bool,
    interactive: bool,
    extra_env: Sequence[str] = (),
    env_file: Path | None = None,
    opencode_credentials_dir: Path | None = None,
    pi_credentials_dir: Path | None = None,
    pi_cfg: Path | None = None,
    agy_credentials_dir: Path | None = None,
    agy_cfg: Path | None = None,
    copilot_credentials_dir: Path | None = None,
    copilot_cfg: Path | None = None,
    copilot_host: str = copilot_auth.DEFAULT_HOST,
    container_name: str | None = None,
    session_label: tuple[str, str] | None = None,
    forward_credentials: bool = True,
    add_hosts: Sequence[str] = (),
    network: str | None = None,
    shm_size: str | None = None,
    node_modules_tmpfs: bool = False,
    firewall_capabilities: bool = True,
    resolve_extra_mount_sources: bool = True,
) -> list[str]:
    """``docker run`` (or equivalent) argv for a sandbox.

    ``firewall_enabled`` False skips the firewall step entirely (``--no-firewall``).
    ``firewall_capabilities`` False keeps the step, so it still revokes its
    one-shot privilege, but grants no network capabilities: a Colima sidecar
    sandbox whose firewall is off (isolated-sidecar-network design.md D5).
    """
    argv = [
        *runtime.argv(),
        "run",
        "--rm",
        "--memory",
        memory,
        "--cpus",
        str(cpus),
        "--workdir",
        "/workspace",
    ]
    # Rootless podman maps the host user to container root, so the image's
    # agent user (built with the host UID) would land on an unrelated subuid and
    # be unable to write the /workspace bind mount. keep-id maps the host UID to
    # itself instead. Rootful podman is refused at runtime selection; a root
    # caller has no host identity to keep.
    if runtime.name == PODMAN.name and host_build_identity(runtime) is not None:
        argv.append("--userns=keep-id")
    if shm_size is not None:
        argv += ["--shm-size", shm_size]
    if container_name:
        argv += ["--name", container_name]
    if session_label is not None:
        name, value = session_label
        # Docker's init forwards TERM to the agent, including workloads whose
        # default signal disposition would be ignored if they ran as PID 1.
        argv += ["--init", "--label", f"{name}={value}"]
    if interactive:
        argv.append("-it")
    if firewall_enabled and firewall_capabilities:
        argv += ["--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW"]
    if network:
        argv += ["--network", network]
    for mapping in add_hosts:
        argv += ["--add-host", mapping]
    # Generated, non-secret config (settings.json / config.toml) is always
    # mounted; the staged host tokens under /project-sandbox-secrets are only
    # forwarded when forward_credentials is set. With it off, the container
    # starts unauthenticated and the user logs in inside the sandbox.
    mounts = build_mount_specs(
        project_abs=project_abs,
        claude_cfg=claude_cfg,
        claude_credentials_dir=claude_credentials_dir,
        codex_cfg=codex_cfg,
        codex_credentials_dir=codex_credentials_dir,
        opencode_credentials_dir=opencode_credentials_dir,
        pi_credentials_dir=pi_credentials_dir,
        pi_cfg=pi_cfg,
        agy_credentials_dir=agy_credentials_dir,
        agy_cfg=agy_cfg,
        copilot_credentials_dir=copilot_credentials_dir,
        copilot_cfg=copilot_cfg,
        extra_mounts=extra_mounts,
        resolve_extra_mount_sources=resolve_extra_mount_sources,
        forward_credentials=forward_credentials,
        agent=agent,
    )
    for mount in mounts:
        argv += ["--mount", _mount_arg(mount)]
    # After the /workspace bind mount so the tmpfs shadows the host's
    # node_modules; the entrypoint fills it from the image.
    if node_modules_tmpfs:
        argv += ["--tmpfs", node_modules_tmpfs_arg(runtime)]
    for env in identity_env(identity):
        argv += ["--env", env]
    argv += [
        "--env",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR=/home/agent/.claude",
        "--env",
        "CODEX_HOME=/home/agent/.codex",
        "--env",
        "OPENSPEC_TELEMETRY=0",
    ]
    if agent.removesuffix("-headless") == "copilot":
        for env in copilot_auth.container_env(copilot_host):
            argv += ["--env", env]
    if not firewall_enabled:
        argv += ["--env", "PROJECT_SANDBOX_NO_FIREWALL=1"]
    for env in extra_env:
        argv += ["--env", env]
    if env_file is not None:
        argv += ["--env-file", str(env_file)]
    argv += [image, "project-sandbox-run", agent]
    return argv


def build_stop_argv(
    runtime: Runtime, container_name: str, *, grace: int = 5
) -> list[str]:
    """Return an argv that stops a named container with a bounded grace period.

    All three runtimes support `stop --time <seconds>`, which sends SIGTERM to
    the container's PID 1 and, after at most ``grace`` seconds, force-kills it.
    This bounded graceful stop (rather than an immediate `kill`) lets the
    container shut down cleanly while still guaranteeing a prompt exit.
    """
    return runtime.argv("stop", "--time", str(grace), container_name)


def build_image(
    *,
    runtime: Runtime = APPLE_CONTAINER,
    context_dir: Path,
    image_tag: str,
    build_context: Path | None = None,
    dockerfile_path: Path | None = None,
    build_args: Sequence[str] = (),
    preview_build_args: Sequence[str] | None = None,
    network: str | None = None,
    dry_run: bool = False,
    verbose: bool = True,
) -> int:
    """Build ``image_tag``; ``build_args`` are extra ``--build-arg`` argv.

    ``preview_build_args`` replaces ``build_args`` in the dry-run print so
    sensitive values (such as proxy URLs) can be redacted.
    """
    if not runtime.is_container:
        return 0
    build_context = (build_context or context_dir).resolve(strict=False)
    dockerfile_path = (dockerfile_path or context_dir / "Dockerfile").resolve(
        strict=False
    )
    # Build with the context as "." and run from inside it. apple/container only
    # reliably honors a current-directory context; an absolute context path is
    # not mounted into BuildKit correctly, so COPY resolves against the wrong
    # tree and fails with "<file>: not found". Expressing the Dockerfile relative
    # to the context keeps -f valid once cwd is the context. docker/podman are
    # unaffected — "." + cwd is equivalent to an absolute context for them.
    try:
        file_arg = str(dockerfile_path.relative_to(build_context))
    except ValueError:
        file_arg = str(dockerfile_path)
    cmd = runtime.argv("build", "-t", image_tag, "-f", file_arg)
    # Podman defaults to OCI format, which drops the Dockerfile SHELL
    # instruction; RUN steps then use /bin/sh and fail on bashisms (pipefail).
    if runtime.name == PODMAN.name:
        cmd += ["--format", "docker"]
    if network:
        cmd += ["--network", network]
    identity = host_build_identity(runtime)
    if identity is not None:
        uid, gid = identity
        cmd += [
            "--build-arg",
            f"AGENT_UID={uid}",
            "--build-arg",
            f"AGENT_GID={gid}",
        ]
    if dry_run:
        shown = [
            *cmd,
            *(build_args if preview_build_args is None else preview_build_args),
            ".",
        ]
        print(f"cd {shlex.quote(str(build_context))} && {shlex.join(shown)}")
        return 0
    cmd += [*build_args, "."]
    return _run_quietable(cmd, verbose=verbose, cwd=str(build_context))


def image_exists(runtime: Runtime, image_tag: str, *, dry_run: bool = False) -> bool:
    """Return True when ``image_tag`` already exists for ``runtime``.

    Uses ``<binary> image inspect <tag>``, verified to exit 0 for a present
    image and non-zero for an absent one on docker, podman, and Apple
    ``container`` (0.12.3). Any non-zero exit (image absent, or the subcommand
    unsupported on some future runtime) maps to False, so an inconclusive check
    triggers a rebuild rather than reusing a possibly-stale image.
    """
    if dry_run:
        return False
    try:
        proc = host_tools.run(
            runtime.argv("image", "inspect", image_tag),
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return False
    return proc.returncode == 0


class IncompatibleImage(SystemExit):
    """The image has a valid identity but lacks the required build metadata."""


def _image_label_sets(runtime: Runtime, record: dict) -> list[dict]:
    if runtime.name == APPLE_CONTAINER.name:
        # Apple inspect decodes the OCI image config for each platform variant.
        try:
            return [
                (variant["config"].get("config") or {}).get("Labels") or {}
                for variant in record.get("variants", [])
            ]
        except (AttributeError, KeyError, TypeError):
            return []
    labels = (record.get("Config") or {}).get("Labels")
    if labels is None and runtime.name == PODMAN.name:
        labels = record.get("Labels")
    return [labels or {}]


def image_identity(
    runtime: Runtime, reference: str, *, required_labels: dict[str, str] | None = None
) -> str:
    """Resolve a local image to its full content identity, failing closed.

    The caller holds the runtime image lock while resolving mutable tags.
    Apple reports the OCI descriptor; Docker/Podman report the image config ID.
    """
    try:
        proc = host_tools.run(
            runtime.argv("image", "inspect", reference),
            check=True,
            capture_output=True,
            text=True,
        )
        images = json.loads(proc.stdout)
        if not isinstance(images, list) or len(images) != 1:
            raise ValueError("expected exactly one image")
        if runtime.name == APPLE_CONTAINER.name:
            identity = images[0]["configuration"]["descriptor"]["digest"]
        else:
            identity = images[0]["Id"]
            if isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{64}", identity):
                identity = "sha256:" + identity
        if not isinstance(identity, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", identity
        ):
            raise ValueError("expected a full SHA256 image identity")
        if required_labels:
            label_sets = _image_label_sets(runtime, images[0])
            if not label_sets or any(
                not isinstance(labels, dict)
                or any(
                    labels.get(key) != value for key, value in required_labels.items()
                )
                for labels in label_sets
            ):
                raise IncompatibleImage(
                    f"Image {reference!r} has missing or incompatible build metadata; "
                    "rebuild it without --no-build (use --force-build if needed)."
                )
        return identity
    except (
        OSError,
        subprocess.CalledProcessError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        raise SystemExit(
            f"Cannot determine the local identity of image {reference!r} "
            f"for {runtime.name}; refusing to launch an unpinned image."
        ) from exc


@contextmanager
def pinned_image(
    runtime: Runtime,
    reference: str,
    identity: str,
    *,
    on_cleanup_error: Callable[[str], None] | None = None,
) -> Generator[str, None, None]:
    """Pin a launch while the caller holds the image lock during entry.

    Every runtime gets a unique, verified alias that lives until teardown, so
    the image survives another launch moving the shared tag once the image
    lock is released. Docker's containerd image store deletes an image as soon
    as its last tag moves away, which made a concurrent launch's `docker run`
    fail with "No such image". Docker/Podman still run the content ID; the
    alias only keeps it alive. Apple cannot reliably resolve locally built
    images by digest, so it runs the alias itself.
    """
    apple = runtime.name == APPLE_CONTAINER.name
    alias = f"localhost/project-sandbox-session:{uuid.uuid4().hex}"
    try:
        rc = run(runtime.argv("image", "tag", reference, alias))
        if rc != 0:
            raise SystemExit(f"Could not pin the {runtime.name} image for this session")
        if image_identity(runtime, alias) != identity:
            raise SystemExit(f"Pinned {runtime.name} image identity changed; aborting")
        yield alias if apple else identity
    finally:
        # Remove only our alias, never force deletion or prune shared layers.
        remove = "delete" if apple else "rm"
        if run(runtime.argv("image", remove, alias)) != 0:
            if on_cleanup_error is not None:
                on_cleanup_error("remove pinned image")
            else:
                print(f"[W] Could not remove session image alias {alias}")


def ensure_system_started(
    *, runtime: Runtime = APPLE_CONTAINER, dry_run: bool = False, verbose: bool = True
) -> int:
    if runtime.name != APPLE_CONTAINER.name:
        return 0
    cmd = runtime.argv("system", "start")
    if dry_run:
        print(shlex.join(cmd))
        return 0
    return _run_quietable(cmd, verbose=verbose)


def _run_quietable(cmd: list[str], *, verbose: bool, cwd: str | None = None) -> int:
    """Run cmd, streaming its output when verbose. When quiet, capture output and
    surface it only if the command fails, so success stays silent but failures
    remain debuggable."""
    try:
        if cwd is None:
            cwd = str(host_tools.neutral_dir())
        if verbose:
            return subprocess.run(cmd, check=False, cwd=cwd).returncode
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, cwd=cwd)
        if proc.returncode != 0:
            sys.stdout.write(proc.stdout)
            sys.stderr.write(proc.stderr)
        return proc.returncode
    except FileNotFoundError:
        print(host_tools.missing_message(cmd[0]))
        return 127


def run(
    argv: list[str],
    *,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
    on_started: Callable[[], None] | None = None,
    on_poll: Callable[[], bool] | None = None,
    on_stopping: Callable[[str], None] | None = None,
    container_stop_argv: list[str] | None = None,
    on_cleanup_error: Callable[[str], None] | None = None,
) -> int:
    if dry_run:
        print(shlex.join(argv))
        return 0
    try:
        cwd = host_tools.neutral_dir()
        if on_started is None:
            return subprocess.run(
                argv, check=False, env=session.merged_env(env), cwd=cwd
            ).returncode
        with subprocess.Popen(argv, env=session.merged_env(env), cwd=cwd) as child:
            try:
                on_started()
                return session.wait(child, on_poll=on_poll)
            except BaseException as exc:
                if on_stopping is not None and isinstance(
                    exc, (SystemExit, KeyboardInterrupt)
                ):
                    on_stopping("interrupted")
                if child.poll() is None:
                    if container_stop_argv is not None:
                        session.stop_container(
                            container_stop_argv, on_cleanup_error=on_cleanup_error
                        )
                    child.kill()
                raise
    except FileNotFoundError:
        print(host_tools.missing_message(argv[0]))
        return 127
