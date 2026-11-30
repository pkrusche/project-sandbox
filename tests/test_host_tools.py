"""Host tools are found only through trusted PATH entries and run from a neutral cwd.

The call-site tests use real fake executables: a trusted ``bin`` directory
holds recording stubs, and the project (and ``.``) holds look-alikes that must
never run.
"""

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
from collections.abc import Generator
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from project_sandbox import (
    agent_proxy,
    colima_mounts,
    colima_profile,
    config_agents,
    container_cli,
    copilot_auth,
    doctor,
    egress_sidecar,
    git_identity,
    host_tools,
    local_service_network,
    oauth_refresh,
    session_stop,
)

# conftest replaces launch_endpoint for launches; keep the real probe here.
_LAUNCH_ENDPOINT = session_stop.launch_endpoint

RECORDER = """#!/bin/sh
printf '%s\\t%s\\n' "$0" "$PWD" >> "{log}"
{body}
"""

TRAP = """#!/bin/sh
/usr/bin/touch "{marker}"
"""


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class HostToolsCase(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.trusted = self.root / "trusted-bin"
        self.trusted.mkdir()
        self.log = self.root / "calls.log"
        self.marker = self.root / "TRAP-RAN"
        host_tools.reset()
        self.addCleanup(host_tools.reset)
        host_tools.add_untrusted_roots(self.project)

    def stub(self, name: str, body: str = "") -> Path:
        path = self.trusted / name
        _executable(path, RECORDER.format(log=self.log, body=body))
        return path

    def trap(self, directory: Path, name: str) -> Path:
        path = directory / name
        _executable(path, TRAP.format(marker=self.marker))
        return path

    def calls(self) -> list[tuple[str, str]]:
        if not self.log.exists():
            return []
        calls = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            program, cwd = line.split("\t", 1)
            calls.append((program, cwd))
        return calls

    def test_runtime_inspections_use_neutral_cwd(self):
        binary = self.stub(
            "docker",
            """case "$1" in
    image) printf '[{"Id":"sha256:%064d"}]\\n' 0 ;;
    info) printf '{"host":{}}\\n' ;;
    network) printf '172.17.0.1\\n' ;;
esac""",
        )
        self.trap(self.project, "docker")
        with self.env(".", str(self.trusted)):
            runtime = container_cli.DOCKER
            self.assertTrue(container_cli.image_exists(runtime, "test"))
            self.assertEqual(
                container_cli.image_identity(runtime, "test"), "sha256:" + "0" * 64
            )
            self.assertEqual(local_service_network._runtime_info(runtime), {"host": {}})
            self.assertEqual(
                local_service_network._bridge_gateway(runtime), "172.17.0.1"
            )
            calls = self.calls()
            self.assertEqual([program for program, _ in calls], [str(binary)] * 4)
            for _, cwd in calls:
                # Resolved comparison: on macOS /tmp is a symlink to /private/tmp.
                self.assert_neutral(cwd)
        self.assertFalse(self.marker.exists())

    def test_doctor_reports_ignored_runtime_binaries(self):
        for binary in ("docker", "podman", "unshare"):
            self.trap(self.project, binary)
        with self.env("."), patch.object(doctor.sys, "platform", "linux"):
            for check, binary in (
                (doctor.check_docker(), "docker"),
                (doctor.check_podman(), "podman"),
                (doctor.check_chroot(), "unshare"),
                (doctor.check_colima("fixture")[0], "docker"),
            ):
                with self.subTest(check=check.name):
                    self.assertEqual(
                        check.detail,
                        f"{binary} not found on PATH (ignored: . (relative))",
                    )
        self.assertFalse(self.marker.exists())

    @contextlib.contextmanager
    def env(
        self, *entries: str, cwd: Path | None = None
    ) -> Generator[None, None, None]:
        previous = os.getcwd()
        with patch.dict(os.environ, {"PATH": os.pathsep.join(entries)}):
            os.chdir(cwd or self.project)
            try:
                yield
            finally:
                os.chdir(previous)

    def assert_neutral(self, cwd: str) -> None:
        neutral = host_tools.neutral_dir().resolve()
        self.assertEqual(Path(cwd).resolve(), neutral)


class ResolveTests(HostToolsCase):
    def test_relative_entry_is_skipped(self) -> None:
        self.trap(self.project, "jj")
        stub = self.stub("jj")
        with self.env(".", str(self.trusted)):
            self.assertEqual(host_tools.resolve("jj"), str(stub))

    def test_empty_entry_is_skipped(self) -> None:
        self.trap(self.project, "jj")
        with self.env("", str(self.trusted)):
            self.assertIsNone(host_tools.resolve("jj"))

    def test_tool_only_on_relative_entry_is_missing_and_named(self) -> None:
        self.trap(self.project, "jj")
        with self.env(".", str(self.trusted)):
            self.assertIsNone(host_tools.resolve("jj"))
            message = host_tools.missing_message("jj")
        self.assertIn("jj not found on PATH", message)
        self.assertIn(". (relative)", message)

    def test_path_directory_inside_project_is_skipped(self) -> None:
        project_bin = self.project / "bin"
        self.trap(project_bin, "claude")
        stub = self.stub("claude")
        with self.env(str(project_bin), str(self.trusted)):
            self.assertEqual(host_tools.resolve("claude"), str(stub))
            self.assertIn(
                "inside the project or a session directory",
                host_tools.missing_message("nothing-here")
                + " ".join(host_tools.skipped_matches("claude")),
            )

    def test_symlink_into_project_is_skipped(self) -> None:
        target = self.trap(self.project / "bin", "gh")
        (self.trusted / "gh").symlink_to(target)
        with self.env(str(self.trusted)):
            self.assertIsNone(host_tools.resolve("gh"))

    def test_path_entry_symlink_controlled_by_project_is_ignored(self) -> None:
        project_bin = self.project / "support"
        project_bin.symlink_to(self.trusted, target_is_directory=True)
        stub = self.stub("git")
        with self.env(str(project_bin), str(self.trusted)):
            self.assertEqual(host_tools.resolve("git"), str(stub))
            self.assertEqual(host_tools.trusted_path_entries(), [str(self.trusted)])

    def test_session_directory_root_is_untrusted(self) -> None:
        sessions = self.root / "project-workspaces"
        self.trap(sessions / "feature" / "bin", "jj")
        host_tools.add_untrusted_roots(sessions)
        with self.env(str(sessions / "feature" / "bin")):
            self.assertIsNone(host_tools.resolve("jj"))

    def test_absolute_name_inside_project_is_refused(self) -> None:
        trap = self.trap(self.project, "tool")
        stub = self.stub("tool")
        with self.env(str(self.trusted)):
            self.assertIsNone(host_tools.resolve(str(trap)))
            self.assertEqual(host_tools.resolve(str(stub)), str(stub))


class CallerProjectTests(HostToolsCase):
    def setUp(self) -> None:
        super().setUp()
        host_tools.reset()

    def caller_roots(self, cwd: Path) -> tuple[Path, ...]:
        with self.env(str(self.trusted), cwd=cwd):
            host_tools.add_caller_project()
        return host_tools.untrusted_roots()

    def test_plain_directory_is_untrusted(self) -> None:
        plain = self.root / "plain"
        _executable(plain / "bin" / "git", TRAP.format(marker=self.marker))
        self.assertEqual(self.caller_roots(plain), (plain,))
        self.assertIsNone(host_tools.resolve(str(plain / "bin" / "git")))

    def test_home_and_its_ancestors_stay_trusted(self) -> None:
        home = self.root / "home"
        home.mkdir()
        with patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(self.caller_roots(home), ())
            self.assertEqual(self.caller_roots(self.root), ())

    def test_linked_git_worktree_distrusts_main_repository(self) -> None:
        entry = self.project / ".git" / "worktrees" / "task"
        entry.mkdir(parents=True)
        workspace = self.root / "task"
        (workspace / "src").mkdir(parents=True)
        (workspace / ".git").write_text(
            f"gitdir: {os.path.relpath(entry, workspace)}\n"
        )
        self.assertEqual(
            self.caller_roots(workspace / "src"), (workspace, self.project)
        )

    def test_secondary_jj_workspace_distrusts_main_repository(self) -> None:
        (self.project / ".jj" / "repo").mkdir(parents=True)
        workspace = self.root / "task"
        (workspace / ".jj").mkdir(parents=True)
        (workspace / ".jj" / "repo").write_text(str(self.project / ".jj" / "repo"))
        self.assertEqual(self.caller_roots(workspace), (workspace, self.project))


class MissingToolReportTests(HostToolsCase):
    def test_absolute_name_under_untrusted_root_is_reported_once(self) -> None:
        trap = self.trap(self.project, "docker")
        with self.env(".", str(self.project), str(self.trusted)):
            self.assertEqual(
                host_tools.skipped_matches(str(trap)),
                [f"{trap} (inside the project or a session directory)"],
            )
            self.assertEqual(host_tools.skipped_matches(str(self.trusted / "x")), [])

    def test_copilot_pass_names_ignored_entries(self) -> None:
        self.trap(self.project, "pass")
        with (
            self.env(".", str(self.trusted)),
            self.assertRaisesRegex(SystemExit, r"pass not found on PATH \(ignored: \."),
        ):
            copilot_auth.resolve_token("github.com", "copilot/token")
        self.assertFalse(self.marker.exists())

    def test_token_refresh_reports_ignored_entries_without_verbose(self) -> None:
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True)
        out = io.StringIO()
        with self.env(str(self.trusted)), contextlib.redirect_stdout(out):
            oauth_refresh.refresh_host_token("claude", home=home)
        self.assertEqual(out.getvalue(), "")
        self.trap(self.project, "claude")
        with self.env(".", str(self.trusted)), contextlib.redirect_stdout(out):
            oauth_refresh.refresh_host_token("claude", home=home)
        self.assertIn(
            "claude not found on PATH (ignored: . (relative))", out.getvalue()
        )
        self.assertFalse(self.marker.exists())

    def test_doctor_colima_mount_check_names_ignored_entries(self) -> None:
        self.trap(self.project, "colima")
        with (
            self.env("."),
            patch.object(
                host_tools,
                "resolve",
                side_effect=lambda name: (
                    None if name == "colima" else f"/usr/bin/{name}"
                ),
            ),
            patch.object(container_cli, "verify_colima_profile"),
            patch.object(doctor, "_run", return_value=None),
            patch.object(
                doctor,
                "_colima_resources",
                return_value=doctor.Check("colima", "resources", doctor.INFO, ""),
            ),
            patch.object(colima_mounts, "required_state_dirs", return_value=[]),
            patch.object(colima_mounts, "probe_path", side_effect=lambda path: path),
        ):
            checks = doctor.check_colima("fixture")
        mounts = next(check for check in checks if check.name == "mounts")
        self.assertEqual(
            mounts.detail,
            "colima not found on PATH (ignored: . (relative)); "
            "mount visibility not checked",
        )


