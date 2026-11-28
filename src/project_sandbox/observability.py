"""Persistent, machine-readable records for direct sandbox sessions."""

import json
import os
import re
import sys
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import generated_files, process_identity, transcript

RATE_LIMIT_EXIT_CODE = 75  # EX_TEMPFAIL: callers should retry after a backoff.
TIMEOUT_EXIT_CODE = 124  # Matches session.run()'s timeout exit code.
# How much of the end of a session log is searched for rate-limit markers.
_RATE_LIMIT_TAIL_BYTES = 32_768


def new_session_id() -> str:
    """Return a sortable session id without exposing project or branch names."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:12]}"


def container_name(session_id: str) -> str:
    """Map a reported session id to the exact runtime container name."""
    return f"project-sandbox-{session_id.lower()}"


def state_dir() -> Path:
    # Per the XDG base directory spec, a relative (or empty) XDG_STATE_HOME is
    # invalid and must be ignored — honouring it would scatter session records
    # into whatever directory the CLI happened to be started from.
    configured = os.environ.get("XDG_STATE_HOME", "")
    base = (
        Path(configured)
        if configured.startswith("/")
        else Path.home() / ".local" / "state"
    )
    return base / "project-sandbox" / "sessions"


SCHEMA_VERSION = 2
_SESSION_KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}")


@dataclass(frozen=True)
class CaptureResult:
    status: str = "not_applicable"
    git_commit_id: str | None = None
    jj_commit_id: str | None = None
    jj_change_id: str | None = None
    cleanup_error: str | None = None


def caller_id(value: str) -> str:
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        size = 0
    if not 1 <= size <= 256 or any(unicodedata.category(c) == "Cc" for c in value):
        raise ValueError("expected 1–256 UTF-8 bytes without control characters")
    return value


def artifact_paths(
    log: Path | None, markdown: Path | None, summary: str | None
) -> dict:
    return {
        "agent_log": str(log) if log is not None else None,
        "transcript": str(markdown) if markdown is not None else None,
        "summary": summary if summary != "-" else None,
        "summary_destination": ("stdout" if summary == "-" else "file")
        if summary
        else None,
    }


class SessionRecord:
    """The launcher owns the snapshot throughout the invocation."""

    def __init__(
        self,
        *,
        session_id: str,
        project: Path,
        agent: str,
        bookmark: str | None,
        caller: str | None,
        artifacts: dict,
        agent_proxy_session_header: bool = False,
    ):
        pid = os.getpid()
        now = timestamp()
        self.data: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "caller_id": caller,
            "project_path": str(project),
            "workspace_path": str(project) if bookmark is None else None,
            "bookmark": bookmark,
            "agent": agent,
            "runtime": None,
            "runtime_context": None,
            "runtime_endpoint": None,
            "container_name": None,
            "status": "running",
            "phase": "preparing",
            "outcome": None,
            "failure_stage": None,
            "pid": pid,
            "process_identity": process_identity.probe(pid)[0],
            "started_at": now,
            "updated_at": now,
            "ended_at": None,
            "exit_code": None,
            "agent_exit_code": None,
            "launcher_exit_code": None,
            "rate_limited": False,
            "artifacts": artifacts,
            "capture": capture_payload(
                CaptureResult("unknown" if bookmark else "not_applicable")
            ),
            "finalization_status": None,
            "cleanup_errors": [],
            "summary_publication": None,
            "runtime_launch_attempted": False,
        }
        if agent_proxy_session_header:
            self.data["agent_proxy_session_header"] = True
        self.path = None
        try:
            self.path = state_dir() / f"{session_id}.json"
        except (OSError, RuntimeError):
            warn_write(
                "publish session record", f"{session_id} in the session registry"
            )
        self.update()

    def update(self, **fields: Any) -> None:
        self.data.update(fields, updated_at=timestamp())
        if self.path is not None:
            try:
                _write(self.path, self.data)
            except (OSError, RuntimeError, ValueError):
                warn_write("publish session record", self.path)


def capture_payload(result: CaptureResult) -> dict:
    return {
        "status": result.status,
        "git_commit_id": result.git_commit_id,
        "jj_commit_id": result.jj_commit_id,
        "jj_change_id": result.jj_change_id,
    }


def warn_write(operation: str, destination: Path | str) -> None:
    print(f"[W] Could not {operation} at {str(destination)!r}", file=sys.stderr)


class RecordError(ValueError):
    """A registry snapshot was absent, unsafe, unreadable or malformed."""


def valid_session_id(session_id: str) -> bool:
    return _SESSION_KEY.fullmatch(session_id) is not None


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _read_record(path: Path, session_id: str) -> dict[str, Any]:
    try:
        record = json.loads(
            generated_files.read_text(path, single_link=True),
            parse_constant=_invalid_constant,
        )
    except FileNotFoundError as exc:
        raise RecordError(f"Session {session_id} was not found") from exc
    except OSError as exc:
        raise RecordError(f"Could not read session {session_id}") from exc
    except (ValueError, RecursionError) as exc:
        raise RecordError(f"Invalid record for session {session_id}") from exc
    if not isinstance(record, dict) or record.get("session_id") != session_id:
        raise RecordError(f"Invalid record for session {session_id}")
    launcher = process_identity.state(record.get("pid"), record.get("process_identity"))
    record["launcher_state"] = launcher
    if record.get("status") == "running" and launcher == "gone":
        record["status"] = "orphaned"
    return record


def read_record(session_id: str) -> dict[str, Any]:
    if not valid_session_id(session_id):
        raise RecordError("Invalid session ID")
    try:
        path = state_dir() / f"{session_id}.json"
    except (OSError, RuntimeError) as exc:
        raise RecordError("Could not open the session registry") from exc
    return _read_record(path, session_id)


def list_records() -> list[dict[str, Any]]:
    records = []
    try:
        directory = state_dir()
        with generated_files.directory(directory) as fd:
            names = sorted(os.listdir(fd))
    except (OSError, RuntimeError):
        return records
    for name in names:
        session_id = name.removesuffix(".json")
        if name == session_id or not valid_session_id(session_id):
            continue
        try:
            records.append(_read_record(directory / name, session_id))
        except RecordError:
            continue
    return records


def print_record(record: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(record, separators=(",", ":"), sort_keys=True))
    else:
        print("SESSION ID\tSTATUS\tCONTAINER\tWORKSPACE")
        _print_row(record)


def print_sessions(*, as_json: bool) -> None:
    records = list_records()
    if as_json:
        print(json.dumps(records, separators=(",", ":"), sort_keys=True))
    elif not records:
        print("No recorded sessions.")
    else:
        print("SESSION ID\tSTATUS\tCONTAINER\tWORKSPACE")
        for record in records:
            _print_row(record)


def _print_row(item: dict) -> None:
    print(
        f"{item['session_id']}\t{item.get('status', '-')}\t"
        f"{item.get('container_name') or '-'}\t{item.get('workspace_path') or '-'}"
    )


def is_rate_limited_failure(exit_code: int, log_path: Path | None) -> bool:
    """Classify a finished session as a rate-limit failure.

    Timeouts keep their 124 exit code even when the log mentions a 429: agents
    routinely recover from transient rate limits, and an orchestrator must not
    be told to retry-without-counting a run that is simply too slow.
    """
    if exit_code in (0, TIMEOUT_EXIT_CODE) or log_path is None:
        return False
    return log_is_rate_limited(log_path)


def pi_json_stream_failed(path: Path | None) -> bool:
    """Detect a failed Pi run whose JSON event stream still exited 0.

    Pi only maps a failed request onto a non-zero exit code in its text output
    mode; under `--mode json` an errored or aborted turn is reported purely as
    the final assistant message's `stopReason` and the process still exits 0.
    Without this, an unsupervised Pi session that never reached the model would
    be recorded as a success.
    """
    if path is None:
        return False
    last_stop_reason: str | None = None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line.startswith("{") or '"message_end"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                message = event.get("message")
                if event.get("type") != "message_end" or not isinstance(message, dict):
                    continue
                if message.get("role") == "assistant":
                    stop_reason = message.get("stopReason")
                    last_stop_reason = (
                        stop_reason if isinstance(stop_reason, str) else None
                    )
    except OSError:
        return False
    return last_stop_reason in ("error", "aborted")


COPILOT_FAILED = "error"
COPILOT_RATE_LIMITED = "rate_limited"
_COPILOT_RATE_LIMIT_MARKERS = (
    "429",
    "rate limit",
    "rate_limit",
    "ratelimit",
    "too many requests",
)


def copilot_json_stream_failure(path: Path | None) -> str | None:
    """Classify a Copilot JSONL stream whose process still exited 0.

    Copilot's JSONL schema and failed-run exit codes are undocumented, so this
    is deliberately conservative: only when the final meaningful record (after
    skipping streaming/lifecycle markers) is an error record does it report
    ``"error"`` — or ``"rate_limited"`` when that record names a rate limit.
    A recovered error (followed by more output) or an ambiguous stream yields
    None, and the original exit code stands.
    """
    if path is None:
        return None
    last: dict | None = None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or not isinstance(
                    event.get("type"), str
                ):
                    continue
                if event["type"] in transcript.COPILOT_QUIET_KINDS:
                    continue
                last = event
    except OSError:
        return None
    if last is None or last["type"] not in transcript.COPILOT_ERROR_KINDS:
        return None
    payload = transcript.copilot_payload(last)
    text = " ".join(
        str(value)
        for value in (
            payload.get("errorType"),
            payload.get("statusCode"),
            transcript.copilot_error_message(last),
        )
        if value is not None
    ).lower()
    if any(marker in text for marker in _COPILOT_RATE_LIMIT_MARKERS):
        return COPILOT_RATE_LIMITED
    return COPILOT_FAILED


def log_is_rate_limited(path: Path) -> bool:
    """Recognize common provider/agent representations of HTTP 429 failures.

    Only the tail of the log is inspected. Agents retry through transient 429s,
    so a marker from the middle of a long run says nothing about why the
    session ended — and reporting exit 75 for a run that actually failed on,
    say, a test error tells an orchestrator to retry it without counting the
    attempt.
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - _RATE_LIMIT_TAIL_BYTES))
            text = handle.read().decode("utf-8", errors="replace").lower()
    except OSError:
        return False
    markers = (
        "status code: 429",
        'status_code":429',
        'status":429',
        "http 429",
        "too many requests",
        "rate_limit_error",
        "rate limit exceeded",
    )
    return any(marker in text for marker in markers)


def timestamp(value: datetime | None = None) -> str:
    return (value or datetime.now(UTC)).astimezone(UTC).isoformat()


def mark_legacy_orphaned(session_id: str) -> None:
    """Keep the e2e reaper's legacy marker without changing witnessed v2 fields."""
    try:
        record = read_record(session_id)
        if "schema_version" not in record and record.get("status") == "orphaned":
            record.pop("launcher_state", None)
            path = state_dir() / f"{session_id}.json"
            record.update(ended_at=timestamp(), exit_code=-1, rate_limited=False)
            _write(path, record)
    except (OSError, RuntimeError, ValueError):
        warn_write("mark legacy orphaned session", session_id)


def _write(path: Path, value: dict[str, Any]) -> None:
    with generated_files.directory(path.parent, create=True, mode=0o700):
        pass
    generated_files.write_text(
        path,
        json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n",
        mode=0o600,
    )
