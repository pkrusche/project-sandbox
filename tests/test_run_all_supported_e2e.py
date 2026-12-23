"""scripts/run_all_supported_e2e_tests.sh: runtime and proxy detection (dry-run)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_all_supported_e2e_tests.sh"
# Host state the script would otherwise pick up. The runtime variables matter
# when this suite runs under run_all_supported_e2e_tests.sh itself, which sets
# them for its pytest step and is honoured by the copy under test.
HOST_ENV_TO_DROP = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "PROJECT_SANDBOX_TEST_RUNTIME",
    "PROJECT_SANDBOX_CONTAINER_TESTS",
)

DOCTOR = {
    "ok": True,
    "checks": [
        {
            "section": "runtimes",
            "name": "apple-container",
            "status": "info",
            "detail": "macOS only",
        },
        {
            "section": "runtimes",
            "name": "docker",
            "status": "ok",
            "detail": "daemon reachable",
        },
        {
            "section": "runtimes",
            "name": "podman",
            "status": "fail",
            "detail": "rootful",
        },
        {
            "section": "runtimes",
            "name": "chroot",
            "status": "ok",
            "detail": "userns ok",
        },
        {
            "section": "runtimes",
            "name": "auto",
            "status": "ok",
            "detail": "selects docker",
        },
    ],
}

# Fake uv: answers `doctor --json` from a file and runs `uv run ... python ARGS`
# with the real interpreter, so the script's JSON parsing is exercised as is.
# `doctor --colima-profile NAME` adds that profile's check, with the status in
# $FAKE_COLIMA_DOCTOR (default ok). `uv sync` exits with $FAKE_UV_SYNC_EXIT
# (default 0), so a failing check can be simulated.
FAKE_UV = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
if args[:1] == ["sync"]:
    sys.exit(int(os.environ.get("FAKE_UV_SYNC_EXIT", "0")))
if "doctor" in args:
    report = json.load(open(os.environ["FAKE_DOCTOR"]))
    if "--colima-profile" in args:
        profile = args[args.index("--colima-profile") + 1]
        report["checks"].append({{
            "section": "colima",
            "name": f"colima ({{profile}})",
            "status": os.environ.get("FAKE_COLIMA_DOCTOR", "ok"),
            "detail": f"profile running, context colima-{{profile}}",
        }})
    json.dump(report, sys.stdout)
    sys.exit(0)
i = args.index("python")
os.execv({sys.executable!r}, [{sys.executable!r}, *args[i + 1:]])
"""

# Fake colima: logs every invocation; `list --json` prints $FAKE_COLIMA_LIST
# (one JSON object per line, as colima does); start/stop succeed. With
# FAKE_COLIMA_ACTIVATES=1, start switches the fake Docker context to the
# profile's, as `colima start` does without --activate=false.
# FAKE_COLIMA_START=fail|hang makes start exit 1 or sleep; FAKE_COLIMA_DNS=fail
# makes `ssh` (the in-VM DNS probe) fail like a VM with a dead nameserver.
FAKE_COLIMA = """#!/usr/bin/env bash
[ -n "${FAKE_COLIMA_LOG:-}" ] && echo "colima $*" >>"$FAKE_COLIMA_LOG"
if [ "$1" = list ]; then printf '%s' "${FAKE_COLIMA_LIST:-}"; fi
if [ "$1" = start ]; then
  case "${FAKE_COLIMA_START:-}" in
    fail) exit 1 ;;
    hang) sleep 30 ;;
  esac
  if [ "${FAKE_COLIMA_ACTIVATES:-0}" = 1 ]; then
    echo "colima-$3" >"$FAKE_DOCKER_CONTEXT_FILE"
  fi
fi
if [ "$1" = ssh ]; then
  if [ "${FAKE_COLIMA_DNS:-ok}" = fail ]; then echo "nameserver 192.168.5.6"; exit 1; fi
  echo "54.208.54.220 registry-1.docker.io"
fi
exit 0
"""

# Fake docker: the active context is the content of $FAKE_DOCKER_CONTEXT_FILE
# (none when it is missing or empty) and its endpoint is $FAKE_DOCKER_HOST or a
# socket named after it. Every other call fails, so no named context (such as
# colima-PROFILE) exists and the real run-e2e-tests.sh plan decides the colima
# suite without reaching a real engine.
FAKE_DOCKER = """#!/usr/bin/env bash
ctx="$(cat "${FAKE_DOCKER_CONTEXT_FILE:-/nonexistent}" 2>/dev/null || true)"
[ -n "$ctx" ] || exit 1
if [ "$1 $2" = "context show" ]; then echo "$ctx"; exit 0; fi
if [ "$1 $2 $3" = "context inspect --format" ]; then
  echo "${FAKE_DOCKER_HOST:-unix:///fake/$ctx.sock}"; exit 0
fi
exit 1
"""


def _install(bindir: Path, name: str, text: str) -> None:
    path = bindir / name
    path.write_text(text)
    path.chmod(0o755)


def _colima_list(*profiles: tuple[str, str]) -> str:
    return "".join(
        json.dumps({"name": name, "status": status, "runtime": "docker"}) + "\n"
        for name, status in profiles
    )