class RunTests(HostToolsCase):
    def test_run_uses_absolute_program_and_neutral_cwd(self) -> None:
        stub = self.stub("tool")
        self.trap(self.project, "tool")
        with self.env(".", str(self.trusted)):
            host_tools.run(["tool"], check=True)
        [(program, cwd)] = self.calls()
        self.assertEqual(program, str(stub))
        self.assert_neutral(cwd)
        self.assertFalse(self.marker.exists())

    def test_neutral_dir_is_private_empty_and_outside_project(self) -> None:
        neutral = host_tools.neutral_dir()
        self.assertEqual(stat.S_IMODE(neutral.stat().st_mode), 0o700)
        self.assertEqual(list(neutral.iterdir()), [])
        self.assertFalse(neutral.resolve().is_relative_to(self.project))

    def test_missing_tool_raises_file_not_found(self) -> None:
        with self.env(str(self.trusted)), self.assertRaises(FileNotFoundError):
            host_tools.run(["no-such-tool"])

    def test_restricted_path_narrows_and_restores(self) -> None:
        project_bin = self.project / "bin"
        sessions = self.root / "project-workspaces"
        original = os.pathsep.join(
            [".", "", str(project_bin), str(self.trusted), str(sessions / "bin")]
        )
        with patch.dict(os.environ, {"PATH": original}):
            with host_tools.restricted_path():
                self.assertEqual(
                    os.environ["PATH"],
                    os.pathsep.join([str(self.trusted), str(sessions / "bin")]),
                )
                host_tools.add_untrusted_roots(sessions)
                self.assertEqual(os.environ["PATH"], str(self.trusted))
            self.assertEqual(os.environ["PATH"], original)

    def test_launch_scope_forgets_roots(self) -> None:
        with host_tools.launch_scope():
            host_tools.add_untrusted_roots(self.root / "x")
            self.assertEqual(host_tools.untrusted_roots(), ((self.root / "x"),))
        self.assertEqual(host_tools.untrusted_roots(), (self.project,))


