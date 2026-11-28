"""Drive the real launcher and Bash through controlled runtime boundaries."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase

from test_session_stop import _Engine

_LAUNCHER = """
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from project_sandbox import cli
from project_sandbox import container_cli

root = Path(os.environ["TEST_ROOT"])
mode = os.environ["TEST_MODE"]

def wait_for(name):
    deadline = time.monotonic() + 10
    while not (root / name).exists() and time.monotonic() < deadline:
        time.sleep(0.02)

def build(**kwargs):
    if mode in ("success", "preparation-stop"):
        (root / "building").touch()
        wait_for("allow-build")
    return 27 if mode == "build-failure" else 0

@contextmanager
def pin(*args, **kwargs):
    yield "sha256:fake"
    if mode == "success":
        (root / "cleaning").touch()
        wait_for("allow-cleanup")
    if mode == "cleanup-failure":
        raise OSError("sensitive cleanup text")

def run_argv(**kwargs):
    if mode == "launch-failure":
        return [str(root / "missing-runner")]
    if mode == "structured":
        event = '{"type":"session.start","data":{"sessionId":"fixture"}}'
        return ["bash", "-c", 'echo "$1"', "bash", event]
    if mode == "rate-limit":
        return ["bash", "-c", "echo 'HTTP 429'; exit 7"]
    if mode == "exit-124":
        return ["bash", "-c", "exit 124"]
    script = (
        'trap "exit 0" TERM; echo "$$" > "$TEST_ROOT/bash-pid"; echo native-marker; '
        'while [ ! -f "$TEST_ROOT/allow-exit" ]; do sleep 0.03; done; '
        'printf captured > change.txt'
    )
    if mode == "native-stop":
        script = (
            'trap "printf partial > change.txt; exit 0" TERM; '
            'echo "$$" > "$TEST_ROOT/bash-pid"; '
            'while [ ! -f "$TEST_ROOT/allow-exit" ]; do sleep 0.03; done'
        )
    if mode in ("cleanup-failure", "capture-failure", "summary-failure"):
        script = 'printf captured > change.txt'
    return ["bash", "-c", f'cd "{kwargs["project_abs"]}"; ' + script]

cli.container_cli.select_runtime = lambda *a, **k: container_cli.DOCKER
cli.container_cli.ensure_system_started = lambda **k: 0
cli.container_cli.image_exists = lambda *a, **k: False
cli.container_cli.image_identity = lambda *a, **k: "sha256:fake"
cli.container_cli.pinned_image = pin
cli.container_cli.build_image = build
cli.container_cli.build_run_argv = run_argv
cli.container_cli.build_stop_argv = lambda *a, **k: ["sleep", "0.2"]
if mode == "native-stop":
    cli.session_stop.bind_command = lambda runtime, cmd, endpoint: cmd
else:
    cli.session_stop.launch_endpoint = lambda *a, **k: None

if mode == "capture-failure":
    real_git = cli.worktree_mod._git
    def git(repo, args, **kwargs):
        if args[0] == "commit":
            raise subprocess.CalledProcessError(1, "git commit")
        return real_git(repo, args, **kwargs)
    cli.worktree_mod._git = git

if mode == "summary-failure":
    replace = os.replace
    def fail_summary(source, destination, **kwargs):
        if destination == "summary.json":
            raise OSError("sensitive summary error")
        return replace(source, destination, **kwargs)
    cli.generated_files.os.replace = fail_summary

