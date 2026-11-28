import contextlib
import io
import json
import os
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from project_sandbox import observability


class ObservabilityTests(TestCase):
    def test_container_name_is_derived_from_session_id(self) -> None:
        self.assertEqual(
            observability.container_name("20260813T120000-AbC123"),
            "project-sandbox-20260813t120000-abc123",
        )

    def test_records_complete_session_as_json(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            writer = observability.SessionRecord(
                session_id="session-1",
                project=Path("/project"),
                agent="codex",
                bookmark=None,
                caller=None,
                artifacts={},
            )
            writer.update(
                exit_code=0,
                status="completed",
                phase="finished",
                container_name="project-sandbox-session-1",
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                observability.print_sessions(as_json=True)
            records = json.loads(out.getvalue())

        self.assertEqual(records[0]["status"], "completed")
        self.assertEqual(records[0]["exit_code"], 0)
        self.assertEqual(records[0]["container_name"], "project-sandbox-session-1")

    def test_dead_running_record_is_listed_as_orphaned(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            writer = observability.SessionRecord(
                session_id="lost",
                project=Path("/project"),
                agent="claude",
                bookmark=None,
                caller=None,
                artifacts={},
            )
            path = writer.path
            assert path is not None
            record = json.loads(path.read_text())
            record["pid"] = 999_999_999
            path.write_text(json.dumps(record))
            self.assertEqual(observability.list_records()[0]["status"], "orphaned")

    def test_rate_limit_detection_covers_structured_429(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session.log"
            log.write_text('{"error":{"status":429}}\n')
            self.assertTrue(observability.log_is_rate_limited(log))

    def test_unrelated_failure_is_not_rate_limited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session.log"
            log.write_text("authentication failed\n")
            self.assertFalse(observability.log_is_rate_limited(log))

    def test_timeout_keeps_its_exit_code_despite_429_in_log(self) -> None:
        # A transient, recovered-from 429 in the log must not reclassify a
        # timeout (or a success) as a rate-limit failure.
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session.log"
            log.write_text("HTTP 429 Too Many Requests; retrying\n")
            self.assertTrue(observability.is_rate_limited_failure(1, log))
            self.assertFalse(
                observability.is_rate_limited_failure(
                    observability.TIMEOUT_EXIT_CODE, log
                )
            )
            self.assertFalse(observability.is_rate_limited_failure(0, log))

    def test_failure_without_log_is_not_rate_limited(self) -> None:
        self.assertFalse(observability.is_rate_limited_failure(1, None))

    def test_pi_stream_outcomes(self) -> None:
        def message(reason, role="assistant"):
            return (
                json.dumps(
                    {
                        "type": "message_end",
                        "message": {
                            "role": role,
                            "stopReason": reason,
                        },
                    }
                )
                + "\n"
            )

        error = message("error")
        success = message("stop")
        cases = {
            "terminal error": ("firewall ready\n" + error, True),
            "aborted": (message("aborted"), True),
            "successful retry": (error + success, False),
            "explicit retry event": (
                error + '{"type":"auto_retry_start","attempt":1}\n' + success,
                False,
            ),
            "later failure": (success + error, True),
            "non-assistant event after error": (error + message("stop", "user"), True),
            "unrelated log": ("plain output\nnot json\n", False),
            "malformed event": ('{"type":"message_end", broken\n', False),
            "empty log": ("", False),
            "missing file": (None, False),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, (content, expected) in cases.items():
                with self.subTest(name=name):
                    log = Path(tmp) / "pi.log"
                    log.unlink(missing_ok=True)
                    if content is not None:
                        log.write_text(content, encoding="utf-8")
                    self.assertEqual(observability.pi_json_stream_failed(log), expected)
        self.assertFalse(observability.pi_json_stream_failed(None))

    def test_copilot_stream_failure_is_conservative(self) -> None:
        def record(kind: str, **data) -> str:
            return json.dumps({"type": kind, "data": data}) + "\n"

        error = record("session.error", message="model not found")
        answer = record("assistant.message", content="done")
        cases = {
            "final error": (answer + error, "error"),
            "final error then lifecycle markers": (
                error + record("session.idle") + record("assistant.turn_end"),
                "error",
            ),
            "bare error kind": (record("error", message="boom"), "error"),
            "rate limit by type": (
                record("session.error", errorType="rate_limit", message="x"),
                "rate_limited",
            ),
            "rate limit by status": (
                record("session.error", statusCode=429, message="x"),
                "rate_limited",
            ),
            "rate limit by message": (
                record("session.error", message="Too Many Requests"),
                "rate_limited",
            ),
            "recovered error": (error + answer, None),
            "unknown final record": (error + record("mystery.kind"), None),
            "plain output": ("firewall ready\nnot json\n", None),
            "malformed": ('{"type":"session.error", broken\n', None),
            "empty": ("", None),
            "missing file": (None, None),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, (content, expected) in cases.items():
                with self.subTest(name=name):
                    log = Path(tmp) / "copilot.log"
                    log.unlink(missing_ok=True)
                    if content is not None:
                        log.write_text(content, encoding="utf-8")
                    self.assertEqual(
                        observability.copilot_json_stream_failure(log), expected
                    )
        self.assertIsNone(observability.copilot_json_stream_failure(None))

    def test_recovered_early_429_does_not_reclassify_a_later_failure(self) -> None:
        # Only the end of the log decides: a 429 the agent retried through and
        # recovered from must not turn an unrelated failure into exit 75, which
        # tells an orchestrator to retry without counting the attempt.
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session.log"
            filler = "x" * (observability._RATE_LIMIT_TAIL_BYTES + 1024)
            log.write_text(f"HTTP 429 Too Many Requests; retrying\n{filler}\nfailed\n")
            self.assertFalse(observability.log_is_rate_limited(log))
            self.assertFalse(observability.is_rate_limited_failure(1, log))

    def test_terminal_429_in_a_long_log_is_still_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session.log"
            filler = "x" * (observability._RATE_LIMIT_TAIL_BYTES + 1024)
            log.write_text(f"{filler}\nrate_limit_error\n")
            self.assertTrue(observability.is_rate_limited_failure(1, log))

    def test_interrupted_session_is_not_left_running(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            writer = observability.SessionRecord(
                session_id="ctrl-c",
                project=Path("/project"),
                agent="claude",
                bookmark=None,
                caller=None,
                artifacts={},
            )
            writer.update(
                exit_code=1, status="interrupted", ended_at=observability.timestamp()
            )
            record = observability.list_records()[0]

        self.assertEqual(record["status"], "interrupted")
        self.assertIsNotNone(record["ended_at"])

    def test_unwritable_state_dir_degrades_to_no_record(self) -> None:
        # Recording is observability, not part of running the agent: it must
        # never turn a working session into a traceback.
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            # A file where the state directory should be: mkdir/write both fail.
            (Path(tmp) / "project-sandbox").write_text("", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stderr(out):
                writer = observability.SessionRecord(
                    session_id="doomed",
                    project=Path("/project"),
                    agent="codex",
                    bookmark=None,
                    caller=None,
                    artifacts={},
                )
                # The caller closes the record unconditionally; None is a no-op.
                writer.update(exit_code=0, status="completed", phase="finished")

            assert writer.path is not None
            self.assertFalse(writer.path.exists())
            self.assertIn("Could not publish session record", out.getvalue())
            self.assertIn("doomed.json", out.getvalue())

    def test_relative_state_home_is_ignored(self) -> None:
        # An invalid XDG_STATE_HOME must not scatter records into the CWD.
        with patch.dict(os.environ, {"XDG_STATE_HOME": "relative/state"}):
            self.assertTrue(observability.state_dir().is_absolute())
        with patch.dict(os.environ, {"XDG_STATE_HOME": ""}):
            self.assertTrue(observability.state_dir().is_absolute())


class SessionInspectionTests(TestCase):
    def test_lookup_uses_the_exact_record_without_listing_state(self) -> None:
        from project_sandbox import cli

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            directory = observability.state_dir()
            directory.mkdir(parents=True)
            record = directory / "legacy-1.json"
            payload = {
                "session_id": "legacy-1",
                "status": "running",
                "pid": os.getpid(),
                "extra": 9,
            }
            content = json.dumps(payload)
            record.write_text(content)
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                patch.object(
                    observability,
                    "list_records",
                    side_effect=AssertionError("unexpected scan"),
                ),
            ):
                self.assertEqual(
                    cli.main(["sessions", "show", "legacy-1", "--json"]), 0
                )
            self.assertEqual(
                json.loads(out.getvalue()), {**payload, "launcher_state": "unknown"}
            )
            self.assertEqual(record.read_text(), content)

    def test_show_failure_has_clean_output_and_rejects_unsafe_targets(self) -> None:
        from project_sandbox import cli

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            directory = observability.state_dir()
            directory.mkdir(parents=True)
            (directory / "corrupt.json").write_text(
                '{"session_id": "corrupt", "bad": NaN}'
            )
            (directory / "wrong-id.json").write_text('{"session_id": "other"}')
            (directory / "symlink.json").symlink_to(Path(tmp) / "elsewhere.json")
            os.mkfifo(directory / "pipe.json")
            outside = Path(tmp) / "outside.json"
            outside.write_text('{"session_id": "hardlink"}')
            (directory / "hardlink.json").hardlink_to(outside)
            for key, diagnostic in (
                ("unknown", "was not found"),
                ("corrupt", "Invalid record"),
                ("wrong-id", "Invalid record"),
                ("symlink", "Could not read"),
                ("pipe", "Invalid record"),
                ("hardlink", "Invalid record"),
            ):
                with self.subTest(key=key):
                    stdout, stderr = io.StringIO(), io.StringIO()
                    with (
                        contextlib.redirect_stdout(stdout),
                        contextlib.redirect_stderr(stderr),
                    ):
                        self.assertEqual(
                            cli.main(["sessions", "show", key, "--json"]), 1
                        )
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn(diagnostic, stderr.getvalue())
            with (
                contextlib.redirect_stdout(io.StringIO()) as out,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(["sessions", "show", "../elsewhere", "--json"])
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(out.getvalue(), "")

    def test_caller_id_enforces_utf8_size_and_control_character_limits(self) -> None:
        self.assertEqual(observability.caller_id("é" * 128), "é" * 128)
        self.assertEqual(observability.caller_id(" with spaces "), " with spaces ")
        for value in ("", "é" * 129, "a\x1b", "a\u0085", "\udcff"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                observability.caller_id(value)

    def test_identity_evidence_distinguishes_reuse_and_unavailable_probes(self) -> None:
        from project_sandbox import process_identity

        original = {"boot_id": "boot", "start_token": "start"}
        for boot, start, gone, state in (
            ("boot", "start", False, "verified"),
            ("boot", "other", False, "gone"),
            ("reboot", "start", False, "gone"),
            ("boot", None, False, "unknown"),
            (None, "start", False, "unknown"),
            (None, None, True, "gone"),
        ):
            with self.subTest(boot=boot, start=start, gone=gone):
                with patch.object(
                    process_identity,
                    "probe",
                    return_value=(
                        {"boot_id": boot, "start_token": start},
                        gone,
                    ),
                ):
                    self.assertEqual(process_identity.state(200, original), state)