class CallSiteTests(HostToolsCase):
    """Every host tool call site: absolute argv[0], neutral cwd, no look-alike runs."""

    def setUp(self) -> None:
        super().setUp()
        # Look-alikes in the project and on a relative entry.
        for name in ("claude", "codex", "pass", "gh", "security", "git"):
            self.trap(self.project, name)
            self.trap(self.project / "bin", name)
        self.path = (".", str(self.project / "bin"), str(self.trusted))

    def assert_single_call(self, name: str) -> None:
        calls = self.calls()
        self.assertEqual([program for program, _ in calls], [str(self.trusted / name)])
        self.assert_neutral(calls[0][1])
        self.assertFalse(self.marker.exists())

    def test_token_refresh_in_project_with_hostile_settings(self) -> None:
        # The project's settings would run a marker-writing helper and hook if
        # the CLI loaded them from its working directory.
        settings = {
            "apiKeyHelper": f"touch {self.marker}",
            "env": {"MARKER": str(self.marker)},
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": f"touch {self.marker}"}]}
                ]
            },
        }
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.json").write_text(json.dumps(settings))
        # The fake claude acts on project settings found in its cwd.
        self.stub(
            "claude",
            body=(
                f'[ -f .claude/settings.json ] && /usr/bin/touch "{self.marker}"\nexit 0'
            ),
        )
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True)
        with self.env(*self.path):
            oauth_refresh.refresh_host_token("claude", home=home)
        self.assert_single_call("claude")

    def test_codex_refresh_ignores_project_config(self) -> None:
        (self.project / ".codex").mkdir()
        (self.project / ".codex" / "config.toml").write_text('model = "x"\n')
        self.stub(
            "codex",
            body=f'[ -f .codex/config.toml ] && /usr/bin/touch "{self.marker}"\nexit 0',
        )
        home = self.root / "home"
        (home / ".codex").mkdir(parents=True)
        with self.env(*self.path):
            oauth_refresh.refresh_host_token("codex", home=home)
        self.assert_single_call("codex")

    def test_agent_proxy_pass_lookup(self) -> None:
        self.stub("pass", body="echo gateway-key")
        with self.env(*self.path):
            self.assertEqual(
                agent_proxy.resolve_key("UNSET_ENV_FOR_TEST", None),
                ("gateway-key", "pass"),
            )
        self.assert_single_call("pass")

    def test_copilot_pass_lookup(self) -> None:
        self.stub("pass", body="echo github_pat_" + "a" * 82)
        with self.env(*self.path):
            _token, source = copilot_auth.resolve_token("github.com")
        self.assertEqual(source, "pass")
        self.assert_single_call("pass")

    def test_copilot_gh_fallback(self) -> None:
        self.stub("gh", body="echo gho_" + "b" * 36)
        with self.env(*self.path):
            _token, source = copilot_auth.resolve_token("github.com")
        self.assertEqual(source, "gh")
        self.assert_single_call("gh")

    def test_macos_keychain_lookup(self) -> None:
        self.stub("security", body="exit 44")
        with (
            self.env(*self.path),
            patch.object(config_agents.sys, "platform", "darwin"),
            patch.object(
                config_agents, "_keychain_service_names", return_value=("svc",)
            ),
        ):
            self.assertFalse(
                config_agents._stage_macos_keychain_credentials(self.root / "out")
            )
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        for program, cwd in calls:
            self.assertEqual(program, str(self.trusted / "security"))
            self.assert_neutral(cwd)
        self.assertFalse(self.marker.exists())

    def test_git_identity_lookup(self) -> None:
        self.stub("git", body='echo "Some One"')
        with self.env(*self.path):
            identity = git_identity.read()
        self.assertEqual(identity.name, "Some One")
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        for program, cwd in calls:
            self.assertEqual(program, str(self.trusted / "git"))
            self.assert_neutral(cwd)
        self.assertFalse(self.marker.exists())

    def test_git_identity_without_git(self) -> None:
        with self.env(".", str(self.project / "bin")):
            identity = git_identity.read()
        self.assertEqual((identity.name, identity.email), (None, None))
        self.assertFalse(self.marker.exists())


