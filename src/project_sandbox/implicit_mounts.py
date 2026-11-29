"""Validate paths exposed to a sandbox."""

import os
import unicodedata
from collections.abc import Sequence
from pathlib import Path

from . import egress_policy, host_locks, mount_options, mount_storage, session_ca

_WORKSPACE = Path("/workspace")
_STARTUP = tuple(
    map(
        Path,
        (
            "/bin",
            "/sbin",
            "/usr/bin",
            "/usr/sbin",
            "/lib",
            "/lib64",
            "/usr/lib",
            "/usr/lib64",
            "/usr/local/lib",
            "/etc/ld.so.preload",
            "/etc/ld.so.conf",
            "/etc/ld.so.conf.d",
            "/etc/sudoers",
            "/usr/local/bin/project-sandbox-init-firewall",
            "/usr/local/bin/project-sandbox-entrypoint",
            "/etc/sudoers.d/agent-firewall",
            "/run/project-sandbox-firewall-init",
            "/project-sandbox-config",
            "/project-sandbox-secrets",
            "/project-sandbox-prompt",
            "/project-sandbox-egress",
            "/project-sandbox-firewall",
            "/etc/hosts",
            "/etc/resolv.conf",
            "/usr/local/share/ca-certificates",
        ),
    )
)


def _overlaps(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def validate_sources(
    project: Path,
    *,
    workspace: Path | None = None,
    build_context: Path | None = None,
    extra_mounts: Sequence[str] = (),
    sources: Sequence[Path] = (),
) -> None:
    exposed = [project, workspace or project, *sources]
    if build_context is not None:
        exposed.append(build_context)
    exposed.extend(mount_options.bind_source(value) for value in extra_mounts)
    # Also check individually resolved managed subtrees in case a managed path
    # has been redirected outside the common root.
    for root in (
        mount_storage.storage_root().parent,
        mount_storage.storage_root(),
        host_locks.locks_root(),
        session_ca.egress_root(),
    ):
        mount_storage.check_exposure(root, exposed)
    egress_policy.check_policy_location(egress_policy.default_policy_path(), exposed)


def validate_user_mounts(
    project: Path,
    workspace: Path,
    values: Sequence[str],
    *,
    csv_paths: bool,
    mask_cargo: bool = False,
    mask_node_modules: bool = False,
) -> list[str]:
    """Check bind sources and targets and return the argv spellings to use."""
    protected = [*_STARTUP, _WORKSPACE / ".project-sandbox"]
    if mask_node_modules:
        protected.append(_WORKSPACE / "node_modules")
    if mask_cargo:
        protected.append(_WORKSPACE / "target")
    roots = {
        (Path(os.path.normpath(root.absolute())), root.resolve())
        for root in (workspace, project)
    }
    checked = []
    for value in values:
        fields = mount_options.bind_fields(value)
        lexical = Path(os.path.normpath(Path(fields["source"]).absolute()))
        source = Path(fields["source"]).resolve()
        if any(
            lexical.is_relative_to(root) and not source.is_relative_to(real)
            for root, real in roots
        ):
            raise ValueError(f"--mount source escapes the workspace: {lexical}")
        target = Path("/" + fields["target"].lstrip("/"))
        local_bin = Path("/usr/local/bin")
        startup_file = (
            target.is_relative_to(local_bin)
            and target != local_bin
            and target.relative_to(local_bin).parts[0].startswith("project-sandbox-")
        )
        if (
            _WORKSPACE.is_relative_to(target)
            or any(_overlaps(target, path) for path in protected)
            or startup_file
        ):
            raise ValueError(f"--mount overlaps a protected container target: {target}")
        text = str(source) + str(target)
        if any(unicodedata.category(c) == "Cc" for c in text):
            raise ValueError("Control characters are unsupported in --mount paths")
        if not csv_paths and any(c in text for c in ',"'):
            raise ValueError(
                "This runtime cannot safely encode commas or quotes in --mount paths"
            )
        fields.update(type="bind", source=str(source), target=str(target))
        checked.append(
            mount_options.encode(
                [
                    key
                    if key in {"readonly", "bind-nonrecursive"} and item == "true"
                    else f"{key}={item}"
                    for key, item in fields.items()
                ]
            )
        )
    validate_sources(project, workspace=workspace, extra_mounts=checked)
    return checked