class RunAllSupportedE2ETests(unittest.TestCase):
    @staticmethod
    def _run(
        *args: str,
        doctor: dict | None = None,
        colima_list: str = "",
        colima_log: list[str] | None = None,
        docker_context: str = "",
        **extra_env: str,
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bindir = tmp_path / "bin"
            bindir.mkdir()
            _install(bindir, "uv", FAKE_UV)
            _install(bindir, "colima", FAKE_COLIMA)
            _install(bindir, "docker", FAKE_DOCKER)
            doctor_path = tmp_path / "doctor.json"
            doctor_path.write_text(json.dumps(DOCTOR if doctor is None else doctor))
            log = tmp_path / "colima.log"
            context_file = tmp_path / "docker-context"
            context_file.write_text(docker_context)
            env = {
                **{k: v for k, v in os.environ.items() if k not in HOST_ENV_TO_DROP},
                "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DOCTOR": str(doctor_path),
                "FAKE_COLIMA_LIST": colima_list,
                "FAKE_COLIMA_LOG": str(log),
                "FAKE_DOCKER_CONTEXT_FILE": str(context_file),
                **extra_env,
            }
            result = subprocess.run(
                ["bash", str(SCRIPT), "--dry-run", *args],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if colima_log is not None:
                colima_log.extend(log.read_text().splitlines() if log.exists() else [])
            return result

    @staticmethod
    def _runs(result: subprocess.CompletedProcess[str]) -> list[str]:
        return [
            line
            for line in result.stdout.splitlines()
            if line.startswith("+ ") and "run-e2e-tests.sh" in line
        ]

    def test_checks_run_before_runtimes_with_container_tests_enabled(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        commands = [
            "+ uv sync --locked",
            "+ uv run python -m compileall -q src tests scripts",
            "+ env PROJECT_SANDBOX_CONTAINER_TESTS=1 PROJECT_SANDBOX_TEST_RUNTIME=docker ",
        ]
        positions = [out.index(command) for command in commands]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("/scripts/run-sandboxed-checks.sh", out)
        self.assertLess(positions[-1], out.index("Runtimes to test:"))

    def test_container_unit_tests_use_a_detected_container_runtime(self) -> None:
        doctor = json.loads(json.dumps(DOCTOR))
        for check in doctor["checks"]:
            if check["name"] == "docker":
                check["status"] = "fail"
            if check["name"] == "podman":
                check["status"] = "ok"
        result = self._run(doctor=doctor)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PROJECT_SANDBOX_TEST_RUNTIME=podman ", result.stdout)
        result = self._run(PROJECT_SANDBOX_TEST_RUNTIME="chroot")
        self.assertIn("PROJECT_SANDBOX_TEST_RUNTIME=chroot ", result.stdout)

    def test_dry_run_prints_the_sidecar_preflight(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        preflight = out[out.index("Preflight") : out.index("Test plan")]
        self.assertRegex(
            preflight,
            r"\+ uv run python \S+/scripts/e2e-sidecar-preflight\.py --runtime docker\n",
        )

    def test_no_checks_runs_only_the_e2e_suites(self) -> None:
        result = self._run("--no-checks")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("uv sync --locked", result.stdout)
        self.assertNotIn("pytest", result.stdout)
        self.assertIn(
            "static checks and unit tests skipped by --no-checks", result.stdout
        )
        self.assertEqual(len(self._runs(result)), 2)

    def test_running_colima_profile_runs_colima_once(self) -> None:
        log: list[str] = []
        result = self._run(
            colima_list=_colima_list(
                ("default", "Stopped"), ("project-sandbox", "Running")
            ),
            colima_log=log,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Colima profile:   project-sandbox (running)", result.stdout)
        docker, chroot = self._runs(result)
        self.assertIn("--with-colima --colima-profile project-sandbox", docker)
        self.assertNotIn("--with-colima", chroot)
        self.assertNotIn("+ colima start", result.stdout)
        self.assertNotIn("+ colima stop", result.stdout)
        # Listing, then the read-only in-VM DNS probe of the preflight.
        self.assertEqual(log[0], "colima list --json")
        self.assertEqual(len(log), 2, log)
        self.assertTrue(log[1].startswith("colima ssh --profile project-sandbox --"))

    def test_stopped_colima_profile_is_started_and_stopped(self) -> None:
        log: list[str] = []
        result = self._run(
            colima_list=_colima_list(("project-sandbox", "Stopped")), colima_log=log
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("is not running; it is started before the plan", out)
        start = out.index("+ colima start --profile project-sandbox")
        self.assertLess(start, out.index("Test plan"))
        self.assertLess(
            out.rindex("e2e-cleanup.py"),
            out.index("+ colima stop --profile project-sandbox"),
        )
        self.assertIn("--with-colima", self._runs(result)[0])
        # A dry run only prints the start and stop.
        self.assertEqual(log, ["colima list --json"])

    def test_missing_colima_profile_is_never_created(self) -> None:
        log: list[str] = []
        result = self._run(
            colima_list=_colima_list(("default", "Running")), colima_log=log
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("colima profile 'project-sandbox' does not exist", result.stdout)
        self.assertIn(
            "project-sandbox colima init --colima-profile project-sandbox",
            result.stdout,
        )
        self.assertTrue(all("--with-colima" not in line for line in self._runs(result)))
        self.assertEqual(log, ["colima list --json"])

    def test_colima_start_timeout_must_be_positive(self) -> None:
        for value in ("0", "-1", "ten"):
            with self.subTest(value=value):
                result = self._run("--colima-start-timeout", value)
                self.assertEqual(result.returncode, 64)
                self.assertIn("positive number of seconds", result.stderr)

    def test_docker_runtime_on_a_colima_context_is_refused(self) -> None:
        for context, host in (
            ("colima-project-sandbox", ""),
            ("colima", ""),
            ("default", "unix:///Users/me/.colima/work/docker.sock"),
        ):
            with self.subTest(context=context):
                # An empty FAKE_DOCKER_HOST falls back to the context's socket.
                result = self._run(
                    "--runtimes",
                    "docker,chroot",
                    docker_context=context,
                    FAKE_DOCKER_HOST=host,
                )
                self.assertEqual(result.returncode, 64, result.stdout)
                self.assertIn(f"active Docker context is {context}", result.stderr)
                self.assertIn("would test that Colima VM", result.stderr)
                self.assertEqual(self._runs(result), [])
                # Refused before the slow static checks, not after them.
                self.assertNotIn("run-sandboxed-checks.sh", result.stdout)

    def test_docker_peer_on_a_colima_context_is_refused(self) -> None:
        for args in ((), ("--runtimes", "chroot")):
            with self.subTest(args=args):
                result = self._run(
                    *args, "--security-peer-runtime", "docker", docker_context="colima"
                )
                self.assertEqual(result.returncode, 64, result.stdout)
                self.assertIn("would test that Colima VM", result.stderr)

    def test_detected_docker_on_a_colima_context_is_skipped(self) -> None:
        doctor = json.loads(json.dumps(DOCTOR))
        for check in doctor["checks"]:
            if check["name"] == "podman":
                check["status"] = "ok"
        result = self._run(
            doctor=doctor,
            docker_context="colima",
            colima_list=_colima_list(("project-sandbox", "Running")),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "runtime docker skipped: the active Docker context is colima "
            "(unix:///fake/colima.sock), a Colima engine",
            result.stdout,
        )
        podman, chroot = self._runs(result)
        self.assertIn("--runtime podman", podman)
        self.assertIn("--with-colima", podman)
        self.assertIn("--runtime chroot", chroot)
        self.assertIn("PROJECT_SANDBOX_TEST_RUNTIME=podman ", result.stdout)

    def test_only_docker_on_a_colima_context_is_refused(self) -> None:
        doctor = json.loads(json.dumps(DOCTOR))
        doctor["checks"] = [c for c in doctor["checks"] if c["name"] == "docker"]
        result = self._run(doctor=doctor, docker_context="colima")
        self.assertEqual(result.returncode, 64, result.stdout)
        self.assertIn("would test that Colima VM", result.stderr)

    def test_colima_context_without_docker_runtime_is_noted(self) -> None:
        result = self._run(
            "--runtimes", "chroot", docker_context="colima-project-sandbox"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "the active Docker context is colima-project-sandbox "
            "(unix:///fake/colima-project-sandbox.sock), a Colima engine",
            result.stdout,
        )

    def test_docker_context_is_reported(self) -> None:
        result = self._run(docker_context="desktop-linux")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Docker context:   desktop-linux (unix:///fake/desktop-linux.sock)",
            result.stdout,
        )

    def test_dry_run_checks_a_running_colima_profile(self) -> None:
        result = self._run(
            colima_list=_colima_list(("project-sandbox", "Running")),
            FAKE_COLIMA_DOCTOR="warn",
        )
        self.assertIn("WARN  colima (project-sandbox)", result.stdout)
        self.assertIn("failed the preflight check; skipping colima", result.stdout)
        self.assertTrue(all("--with-colima" not in line for line in self._runs(result)))

    def test_dry_run_defers_the_check_of_a_stopped_profile(self) -> None:
        result = self._run(colima_list=_colima_list(("project-sandbox", "Stopped")))
        self.assertIn(
            "+ uv run project-sandbox doctor --json --colima-profile "
            "project-sandbox  (after the start)",
            result.stdout,
        )

    def test_colima_profile_without_the_docker_runtime_is_skipped(self) -> None:
        log: list[str] = []
        result = self._run(
            colima_list=json.dumps(
                {
                    "name": "project-sandbox",
                    "status": "Stopped",
                    "runtime": "containerd",
                }
            )
            + "\n",
            colima_log=log,
        )
        self.assertIn("uses Colima's containerd runtime, not docker", result.stdout)
        self.assertNotIn("+ colima start", result.stdout)
        self.assertTrue(all("--with-colima" not in line for line in self._runs(result)))

    def test_colima_profile_option_selects_the_profile(self) -> None:
        result = self._run(
            "--colima-profile",
            "work",
            colima_list=_colima_list(
                ("project-sandbox", "Running"), ("work", "Stopped")
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "+ colima start --profile work --activate=false --ssh-config=false",
            result.stdout,
        )
        self.assertIn("--with-colima --colima-profile work", self._runs(result)[0])

    def test_colima_runs_with_the_first_container_runtime(self) -> None:
        doctor = json.loads(json.dumps(DOCTOR))
        for check in doctor["checks"]:
            if check["name"] == "podman":
                check["status"] = "ok"
        result = self._run(
            "--runtimes",
            "chroot,podman,docker",
            doctor=doctor,
            colima_list=_colima_list(("project-sandbox", "Running")),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        chroot, podman, docker = self._runs(result)
        self.assertIn("--with-colima", podman)
        self.assertNotIn("--with-colima", chroot)
        self.assertNotIn("--with-colima", docker)

    def test_no_colima_and_no_build_leave_colima_alone(self) -> None:
        stopped = _colima_list(("project-sandbox", "Stopped"))
        for flag, note in (
            ("--no-colima", "colima disabled by --no-colima"),
            ("--no-build", "copilot-egress and colima"),
        ):
            with self.subTest(flag=flag):
                log: list[str] = []
                result = self._run(flag, colima_list=stopped, colima_log=log)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(note, result.stdout)
                self.assertNotIn("+ colima start", result.stdout)
                self.assertTrue(
                    all("--with-colima" not in line for line in self._runs(result))
                )
                self.assertEqual(log, [])

    def test_colima_not_on_path_is_noted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bindir = tmp_path / "bin"
            bindir.mkdir()
            _install(bindir, "uv", FAKE_UV)
            # --incremental fingerprints the checkout with jj or git, which may
            # live outside the system directories (e.g. ~/.cargo/bin/jj).
            for vcs in ("jj", "git"):
                if found := shutil.which(vcs):
                    (bindir / vcs).symlink_to(found)
            doctor_path = tmp_path / "doctor.json"
            doctor_path.write_text(json.dumps(DOCTOR))
            # System directories only, so a Homebrew/user colima stays invisible.
            path = os.pathsep.join((str(bindir), "/usr/bin", "/bin"))
            if shutil.which("colima", path=path) or not shutil.which("bash", path=path):
                self.skipTest("needs a PATH with bash and without colima")
            result = subprocess.run(
                ["bash", str(SCRIPT), "--dry-run", "--runtimes", "chroot"],
                env={**os.environ, "PATH": path, "FAKE_DOCTOR": str(doctor_path)},
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("colima not available: colima not on PATH", result.stdout)
        self.assertIn("Colima profile:   project-sandbox (absent)", result.stdout)

    def test_incremental_is_forwarded_to_every_runtime(self) -> None:
        result = self._run(
            "--incremental",
            "--internet-proxy-dir",
            "/nonexistent/ipl",
            "--agentgateway-dir",
            "/nonexistent/agw",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = [
            line
            for line in result.stdout.splitlines()
            if line.startswith("+ ") and "run-e2e-tests.sh" in line
        ]
        self.assertEqual(len(runs), 2)
        for line in runs:
            self.assertIn("--incremental", line)

    def test_strict_security_coverage_is_opt_in_and_forwarded(self) -> None:
        args = ("--internet-proxy-dir", "/nonexistent/ipl")
        args += ("--agentgateway-dir", "/nonexistent/agw")
        default = self._run(*args)
        strict = self._run("--strict-security-coverage", *args)
        self.assertEqual(strict.returncode, 0, strict.stderr)
        self.assertNotIn("--strict-security-coverage", default.stdout)
        runs = [
            line
            for line in strict.stdout.splitlines()
            if line.startswith("+ ") and "run-e2e-tests.sh" in line
        ]
        self.assertEqual(len(runs), 2)
        for line in runs:
            self.assertIn("--strict-security-coverage", line)

    def test_plans_only_ok_runtimes_and_notes_missing_proxies(self) -> None:
        result = self._run(
            "--no-checks",  # Counts only the e2e commands; checks are tested above.
            "--internet-proxy-dir",
            "/nonexistent/ipl",
            "--agentgateway-dir",
            "/nonexistent/agw",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("Runtimes to test: docker chroot", out)
        self.assertIn("runtime podman not available: rootful", out)
        self.assertIn("internet proxy not available", out)
        self.assertIn("agent proxy not available", out)
        commands = [line for line in out.splitlines() if line.startswith("+ ")]
        self.assertEqual(len(commands), 5)
        sidecar, before, docker, chroot, after = commands
        self.assertTrue(
            sidecar.endswith("e2e-sidecar-preflight.py --runtime docker"), sidecar
        )
        self.assertIn("--runtime docker", docker)
        self.assertIn("--with-proxy-endpoints", docker)
        self.assertIn("--with-egress-sidecar", docker)
        self.assertIn("--with-security", docker)
        self.assertNotIn("--security-peer-runtime", docker)
        self.assertRegex(out, r"security\s+RUN\s+SKIP")
        self.assertIn("pass --security-peer-runtime NAME to run it", out)
        self.assertIn("--with-copilot", docker)
        self.assertIn("--with-copilot-egress", docker)
        for flag in (
            "--with-build-proxy",
            "--with-agent-proxy",
            "--with-internet-proxy",
        ):
            self.assertNotIn(flag, docker)
        self.assertTrue(
            chroot.endswith(
                "run-e2e-tests.sh --runtime chroot --replace-existing --incremental"
            ),
            chroot,
        )
        # Cleanup brackets the runs and covers container runtimes only.
        for cleanup in (before, after):
            self.assertTrue(
                cleanup.endswith("e2e-cleanup.py --runtime docker"), cleanup
            )

    def test_security_peer_is_opt_in(self) -> None:
        doctor = json.loads(json.dumps(DOCTOR))
        for check in doctor["checks"]:
            if check["name"] in ("apple-container", "podman"):
                check["status"] = "ok"

        def commands(result):
            self.assertEqual(result.returncode, 0, result.stderr)
            return {
                runtime: next(
                    line
                    for line in result.stdout.splitlines()
                    if line.startswith("+ ")
                    and "run-e2e-tests.sh" in line
                    and f"--runtime {runtime}" in line
                )
                for runtime in ("apple-container", "docker", "podman", "chroot")
            }

        # Never chosen automatically, even with several container runtimes.
        default = self._run(doctor=doctor)
        for runtime, command in commands(default).items():
            self.assertNotIn("--security-peer-runtime", command, runtime)
            if runtime != "chroot":
                self.assertIn("--with-security", command)
        self.assertIn("pass --security-peer-runtime NAME to run it", default.stdout)

        chosen = commands(self._run("--security-peer-runtime", "podman", doctor=doctor))
        for runtime in ("apple-container", "docker"):
            self.assertIn("--security-peer-runtime podman", chosen[runtime])
        self.assertNotIn("--security-peer-runtime", chosen["podman"])
        self.assertNotIn("--security-peer-runtime", chosen["chroot"])

    def test_security_peer_must_be_an_available_container_runtime(self) -> None:
        for peer in ("podman", "chroot", "colima"):
            with self.subTest(peer=peer):
                result = self._run("--security-peer-runtime", peer)
                self.assertEqual(result.returncode, 64)
                self.assertIn("not an available container runtime", result.stderr)

    def test_no_build_omits_security_and_peer_selection(self) -> None:
        result = self._run("--no-build")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [
            line for line in result.stdout.splitlines() if line.startswith("+ ")
        ]
        self.assertTrue(all("--with-security" not in line for line in commands))
        self.assertTrue(all("--security-peer-runtime" not in line for line in commands))
        self.assertRegex(result.stdout, r"security\s+SKIP\s+SKIP")
        self.assertIn("egress-sidecar, security, build-proxy", result.stdout)

    def test_security_fixture_options_are_forwarded(self) -> None:
        result = self._run(
            "--runtimes",
            "docker",
            "--",
            "--security-peer-runtime",
            "podman",
            "--security-fixture-host",
            "192.0.2.10",
            "--security-nat64-origin",
            "origin.example.test",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        command = next(
            line
            for line in result.stdout.splitlines()
            if line.startswith("+ ") and "run-e2e-tests.sh" in line
        )
        self.assertIn("--security-peer-runtime podman", command)
        self.assertIn("--security-fixture-host 192.0.2.10", command)
        self.assertIn("--security-nat64-origin origin.example.test", command)

    def test_no_copilot_drops_copilot_suites(self) -> None:
        result = self._run("--runtimes", "docker", "--no-copilot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("disabled by --no-copilot", result.stdout)
        docker = next(
            line for line in result.stdout.splitlines() if "run-e2e-tests.sh" in line
        )
        self.assertNotIn("--with-copilot", docker)

    def test_chroot_only_skips_cleanup(self) -> None:
        result = self._run("--runtimes", "chroot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("e2e-cleanup.py", result.stdout)

    def test_found_but_down_services_still_run_proxy_suites(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ipl = Path(tmp) / "ipl"
            agw = Path(tmp) / "agw"
            ipl.mkdir()
            agw.mkdir()
            (ipl / "pyproject.toml").write_text("")
            (agw / "pyproject.toml").write_text("")
            result = self._run(
                "--runtimes",
                "docker",
                "--internet-proxy-dir",
                str(ipl),
                "--agentgateway-dir",
                str(agw),
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        # A real service may listen on a default port; only expect the
        # "not up" note for a service that is actually down.
        if "(down)" in next(
            line
            for line in result.stdout.splitlines()
            if line.startswith("Internet proxy:")
        ):
            self.assertIn("internet proxy not up", result.stdout)
        if "(down)" in next(
            line
            for line in result.stdout.splitlines()
            if line.startswith("Agent proxy:")
        ):
            self.assertIn("agent proxy not up", result.stdout)
        docker = next(
            line for line in result.stdout.splitlines() if "run-e2e-tests.sh" in line
        )
        # Checkouts alone enable the proxy suites; down services are only noted.
        for flag in (
            "--with-build-proxy",
            "--with-agent-proxy",
            "--with-internet-proxy",
        ):
            self.assertIn(flag, docker)
        self.assertIn(f"--internet-proxy-dir {ipl}", docker)
        self.assertIn(f"--agentgateway-dir {agw}", docker)

    def test_legacy_run_py_gateway_checkout_is_not_detected(self) -> None:
        # agentgateway-locally is a uv package now: pyproject.toml marks the
        # checkout, and a bare run.py from the old layout is not enough.
        with tempfile.TemporaryDirectory() as tmp:
            agw = Path(tmp) / "agw"
            agw.mkdir()
            (agw / "run.py").write_text("")
            result = self._run(
                "--runtimes",
                "docker",
                "--internet-proxy-dir",
                "/nonexistent/ipl",
                "--agentgateway-dir",
                str(agw),
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("agent proxy not available", result.stdout)
        docker = next(
            line for line in result.stdout.splitlines() if "run-e2e-tests.sh" in line
        )
        self.assertNotIn("--agentgateway-dir", docker)
        self.assertNotIn("--with-agent-proxy", docker)

    def test_no_internet_proxy_isolation_keeps_agent_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ipl = Path(tmp) / "ipl"
            agw = Path(tmp) / "agw"
            ipl.mkdir()
            agw.mkdir()
            (ipl / "pyproject.toml").write_text("")
            (agw / "pyproject.toml").write_text("")
            result = self._run(
                "--runtimes",
                "docker",
                "--internet-proxy-dir",
                str(ipl),
                "--agentgateway-dir",
                str(agw),
                "--no-internet-proxy-isolation",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("disabled by --no-internet-proxy-isolation", result.stdout)
        docker = next(
            line for line in result.stdout.splitlines() if "run-e2e-tests.sh" in line
        )
        self.assertIn("--with-agent-proxy", docker)
        self.assertNotIn("--with-internet-proxy", docker)

    def test_unavailable_runtime_is_rejected(self) -> None:
        result = self._run("--runtimes", "podman")
        self.assertEqual(result.returncode, 64)
        self.assertIn("runtime 'podman' is not available", result.stderr)


# Stub runner: --plan prints RUN rows; execution fails security on Docker
# and smoke on chroot, mimicking run-e2e-tests.sh's Summary format.
FAKE_RUNNER = """#!/usr/bin/env bash
rt=""; plan=0; security=0; colima=0
while [ $# -gt 0 ]; do
  case "$1" in --runtime) rt="$2"; shift 2 ;; --plan) plan=1; shift ;; --with-security) security=1; shift ;; --with-colima) colima=1; shift ;; *) shift ;; esac
done
[ -n "${FAKE_COLIMA_LOG:-}" ] && echo "runner $rt plan=$plan" >>"$FAKE_COLIMA_LOG"
echo "[1/2] smoke ..."
echo "========================================"
echo "Summary"
echo "========================================"
if [ -n "${FAKE_COLIMA_ROWS:-}" ]; then
  if [ "$colima" = 1 ]; then echo "  $([ "$plan" = 1 ] && echo RUN || echo PASS)  colima"
  else echo "  SKIP colima  (pass --with-colima; needs a running Colima profile, network and builds)"; fi
fi
if [ "$plan" = 1 ]; then
  echo "  RUN  smoke"
  if [ "$rt" = chroot ]; then echo "  SKIP egress-sidecar  (pass --with-egress-sidecar; needs network and builds)"
  else echo "  RUN  egress-sidecar"; fi
  if [ "$security" = 1 ]; then echo "  RUN  security"
  else echo "  SKIP security  (pass --with-security)"; fi
  exit 0
fi
if [ "$rt" = chroot ]; then
  echo "  FAIL smoke  (log: /tmp/x/smoke.log)"
  echo "  SKIP egress-sidecar  (pass --with-egress-sidecar; needs network and builds)"
  echo "  SKIP security  (pass --with-security)"
  exit 1
fi
echo "  PASS smoke"
echo "  PASS egress-sidecar"
if [ "$security" = 1 ]; then
  echo "  FAIL security  (log: /tmp/x/security.log)"
  exit 1
fi
echo "  SKIP security  (pass --with-security)"
"""


# Fake sidecar preflight: logs its runtimes and exits $FAKE_SIDECAR_PREFLIGHT_EXIT.
FAKE_SIDECAR_PREFLIGHT = """import os, sys
with open(os.environ["FAKE_COLIMA_LOG"], "a") as log:
    log.write("sidecar-preflight " + " ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAKE_SIDECAR_PREFLIGHT_EXIT", "0")))
"""


class RunAllSupportedE2ETablesTests(unittest.TestCase):
    def _execute(
        self,
        colima_list: str = "",
        docker_context: str = "",
        args: tuple[str, ...] = (),
        checks: bool = False,
        **extra_env: str,
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Really run the script against FAKE_RUNNER, a fake uv and a fake colima.

        The static checks would run the real toolchain in a bare copy of the
        script, so they are skipped unless ``checks`` is set.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts = tmp_path / "repo" / "scripts"
            scripts.mkdir(parents=True)
            runner = scripts / "run_all_supported_e2e_tests.sh"
            runner.write_text(SCRIPT.read_text())
            _install(scripts, "run-e2e-tests.sh", FAKE_RUNNER)
            (scripts / "e2e-cleanup.py").write_text("print('cleaned')\n")
            (scripts / "e2e-sidecar-preflight.py").write_text(FAKE_SIDECAR_PREFLIGHT)
            bindir = tmp_path / "bin"
            bindir.mkdir()
            _install(bindir, "uv", FAKE_UV)
            _install(bindir, "colima", FAKE_COLIMA)
            _install(bindir, "docker", FAKE_DOCKER)
            doctor = tmp_path / "doctor.json"
            doctor.write_text(json.dumps(DOCTOR))
            log = tmp_path / "calls.log"
            context_file = tmp_path / "docker-context"
            context_file.write_text(docker_context)
            env = {
                **{k: v for k, v in os.environ.items() if k not in HOST_ENV_TO_DROP},
                "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DOCTOR": str(doctor),
                "FAKE_COLIMA_LIST": colima_list,
                "FAKE_COLIMA_LOG": str(log),
                "FAKE_DOCKER_CONTEXT_FILE": str(context_file),
                "TMPDIR": str(tmp_path),
                **extra_env,
            }
            result = subprocess.run(
                [
                    "bash",
                    str(runner),
                    "--internet-proxy-dir",
                    "/nonexistent",
                    "--agentgateway-dir",
                    "/nonexistent",
                    *(() if checks else ("--no-checks",)),
                    *args,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def test_sidecar_preflight_checks_container_runtimes(self) -> None:
        _, calls = self._execute()
        # chroot publishes no sidecar, so only docker is checked, before any plan.
        checks = [c for c in calls if c.startswith("sidecar-preflight")]
        self.assertEqual(checks, ["sidecar-preflight --runtime docker"])
        self.assertLess(calls.index(checks[0]), calls.index("runner docker plan=1"))
        self.assertIn("runner docker plan=0", calls)

    def test_sidecar_port_conflict_stops_before_cleanup_and_suites(self) -> None:
        result, calls = self._execute(FAKE_SIDECAR_PREFLIGHT_EXIT="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("egress sidecar port is not usable", result.stderr)
        self.assertIn("sidecar-preflight --runtime docker", calls)
        self.assertFalse(any(c.startswith("runner") for c in calls), calls)
        self.assertNotIn("Cleanup (before)", result.stdout)

    def test_no_build_skips_the_sidecar_preflight(self) -> None:
        _, calls = self._execute(args=("--no-build",))
        self.assertIn("runner docker plan=0", calls)
        self.assertFalse(any(c.startswith("sidecar-preflight") for c in calls))

    def test_failed_check_stops_before_any_runtime(self) -> None:
        result, calls = self._execute(checks=True, FAKE_UV_SYNC_EXIT="3")
        self.assertEqual(result.returncode, 3)
        self.assertIn("not running the end-to-end suites", result.stderr)
        self.assertNotIn("Runtimes to test:", result.stdout)
        self.assertEqual(calls, [])

    def test_stopped_colima_profile_is_started_for_the_run_and_stopped(self) -> None:
        result, calls = self._execute(
            _colima_list(("project-sandbox", "Stopped")), FAKE_COLIMA_ROWS="1"
        )
        out = result.stdout
        probes = [c for c in calls if c.startswith("colima ssh")]
        self.assertEqual(len(probes), 1, calls)
        self.assertIn("getent hosts registry-1.docker.io", probes[0])
        self.assertEqual(
            [c for c in calls if not c.startswith("colima ssh")],
            [
                "colima list --json",
                (
                    "colima start --profile project-sandbox"
                    " --activate=false --ssh-config=false"
                ),
                "sidecar-preflight --runtime docker",
                "runner docker plan=1",
                "runner chroot plan=1",
                "runner docker plan=0",
                "runner chroot plan=0",
                "colima stop --profile project-sandbox",
            ],
        )
        plan = out[out.index("Test plan") : out.index("Cleanup (before)")]
        self.assertRegex(plan, r"colima\s+RUN\s+SKIP")
        self.assertIn("colima [chroot]: runs once, with docker", plan)
        outcome = out[out.index("Outcome") :]
        self.assertRegex(outcome, r"colima\s+PASS\s+SKIP")
        self.assertIn("PASS colima-start", outcome)
        self.assertIn("PASS colima-stop", outcome)

    def test_already_running_colima_profile_is_left_running(self) -> None:
        _, calls = self._execute(_colima_list(("project-sandbox", "Running")))
        self.assertFalse(any(c.startswith("colima start") for c in calls))
        self.assertFalse(any(c.startswith("colima stop") for c in calls))

    def test_preflight_checks_the_started_profile(self) -> None:
        result, _ = self._execute(
            _colima_list(("project-sandbox", "Stopped")),
            docker_context="desktop-linux",
            FAKE_COLIMA_ROWS="1",
        )
        out = result.stdout
        preflight = out[out.index("Preflight") : out.index("Test plan")]
        self.assertIn("Docker context:   desktop-linux", preflight)
        self.assertIn(
            "OK    colima (project-sandbox): profile running, "
            "context colima-project-sandbox",
            preflight,
        )
        self.assertIn(
            "OK    colima (project-sandbox) DNS: registry-1.docker.io resolves",
            preflight,
        )
        self.assertRegex(out[out.index("Outcome") :], r"colima\s+PASS\s+SKIP")

    def test_context_switched_by_colima_start_stops_the_run(self) -> None:
        result, calls = self._execute(
            _colima_list(("project-sandbox", "Stopped")),
            docker_context="desktop-linux",
            FAKE_COLIMA_ACTIVATES="1",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("active Docker context changed from desktop-linux", result.stderr)
        self.assertIn("docker context use desktop-linux", result.stderr)
        self.assertFalse(any(c.startswith("runner") for c in calls), calls)
        # The profile this run started is stopped again.
        self.assertEqual(calls[-1], "colima stop --profile project-sandbox")

    def test_failed_colima_start_still_stops_the_profile(self) -> None:
        result, calls = self._execute(
            _colima_list(("project-sandbox", "Stopped")),
            docker_context="desktop-linux",
            FAKE_COLIMA_START="fail",
            FAKE_COLIMA_ROWS="1",
        )
        self.assertEqual(result.returncode, 1)
        # A failed start can leave the VM half-booted; this run stops it.
        self.assertEqual(calls[-1], "colima stop --profile project-sandbox")
        self.assertFalse(any(c.startswith("colima ssh") for c in calls), calls)
        outcome = result.stdout[result.stdout.index("Outcome") :]
        self.assertIn("FAIL colima-start  (exit 1)", outcome)
        self.assertRegex(outcome, r"colima\s+SKIP\s+SKIP")

    def test_stuck_colima_start_times_out_and_is_stopped(self) -> None:
        result, calls = self._execute(
            _colima_list(("project-sandbox", "Stopped")),
            docker_context="desktop-linux",
            args=("--colima-start-timeout", "1"),
            FAKE_COLIMA_START="hang",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("timed out after 1s", result.stderr)
        self.assertIn("did not start within 1s", result.stdout)
        self.assertIn("FAIL colima-start  (exit 124)", result.stdout)
        self.assertEqual(calls[-1], "colima stop --profile project-sandbox")

    def test_vm_without_dns_drops_the_colima_suite(self) -> None:
        result, _ = self._execute(
            _colima_list(("project-sandbox", "Running")),
            docker_context="desktop-linux",
            FAKE_COLIMA_DNS="fail",
            FAKE_COLIMA_ROWS="1",
        )
        out = result.stdout
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "FAIL  colima (project-sandbox) DNS: the VM cannot resolve "
            "registry-1.docker.io",
            out,
        )
        self.assertIn("nameserver 192.168.5.6", out)
        outcome = out[out.index("Outcome") :]
        self.assertIn("FAIL colima-preflight", outcome)
        self.assertRegex(outcome, r"colima\s+SKIP\s+SKIP")

    def test_unhealthy_colima_profile_drops_the_colima_suite(self) -> None:
        result, calls = self._execute(
            _colima_list(("project-sandbox", "Running")),
            docker_context="desktop-linux",
            FAKE_COLIMA_DOCTOR="warn",
            FAKE_COLIMA_ROWS="1",
        )
        out = result.stdout
        self.assertEqual(result.returncode, 1)
        self.assertIn("WARN  colima (project-sandbox)", out)
        outcome = out[out.index("Outcome") :]
        self.assertIn("FAIL colima-preflight", outcome)
        self.assertRegex(outcome, r"colima\s+SKIP\s+SKIP")
        self.assertIn("failed the preflight check; skipping colima", outcome)
        self.assertIn("runner docker plan=0", calls)

    def test_plan_and_outcome_tables(self) -> None:
        result, _ = self._execute()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        plan = out[out.index("Test plan") : out.index("Cleanup (before)")]
        self.assertRegex(plan, r"Suite\s+docker\s+chroot")
        self.assertRegex(plan, r"smoke\s+RUN\s+RUN")
        self.assertRegex(plan, r"egress-sidecar\s+RUN\s+SKIP")
        self.assertRegex(plan, r"security\s+RUN\s+SKIP")
        self.assertIn("egress-sidecar [chroot]: needs a container runtime", plan)
        outcome = out[out.index("Outcome") :]
        self.assertRegex(outcome, r"smoke\s+PASS\s+FAIL")
        self.assertRegex(outcome, r"egress-sidecar\s+PASS\s+SKIP")
        self.assertRegex(outcome, r"security\s+FAIL\s+SKIP")
        self.assertIn("Totals: 2 PASS, 2 FAIL, 2 SKIP", outcome)
        self.assertIn("security [docker]: log: /tmp/x/security.log", outcome)
        self.assertIn("FAIL docker  (exit 1)", outcome)
        self.assertIn("smoke [chroot]: log: /tmp/x/smoke.log", outcome)
        self.assertIn("PASS cleanup-before", outcome)
        self.assertIn("FAIL chroot  (exit 1)", outcome)
        self.assertIn("PASS cleanup-after", outcome)


class RunE2EPlanTests(unittest.TestCase):
    def test_plan_executes_nothing(self) -> None:
        """--plan decides every suite but runs none (chroot keeps it host-only)."""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    "bash",
                    str(ROOT / "scripts" / "run-e2e-tests.sh"),
                    "--plan",
                    "--runtime",
                    "chroot",
                ],
                env={**os.environ, "TMPDIR": tmp},
                capture_output=True,
                text=True,
                check=False,
            )
            leftovers = list(Path(tmp).iterdir())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  RUN  smoke", result.stdout)
        self.assertIn("  SKIP timeout-teardown", result.stdout)
        self.assertNotIn("PASS", result.stdout)
        self.assertRegex(result.stdout, r"Plan: \d+ suite\(s\) would run")
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()


class DefaultForwardingTests(unittest.TestCase):
    """--replace-existing and --incremental are on by default in run_all_supported."""

    RUNNER = SCRIPT.parent / "run-e2e-tests.sh"
    _run = staticmethod(RunAllSupportedE2ETests._run)
    _runs = staticmethod(RunAllSupportedE2ETests._runs)
    PROXIES = (
        "--internet-proxy-dir",
        "/nonexistent/ipl",
        "--agentgateway-dir",
        "/nonexistent/agw",
    )

    def forwarded(self, *args: str) -> list[str]:
        result = self._run(*args, *self.PROXIES)
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = self._runs(result)
        self.assertEqual(len(runs), 2)
        return runs

    def test_both_are_forwarded_by_default(self) -> None:
        for line in self.forwarded():
            self.assertIn(" --replace-existing", line)
            self.assertIn(" --incremental", line)

    def test_each_can_be_turned_off(self) -> None:
        for line in self.forwarded("--no-replace-existing"):
            self.assertNotIn("--replace-existing", line)
            self.assertIn(" --incremental", line)
        for line in self.forwarded("--no-incremental"):
            self.assertNotIn("--incremental", line)
            self.assertIn(" --replace-existing", line)

    def test_explicit_flags_are_not_forwarded_twice(self) -> None:
        for line in self.forwarded("--incremental"):
            self.assertEqual(line.count("--incremental"), 1)
        for line in self.forwarded("--no-incremental", "--incremental"):
            self.assertEqual(line.count("--incremental"), 1)

    def runner_args(self, suite: str, *extra: str) -> list[str]:
        """The arguments run-e2e-tests.sh passes to ``suite``'s script."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "arguments"
            fake_uv = root / "uv"
            fake_uv.write_text(
                '#!/bin/sh\nprintf "%s " "$@" >> "$E2E_ARGUMENT_LOG"\n'
                'echo >> "$E2E_ARGUMENT_LOG"\n'
            )
            fake_uv.chmod(0o755)
            result = subprocess.run(
                [
                    "bash",
                    str(self.RUNNER),
                    "--only",
                    suite,
                    "--runtime",
                    "docker",
                    *extra,
                ],
                env={
                    **os.environ,
                    "PATH": str(root) + os.pathsep + os.environ["PATH"],
                    "E2E_ARGUMENT_LOG": str(log),
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            lines = log.read_text().splitlines() if log.exists() else []
        script = {
            "agent-proxy": "check-agent-proxy.py",
            "egress-sidecar": "e2e-egress-sidecar.py",
            "copilot-egress": "e2e-copilot-egress.py",
            "colima": "e2e-colima.py",
            "security": "security_e2e",
        }[suite]
        runs = [
            line.split()
            for line in lines
            if script in line and "--check-available" not in line
        ]
        self.assertEqual(len(runs), 1, result.stdout + result.stderr + str(lines))
        return runs[0]

    def test_the_runner_forwards_gateway_checkout_to_the_billable_checker(self) -> None:
        self.assertNotIn("--agentgateway-dir", self.runner_args("agent-proxy"))
        args = self.runner_args("agent-proxy", "--agentgateway-dir", "/tmp/gateway")
        self.assertEqual(args[args.index("--agentgateway-dir") + 1], "/tmp/gateway")

    def test_the_runner_forwards_replace_existing_only_when_asked(self) -> None:
        for suite in ("egress-sidecar", "copilot-egress", "colima", "security"):
            with self.subTest(suite=suite):
                self.assertNotIn("--replace-existing", self.runner_args(suite))
                self.assertIn(
                    "--replace-existing",
                    self.runner_args(suite, "--replace-existing"),
                )

    def test_the_security_suite_refuses_an_existing_sidecar_unless_asked(self) -> None:
        source = (ROOT / "scripts/security_e2e/test_network.py").read_text()
        fixture = source[source.index("def sidecar(sandbox, request):") :]
        fixture = fixture[: fixture.index("def reached(")]
        self.assertIn('getoption("--replace-existing")', fixture)
        self.assertIn("assert existing is None or replace", fixture)
        # The replacement is an explicit `down` before the first launch.
        self.assertLess(fixture.index('cli("down"'), fixture.index("yield fixture"))
        conftest = (ROOT / "scripts/security_e2e/conftest.py").read_text()
        self.assertIn('"--replace-existing"', conftest)
