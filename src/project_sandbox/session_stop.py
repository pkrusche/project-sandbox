"""Cooperative launcher shutdown and Docker-compatible runtime reconciliation."""

import http.client
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

from . import (
    container_cli,
    generated_files,
    host_locks,
    host_tools,
    mount_storage,
    observability,
    process_identity,
)

LABEL = "io.project-sandbox.session-id"
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
PROGRESS = 3
_WAIT_SECONDS = 2.0


def launch_endpoint(runtime: container_cli.Runtime) -> dict | None:
    """Select a local Docker socket whose identity can be persisted safely."""
    if runtime.name not in ("docker", "colima"):
        return None
    try:
        address = (
            os.environ.get("DOCKER_HOST")
            if runtime.context is None and not os.environ.get("DOCKER_CONTEXT")
            else None
        )
        if not address:
            result = host_tools.run(
                runtime.argv(
                    "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
                ),
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
            if result.returncode != 0:
                return None
            address = result.stdout.strip()
        if not address.startswith("unix:///"):
            return None
        path = Path(address.removeprefix("unix://")).resolve(strict=True)
        if runtime.profile is not None and not container_cli.is_colima_socket(
            path, runtime.profile
        ):
            return None
        info = path.stat()
        if not stat.S_ISSOCK(info.st_mode):
            return None
        return {
            "socket": str(path),
            "device": info.st_dev,
            "inode": info.st_ino,
            "changed_ns": info.st_ctime_ns,
        }
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None


def bind_command(
    runtime: container_cli.Runtime, command: list[str], endpoint: dict
) -> list[str]:
    # Use the selected local endpoint for this launch and its existing timeout
    # cleanup, even if the ambient Docker context changes.
    return [
        *container_cli.DOCKER.argv("--host", f"unix://{endpoint['socket']}"),
        *command[len(runtime.argv()) :],
    ]


class _Connection(http.client.HTTPConnection):
    def __init__(self, endpoint: dict):
        super().__init__("localhost", timeout=0.5)
        self.endpoint = endpoint

    def connect(self) -> None:
        path = self.endpoint["socket"]
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("Invalid runtime socket")
        info = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISSOCK(info.st_mode)
            or info.st_dev != self.endpoint["device"]
            or info.st_ino != self.endpoint["inode"]
            or info.st_ctime_ns != self.endpoint["changed_ns"]
        ):
            raise OSError("Runtime socket identity changed")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(path)
        current = os.stat(path, follow_symlinks=False)
        if (current.st_dev, current.st_ino, current.st_ctime_ns) != (
            info.st_dev,
            info.st_ino,
            info.st_ctime_ns,
        ):
            raise OSError("Runtime socket changed while connecting")


_CONTROL_FIELDS = (
    "schema_version",
    "session_id",
    "pid",
    "process_identity",
    "phase",
    "runtime",
    "runtime_launch_attempted",
    "runtime_endpoint",
)


def _control_root() -> Path:
    # The launcher's private lock store is deliberately excluded from sandbox
    # mounts. Discovery records are not control messages.
    return host_locks.locks_root() / "session-stop"


def publish(record: dict) -> None:
    root = _control_root()
    path = root / f"{record['session_id']}.json"
    with mount_storage.directory(root, root=root.parent, create=True):
        generated_files.write_text(
            path,
            json.dumps({key: record.get(key) for key in _CONTROL_FIELDS}) + "\n",
            mode=0o600,
        )


def _control(session_id: str) -> dict:
    root = _control_root()
    with mount_storage.directory(root, root=root.parent):
        value = json.loads(
            generated_files.read_text(root / f"{session_id}.json", single_link=True)
        )
    if not isinstance(value, dict) or value.get("session_id") != session_id:
        raise ValueError("Invalid stop control record")
    value["launcher_state"] = process_identity.state(
        value.get("pid"), value.get("process_identity")
    )
    return value


def _request_path(session_id: str) -> Path:
    return _control_root() / f"{session_id}.stop"


def _intent(session_id: str) -> dict:
    try:
        path = _request_path(session_id)
        with mount_storage.directory(path.parent, root=path.parent.parent):
            value = json.loads(generated_files.read_text(path, single_link=True))
    except (OSError, RuntimeError, ValueError):
        return {}
    return (
        value
        if isinstance(value, dict) and value.get("session_id") == session_id
        else {}
    )


def requested(session_id: str) -> bool:
    return bool(_intent(session_id))


def _write_intent(path: Path, session_id: str, **fields) -> None:
    generated_files.write_text(
        path,
        json.dumps({"session_id": session_id, **fields}) + "\n",
        mode=0o600,
    )


def _api(conn: _Connection, method: str, path: str, body: dict | None = None):
    conn.request(
        method,
        path,
        None if body is None else json.dumps(body).encode(),
        {} if body is None else {"Content-Type": "application/json"},
    )
    response = conn.getresponse()
    raw = response.read()
    return response.status, json.loads(raw) if raw and response.status < 300 else None