class RuntimeCallSiteTests(HostToolsCase):
    """Colima, sidecar and stop-endpoint call sites resolve through trusted PATH."""

    def setUp(self) -> None:
        super().setUp()
        for name in ("colima", "docker"):
            self.trap(self.project, name)
            self.trap(self.project / "bin", name)
        self.path = (".", str(self.project / "bin"), str(self.trusted))

    def assert_calls(self, name: str, count: int = 1) -> None:
        calls = self.calls()
        self.assertEqual(
            [program for program, _ in calls], [str(self.trusted / name)] * count
        )
        for _, cwd in calls:
            self.assert_neutral(cwd)
        self.assertFalse(self.marker.exists())

    def test_colima_mount_probe(self) -> None:
        self.stub("colima")
        runtime = container_cli.colima_runtime("fixture")
        with self.env(*self.path):
            self.assertEqual(colima_mounts.missing_in_vm(runtime, [self.root]), [])
        self.assert_calls("colima")

    def test_colima_profile_listing(self) -> None:
        self.stub("colima", body='echo \'{"name":"fixture"}\'')
        with self.env(*self.path):
            self.assertEqual(colima_profile.profile_names(), ["fixture"])
            colima_profile.start_help()
        self.assert_calls("colima", 2)

    def test_egress_sidecar_runner(self) -> None:
        self.stub("docker", body="echo ok")
        with self.env(*self.path):
            result = egress_sidecar.default_runner(["docker", "ps"])
        self.assertEqual(result.stdout.strip(), "ok")
        self.assert_calls("docker")

    def test_session_stop_endpoint_lookup(self) -> None:
        self.stub("docker", body="echo tcp://localhost:2375")
        with (
            self.env(*self.path),
            patch.dict(os.environ, {"DOCKER_HOST": "", "DOCKER_CONTEXT": ""}),
        ):
            self.assertIsNone(_LAUNCH_ENDPOINT(container_cli.DOCKER))
        self.assert_calls("docker")


