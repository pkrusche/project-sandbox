"""Input fingerprinting so a matching image can be reused without rebuilding.

The CLI rebuilds the container image on every run by default. When the build
inputs have not changed and the image still exists, that work is wasted. This
module computes a deterministic fingerprint of the build inputs and records it,
alongside the image tag and resolved identity, in a sidecar JSON file under
the generated ``.project-sandbox`` directory. The caller compares the current
fingerprint with the recorded one and the tag's current identity to decide
whether the build can be skipped.

Reuse requires an exact fingerprint, tag, and image identity match,
and any read/parse problem degrades to "not cached" so the build runs.
"""

import hashlib
import json
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from . import firewall_init, generated_files, host_locks, mount_storage

# Top-level generated files tracked for default-flow image reuse.
_BUILD_INPUT_FILES = (
    "Dockerfile",
    "entrypoint.sh",
    "init-firewall.sh",
    ".dockerignore",
    "Dockerfile.dockerignore",
)

_STATE_FILENAME = ".build-state.json"

COMPATIBILITY_LABEL = "org.project-sandbox.build-inputs"


def private_context_root() -> Path:
    return mount_storage.storage_root().parent / "build-contexts"


@contextmanager
def private_context() -> Generator[Path, None, None]:
    """Create a fresh build context outside the checkout."""
    root = private_context_root()
    with (
        mount_storage.directory(root, root=root, create=True),
        tempfile.TemporaryDirectory(prefix="build-", dir=root) as directory,
    ):
        yield Path(directory)


def compatibility_fingerprint(
    *,
    base_image: str | None,
    generated_dockerfile: Path | None,
    install_agents: tuple[str, ...],
    host_identity: tuple[int, int] | None,
    ca_certificates: tuple[bytes, ...],
    build_ca_certificates: tuple[bytes, ...],
) -> str:
    def digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    templates = Path(__file__).with_name("templates")
    generated_assets = {
        name: digest((templates / name).read_bytes())
        for name in (
            "Dockerfile.j2",
            "entrypoint.sh.j2",
            "_provision.sh.j2",
            "_build-network.Dockerfile.j2",
            "_build-proxy-args.Dockerfile.j2",
        )
    }
    generated_assets["init-firewall.sh"] = digest(
        Path(firewall_init.__file__).read_bytes()
    )
    if generated_dockerfile is not None:
        generated_assets["language flavor"] = digest(generated_dockerfile.read_bytes())
    inputs = {
        "assets": generated_assets,
        "base_image": base_image,
        "agents": sorted(
            set(install_agents)
            & {"claude", "codex", "opencode", "pi", "copilot", "agy"}
        ),
        "uid_gid": host_identity,
        "runtime_ca": [digest(data) for data in ca_certificates],
        "build_ca": [digest(data) for data in build_ca_certificates],
    }
    return digest(json.dumps(inputs, sort_keys=True).encode())


@contextmanager
def build_lock(context_dir: Path) -> Generator[None, None, None]:
    """Serialize rendering and builds of one generated context.

    The lock lives outside the project so it is neither included in build
    contexts nor exposed to a sandbox. Hold it before the first generated write
    through image selection. Running CLI sessions mount private inputs and can
    release this lock before staging credentials or starting the agent.
    """
    with host_locks.path_lock("build", context_dir):
        yield


@contextmanager
def image_lock(runtime_name: str) -> Generator[None, None, None]:
    """Protect shared tags from cache inspection through session image pinning.

    Serialize the runtime's image store, rather than spellings of a tag: tags
    such as foo and foo:latest can alias the same image. Different projects
    must share this lock too. Always acquire context locks before this lock.
    """
    with host_locks.path_lock("image", Path("/") / runtime_name):
        yield


def state_path(context_dir: Path) -> Path:
    return context_dir / _STATE_FILENAME


def compute_fingerprint(context_dir: Path, *, extra: dict[str, str]) -> str:
    """Return a SHA256 over the build-input files plus the ``extra`` mapping.

    ``extra`` carries inputs that are not files in ``context_dir`` (the resolved
    base image and the image tag). Missing input files are simply skipped, so
    the fingerprint still reflects which files are present.
    """
    h = hashlib.sha256()
    names = set(_BUILD_INPUT_FILES)
    names.update(p.name for p in context_dir.glob("project-sandbox-*.crt"))
    for name in sorted(names):
        path = context_dir / name
        if not path.is_file():
            continue
        h.update(name.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(path.read_bytes()).hexdigest().encode("ascii"))
        h.update(b"\0")
    h.update(b"extra\0")
    h.update(json.dumps(extra, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest()


def read_state(context_dir: Path) -> dict | None:
    try:
        data = json.loads(state_path(context_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(
    context_dir: Path,
    *,
    image_tag: str,
    fingerprint: str,
    image_id: str,
) -> None:
    generated_files.write_text(
        state_path(context_dir),
        json.dumps(
            {"image_tag": image_tag, "fingerprint": fingerprint, "image_id": image_id}
        )
        + "\n",
        encoding="utf-8",
    )


def is_cache_valid(
    context_dir: Path,
    *,
    image_tag: str,
    fingerprint: str,
    image_id: str,
) -> bool:
    state = read_state(context_dir)
    return (
        state is not None
        and state.get("image_tag") == image_tag
        and state.get("fingerprint") == fingerprint
        and state.get("image_id") == image_id
    )