raise SystemExit(cli.main(sys.argv[1:]))
"""


class SessionLifecycleTests(TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.summary = self.root / "summary.json"
        self.env = {
            **os.environ,
            "XDG_STATE_HOME": str(self.root / "state"),
            "TEST_ROOT": str(self.root),
        }
        self.registry = self.root / "state" / "project-sandbox" / "sessions"

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.project), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def _init_git(self) -> None:
        self._git("init", "-q")
        self._git("config", "user.name", "Test Author")
        self._git("config", "user.email", "test@example.com")
        self._git("commit", "--allow-empty", "-m", "initial")

    def _launch(self, mode: str, *arguments: str) -> subprocess.Popen:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                _LAUNCHER,
                "--agent",
                "bash",
                "--prompt-text",
                "hidden test prompt",
                "--caller-id",
                "job-⓵",
                "--json-summary",
                str(self.summary),
                "--no-forward-credentials",
                *arguments,
                str(self.project),
                "python:3.12-slim",
            ],
            env={**self.env, "TEST_MODE": mode},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._reap, proc)
        return proc

    def _reap(self, proc: subprocess.Popen) -> None:
        for name in ("allow-build", "allow-exit", "allow-cleanup"):
            (self.root / name).touch()
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()

    def _until(self, check):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            found = check()
            if found:
                return found
            time.sleep(0.02)
        self.fail("timed out waiting for launcher state")

    def _record(self, phase: str):
        records = list(self.registry.glob("*.json"))
        if records:
            [path] = records
            record = json.loads(path.read_text())
            if record["phase"] == phase:
                return record
        return None

    def _read(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "project_sandbox", "sessions", *arguments],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=8,
        )

    def _exit(self, proc: subprocess.Popen, expected: int) -> str:
        out, err = proc.communicate(timeout=12)
        self.assertEqual(proc.returncode, expected, out + err)
        return err

    def test_live_artifact_capture_and_terminal_publication_order(self) -> None:
        self._init_git()
        proc = self._launch("success", "--branch", "task")
        self._until(lambda: (self.root / "building").exists())
        preparing = self._until(lambda: self._record("preparing"))
        session_id = preparing["session_id"]
        self.assertIsNone(preparing["exit_code"])
        log = Path(preparing["artifacts"]["agent_log"])
        self.assertFalse(log.exists())
        self.assertFalse(self.summary.exists())
        self.assertEqual(preparing["bookmark"], "task")
        (self.root / "allow-build").touch()

        executing = self._until(lambda: self._record("executing"))
        self.assertEqual(executing["session_id"], session_id)
        self._until(lambda: log.exists() and "native-marker\n" in log.read_text())
        show = self._read("show", session_id, "--json")
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertEqual(json.loads(show.stdout)["launcher_state"], "verified")
        self.assertIsNone(proc.poll())
        (self.root / "allow-exit").touch()

        self._until(lambda: (self.root / "cleaning").exists())
        finalizing = self._until(lambda: self._record("finalizing"))
        self.assertEqual(finalizing["exit_code"], 0)
        self.assertFalse(self.summary.exists())
        self.assertFalse(Path(finalizing["workspace_path"]).exists())
        (self.root / "allow-cleanup").touch()
        self._exit(proc, 0)
        finished = self._until(lambda: self._record("finished"))
        self.assertEqual(finished["summary_publication"], "published")
        result = json.loads(self.summary.read_text())
        self.assertEqual(result["session_id"], session_id)
        self.assertEqual(result["caller_id"], "job-⓵")
        self.assertEqual(result["schema_version"], 2)
        self.assertEqual(result["agent_exit_code"], 0)
        self.assertEqual(
            result["capture"]["git_commit_id"], self._git("rev-parse", "task")
        )
        self.assertEqual(finished["capture"], result["capture"])
        self.assertNotIn("hidden test prompt", json.dumps(finished))
        (self.registry / f"{session_id}.json").unlink()
        self.assertTrue(log.exists())
        self.assertTrue(self.summary.exists())

    def test_build_and_launch_failures_publish_a_summary(self) -> None:
        for mode, exit_code, stage in (
            ("build-failure", 27, "preparation"),
            ("launch-failure", 1, "launch"),
        ):
            with self.subTest(mode=mode):
                self._exit(self._launch(mode), exit_code)
                finished = self._until(lambda: self._record("finished"))
                result = json.loads(self.summary.read_text())
                self.assertEqual(finished["failure_stage"], stage)
                self.assertEqual(result["failure_stage"], stage)
                self.assertIsNone(result["agent_exit_code"])
                self.assertIsNone(result["started_at"])
                next(self.registry.glob("*.json")).unlink()

    def test_agent_exit_124_and_native_timeout_are_distinct(self) -> None:
        self._exit(self._launch("exit-124"), 124)
        ordinary = self._until(lambda: self._record("finished"))
        self.assertEqual(ordinary["outcome"], "failure")
        self.assertEqual(ordinary["agent_exit_code"], 124)
        next(self.registry.glob("*.json")).unlink()
        proc = self._launch("timeout", "--timeout", "1")
        self._until(lambda: self._record("stopping"))
        self._exit(proc, 124)
        timed = self._until(lambda: self._record("finished"))
        self.assertEqual(timed["outcome"], "timeout")
        self.assertIsNone(timed["agent_exit_code"])
        self.assertEqual(timed["exit_code"], 124)

    def test_sigterm_and_abrupt_death_have_different_evidence(self) -> None:
        proc = self._launch("interrupt")
        self._until(lambda: (self.root / "bash-pid").exists())
        proc.terminate()
        self._until(lambda: self._record("stopping"))
        self._exit(proc, 143)
        finished = self._until(lambda: self._record("finished"))
        self.assertEqual(finished["outcome"], "interrupted")
        self.assertEqual(finished["launcher_exit_code"], 143)
        next(self.registry.glob("*.json")).unlink()

        pidfile = self.root / "bash-pid"
        pidfile.unlink()
        proc = self._launch("abrupt")
        self._until(pidfile.exists)
        child = int(pidfile.read_text().strip())
        try:
            executing = self._until(lambda: self._record("executing"))
            proc.kill()
            proc.wait(timeout=5)
            report = self._read("show", executing["session_id"], "--json")
            self.assertEqual(report.returncode, 0, report.stderr)
            record = json.loads(report.stdout)
            self.assertEqual(record["status"], "orphaned")
            self.assertEqual(record["phase"], "executing")
            self.assertIsNone(record["ended_at"])
            self.assertEqual(self._record("executing")["status"], "running")
        finally:
            os.killpg(child, signal.SIGKILL)

    def test_failed_capture_and_cleanup_preserve_effective_exit(self) -> None:
        self._init_git()
        self._exit(self._launch("capture-failure", "--branch", "failed-capture"), 0)
        record = self._until(lambda: self._record("finished"))
        self.assertEqual(record["outcome"], "success")
        self.assertEqual(record["finalization_status"], "failed")
        self.assertEqual(record["capture"]["status"], "failed")
        self.assertIsNone(record["capture"]["git_commit_id"])
        self.assertTrue((Path(record["workspace_path"]) / "change.txt").exists())
        next(self.registry.glob("*.json")).unlink()

        err = self._exit(
            self._launch("cleanup-failure", "--branch", "failed-cleanup"), 0
        )
        record = self._until(lambda: self._record("finished"))
        self.assertEqual(record["finalization_status"], "failed")
        self.assertEqual(record["capture"]["status"], "captured")
        self.assertEqual(record["cleanup_errors"], ["remove pinned image"])
        self.assertNotIn("sensitive cleanup text", err)

    def test_stop_during_preparation_prevents_runtime_launch(self) -> None:
        proc = self._launch("preparation-stop")
        self._until(lambda: (self.root / "building").exists())
        record = self._until(lambda: self._record("preparing"))
        result = self._read("stop", record["session_id"])
        self.assertEqual(result.returncode, 3, result.stderr)
        (self.root / "allow-build").touch()
        self._exit(proc, 143)
        result = self._read("stop", record["session_id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "bash-pid").exists())

    def test_failed_summary_replacement_keeps_the_previous_result(self) -> None:
        previous = '{"session_id":"previous"}\n'
        self.summary.write_text(previous)
        error = self._exit(self._launch("summary-failure"), 0)
        record = self._until(lambda: self._record("finished"))
        self.assertIn("summary.json", error)
        self.assertNotIn("sensitive summary error", error)
        self.assertEqual(self.summary.read_text(), previous)
        self.assertEqual(record["summary_publication"], "failed")
        self.assertEqual(record["outcome"], "success")

    def test_concurrent_sessions_keep_distinct_ids_and_workspaces(self) -> None:
        self._init_git()
        first = self._launch("success", "--branch", "first")
        self._until(lambda: (self.root / "building").exists())
        second_summary = self.root / "second.json"
        second = self._launch(
            "success",
            "--branch",
            "second",
            "--json-summary",
            str(second_summary),
        )
        self._until(lambda: len(list(self.registry.glob("*.json"))) == 2)
        for name in ("allow-build", "allow-exit", "allow-cleanup"):
            (self.root / name).touch()
        self._exit(first, 0)
        self._exit(second, 0)

        a, b = [json.loads(path.read_text()) for path in (self.summary, second_summary)]
        self.assertNotEqual(a["session_id"], b["session_id"])
        self.assertNotEqual(a["workspace_path"], b["workspace_path"])
        self.assertEqual(a["project_path"], b["project_path"])
        self.assertEqual(a["caller_id"], b["caller_id"])
        self.assertEqual((a["bookmark"], b["bookmark"]), ("first", "second"))

    def test_dry_run_creates_neither_record_nor_summary(self) -> None:
        self._exit(self._launch("dry-run", "--dry-run"), 0)
        self.assertFalse(self.registry.exists())
        self.assertFalse(self.summary.exists())
        self.assertEqual(list(self.project.iterdir()), [])

    def test_structured_explicit_log_and_transcript_survive_registry_removal(
        self,
    ) -> None:
        log = self.root / "raw.md"
        proc = self._launch("structured", "--agent", "copilot", "--log", str(log))
        self._exit(proc, 0)
        record = self._until(lambda: self._record("finished"))
        artifacts = record["artifacts"]
        self.assertEqual(artifacts["agent_log"], str(log))
        self.assertEqual(artifacts["summary"], str(self.summary))
        sidecar = self.root / "raw.transcript.md"
        self.assertEqual(artifacts["transcript"], str(sidecar))
        next(self.registry.glob("*.json")).unlink()
        self.assertEqual(json.loads(log.read_text())["type"], "session.start")
        self.assertIn("fixture", sidecar.read_text())
        self.assertTrue(self.summary.exists())

    def test_interactive_stdout_summary_has_no_artifact_file(self) -> None:
        proc = self._launch(
            "cleanup-failure", "--prompt-text", "", "--json-summary", "-"
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, out + err)
        result = json.loads(
            next(line for line in out.splitlines() if line.startswith("{"))
        )
        record = self._until(lambda: self._record("finished"))
        self.assertEqual(result["session_id"], record["session_id"])
        self.assertEqual(
            record["artifacts"],
            {
                "agent_log": None,
                "transcript": None,
                "summary": None,
                "summary_destination": "stdout",
            },
        )
        self.assertFalse(self.summary.exists())

    def test_verified_runtime_stop_captures_and_retains_partial_work(self) -> None:
        self._init_git()
        socket_path = self.root / "docker.sock"
        engine = _Engine(socket_path)
        thread = threading.Thread(
            target=engine.serve_forever, kwargs={"poll_interval": 0.02}
        )
        thread.start()
        self.addCleanup(engine.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(engine.shutdown)
        self.env.update(DOCKER_HOST=f"unix://{socket_path}", DOCKER_CONTEXT="")
        proc = self._launch("native-stop", "--branch", "partial")
        pidfile = self.root / "bash-pid"
        self._until(lambda: pidfile.exists() and pidfile.read_text().strip())
        executing = self._until(lambda: self._record("executing"))
        engine.label = executing["session_id"]
        child = int(pidfile.read_text())
        engine.on_signal = lambda: os.kill(child, signal.SIGTERM)
        result = self._read("stop", executing["session_id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self._exit(proc, 143)
        finished = self._until(lambda: self._record("finished"))
        self.assertEqual(finished["outcome"], "interrupted")
        self.assertEqual(
            finished["capture"]["git_commit_id"], self._git("rev-parse", "partial")
        )
        self.assertEqual(
            (Path(finished["workspace_path"]) / "change.txt").read_text(), "partial"
        )
        self.assertEqual(len(engine.signals), 1)

    def test_rate_limit_keeps_raw_agent_exit(self) -> None:
        self._exit(self._launch("rate-limit"), 75)
        record = self._until(lambda: self._record("finished"))
        self.assertEqual(record["status"], "rate_limited")
        self.assertEqual(record["outcome"], "rate_limited")
        self.assertEqual(record["agent_exit_code"], 7)