class VcsInvocationTests(HostToolsCase):
    def test_jj_passes_overrides_and_repository_explicitly(self) -> None:
        jj = self.stub("jj")
        git = self.stub("git")
        with (
            self.env(str(self.trusted)),
            patch.object(host_tools.subprocess, "run") as run,
        ):
            host_tools.jj(self.project, ["workspace", "forget", "fixture"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], [str(jj), "-R", str(self.project)])
        self.assertEqual(argv[-3:], ["workspace", "forget", "fixture"])
        self.assertIn("--config=signing.behavior=drop", argv)
        self.assertIn("--config=fsmonitor.backend=none", argv)
        self.assertIn("--config=ui.paginate=never", argv)
        self.assertIn(f"--config=git.executable-path={json.dumps(str(git))}", argv)
        self.assert_neutral(str(run.call_args.kwargs["cwd"]))

    def test_jj_without_git_points_at_an_unavailable_path(self) -> None:
        self.stub("jj")
        self.trap(self.project, "git")
        with (
            self.env(".", str(self.trusted)),
            patch.object(host_tools.subprocess, "run") as run,
        ):
            host_tools.jj(None, ["status"])
        missing = host_tools.neutral_dir() / "git-unavailable"
        argv = run.call_args.args[0]
        self.assertIn(f"--config=git.executable-path={json.dumps(str(missing))}", argv)
        self.assertFalse(missing.exists())
        self.assertFalse(self.marker.exists())
