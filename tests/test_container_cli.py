import contextlib
import inspect
import io
import sys
import tempfile
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from unittest.mock import patch

from project_sandbox.container_cli import (
    APPLE_CONTAINER,
    CHROOT,
    DOCKER,
    PODMAN,
    MountSpec,
    _mount_arg,
    _run_quietable,
    build_chroot_argv,
    build_image,
    build_mount_specs,
    build_run_argv,
    build_stop_argv,
    ensure_system_started,
    image_exists,
    parse_mount,
    run,
    select_runtime,
)
from project_sandbox.git_identity import GitIdentity


class _CredentialMountArgs(TypedDict):
    project_abs: Path
    claude_cfg: Path
    codex_cfg: Path
    claude_credentials_dir: Path
    codex_credentials_dir: Path
    opencode_credentials_dir: Path
    pi_credentials_dir: Path


class ContainerCliTests(TestCase):
    def test_sessions_always_use_fresh_auto_removed_containers(self) -> None:
        for runtime in (APPLE_CONTAINER, DOCKER, PODMAN):
            with self.subTest(runtime=runtime.name):
                cmd = build_run_argv(
                    runtime=runtime,
                    image="project-sandbox:test",
                    project_abs=Path("/workspace"),
                    claude_cfg=Path("/config/claude/settings.json"),
                    codex_cfg=Path("/config/codex/config.toml"),
                    codex_credentials_dir=None,
                    identity=GitIdentity(None, None),
                    memory="8g",
                    cpus=4,
                    extra_mounts=[],
                    agent="bash",
                    firewall_enabled=True,
                    interactive=False,
                )
                self.assertEqual(cmd[:3], [runtime.binary, "run", "--rm"])

    def test_mount_builder_requires_explicit_agent_policy(self) -> None:
        parameter = inspect.signature(build_mount_specs).parameters["agent"]
        self.assertIs(parameter.default, inspect.Parameter.empty)

    def test_build_run_argv_adds_explicit_host_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmd = build_run_argv(
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                identity=GitIdentity(None, None),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="pi",
                firewall_enabled=True,
                interactive=False,
                add_hosts=["host.docker.internal:host-gateway"],
            )
        index = cmd.index("--add-host")
        self.assertEqual(cmd[index + 1], "host.docker.internal:host-gateway")

    def test_build_run_argv_passes_network_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def argv(**extra) -> list[str]:
                return build_run_argv(
                    runtime=PODMAN,
                    image="project-sandbox:test",
                    project_abs=root / "workspace",
                    claude_cfg=root / "claude/settings.json",
                    codex_cfg=root / "codex/config.toml",
                    codex_credentials_dir=None,
                    identity=GitIdentity(None, None),
                    memory="8g",
                    cpus=4,
                    extra_mounts=[],
                    agent="pi",
                    firewall_enabled=True,
                    interactive=False,
                    **extra,
                )

            default = argv()
            forwarded = argv(network="pasta:-4,-T,11434:11434")
        self.assertNotIn("--network", default)
        index = forwarded.index("--network")
        self.assertEqual(forwarded[index + 1], "pasta:-4,-T,11434:11434")
        # The option must precede the image, or podman passes it to the agent.
        self.assertLess(index, forwarded.index("project-sandbox:test"))

    def test_select_runtime_chroot_is_explicit_linux_only(self) -> None:
        with (
            patch("project_sandbox.container_cli.sys.platform", "linux"),
            patch(
                "project_sandbox.container_cli.host_tools.resolve",
                return_value="/usr/bin/unshare",
            ),
        ):
            self.assertEqual(select_runtime("chroot").binary, "/usr/bin/unshare")
        with patch("project_sandbox.container_cli.sys.platform", "darwin"):
            with self.assertRaisesRegex(SystemExit, "Linux only"):
                select_runtime("chroot", dry_run=True)

    def test_auto_never_selects_chroot(self) -> None:
        with (
            patch("project_sandbox.container_cli.sys.platform", "linux"),
            patch(
                "project_sandbox.container_cli.host_tools.resolve",
                side_effect=lambda binary: (
                    "/usr/bin/unshare" if binary == "unshare" else None
                ),
            ),
            self.assertRaisesRegex(SystemExit, "No supported container runtime"),
        ):
            select_runtime("auto")

    def test_chroot_argv_consumes_shared_mount_specs(self) -> None:
        root = Path("/tmp/layout")
        mounts = build_mount_specs(
            project_abs=root / "workspace",
            claude_cfg=root / "config/claude/settings.json",
            claude_credentials_dir=root / "secrets/claude",
            codex_cfg=root / "config/codex/config.toml",
            codex_credentials_dir=root / "secrets/codex",
            opencode_credentials_dir=None,
            agent="bash-headless",
            extra_mounts=[
                "type=bind,source=/tmp/prompt,target=/project-sandbox-prompt,readonly"
            ],
        )
        argv = build_chroot_argv(
            script=root / "run",
            jail_root=root / "root",
            mounts=mounts,
            agent="bash-headless",
            extra_env=("PROJECT_SANDBOX_PROMPT_FILE=/prompt",),
        )
        self.assertEqual(argv[:4], ["unshare", "--map-root-user", "--mount", "--"])
        self.assertIn(
            MountSpec((root / "workspace").resolve(strict=False), "/workspace"), mounts
        )
        self.assertIn("/project-sandbox-prompt", argv)
        self.assertEqual(
            argv[-3:],
            ["--", "bash-headless", "PROJECT_SANDBOX_PROMPT_FILE=/prompt"],
        )

    def test_chroot_bash_retains_all_credentials_and_purges_when_disabled(
        self,
    ) -> None:
        root = Path("/tmp/layout")
        common: _CredentialMountArgs = {
            "project_abs": root / "workspace",
            "claude_cfg": root / "config/claude/settings.json",
            "codex_cfg": root / "config/codex/config.toml",
            "claude_credentials_dir": root / "secrets/claude",
            "codex_credentials_dir": root / "secrets/codex",
            "opencode_credentials_dir": root / "secrets/opencode",
            "pi_credentials_dir": root / "secrets/pi",
        }

        for mode in ("bash", "bash-headless"):
            with self.subTest(mode=mode):
                mounts = build_mount_specs(**common, agent=mode)
                argv = build_chroot_argv(
                    script=root / "run",
                    jail_root=root / "root",
                    mounts=mounts,
                    agent=mode,
                )
                for agent in ("claude", "codex", "opencode", "pi"):
                    self.assertIn(f"/project-sandbox-secrets/{agent}", argv)
                    self.assertIn(
                        str((root / "secrets" / agent).resolve(strict=False)), argv
                    )

                purged_mounts = build_mount_specs(
                    **common, agent=mode, forward_credentials=False
                )
                purged_argv = build_chroot_argv(
                    script=root / "run",
                    jail_root=root / "root",
                    mounts=purged_mounts,
                    agent=mode,
                )
                self.assertFalse(
                    any("/project-sandbox-secrets/" in item for item in purged_argv)
                )

    def test_chroot_argv_rejects_target_outside_jail(self) -> None:
        with self.assertRaisesRegex(ValueError, "absolute jail path"):
            build_chroot_argv(
                script=Path("/tmp/run"),
                jail_root=Path("/tmp/root"),
                mounts=[MountSpec(Path("/tmp/source"), "../outside")],
            )

    def test_mount_parser_rejects_relative_target(self) -> None:
        with self.assertRaisesRegex(SystemExit, "absolute jail path"):
            build_mount_specs(
                project_abs=Path("/tmp/workspace"),
                claude_cfg=Path("/tmp/claude/settings.json"),
                claude_credentials_dir=None,
                codex_cfg=Path("/tmp/codex/config.toml"),
                codex_credentials_dir=None,
                opencode_credentials_dir=None,
                agent="bash",
                extra_mounts=["type=bind,source=/tmp/source,target=relative"],
            )

    def test_chroot_image_build_is_noop(self) -> None:
        with patch("project_sandbox.container_cli.subprocess.run") as run_mock:
            rc = build_image(
                runtime=CHROOT, context_dir=Path("/missing"), image_tag="unused"
            )
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()

    def test_chroot_is_not_a_container_runtime(self) -> None:
        self.assertFalse(CHROOT.is_container)
        for runtime in (DOCKER, PODMAN):
            self.assertTrue(runtime.is_container)

    def test_parse_mount_honors_docker_ro_shorthand(self) -> None:
        mount = parse_mount("type=bind,source=/x,target=/y,ro")
        self.assertTrue(mount.readonly)

    def test_parse_mount_honors_src_dst_aliases(self) -> None:
        mount = parse_mount("type=bind,src=/x,dst=/y")
        self.assertIsNone(mount.raw)
        self.assertEqual(mount.target, "/y")

    def test_parse_mount_passes_through_non_bind_mounts_unchanged(self) -> None:
        value = "type=tmpfs,target=/scratch"
        mount = parse_mount(value)
        self.assertEqual(mount.raw, value)
        self.assertEqual(_mount_arg(mount), value)

    def test_parse_mount_passes_through_unrecognized_bind_options_unchanged(
        self,
    ) -> None:
        value = "type=bind,source=/x,target=/y,bind-propagation=rshared"
        mount = parse_mount(value)
        self.assertEqual(mount.raw, value)
        self.assertEqual(_mount_arg(mount), value)

    def test_build_chroot_argv_rejects_raw_passthrough_mounts(self) -> None:
        with self.assertRaisesRegex(ValueError, "only supports bind mounts"):
            build_chroot_argv(
                script=Path("/tmp/run"),
                jail_root=Path("/tmp/root"),
                mounts=[parse_mount("type=tmpfs,target=/scratch")],
            )

    def test_build_chroot_argv_injects_git_identity_env(self) -> None:
        argv = build_chroot_argv(
            script=Path("/tmp/run"),
            jail_root=Path("/tmp/root"),
            mounts=[],
            identity=GitIdentity("Ada Lovelace", "ada@example.com"),
            agent="bash",
            extra_env=("PROJECT_SANDBOX_QUIET=1",),
        )
        self.assertIn("GIT_AUTHOR_NAME=Ada Lovelace", argv)
        self.assertIn("GIT_AUTHOR_EMAIL=ada@example.com", argv)
        self.assertIn("GIT_COMMITTER_NAME=Ada Lovelace", argv)
        # extra_env still arrives, after the identity vars.
        self.assertEqual(argv[-1], "PROJECT_SANDBOX_QUIET=1")

    def test_build_run_argv_uses_arg_list_for_headless_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmd = build_run_argv(
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=root / "claude-secrets",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                identity=GitIdentity("Ada Lovelace", "ada@example.com"),
                memory="8g",
                cpus=4,
                extra_mounts=[
                    "type=bind,source=/tmp/prompt.txt,target=/workspace/prompt,readonly"
                ],
                agent="claude-headless",
                firewall_enabled=True,
                interactive=False,
                extra_env=["PROJECT_SANDBOX_QUIET=1"],
            )

        self.assertNotIn("-it", cmd)
        self.assertIn("--cap-add", cmd)
        self.assertIn("NET_ADMIN", cmd)
        self.assertIn("PROJECT_SANDBOX_QUIET=1", cmd)
        self.assertNotIn("CLAUDE_CONFIG_DIR=/home/agent/.claude", cmd)
        self.assertIn("CLAUDE_SECURESTORAGE_CONFIG_DIR=/home/agent/.claude", cmd)
        self.assertIn("OPENSPEC_TELEMETRY=0", cmd)
        self.assertIn(
            f"type=bind,source={(root / 'claude').resolve(strict=False)},target=/project-sandbox-config/claude,readonly",
            cmd,
        )
        self.assertIn(
            f"type=bind,source={(root / 'claude-secrets').resolve(strict=False)},target=/project-sandbox-secrets/claude,readonly",
            cmd,
        )
        self.assertIn(
            f"type=bind,source={(root / 'codex').resolve(strict=False)},target=/project-sandbox-config/codex,readonly",
            cmd,
        )
        self.assertNotIn(
            f"type=bind,source={(root / 'claude/settings.json').resolve(strict=False)},target=/home/agent/.claude/settings.json,readonly",
            cmd,
        )
        self.assertEqual(
            cmd[-3:], ["project-sandbox:test", "project-sandbox-run", "claude-headless"]
        )

    def test_build_run_argv_mounts_only_selected_agent_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_secrets = root / "secrets" / "codex"
            opencode_secrets = root / "secrets" / "opencode"
            pi_secrets = root / "secrets" / "pi"

            cmd = build_run_argv(
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=root / "claude-secrets",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=codex_secrets,
                opencode_credentials_dir=opencode_secrets,
                pi_credentials_dir=pi_secrets,
                identity=GitIdentity("Ada Lovelace", "ada@example.com"),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="opencode",
                firewall_enabled=False,
                interactive=True,
            )

        self.assertIn(
            f"type=bind,source={opencode_secrets.resolve(strict=False)},target=/project-sandbox-secrets/opencode,readonly",
            cmd,
        )
        secret_mounts = [item for item in cmd if "/project-sandbox-secrets/" in item]
        self.assertEqual(len(secret_mounts), 1)
        # Pi has no baked config file, so no /project-sandbox-config/pi mount.
        self.assertNotIn("/project-sandbox-config/pi", "".join(cmd))

    def test_mount_builder_filters_overbroad_credentials_by_runtime_agent(self) -> None:
        root = Path("/tmp/layout")
        common: _CredentialMountArgs = {
            "project_abs": root / "workspace",
            "claude_cfg": root / "config/claude/settings.json",
            "codex_cfg": root / "config/codex/config.toml",
            "claude_credentials_dir": root / "secrets/claude",
            "codex_credentials_dir": root / "secrets/codex",
            "opencode_credentials_dir": root / "secrets/opencode",
            "pi_credentials_dir": root / "secrets/pi",
        }
        for agent in ("claude", "codex", "opencode", "pi"):
            for mode in (agent, f"{agent}-headless"):
                with self.subTest(mode=mode):
                    mounts = build_mount_specs(**common, agent=mode)
                    secret_targets = {
                        mount.target
                        for mount in mounts
                        if mount.target.startswith("/project-sandbox-secrets/")
                    }
                    self.assertEqual(
                        secret_targets, {f"/project-sandbox-secrets/{agent}"}
                    )

        for mode in ("bash", "bash-headless"):
            with self.subTest(mode=mode):
                mounts = build_mount_specs(**common, agent=mode)
                secret_targets = {
                    mount.target
                    for mount in mounts
                    if mount.target.startswith("/project-sandbox-secrets/")
                }
                self.assertEqual(
                    secret_targets,
                    {
                        f"/project-sandbox-secrets/{name}"
                        for name in ("claude", "codex", "opencode", "pi")
                    },
                )

    def test_build_run_argv_mounts_pi_config_only_when_pi_cfg_given(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pi_cfg = root / "pi" / "models.json"

            cmd = build_run_argv(
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                pi_cfg=pi_cfg,
                identity=GitIdentity("Ada Lovelace", "ada@example.com"),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="pi",
                firewall_enabled=False,
                interactive=True,
            )

        self.assertIn(
            f"type=bind,source={pi_cfg.parent.resolve(strict=False)},"
            "target=/project-sandbox-config/pi,readonly",
            cmd,
        )

    def test_build_mount_specs_omits_pi_config_mount_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mounts = build_mount_specs(
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=None,
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                opencode_credentials_dir=None,
                agent="pi",
            )
        self.assertFalse(any(m.target == "/project-sandbox-config/pi" for m in mounts))

    def test_no_forward_credentials_omits_secrets_but_keeps_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmd = build_run_argv(
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=root / "claude-secrets",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=root / "codex-secrets",
                opencode_credentials_dir=root / "opencode-secrets",
                pi_credentials_dir=root / "pi-secrets",
                identity=GitIdentity("Ada Lovelace", "ada@example.com"),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="claude",
                firewall_enabled=False,
                interactive=True,
                forward_credentials=False,
            )

        # No staged host tokens are forwarded...
        self.assertNotIn("/project-sandbox-secrets/claude,readonly", "".join(cmd))
        self.assertNotIn("/project-sandbox-secrets/codex,readonly", "".join(cmd))
        self.assertNotIn("/project-sandbox-secrets/opencode,readonly", "".join(cmd))
        self.assertNotIn("/project-sandbox-secrets/pi,readonly", "".join(cmd))
        # ...but generated, non-secret config still is.
        self.assertIn(
            f"type=bind,source={(root / 'claude').resolve(strict=False)},target=/project-sandbox-config/claude,readonly",
            cmd,
        )
        self.assertIn(
            f"type=bind,source={(root / 'codex').resolve(strict=False)},target=/project-sandbox-config/codex,readonly",
            cmd,
        )

    def test_build_image_can_use_generated_dockerfile_with_project_context(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = root / ".project-sandbox"
            context.mkdir()
            out = io.StringIO()

            with contextlib.redirect_stdout(out):
                rc = build_image(
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    build_context=root,
                    dockerfile_path=context / "Dockerfile",
                    dry_run=True,
                )

        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().strip(),
            f"cd {root.resolve()} && container build -t project-sandbox:test "
            "-f .project-sandbox/Dockerfile .",
        )

    @patch("project_sandbox.container_cli.host_build_identity", return_value=None)
    def test_build_image_uses_selected_docker_runtime(self, _identity) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = root / ".project-sandbox"
            context.mkdir()
            out = io.StringIO()

            with contextlib.redirect_stdout(out):
                rc = build_image(
                    runtime=DOCKER,
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    build_context=root,
                    dockerfile_path=context / "Dockerfile",
                    dry_run=True,
                )

        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().strip(),
            f"cd {root.resolve()} && docker build -t project-sandbox:test "
            "-f .project-sandbox/Dockerfile .",
        )

    @patch("project_sandbox.container_cli.host_build_identity", return_value=None)
    def test_build_image_appends_build_args_and_redacts_preview(
        self, _identity
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp)
            build_args = ["--build-arg", "http_proxy=http://proxy.example:3128"]
            with patch(
                "project_sandbox.container_cli._run_quietable", return_value=0
            ) as run:
                rc = build_image(
                    runtime=DOCKER,
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    build_args=build_args,
                )
            self.assertEqual(rc, 0)
            argv = run.call_args.args[0]
            self.assertEqual(argv[-3:], [*build_args, "."])

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                build_image(
                    runtime=DOCKER,
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    build_args=build_args,
                    preview_build_args=["--build-arg", "http_proxy=<redacted>"],
                    dry_run=True,
                )
        self.assertIn("--build-arg 'http_proxy=<redacted>' .", out.getvalue())
        self.assertNotIn("proxy.example", out.getvalue())

    @patch("project_sandbox.container_cli.os.getgid", return_value=2345)
    @patch("project_sandbox.container_cli.os.getuid", return_value=1234)
    @patch("project_sandbox.container_cli.sys.platform", "linux")
    def test_build_image_matches_linux_host_identity(self, _getuid, _getgid) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = build_image(
                    runtime=DOCKER,
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    dry_run=True,
                )

        self.assertEqual(rc, 0)
        self.assertIn(
            "--build-arg AGENT_UID=1234 --build-arg AGENT_GID=2345",
            out.getvalue(),
        )

    @patch("project_sandbox.container_cli.os.getgid", return_value=4567)
    @patch("project_sandbox.container_cli.os.getuid", return_value=3456)
    @patch("project_sandbox.container_cli.sys.platform", "linux")
    def test_podman_build_matches_linux_host_identity(self, _getuid, _getgid) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = build_image(
                    runtime=PODMAN,
                    context_dir=Path(tmp),
                    image_tag="project-sandbox:test",
                    dry_run=True,
                )

        self.assertEqual(rc, 0)
        self.assertIn(
            "podman build -t project-sandbox:test"
            " -f Dockerfile --format docker --build-arg AGENT_UID=3456"
            " --build-arg AGENT_GID=4567 .",
            out.getvalue(),
        )

    def test_podman_build_passes_the_requested_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                build_image(
                    runtime=PODMAN,
                    context_dir=Path(tmp),
                    image_tag="project-sandbox:test",
                    network="pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1",
                    dry_run=True,
                )
        self.assertIn(
            "--format docker --network pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1",
            out.getvalue(),
        )

    @patch("project_sandbox.container_cli.os.getgid", return_value=0)
    @patch("project_sandbox.container_cli.os.getuid", return_value=1234)
    @patch("project_sandbox.container_cli.sys.platform", "linux")
    def test_build_image_matches_host_gid_zero(self, _getuid, _getgid) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = build_image(
                    runtime=DOCKER,
                    context_dir=Path(tmp),
                    image_tag="project-sandbox:test",
                    dry_run=True,
                )

        self.assertEqual(rc, 0)
        self.assertIn(
            "--build-arg AGENT_UID=1234 --build-arg AGENT_GID=0",
            out.getvalue(),
        )

    def test_build_image_runs_from_the_build_context_dir(self) -> None:
        # apple/container mounts the working directory as the BuildKit context,
        # so the build must run with cwd set to the build context — otherwise
        # COPY instructions resolve against whatever cwd the caller happened to
        # have and fail with "<file>: not found".
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp) / ".project-sandbox"
            context.mkdir()
            with patch("project_sandbox.container_cli.subprocess.run") as run_mock:
                run_mock.return_value.returncode = 0
                rc = build_image(
                    context_dir=context,
                    image_tag="project-sandbox:test",
                    build_context=context,
                    dockerfile_path=context / "Dockerfile",
                    verbose=True,
                )

        self.assertEqual(rc, 0)
        self.assertEqual(run_mock.call_args.kwargs["cwd"], str(context.resolve()))
        # Context must be passed as "." (apple/container ignores absolute paths).
        self.assertEqual(run_mock.call_args.args[0][-1], ".")

    def test_image_exists_inspects_tag_and_maps_returncode(self) -> None:
        with patch("project_sandbox.container_cli.host_tools.run") as run_mock:
            run_mock.return_value.returncode = 0
            self.assertTrue(image_exists(DOCKER, "project-sandbox:test"))
        self.assertEqual(
            run_mock.call_args.args[0],
            ["docker", "image", "inspect", "project-sandbox:test"],
        )

    def test_image_exists_false_on_nonzero_exit(self) -> None:
        with patch("project_sandbox.container_cli.host_tools.run") as run_mock:
            run_mock.return_value.returncode = 1
            self.assertFalse(image_exists(DOCKER, "project-sandbox:missing"))

    def test_image_exists_false_when_binary_absent(self) -> None:
        with patch(
            "project_sandbox.container_cli.host_tools.run",
            side_effect=FileNotFoundError,
        ):
            self.assertFalse(image_exists(PODMAN, "project-sandbox:test"))

    def test_image_exists_dry_run_does_not_invoke_runtime(self) -> None:
        with patch("project_sandbox.container_cli.host_tools.run") as run_mock:
            self.assertFalse(image_exists(DOCKER, "project-sandbox:test", dry_run=True))
        run_mock.assert_not_called()

    def test_build_run_argv_uses_selected_podman_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmd = build_run_argv(
                runtime=PODMAN,
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=root / "claude-secrets",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                identity=GitIdentity(None, None),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="bash",
                firewall_enabled=False,
                interactive=True,
            )

        self.assertEqual(cmd[:2], ["podman", "run"])
        self.assertIn("-it", cmd)
        self.assertNotIn("--cap-add", cmd)

    def _run_argv(self, runtime) -> list[str]:
        root = Path("/tmp/ps-test")
        return build_run_argv(
            runtime=runtime,
            image="project-sandbox:test",
            project_abs=root / "workspace",
            claude_cfg=root / "claude/settings.json",
            claude_credentials_dir=root / "claude-secrets",
            codex_cfg=root / "codex/config.toml",
            codex_credentials_dir=None,
            identity=GitIdentity(None, None),
            memory="8g",
            cpus=4,
            extra_mounts=[],
            agent="bash",
            firewall_enabled=False,
            interactive=False,
        )

    @patch("project_sandbox.container_cli.os.getgid", return_value=1000)
    @patch("project_sandbox.container_cli.os.getuid", return_value=1000)
    @patch("project_sandbox.container_cli.sys.platform", "linux")
    def test_rootless_podman_run_keeps_host_uid(self, _getuid, _getgid) -> None:
        self.assertIn("--userns=keep-id", self._run_argv(PODMAN))
        self.assertNotIn("--userns=keep-id", self._run_argv(DOCKER))

    @patch("project_sandbox.container_cli.os.getgid", return_value=0)
    @patch("project_sandbox.container_cli.os.getuid", return_value=0)
    @patch("project_sandbox.container_cli.sys.platform", "linux")
    def test_root_podman_run_does_not_use_keep_id(self, _getuid, _getgid) -> None:
        self.assertNotIn("--userns=keep-id", self._run_argv(PODMAN))

    def test_docker_runtime_does_not_start_apple_system_service(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ensure_system_started(runtime=DOCKER, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")

    def test_select_runtime_prefers_docker_on_linux_auto(self) -> None:
        def fake_which(binary: str) -> str | None:
            return f"/usr/bin/{binary}" if binary == "docker" else None

        with (
            patch("project_sandbox.container_cli.sys.platform", "linux"),
            patch(
                "project_sandbox.container_cli.host_tools.resolve",
                side_effect=fake_which,
            ),
        ):
            runtime = select_runtime("auto")

        self.assertEqual(runtime.argv("info"), ["/usr/bin/docker", "info"])

    def test_select_runtime_dry_run_does_not_require_binary(self) -> None:
        with patch(
            "project_sandbox.container_cli.host_tools.resolve", return_value=None
        ):
            runtime = select_runtime("podman", dry_run=True)
        self.assertEqual(runtime, PODMAN)

    def _select_podman(self, requested: str, info: SimpleNamespace):
        with (
            patch("project_sandbox.container_cli.sys.platform", "linux"),
            patch(
                "project_sandbox.container_cli.host_tools.resolve",
                side_effect=lambda b: "/usr/bin/podman" if b == "podman" else None,
            ),
            patch(
                "project_sandbox.container_cli.subprocess.run", return_value=info
            ) as run,
        ):
            return select_runtime(requested), run

    def test_select_runtime_accepts_rootless_podman(self) -> None:
        for requested in ("podman", "auto"):
            with self.subTest(requested=requested):
                runtime, run = self._select_podman(
                    requested, SimpleNamespace(returncode=0, stdout="true\n")
                )
                self.assertEqual(runtime.binary, "/usr/bin/podman")
                self.assertIn("{{.Host.Security.Rootless}}", run.call_args.args[0])

    def test_select_runtime_refuses_rootful_or_unknown_podman(self) -> None:
        for requested in ("podman", "auto"):
            for info, message in (
                (SimpleNamespace(returncode=0, stdout="false\n"), "rootful"),
                (SimpleNamespace(returncode=125, stdout=""), "Could not determine"),
            ):
                with (
                    self.subTest(requested=requested, message=message),
                    self.assertRaisesRegex(SystemExit, message),
                ):
                    self._select_podman(requested, info)

    def test_select_runtime_explicit_missing_binary_raises(self) -> None:
        with patch(
            "project_sandbox.container_cli.host_tools.resolve", return_value=None
        ):
            with self.assertRaises(SystemExit) as raised:
                select_runtime("docker")
        self.assertIn("docker not found", str(raised.exception))

    def test_run_quietable_swallows_output_on_success(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = _run_quietable(["sh", "-c", "echo hello"], verbose=False)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    def test_run_quietable_surfaces_output_on_failure(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = _run_quietable(["sh", "-c", "echo oops >&2; exit 7"], verbose=False)
        self.assertEqual(rc, 7)
        self.assertIn("oops", err.getvalue())

    def test_run_quietable_returns_127_when_container_not_on_path_verbose(self) -> None:
        out = io.StringIO()
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with contextlib.redirect_stdout(out):
                rc = _run_quietable(["container", "system", "start"], verbose=True)
        self.assertEqual(rc, 127)
        self.assertIn("container not found on PATH", out.getvalue())

    def test_run_quietable_returns_127_when_container_not_on_path_quiet(self) -> None:
        out = io.StringIO()
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with contextlib.redirect_stdout(out):
                rc = _run_quietable(
                    ["container", "build", "-t", "x", "."], verbose=False
                )
        self.assertEqual(rc, 127)
        self.assertIn("container not found on PATH", out.getvalue())

    def test_build_stop_argv_uses_bounded_graceful_stop(self) -> None:
        argv = build_stop_argv(DOCKER, "project-sandbox-abc123")
        self.assertEqual(
            argv, ["docker", "stop", "--time", "5", "project-sandbox-abc123"]
        )

    def test_build_stop_argv_honours_custom_grace_and_runtime(self) -> None:
        argv = build_stop_argv(PODMAN, "project-sandbox-xyz", grace=12)
        self.assertEqual(argv[0], "podman")
        self.assertIn("stop", argv)
        self.assertIn("--time", argv)
        self.assertIn("12", argv)
        self.assertIn("project-sandbox-xyz", argv)
        self.assertNotIn("kill", argv)

    def test_run_returns_127_when_container_not_on_path(self) -> None:
        out = io.StringIO()
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with contextlib.redirect_stdout(out):
                rc = run(["container", "run", "--rm", "some-image", "cmd"])
        self.assertEqual(rc, 127)
        self.assertIn("container not found on PATH", out.getvalue())

    def test_run_helpers_use_neutral_cwd_and_report_ignored_path_entries(
        self,
    ) -> None:
        from project_sandbox import host_tools

        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            run(["docker", "run", "image"])
            _run_quietable(["container", "system", "start"], verbose=True)
            _run_quietable(["docker", "build", "."], verbose=False, cwd="/ctx")
        cwds = [call.kwargs["cwd"] for call in mock_run.call_args_list]
        self.assertEqual(
            cwds,
            [host_tools.neutral_dir(), str(host_tools.neutral_dir()), "/ctx"],
        )
        with patch("subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value.poll.return_value = 0
            with patch("project_sandbox.session.wait", return_value=0):
                run(["docker", "run", "image"], on_started=lambda: None)
        self.assertEqual(popen.call_args.kwargs["cwd"], host_tools.neutral_dir())
        out = io.StringIO()
        with (
            patch("subprocess.run", side_effect=FileNotFoundError),
            patch.object(
                host_tools, "missing_message", return_value="docker not found (ignored)"
            ),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(run(["docker", "run", "image"]), 127)
            self.assertEqual(_run_quietable(["docker", "x"], verbose=True), 127)
        self.assertEqual(out.getvalue().count("docker not found (ignored)"), 2)

    def test_run_without_env_inherits_parent_environment(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            rc = run(["docker", "run", "image"])
        self.assertEqual(rc, 0)
        self.assertIsNone(mock_run.call_args.kwargs["env"])

    def test_run_merges_extra_env_without_leaking_into_argv(self) -> None:
        import os

        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            argv = ["docker", "run", "--env", "MY_SECRET", "image"]
            rc = run(argv, env={"MY_SECRET": "top-secret-value"})

        self.assertEqual(rc, 0)
        called_argv, called_kwargs = mock_run.call_args.args, mock_run.call_args.kwargs
        self.assertEqual(called_argv[0], argv)
        self.assertFalse(any("top-secret-value" in token for token in called_argv[0]))
        merged_env = called_kwargs["env"]
        self.assertEqual(merged_env["MY_SECRET"], "top-secret-value")
        # The rest of the parent environment must still be present.
        self.assertEqual(merged_env.get("PATH"), os.environ.get("PATH"))


class NodeNpmRunArgvTests(TestCase):
    def _argv(self, runtime, **kwargs) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            return build_run_argv(
                runtime=runtime,
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=None,
                identity=GitIdentity(None, None),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent="bash",
                firewall_enabled=True,
                interactive=False,
                **kwargs,
            )

    def test_tmpfs_and_shm_size_per_runtime(self) -> None:
        expected = {
            DOCKER: "/workspace/node_modules:rw,exec,mode=1777",
            PODMAN: "/workspace/node_modules:rw,exec,mode=1777,notmpcopyup",
            APPLE_CONTAINER: "/workspace/node_modules",
        }
        for runtime, tmpfs in expected.items():
            with self.subTest(runtime=runtime.name):
                cmd = self._argv(runtime, shm_size="2g", node_modules_tmpfs=True)
                self.assertEqual(cmd[cmd.index("--tmpfs") + 1], tmpfs)
                self.assertEqual(cmd[cmd.index("--shm-size") + 1], "2g")
                # The tmpfs must come after the /workspace bind so it shadows
                # the host's node_modules.
                workspace_bind = next(
                    i for i, arg in enumerate(cmd) if arg.endswith("target=/workspace")
                )
                self.assertLess(workspace_bind, cmd.index("--tmpfs"))
                self.assertLess(cmd.index("--tmpfs"), cmd.index("project-sandbox:test"))

    def test_no_tmpfs_or_shm_size_by_default(self) -> None:
        for runtime in (DOCKER, PODMAN, APPLE_CONTAINER):
            with self.subTest(runtime=runtime.name):
                cmd = self._argv(runtime)
                self.assertNotIn("--tmpfs", cmd)
                self.assertNotIn("--shm-size", cmd)


class CopilotMountTests(TestCase):
    """The Copilot token mount and env exist only for Copilot runs."""

    SECRET = "/project-sandbox-secrets/copilot"
    CONFIG = "/project-sandbox-config/copilot"

    def _argv(
        self,
        agent: str,
        *,
        host: str = "github.com",
        forward_credentials: bool = True,
        copilot_cfg: bool = True,
    ) -> tuple[list[str], Path]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            argv = build_run_argv(
                runtime=DOCKER,
                image="project-sandbox:test",
                project_abs=root / "workspace",
                claude_cfg=root / "claude/settings.json",
                claude_credentials_dir=root / "creds/claude",
                codex_cfg=root / "codex/config.toml",
                codex_credentials_dir=root / "creds/codex",
                opencode_credentials_dir=root / "creds/opencode",
                pi_credentials_dir=root / "creds/pi",
                copilot_credentials_dir=root / "creds/copilot",
                copilot_cfg=root / "copilot/config.json" if copilot_cfg else None,
                copilot_host=host,
                identity=GitIdentity(None, None),
                memory="8g",
                cpus=4,
                extra_mounts=[],
                agent=agent,
                firewall_enabled=True,
                interactive=not agent.endswith("-headless"),
                forward_credentials=forward_credentials,
            )
        return argv, root

    def _mount_targets(self, argv: list[str]) -> list[str]:
        return [
            value.split("target=", 1)[1].split(",", 1)[0]
            for flag, value in pairwise(argv)
            if flag == "--mount" and "target=" in value
        ]

    def _envs(self, argv: list[str]) -> list[str]:
        return [value for flag, value in pairwise(argv) if flag == "--env"]

    def test_copilot_github_com_mounts_token_and_sets_env(self) -> None:
        for agent in ("copilot", "copilot-headless"):
            with self.subTest(agent=agent):
                argv, root = self._argv(agent)
                self.assertIn(
                    f"type=bind,source={(root / 'creds/copilot').resolve()},"
                    f"target={self.SECRET},readonly",
                    argv,
                )
                self.assertIn(self.CONFIG, self._mount_targets(argv))
                envs = self._envs(argv)
                self.assertIn("COPILOT_HOME=/home/agent/.copilot", envs)
                self.assertIn("COPILOT_AUTO_UPDATE=false", envs)
                self.assertFalse(any(e.startswith("COPILOT_GH_HOST") for e in envs))
                self.assertFalse(any("COPILOT_GITHUB_TOKEN" in a for a in argv))
                # Only the selected agent's credential family is mounted.
                targets = self._mount_targets(argv)
                for other in ("claude", "codex", "opencode", "pi"):
                    self.assertNotIn(f"/project-sandbox-secrets/{other}", targets)

    def test_copilot_tenant_sets_gh_host(self) -> None:
        argv, _root = self._argv("copilot-headless", host="acme.ghe.com")
        self.assertIn("COPILOT_GH_HOST=acme.ghe.com", self._envs(argv))
        self.assertIn(self.SECRET, self._mount_targets(argv))

    def test_copilot_without_forwarding_mounts_no_token(self) -> None:
        argv, _root = self._argv("copilot", forward_credentials=False)
        self.assertNotIn(self.SECRET, self._mount_targets(argv))
        self.assertIn(self.CONFIG, self._mount_targets(argv))

    def test_bash_never_mounts_copilot_token_or_env(self) -> None:
        for agent in ("bash", "bash-headless"):
            for forward in (True, False):
                with self.subTest(agent=agent, forward=forward):
                    argv, _root = self._argv(agent, forward_credentials=forward)
                    self.assertNotIn(self.SECRET, self._mount_targets(argv))
                    self.assertFalse(
                        any(e.startswith("COPILOT_") for e in self._envs(argv))
                    )
                    if forward:
                        # Other families still follow the multi-agent convention.
                        self.assertIn(
                            "/project-sandbox-secrets/claude", self._mount_targets(argv)
                        )

    def test_other_agents_never_mount_copilot_token_or_env(self) -> None:
        for agent in ("claude", "codex", "opencode", "pi"):
            for mode in (agent, f"{agent}-headless"):
                with self.subTest(mode=mode):
                    argv, _root = self._argv(mode, copilot_cfg=False)
                    targets = self._mount_targets(argv)
                    self.assertNotIn(self.SECRET, targets)
                    self.assertNotIn(self.CONFIG, targets)
                    self.assertFalse(
                        any(e.startswith("COPILOT_") for e in self._envs(argv))
                    )


class AvailableCpusTests(TestCase):
    """Docker refuses --cpus above the engine's CPUs (a 2-CPU Colima VM)."""

    @staticmethod
    def _runner(stdout: str = "2\n", returncode: int = 0):
        calls: list[list[str]] = []

        def run(argv, **_kwargs):
            calls.append(list(argv))
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

        return run, calls

    def test_colima_reports_the_vm_cpus_through_its_context(self) -> None:
        from project_sandbox.container_cli import available_cpus, colima_runtime

        run, calls = self._runner("2\n")
        self.assertEqual(available_cpus(colima_runtime(), run=run), 2)
        self.assertEqual(
            calls,
            [
                [
                    "docker",
                    "--context",
                    "colima-project-sandbox",
                    "info",
                    "--format",
                    "{{.NCPU}}",
                ]
            ],
        )

    def test_non_docker_runtimes_are_not_probed(self) -> None:
        from project_sandbox.container_cli import available_cpus

        run, calls = self._runner()
        for runtime in (APPLE_CONTAINER, PODMAN, CHROOT):
            self.assertIsNone(available_cpus(runtime, run=run))
        self.assertEqual(calls, [])

    def test_an_unanswered_or_garbled_probe_is_unknown(self) -> None:
        from project_sandbox.container_cli import available_cpus

        for stdout, returncode in (("2\n", 1), ("garbage\n", 0), ("0\n", 0)):
            run, _ = self._runner(stdout, returncode)
            self.assertIsNone(available_cpus(DOCKER, run=run))

        def missing(*_args, **_kwargs):
            raise FileNotFoundError("docker")

        self.assertIsNone(available_cpus(DOCKER, run=missing))


class FirewallCapabilityTests(TestCase):
    """isolated-sidecar-network task 6.2: network capabilities only when it is on."""

    def argv(self, **kwargs) -> list[str]:
        root = Path("/inputs")
        return build_run_argv(
            runtime=DOCKER,
            image="project-sandbox:test",
            project_abs=Path("/workspace"),
            claude_cfg=root / "claude/settings.json",
            codex_cfg=root / "codex/config.toml",
            codex_credentials_dir=None,
            identity=GitIdentity(None, None),
            memory="8g",
            cpus=4,
            extra_mounts=[],
            agent="bash",
            interactive=False,
            **kwargs,
        )

    def caps(self, argv) -> list[str]:
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--cap-add"]

    def test_capabilities_follow_the_firewall(self) -> None:
        on = self.argv(firewall_enabled=True)
        self.assertEqual(self.caps(on), ["NET_ADMIN", "NET_RAW"])
        self.assertNotIn("PROJECT_SANDBOX_NO_FIREWALL=1", on)
        skipped = self.argv(firewall_enabled=False)
        self.assertEqual(self.caps(skipped), [])
        self.assertIn("PROJECT_SANDBOX_NO_FIREWALL=1", skipped)

    def test_a_colima_sandbox_without_its_firewall_keeps_the_step(self) -> None:
        off = self.argv(firewall_enabled=True, firewall_capabilities=False)
        self.assertEqual(self.caps(off), [])
        # The step still runs, so it revokes its one-shot sudo rule.
        self.assertNotIn("PROJECT_SANDBOX_NO_FIREWALL=1", off)