def _signal_container(
    conn: _Connection, container_id: str, session_id: str, intent: dict
) -> str:
    # Docker's container operations can fall back from a missing ID to a
    # matching name. An exec handle can only start in the inspected container.
    exec_id = intent.get("exec_id")
    if exec_id is None:
        status, created = _api(
            conn,
            "POST",
            f"/containers/{container_id}/exec",
            {
                "Cmd": ["/bin/sh", "-c", "kill -TERM 1"],
            },
        )
        if status != 201 or not isinstance(created, dict):
            return "pending" if status in (404, 409) else "unresolved"
        exec_id = created.get("Id")
    if not isinstance(exec_id, str) or _CONTAINER_ID.fullmatch(exec_id) is None:
        return "unresolved"
    status, info = _api(conn, "GET", f"/exec/{exec_id}/json")
    if status == 404:
        return "pending"
    if (
        status != 200
        or not isinstance(info, dict)
        or info.get("ContainerID") != container_id
    ):
        return "unresolved"
    if info.get("Running") or info.get("ExitCode") == 0:
        return "pending"
    if info.get("ExitCode") is not None:
        return "unresolved"
    _write_intent(
        _request_path(session_id),
        session_id,
        observed_container=container_id,
        exec_id=exec_id,
    )
    status, _ = _api(conn, "POST", f"/exec/{exec_id}/start", {"Detach": True})
    return "pending" if status in (200, 404, 409) else "unresolved"


def _runtime_state(record: dict, *, issue_request: bool) -> str:
    """Reconcile a single runtime. The caller holds the stop request lock."""
    session_id = record["session_id"]
    endpoint = record.get("runtime_endpoint")
    if not isinstance(endpoint, dict) or record.get("runtime") not in {
        "docker",
        "colima",
    }:
        return "unresolved"
    path = _request_path(session_id)
    intent = _intent(session_id)
    filters = urlencode(
        {"all": 1, "filters": json.dumps({"label": [f"{LABEL}={session_id}"]})}
    )
    conn = _Connection(endpoint)
    try:
        status, matches = _api(conn, "GET", f"/containers/json?{filters}")
        if status != 200 or not isinstance(matches, list):
            return "unresolved"
        if not matches:
            if record.get("phase") == "finished" or intent.get("observed_container"):
                return "stopped"
            if record.get("launcher_state") == "verified":
                if issue_request and not intent:
                    _write_intent(path, session_id)
                return "pending"
            return "unresolved"
        if len(matches) != 1:
            return "unresolved"
        target = matches[0]
        if (
            not isinstance(target, dict)
            or not isinstance(target.get("Labels"), dict)
            or target["Labels"].get(LABEL) != session_id
            or not isinstance(target.get("Id"), str)
            or _CONTAINER_ID.fullmatch(target["Id"]) is None
            or (
                intent.get("observed_container")
                and intent["observed_container"] != target["Id"]
            )
        ):
            return "unresolved"
        if target.get("State") in {"exited", "dead"}:
            if issue_request:
                _write_intent(path, session_id, observed_container=target["Id"])
            return "stopped"
        if not issue_request:
            return "pending"
        if not intent.get("observed_container"):
            _write_intent(path, session_id, observed_container=target["Id"])
        if target.get("State") != "running":
            return "pending"
        return _signal_container(conn, target["Id"], session_id, intent)
    except (OSError, KeyError, ValueError, http.client.HTTPException):
        return "unresolved"
    finally:
        conn.close()


def _advance(session_id: str) -> str:
    try:
        path = _request_path(session_id)
        with host_locks.path_lock("session-stop", path, blocking=False):
            record = _control(session_id)
            if record.get("schema_version") != observability.SCHEMA_VERSION:
                return "unresolved"
            phase = record.get("phase")
            launcher = record.get("launcher_state")
            attempted = record.get("runtime_launch_attempted")
            if phase == "finished" and attempted is False:
                return "stopped"
            if launcher == "verified" and attempted is False:
                if phase == "preparing" and not requested(session_id):
                    _write_intent(path, session_id)
                return "pending"
            return _runtime_state(
                record,
                issue_request=phase not in {"finalizing", "finished"}
                or launcher == "gone",
            )
    except BlockingIOError:
        return "pending"
    except (OSError, RuntimeError, ValueError, SystemExit):
        return "unresolved"


def advance_requested(session_id: str) -> None:
    """Let a live launcher advance a request that arrived as it was starting."""
    _advance(session_id)


def stop(session_id: str) -> int:
    deadline = time.monotonic() + _WAIT_SECONDS
    while True:
        state = _advance(session_id)
        if state != "pending" or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    if state == "stopped":
        print(f"Session {session_id}: stopped")
        return 0
    if state == "pending":
        print(f"Session {session_id}: shutdown in progress")
        return PROGRESS
    print(f"Session {session_id}: termination unresolved", file=sys.stderr)
    return 1
