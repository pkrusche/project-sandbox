"""Invocation state shared by the launcher, its cleanup and result publication."""

import json
import sys
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import config_watch, generated_files, observability, session_stop


class Terminated(SystemExit):
    """A signal handled by the launcher, with its traditional exit code."""

    def __init__(self, exit_code: int):
        super().__init__(exit_code)
        self.exit_code = exit_code


class Invocation:
    def __init__(self):
        self.record: observability.SessionRecord | None = None
        self.started_at: datetime | None = None
        self.failure_stage = "preparation"
        self.launch_failed = False
        self.outcome: str | None = None
        self.agent_exit_code: int | None = None
        self.exit_code: int | None = None
        self.capture = observability.CaptureResult()
        self.cleanup_errors: list[str] = []
        self.config_changes: list[config_watch.Change] = []
        self.legacy_change_id: Callable[[], str | None] | None = None
        self.summary: str | None = None
        self.stop_requested = False
        self._control_warned = False

    def update(self, **fields) -> None:
        if self.record is not None:
            self.record.update(**fields)
            if not fields or any(
                key in fields
                for key in (
                    "phase",
                    "runtime",
                    "runtime_launch_attempted",
                    "runtime_endpoint",
                )
            ):
                try:
                    session_stop.publish(self.record.data)
                except (OSError, ValueError, RuntimeError):
                    if not self._control_warned:
                        observability.warn_write(
                            "publish session stop state", self.record.data["session_id"]
                        )
                        self._control_warned = True

    def launching(self) -> None:
        self.failure_stage = "launch"
        self.check_stop()
        self.update(runtime_launch_attempted=True)
        # Cover a request delivered while the launch boundary was published.
        self.check_stop()

    def check_stop(self) -> None:
        if self.record is not None and session_stop.requested(
            self.record.data["session_id"]
        ):
            self.update(runtime_launch_attempted=False)
            self.stopping("interrupted")
            raise Terminated(143)

    def started(self) -> None:
        self.started_at = datetime.now(UTC)
        self.update(phase="executing")

    def poll_stop(self, *, advance: bool = True) -> bool:
        if (
            self.record is not None
            and self.outcome in (None, "interrupted")
            and session_stop.requested(self.record.data["session_id"])
        ):
            if not self.stop_requested:
                self.stop_requested = True
                self.stopping("interrupted")
            if advance:
                session_stop.advance_requested(self.record.data["session_id"])
        return self.stop_requested

    def stopping(self, outcome: str) -> None:
        self.outcome = outcome
        self.update(phase="stopping", outcome=outcome)

    def result(self, exit_code: int | None) -> None:
        self.exit_code = exit_code
        if self.outcome is None:
            self.outcome = (
                "success"
                if exit_code == 0
                else ("failure" if exit_code is not None else "unknown")
            )

    def failed(self, exc: BaseException) -> None:
        if isinstance(exc, (Terminated, KeyboardInterrupt)):
            if self.outcome != "interrupted":
                self.stopping("interrupted")
            self.result(exc.exit_code if isinstance(exc, Terminated) else 130)
        else:
            code = exc.code if isinstance(exc, SystemExit) else 1
            self.result(0 if code is None else code if isinstance(code, int) else 1)

    def result_fields(self) -> dict:
        status = {
            "rate_limited": "rate_limited",
            "interrupted": "interrupted",
        }.get(self.outcome, "completed")
        return {
            "status": status,
            "outcome": self.outcome,
            "failure_stage": (
                self.failure_stage
                if self.outcome == "failure"
                and (self.started_at is None or self.launch_failed)
                else None
            ),
            "exit_code": self.exit_code,
            "launcher_exit_code": None
            if self.exit_code is None
            else self.exit_code % 256,
            "agent_exit_code": self.agent_exit_code,
            "rate_limited": self.outcome == "rate_limited",
        }

    def finalizing(self) -> None:
        if self.record is not None and self.record.data["phase"] != "finalizing":
            fields = self.result_fields()
            fields.pop("status")
            self.update(phase="finalizing", **fields)

    def cleanup(self, operation: str, callback: Callable, *args, **kwargs):
        try:
            return callback(*args, **kwargs)
        except Exception:
            if self.record is None:
                raise
            self.cleanup_failed(operation)
            return None

    def cleanup_failed(self, operation: str) -> None:
        self.cleanup_errors.append(operation)
        print(f"[W] Session cleanup failed during {operation}", file=sys.stderr)

    @contextmanager
    def resource(self, operation: str, manager):
        value = manager.__enter__()
        try:
            yield value
        except BaseException as exc:
            self.cleanup(operation, manager.__exit__, type(exc), exc, exc.__traceback__)
            raise
        else:
            self.cleanup(operation, manager.__exit__, None, None, None)

    def finish(self) -> None:
        if self.record is None:
            return
        self.finalizing()
        if self.started_at is None:
            artifacts = self.record.data["artifacts"]
            if artifacts.get("transcript") is not None:
                self.update(artifacts={**artifacts, "transcript": None})
        finalization = {
            "capture": observability.capture_payload(self.capture),
            "finalization_status": (
                "failed"
                if self.cleanup_errors or self.capture.status == "failed"
                else "unknown"
                if self.capture.status == "unknown"
                else "completed"
            ),
            "cleanup_errors": self.cleanup_errors,
        }
        publication = "not_configured"
        if self.summary is not None:
            summary = {
                key: self.record.data[key]
                for key in (
                    "schema_version",
                    "session_id",
                    "caller_id",
                    "agent",
                    "bookmark",
                    "container_name",
                    "workspace_path",
                    "project_path",
                )
            }
            # This legacy field still represents the bookmark lookup.
            change_id = None
            if self.legacy_change_id is not None:
                try:
                    change_id = self.legacy_change_id()
                except (OSError, RuntimeError, ValueError):
                    observability.warn_write(
                        "resolve the summary bookmark", self.summary
                    )
            summary.update(
                started_at=observability.timestamp(self.started_at)
                if self.started_at
                else None,
                ended_at=observability.timestamp(),
                jj_change_id=change_id,
                config_changes=self.config_changes,
                **self.result_fields(),
                **finalization,
            )
            publication = write_summary(self.summary, summary)
        self.update(
            phase="finished",
            ended_at=observability.timestamp(),
            summary_publication=publication,
            **self.result_fields(),
            **finalization,
        )


def write_summary(destination: str, payload: dict) -> str:
    try:
        line = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        if destination == "-":
            print(line, flush=True)
        else:
            path = Path(destination)
            generated_files.ensure_dir(path.parent)
            generated_files.write_text(path, line + "\n", mode=0o600)
    except (OSError, RuntimeError, ValueError):
        observability.warn_write("write JSON session summary", destination)
        return "failed"
    return "published"
