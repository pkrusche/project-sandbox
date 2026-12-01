#!/usr/bin/env python3
"""Exercise session lifecycle and graceful stop against a live container runtime.

Deterministic ``--agent bash`` sessions (no LLM calls, no credentials, no
firewall) in throwaway Git repositories under ``.project-sandbox/e2e``, with
an isolated ``XDG_STATE_HOME`` so the registry and stop control state hold only
this run's sessions. Parts:

timeout  ``--timeout`` ends a sleeping session: exit 124, outcome ``timeout``,
         status ``completed``, finalization completed, container gone.
sigterm  SIGTERM to the launcher of a ``--branch`` session: exit 143, outcome
         and status ``interrupted``, and the work written before the signal is
         captured on the branch (``capture.git_commit_id`` holds it).
stop     ``sessions stop`` on a running session. Where the record has a local
         Docker socket (Docker, Colima) it must confirm termination (exit 0,
         repeating while it reports 3) and the launcher exits 143. Elsewhere
         (Apple ``container``, Podman) it must report termination unresolved
         (exit 1) and leave the session running.
killed   SIGKILL the launcher: ``sessions show`` reports ``orphaned`` with
         ``launcher_state`` ``gone``. ``sessions stop`` then stops the
         container where a Docker socket is recorded, and reports unresolved
         elsewhere (the suite removes the container itself).

Results, including which runtimes confirmed termination, go to
``results.json`` in the work directory.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from project_sandbox import observability

STOP_CONFIRMED = 0
STOP_PROGRESS = 3
STOP_UNRESOLVED = 1
# The agent writes this once it runs; the launcher has published "executing"
# by then.
READY = "session-ready"
HOLD = f"echo work > work.txt; touch {READY}; sleep 600"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def git(project: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Sessions E2E",
            "-c",
            "user.email=sessions-e2e@example.invalid",
            "-C",
            str(project),
            *args,
        ],
        text=True,
    )


class Suite:
    def __init__(self, args: argparse.Namespace, workdir: Path) -> None:
        self.args = args
        self.workdir = workdir
        self.image = f"project-sandbox-sessions:{uuid4().hex[:12]}"
        self.built = False
        self.results: dict[str, object] = {"runtime": args.runtime}

    # -- runtime -------------------------------------------------------------

    def runtime_argv(self) -> list[str]:
        if self.args.runtime == "apple-container":
            return ["container"]
        if self.args.runtime == "colima":
            return ["docker", "--context", f"colima-{self.args.colima_profile}"]
        return [self.args.runtime]

    def container_running(self, name: str) -> bool:
        """Whether a container of that name exists and is running."""
        if self.args.runtime == "apple-container":
            proc = subprocess.run(
                ["container", "inspect", name],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                return False
            try:
                info = json.loads(proc.stdout)
            except ValueError:
                return False
            entries = info if isinstance(info, list) else [info]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                # container 1.7 nests the state: {"status": {"state": "running"}}.
                status = entry.get("status")
                state = status.get("state") if isinstance(status, dict) else status
                if state == "running":
                    return True
            return False
        proc = subprocess.run(
            [*self.runtime_argv(), "inspect", "--format", "{{.State.Running}}", name],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def remove_container(self, name: str) -> None:
        if self.args.runtime == "apple-container":
            argv = ["container", "delete", "--force", name]
        else:
            argv = [*self.runtime_argv(), "rm", "-f", name]
        subprocess.run(argv, capture_output=True, check=False)

    # -- sessions ------------------------------------------------------------

    def new_project(self, name: str) -> Path:
        project = self.workdir / name
        project.mkdir()
        (project / "README.md").write_text("sessions fixture\n")
        (project / ".gitignore").write_text(".project-sandbox/\n")
        git(project, "init", "-q")
        git(project, "add", ".")
        git(project, "commit", "-q", "-m", "fixture")
        return project

    def launcher_argv(self, project: Path, prompt: str, *extra: str) -> list[str]:
        argv = [
            sys.executable,
            "-m",
            "project_sandbox",
            "--runtime",
            self.args.runtime,
            "--image-tag",
            self.image,
            "--agent",
            "bash",
            "--prompt-text",
            prompt,
            "--no-forward-credentials",
            "--no-token-refresh",
            "--no-firewall",
            *extra,
        ]
        if self.args.runtime == "colima":
            argv += ["--colima-profile", self.args.colima_profile]
        if self.built:
            argv.append("--no-build")
        return argv + [str(project), self.args.base_image]

    def sessions(self, *command: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "project_sandbox", "sessions", *command],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def show(self, session_id: str) -> dict:
        proc = self.sessions("show", session_id, "--json")
        require(proc.returncode == 0, f"sessions show failed: {proc.stderr.strip()}")
        return json.loads(proc.stdout)

    @staticmethod
    def record_for(pid: int) -> dict | None:
        for record in observability.list_records():
            if record.get("pid") == pid:
                return record
        return None

    def warmup(self) -> None:
        project = self.new_project("warmup")
        log = self.workdir / "warmup.log"
        print(f"Building the image: {log}", flush=True)
        with log.open("w") as stream:
            proc = subprocess.run(
                self.launcher_argv(project, "true"),
                cwd=ROOT,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=False,
            )
        require(proc.returncode == 0, f"warmup exited {proc.returncode}; log: {log}")
        self.built = True

    def start(self, name: str, *extra: str) -> tuple[subprocess.Popen, dict, Path]:
        """Launch a holding session; return it once its agent is running."""
        project = self.new_project(name)
        log = self.workdir / f"{name}.log"
        print(f"Running {name}: {log}", flush=True)
        with log.open("w") as stream:
            proc = subprocess.Popen(
                self.launcher_argv(project, HOLD, *extra),
                cwd=ROOT,
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + self.args.timeout
        while True:
            if proc.poll() is not None:
                tail = log.read_text(errors="replace")[-2000:]
                raise RuntimeError(f"{name}: session ended early\n{tail}")
            require(time.monotonic() < deadline, f"{name}: session never got ready")
            record = self.record_for(proc.pid)
            workspace = (record or {}).get("workspace_path")
            if (
                record
                and record.get("phase") == "executing"
                and workspace
                and (Path(workspace) / READY).exists()
            ):
                return proc, record, project
            time.sleep(1)

    def wait(self, proc: subprocess.Popen, name: str) -> int:
        try:
            return proc.wait(timeout=self.args.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError(f"{name}: launcher did not exit") from None

    def check_finished(
        self, name: str, record: dict, *, exit_code: int, outcome: str, status: str
    ) -> None:
        require(
            record.get("phase") == "finished", f"{name}: phase {record.get('phase')}"
        )
        require(
            record.get("outcome") == outcome, f"{name}: outcome {record.get('outcome')}"
        )
        require(
            record.get("status") == status, f"{name}: status {record.get('status')}"
        )
        require(
            record.get("exit_code") == exit_code,
            f"{name}: exit_code {record.get('exit_code')}",
        )
        require(
            record.get("finalization_status") == "completed",
            f"{name}: finalization {record.get('finalization_status')} "
            f"{record.get('cleanup_errors')}",
        )
        container = record.get("container_name")
        require(isinstance(container, str), f"{name}: no container name recorded")
        assert isinstance(container, str)
        require(
            not self.container_running(container),
            f"{name}: container {container} still running",
        )

    def stop_until_settled(self, session_id: str) -> int:
        """Repeat ``sessions stop`` while it reports shutdown in progress."""
        deadline = time.monotonic() + 120
        while True:
            code = self.sessions("stop", session_id).returncode
            if code != STOP_PROGRESS or time.monotonic() >= deadline:
                return code
            time.sleep(2)

    # -- parts ---------------------------------------------------------------

    def part_timeout(self) -> None:
        project = self.new_project("timeout")
        log = self.workdir / "timeout.log"
        print(f"Running timeout: {log}", flush=True)
        with log.open("w") as stream:
            proc = subprocess.Popen(
                self.launcher_argv(project, "sleep 600", "--timeout", "20"),
                cwd=ROOT,
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        code = self.wait(proc, "timeout")
        require(code == 124, f"timeout: launcher exited {code}, expected 124")
        record = self.record_for(proc.pid)
        require(record is not None, "timeout: no session record")
        assert record is not None
        record = self.show(record["session_id"])
        self.check_finished(
            "timeout", record, exit_code=124, outcome="timeout", status="completed"
        )
        self.results["timeout"] = "pass"
        print("timeout: exit 124, outcome timeout, container gone")

    def part_sigterm(self) -> None:
        branch = "e2e-sigterm"
        proc, record, project = self.start("sigterm", "--branch", branch)
        proc.send_signal(signal.SIGTERM)
        code = self.wait(proc, "sigterm")
        require(code == 143, f"sigterm: launcher exited {code}, expected 143")
        record = self.show(record["session_id"])
        self.check_finished(
            "sigterm",
            record,
            exit_code=143,
            outcome="interrupted",
            status="interrupted",
        )
        capture = record.get("capture") or {}
        commit = capture.get("git_commit_id")
        require(
            capture.get("status") == "captured" and bool(commit),
            f"sigterm: capture {capture}",
        )
        assert commit is not None
        require(
            git(project, "rev-parse", branch).strip() == commit,
            f"sigterm: {branch} is not at the captured commit {commit}",
        )
        require(
            git(project, "show", f"{commit}:work.txt") == "work\n",
            "sigterm: work written before the signal is not in the capture",
        )
        self.results["sigterm"] = "pass"
        print(f"sigterm: exit 143, interrupted, work captured at {commit[:12]}")

    def confirms(self, record: dict) -> bool:
        """Whether stop can confirm termination: a recorded Docker socket."""
        confirms = bool(record.get("runtime_endpoint")) and record.get("runtime") in (
            "docker",
            "colima",
        )
        if self.args.runtime in ("docker", "colima"):
            require(
                confirms,
                f"{self.args.runtime}: no local Docker socket recorded "
                f"(runtime_endpoint={record.get('runtime_endpoint')})",
            )
        return confirms

    def part_stop(self) -> None:
        proc, record, _project = self.start("stop")
        session_id = record["session_id"]
        container = record["container_name"]
        try:
            confirms = self.confirms(self.show(session_id))
            code = self.stop_until_settled(session_id)
            if confirms:
                require(code == STOP_CONFIRMED, f"stop: sessions stop exited {code}")
                launcher = self.wait(proc, "stop")
                require(launcher == 143, f"stop: launcher exited {launcher}")
                self.check_finished(
                    "stop",
                    self.show(session_id),
                    exit_code=143,
                    outcome="interrupted",
                    status="interrupted",
                )
            else:
                require(
                    code == STOP_UNRESOLVED,
                    f"stop: sessions stop exited {code}, expected unresolved (1)",
                )
                require(
                    proc.poll() is None, "stop: launcher exited after unresolved stop"
                )
                require(
                    self.container_running(container),
                    "stop: container stopped although stop reported unresolved",
                )
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                self.wait(proc, "stop cleanup")
        self.results["stop"] = "confirmed" if confirms else "unresolved"
        print(f"stop: {'termination confirmed' if confirms else 'reported unresolved'}")

    def part_killed(self) -> None:
        proc, record, _project = self.start("killed")
        session_id = record["session_id"]
        container = record["container_name"]
        try:
            proc.send_signal(signal.SIGKILL)
            proc.wait()
            orphan = self.show(session_id)
            require(
                orphan.get("status") == "orphaned"
                and orphan.get("launcher_state") == "gone",
                f"killed: status {orphan.get('status')} "
                f"launcher {orphan.get('launcher_state')}",
            )
            require(
                self.container_running(container),
                "killed: container did not outlive its launcher",
            )
            confirms = self.confirms(orphan)
            code = self.stop_until_settled(session_id)
            if confirms:
                require(code == STOP_CONFIRMED, f"killed: sessions stop exited {code}")
                deadline = time.monotonic() + 60
                while self.container_running(container):
                    require(
                        time.monotonic() < deadline,
                        "killed: container still running after a confirmed stop",
                    )
                    time.sleep(1)
            else:
                require(
                    code == STOP_UNRESOLVED,
                    f"killed: sessions stop exited {code}, expected unresolved (1)",
                )
        finally:
            self.remove_container(container)
        self.results["killed"] = "confirmed" if confirms else "unresolved"
        print(
            "killed: orphaned; "
            f"{'stop confirmed termination' if confirms else 'stop reported unresolved'}"
        )


PARTS = ("timeout", "sigterm", "stop", "killed")


def remove_workdir(workdir: Path) -> None:
    """Delete the work directory, including files a killed launcher left locked.

    A SIGKILLed full-access launcher leaves ``.git/config`` with the macOS
    user immutable flag until ``doctor`` or the next launch recovers it; that
    is expected, but it blocks deletion.
    """
    if sys.platform == "darwin":
        for path in workdir.rglob("*"):
            try:
                flags = os.lstat(path).st_flags
                if flags & stat.UF_IMMUTABLE:
                    os.chflags(path, flags & ~stat.UF_IMMUTABLE, follow_symlinks=False)
            except OSError:
                pass
    try:
        shutil.rmtree(workdir)
    except OSError as exc:
        print(f"Could not remove {workdir}: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--runtime",
        required=True,
        choices=("docker", "podman", "apple-container", "colima"),
    )
    parser.add_argument("--colima-profile", default="project-sandbox")
    parser.add_argument("--base-image", default="python:3.12-slim")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument(
        "--parts",
        default=",".join(PARTS),
        help=f"comma-separated subset of {', '.join(PARTS)}",
    )
    args = parser.parse_args()
    parts = [p for p in args.parts.split(",") if p]
    unknown = sorted(set(parts) - set(PARTS))
    if unknown:
        parser.error(f"unknown parts: {', '.join(unknown)}")
    # Apple's VM and Colima's exports cannot see the macOS per-user temp dir.
    base = ROOT / ".project-sandbox" / "e2e"
    base.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="sessions.", dir=base))
    print(f"Workdir: {workdir}", flush=True)
    # Isolated registry and stop control state: only this run's sessions.
    os.environ["XDG_STATE_HOME"] = str(workdir / "state")
    suite = Suite(args, workdir)
    success = False
    try:
        suite.warmup()
        for part in parts:
            getattr(suite, f"part_{part}")()
        success = True
    finally:
        (workdir / "results.json").write_text(json.dumps(suite.results, indent=2))
        for record in observability.list_records():
            if record.get("container_name"):
                suite.remove_container(record["container_name"])
        if suite.built:
            subprocess.run(
                [*suite.runtime_argv(), "image", "rm", suite.image]
                if args.runtime != "apple-container"
                else ["container", "image", "delete", suite.image],
                capture_output=True,
                check=False,
            )
        if success and not args.keep:
            remove_workdir(workdir)
        else:
            print(f"Workdir retained: {workdir}")
    print(f"PASS: sessions on {args.runtime} {json.dumps(suite.results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
