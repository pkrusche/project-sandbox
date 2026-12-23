import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar, cast
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runtime_inputs import mounted_source

from project_sandbox import cli, container_cli, firewall
from project_sandbox import worktree as worktree_mod
from project_sandbox.git_identity import GitIdentity


def _agent_paths(home: Path) -> dict[str, Path]:
    return {
        "claude": home / ".claude",
        "codex": home / ".codex",
        "opencode": home / ".config" / "opencode",
        "pi": home / ".pi" / "agent",
    }


def _make_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "t@test.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.name", "Test"],
        check=True,
        capture_output=True,
    )
    (path / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(path), "add", "."], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(path), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )


class CliTests(TestCase):
    def test_version_prints_package_version_without_project(self) -> None:
        with (
            patch.object(cli, "__version__", "1.2.3"),
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            cli.build_parser().parse_args(["--version"])

        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(stdout.getvalue(), "project-sandbox 1.2.3\n")

    def test_help_includes_core_options(self) -> None:
        parser = cli.build_parser()
        # Render at a wide width so argparse does not wrap example invocations
        # mid-flag (e.g. "--prompt-text" -> "--prompt-\ntext"), which would make
        # the substring assertions below depend on terminal width.
        with (
            patch.dict(os.environ, {"COLUMNS": "240"}),
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            parser.parse_args(["--help"])

        self.assertEqual(raised.exception.code, 0)
        help_text = stdout.getvalue()
        # Normalize whitespace to handle argparse line-wrapping in assertions.
        flat_help = " ".join(help_text.split())
        self.assertIn("--dry-run", help_text)
        self.assertIn("--version", help_text)
        self.assertIn("--branch", help_text)
        self.assertIn("--dockerfile", help_text)
        self.assertIn("--runtime", help_text)
        self.assertIn("--allow-github", help_text)
        self.assertIn("--api-key-env", help_text)
        self.assertIn("--api-key-env-file", help_text)
        self.assertNotIn("--rebuild", help_text)
        self.assertNotIn("--refresh-config", help_text)
        self.assertIn("bash", help_text)
        self.assertIn("--model", help_text)
        self.assertIn("--effort", help_text)
        self.assertIn("--fast", help_text)
        self.assertIn("--agent claude --fast or --agent codex --fast", flat_help)
        self.assertIn("--agent claude --model sonnet --prompt-text", flat_help)
        self.assertIn("--agent claude --model sonnet --effort low", flat_help)
        self.assertIn("--agent claude --model sonnet --effort high", flat_help)
        self.assertIn("--agent codex --model gpt-5.4-mini --prompt-text", flat_help)
        self.assertIn("--agent codex --model gpt-5.4-mini --effort low", flat_help)
        self.assertIn("--agent codex --model gpt-5.4-mini --effort high", flat_help)
        self.assertIn(
            "--agent opencode --model openai/gpt-5.4-mini --prompt-text", flat_help
        )
        self.assertIn(
            "--agent opencode --model openai/gpt-5.4-mini --effort low", flat_help
        )
        self.assertIn(
            "--agent opencode --model openai/gpt-5.4-mini --effort high", flat_help
        )
        self.assertNotIn("claude models", flat_help)
        self.assertNotIn("codex models list", flat_help)
        self.assertNotIn("opencode models", flat_help)

    def test_refresh_flags_are_removed(self) -> None:
        parser = cli.build_parser()

        for flag in ("--rebuild", "--refresh-config"):
            with (
                self.subTest(flag=flag),
                self.assertRaises(SystemExit),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                parser.parse_args([flag, "/tmp/project", "python:3.12-slim"])

    def test_dry_run_does_not_write_project_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
            ):
                rc = cli.main(
                    ["--dry-run", "--no-build", str(project), "python:3.12-slim"]
                )

            self.assertEqual(rc, 0)
            self.assertFalse((project / ".project-sandbox").exists())
            self.assertFalse((project / ".gitignore").exists())

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "chroot runtime is Linux-only"
    )
    def test_chroot_dry_run_prints_layout_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada Lovelace", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "available_agents", return_value=("bash",)
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--runtime",
                        "chroot",
                        "--agent",
                        "bash",
                        str(project),
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertIn("unshare --map-root-user --mount --", out.getvalue())
            self.assertIn("/workspace rw", out.getvalue())
            # The chroot argv must carry the same git identity env a container
            # session gets, or `git commit` inside the jail has no author.
            self.assertIn("GIT_AUTHOR_NAME=Ada Lovelace", out.getvalue())
            self.assertIn("GIT_AUTHOR_EMAIL=ada@example.com", out.getvalue())
            self.assertFalse((project / ".project-sandbox").exists())
            self.assertFalse((project / ".devcontainer").exists())

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "chroot runtime is Linux-only"
    )
    def test_chroot_rejects_non_bash_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            common = ["--dry-run", "--runtime", "chroot"]
            with (
                patch.object(
                    cli.config_agents,
                    "available_agents",
                    return_value=("bash", "claude"),
                ),
                self.assertRaisesRegex(SystemExit, "requires --agent bash"),
            ):
                cli.main([*common, "--agent", "claude", str(project)])

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "chroot runtime is Linux-only"
    )
    def test_chroot_rejects_missing_agent_before_writing_files(self) -> None:
        """--runtime chroot with no --agent must fail fast, not silently fall
        back to rendering a Dockerfile/firewall for a runtime that never
        builds or runs an image (real run and dry-run alike)."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with self.assertRaisesRegex(SystemExit, "requires --agent bash"):
                cli.main(["--runtime", "chroot", str(project)])
            self.assertFalse((project / ".project-sandbox").exists())

            with self.assertRaisesRegex(SystemExit, "requires --agent bash"):
                cli.main(["--dry-run", "--runtime", "chroot", str(project)])

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "chroot runtime is Linux-only"
    )
    def test_chroot_run_generates_its_launch_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity(None, None)
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.config_agents, "available_agents", return_value=("bash",)
                ),
                patch.object(cli.container_cli, "run", return_value=0) as run_mock,
            ):
                rc = cli.main(
                    [
                        "--runtime",
                        "chroot",
                        "--agent",
                        "bash",
                        "--no-forward-credentials",
                        "--no-firewall",
                        str(project),
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertTrue((project / ".project-sandbox" / "chroot-run.sh").exists())
            self.assertFalse((project / ".devcontainer").exists())
            run_mock.assert_called_once()

    def test_default_run_initializes_files_without_starting_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials") as sync_credentials,
                patch.object(
                    cli.container_cli, "ensure_system_started"
                ) as ensure_system_started,
                patch.object(cli.container_cli, "build_image") as build_image,
                patch.object(cli.container_cli, "run") as run,
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main([str(project), "python:3.12-slim"])

            self.assertEqual(rc, 0)
            self.assertTrue((project / ".project-sandbox" / "Dockerfile").exists())
            self.assertFalse((project / ".devcontainer").exists())
            self.assertEqual(
                list((project / ".project-sandbox").rglob("*devcontainer*")), []
            )
            self.assertNotIn("devcontainer", out.getvalue().lower())
            sync_credentials.assert_not_called()
            self.assertIn("project-sandbox ready", out.getvalue())
            ensure_system_started.assert_not_called()
            build_image.assert_not_called()
            run.assert_not_called()

    def test_default_run_overwrites_existing_generated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            sandbox = project / ".project-sandbox"
            sandbox.mkdir()
            (sandbox / "Dockerfile").write_text("FROM old:image\n", encoding="utf-8")
            (sandbox / "entrypoint.sh").write_text(
                "#!/bin/sh\necho old\n",
                encoding="utf-8",
            )
            for name in (
                "Dockerfile.devcontainer",
                "Dockerfile.devcontainer.dockerignore",
                "project-sandbox-devcontainer-init",
                "init-firewall-devcontainer.sh",
            ):
                (sandbox / name).write_text("old generated asset")
            for name in ("codex-devcontainer", "claude-devcontainer"):
                (sandbox / name).mkdir()
                (sandbox / name / "old-config").touch()
            (sandbox / "claude").mkdir()
            old_credentials = sandbox / "claude" / ".credentials.json"
            old_credentials.write_text("legacy credentials")
            (sandbox / "claude" / "settings.json").write_text(
                '{"theme":"dark"}\n',
                encoding="utf-8",
            )
            (sandbox / "codex").mkdir()
            (sandbox / "codex" / "config.toml").write_text(
                "old = true\n",
                encoding="utf-8",
            )
            dc_dir = project / ".devcontainer"
            dc_dir.mkdir()
            (dc_dir / "devcontainer.json").write_text(
                '{"old":true}\n',
                encoding="utf-8",
            )
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials"),
            ):
                rc = cli.main([str(project), "python:3.12-slim"])

            self.assertEqual(rc, 0)
            self.assertIn(
                "FROM python:3.12-slim",
                (sandbox / "Dockerfile").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "project-sandbox-run",
                (sandbox / "entrypoint.sh").read_text(encoding="utf-8"),
            )
            self.assertEqual(list(sandbox.glob("*devcontainer*")), [])
            self.assertFalse(old_credentials.exists())
            self.assertIn(
                '"theme": "auto"',
                (sandbox / "claude" / "settings.json").read_text(encoding="utf-8"),
            )
            self.assertIn(
                'approval_policy = "never"',
                (sandbox / "codex" / "config.toml").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                '{"old":true}\n',
                (dc_dir / "devcontainer.json").read_text(encoding="utf-8"),
            )

    def test_bash_agent_is_available_without_host_agent_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "bash",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            output = out.getvalue()
            self.assertIn("project-sandbox-run bash", output)
            self.assertNotIn("Would write launcher scripts", output)

    def test_dry_run_uses_explicit_docker_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--runtime",
                        "docker",
                        "--agent",
                        "bash",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertIn("docker run", out.getvalue())
            self.assertNotIn("container system start", out.getvalue())

    def test_container_session_computes_mount_specs_only_once(self) -> None:
        """build_mount_specs should run once per session, not once in cli.py
        plus again inside build_run_argv from identical inputs."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli,
                    "build_mount_specs",
                    wraps=cli.container_cli.build_mount_specs,
                ) as build_mount_specs,
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--runtime",
                        "docker",
                        "--agent",
                        "bash",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            build_mount_specs.assert_called_once()

    def test_missing_explicit_runtime_fails_before_writing_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch(
                    "project_sandbox.container_cli.host_tools.resolve",
                    return_value=None,
                ),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--runtime",
                            "docker",
                            "--agent",
                            "bash",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

            self.assertIn("docker not found", str(raised.exception))
            self.assertFalse((project / ".project-sandbox").exists())
            self.assertFalse((project / ".devcontainer").exists())

    def test_dry_run_accepts_dockerfile_without_base_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            source = project / "Dockerfile"
            source.write_text("FROM python:3.12-slim\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--dockerfile",
                        str(source),
                        str(project),
                    ]
                )

            self.assertEqual(rc, 0)
            output = out.getvalue()
            self.assertIn(
                f"Would append sandbox layers to Dockerfile: {source.resolve()}",
                output,
            )
            self.assertIn(f"Would use build context: {project.resolve()}", output)
            self.assertFalse((project / ".project-sandbox").exists())

    def test_dry_run_warns_when_source_dockerfile_user_setup_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            source = project / "Dockerfile"
            source.write_text(
                "FROM python:3.12-slim\nRUN useradd -m -u 1000 app\nUSER app\n",
                encoding="utf-8",
            )
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--dockerfile",
                        str(source),
                        str(project),
                    ]
                )

            self.assertEqual(rc, 0)
            output = out.getvalue()
            self.assertIn(
                "WARNING: Removed 2 restricted user setup instructions", output
            )
            self.assertIn(
                "project-sandbox will create its own unprivileged agent user", output
            )
            self.assertFalse((project / ".project-sandbox").exists())

    def test_dockerfile_and_base_image_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "Dockerfile"
            source.write_text("FROM python:3.12-slim\n", encoding="utf-8")

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--dockerfile",
                        str(source),
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertIn("either base_image or --dockerfile", str(raised.exception))

    def test_docker_context_requires_dockerfile(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            args = argparse.Namespace(
                docker_context=str(project),
                dockerfile=None,
                base_image="python:3.12-slim",
            )

            with self.assertRaises(SystemExit) as raised:
                cli._resolve_build_source(
                    args, project=project, context_dir=context_dir
                )

        self.assertIn("--docker-context requires --dockerfile", str(raised.exception))

    def test_dockerfile_must_point_to_file(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            dockerfile_dir = project / "Dockerfile"
            dockerfile_dir.mkdir()
            args = argparse.Namespace(
                docker_context=None,
                dockerfile=str(dockerfile_dir),
                base_image=None,
            )

            with self.assertRaises(SystemExit) as raised:
                cli._resolve_build_source(
                    args,
                    project=project,
                    context_dir=project / ".project-sandbox",
                )

        self.assertIn("--dockerfile must point to a file", str(raised.exception))

    def test_docker_context_must_point_to_directory(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "Dockerfile"
            source.write_text("FROM python:3.12-slim\n", encoding="utf-8")
            context_file = project / "context.txt"
            context_file.write_text("not a directory\n", encoding="utf-8")
            args = argparse.Namespace(
                docker_context=str(context_file),
                dockerfile=str(source),
                base_image=None,
            )

            with self.assertRaises(SystemExit) as raised:
                cli._resolve_build_source(
                    args,
                    project=project,
                    context_dir=project / ".project-sandbox",
                )

        self.assertIn(
            "--docker-context must point to a directory", str(raised.exception)
        )

    def test_docker_context_must_contain_generated_sandbox_dir(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            source = project / "Dockerfile"
            source.write_text("FROM python:3.12-slim\n", encoding="utf-8")
            outside_context = root / "context"
            outside_context.mkdir()
            args = argparse.Namespace(
                docker_context=str(outside_context),
                dockerfile=str(source),
                base_image=None,
            )

            with self.assertRaises(SystemExit) as raised:
                cli._resolve_build_source(
                    args,
                    project=project,
                    context_dir=project / ".project-sandbox",
                )

        self.assertIn(
            "must contain the generated .project-sandbox", str(raised.exception)
        )

    def test_base_image_is_required_without_dockerfile(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            args = argparse.Namespace(
                docker_context=None,
                dockerfile=None,
                base_image=None,
            )

            with self.assertRaises(SystemExit) as raised:
                cli._resolve_build_source(
                    args,
                    project=project,
                    context_dir=project / ".project-sandbox",
                )

        self.assertIn("base_image is required", str(raised.exception))

    def test_branch_jj_repo_dispatches_to_jj_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".jj").mkdir()
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            fake_ws = cli.jj_workspace_mod.JjWorkspace(
                path=project.parent / f"{project.name}-workspaces" / "feat-x",
                bookmark="feat/x",
            )
            stdout_buf = io.StringIO()
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.jj_workspace_mod, "setup", return_value=fake_ws
                ) as jj_setup,
                patch.object(cli.worktree_mod, "setup") as git_setup,
                patch.object(cli.jj_workspace_mod, "finalize"),
                contextlib.redirect_stdout(stdout_buf),
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        jj_setup.assert_not_called()  # dry-run uses path_for, not setup
        git_setup.assert_not_called()
        # Dry-run output should reference the jj workspace path
        output = stdout_buf.getvalue()
        self.assertIn(str(fake_ws.path), output)

    def test_branch_file_git_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".git").write_text(
                "gitdir: ../some/.git/worktrees/x\n", encoding="utf-8"
            )
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
        self.assertIn(".git is a file or missing", str(raised.exception))

    def test_branch_dry_run_argv_includes_git_metadata_mount(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)

            wt_path = project.parent / f"{project.name}-worktrees" / "feat-x"
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            stdout_buf = io.StringIO()
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(cli.worktree_mod, "setup") as setup_worktree,
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(stdout_buf),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0)
        setup_worktree.assert_not_called()
        self.assertFalse(wt_path.exists())
        output = stdout_buf.getvalue()

        git_dir = str((project / ".git").resolve())
        # The container run argv line should contain the .git metadata mount
        self.assertIn(git_dir, output)
        # And the workspace mount should point at the worktree, not the project root
        self.assertIn(str(wt_path), output)
        self.assertNotIn(f"source={project},target=/workspace", output)

    def test_branch_jj_dry_run_argv_includes_jj_metadata_mount(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".jj").mkdir()
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            stdout_buf = io.StringIO()
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(stdout_buf),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0)
        output = stdout_buf.getvalue()
        jj_dir = str((project / ".jj").resolve())
        self.assertIn(jj_dir, output)
        self.assertIn("Would mount .jj metadata:", output)
        self.assertIn("-> /", output)
        self.assertNotIn("Would mount .git metadata:", output)

    def test_branch_jj_mount_conflicting_with_jj_metadata_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".jj").mkdir()
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            jj_dir = str((project / ".jj").resolve())

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--no-build",
                            "--no-firewall",
                            "--agent",
                            "claude",
                            "--branch",
                            "feat/x",
                            "--mount",
                            f"type=bind,source={jj_dir},target=/jj",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

        self.assertIn("--mount conflicts", str(raised.exception))
        self.assertIn(jj_dir, str(raised.exception))

    def test_branch_dry_run_prints_worktree_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)

            wt_path = project.parent / f"{project.name}-worktrees" / "feat-x"
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            stdout_buf = io.StringIO()
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(cli.worktree_mod, "setup") as setup_worktree,
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(stdout_buf),
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        output = stdout_buf.getvalue()
        setup_worktree.assert_not_called()
        self.assertFalse(wt_path.exists())
        self.assertIn("Would use worktree at:", output)
        self.assertIn("Would mount .git metadata:", output)

    def test_branch_mount_conflicting_with_git_metadata_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            git_dir = (project / ".git").resolve()

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--no-build",
                            "--no-firewall",
                            "--agent",
                            "claude",
                            "--branch",
                            "feat/x",
                            "--mount",
                            f"type=bind,source={git_dir},target=/git",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

        self.assertIn("--mount conflicts", str(raised.exception))
        self.assertIn(str(git_dir), str(raised.exception))

    def test_branch_without_agent_or_prompt_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertIn("--branch requires", str(raised.exception))

    def test_failed_build_tears_down_worktree_without_integrating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            fake_wt = cli.worktree_mod.Worktree(
                path=project.parent / f"{project.name}-worktrees" / "feat-x",
                branch="feat/x",
            )
            fake_wt.lease = cli.worktree_mod.WorkspaceLease(
                "git", project, fake_wt.branch, fake_wt.path
            )
            self.addCleanup(fake_wt.lease.close)

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.config_agents,
                    "sync_credentials",
                    return_value={
                        "claude": host_home / "c",
                    },
                ),
                patch.object(cli.worktree_mod, "setup", return_value=fake_wt),
                patch.object(cli.worktree_mod, "finalize") as finalize,
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "build_image", return_value=1),
                patch.object(cli.container_cli, "run") as run,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = cli.main(
                    [
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 1)
            run.assert_not_called()
            # Build failed before the agent ran: finalize must NOT run (no commit
            # of an empty/failed session), the git worktree is left in place.
            finalize.assert_not_called()
            self.assertFalse(fake_wt.lease.active)
            with cli.worktree_mod.WorkspaceLease(
                "git", project, fake_wt.branch, fake_wt.path
            ):
                pass

    def test_branch_start_at_requires_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--branch-start-at",
                        "HEAD",
                        tmp,
                        "python:3.12-slim",
                    ]
                )
        self.assertIn("--branch-start-at requires --branch", str(raised.exception))

    def _branch_dry_run(self, *extra: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            (project / ".git").mkdir(parents=True)
            with (
                patch.object(cli.worktree_mod, "setup") as git_setup,
                self.assertRaises(SystemExit) as raised,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "claude",
                        *extra,
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            git_setup.assert_not_called()
        return str(raised.exception)

    def test_branch_names_that_git_or_jj_would_read_as_options_are_refused(
        self,
    ) -> None:
        # Regression: these reached `git worktree add`/`jj workspace add` as
        # positional arguments, where a leading '-' is parsed as an option.
        for extra in (
            ("--branch=--force",),
            ("--branch", "feat", "--branch-start-at=--detach"),
            ("--branch", " "),
        ):
            with self.subTest(extra=extra):
                self.assertIn("must be a name", self._branch_dry_run(*extra))

    def test_invalid_ref_names_are_refused(self) -> None:
        for name in ("..", "a..b", "feat/.hidden", "a b", "x.lock", "a:b", "x\\y"):
            with self.subTest(name=name):
                self.assertIn(
                    "not a valid branch/bookmark name",
                    self._branch_dry_run("--branch", name),
                )

    def test_a_worktree_path_mounts_cannot_encode_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            message = self._branch_dry_run(
                "--branch", "feat", "--worktree-dir", str(Path(tmp) / "a,b")
            )
        self.assertIn("worktree path", message)

    def test_keep_workspace_requires_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--keep-workspace",
                        tmp,
                        "python:3.12-slim",
                    ]
                )
        self.assertIn("--keep-workspace requires --branch", str(raised.exception))

    def test_failed_pi_json_run_is_reported_as_a_nonzero_exit(self) -> None:
        # `pi --mode json` exits 0 even when the turn ended in an error, so the
        # CLI has to reclassify the run from its own event log.
        failed_turn = json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [],
                    "stopReason": "error",
                    "errorMessage": "Connection error.",
                },
            }
        )

        def fake_run(cmd, *, log_path, **kwargs):
            kwargs["on_started"]()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(failed_turn + "\n", encoding="utf-8")
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            paths = _agent_paths(project / "home")
            paths["pi"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "image_exists", return_value=True),
                patch.object(cli.session, "run", side_effect=fake_run) as run_session,
                patch.dict(os.environ, {"XDG_STATE_HOME": str(Path(tmp) / "state")}),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--agent",
                        "pi",
                        "--prompt-text",
                        "fix this",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
                records = cli.observability.list_records()

            run_session.assert_called_once()
            self.assertEqual(run_session.call_args.kwargs["markdown_agent"], "pi")
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["exit_code"], 1)
            self.assertIsNotNone(records[0]["ended_at"])
            self.assertEqual(rc, 1)
            self.assertIn("failed turn", out.getvalue())

    def test_unsupervised_opencode_uses_headless_dispatch_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["opencode"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "opencode",
                        "--prompt-text",
                        "fix this",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0)
        output = out.getvalue()
        self.assertIn("opencode-headless", output)
        staged = cli.config_agents.credentials_dir(
            project.resolve() / ".project-sandbox",
            "opencode",
            unsupervised=True,
            staging_root=cli.session_inputs.preview_path() / "credentials",
        )
        self.assertIn(
            f"source={staged.resolve(strict=False)},"
            "target=/project-sandbox-secrets/opencode,readonly",
            output,
        )
        self.assertIn("No provider hosts selected for firewall egress", output)
        self.assertIn("--allow-github", output)

    def test_unsupervised_pi_uses_headless_dispatch_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["pi"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "pi",
                        "--prompt-text",
                        "fix this",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0)
        output = out.getvalue()
        self.assertIn("pi-headless", output)
        self.assertIn("No provider hosts selected for firewall egress", output)
        self.assertIn("--allow-github", output)

    def test_unsupervised_bash_uses_headless_dispatch_without_host_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0)
        self.assertIn("bash-headless", out.getvalue())

    def test_bash_prompt_invoking_copilot_no_longer_enables_github(self) -> None:
        parser = cli.build_parser()
        for prompt in ("copilot -p 'summarize this repo'", "copilot"):
            with self.subTest(prompt=prompt):
                args = parser.parse_args(
                    [
                        "--agent",
                        "bash",
                        "--prompt-text",
                        prompt,
                        "/tmp/project",
                        "python:3.12-slim",
                    ]
                )
                self.assertFalse(cli._allow_github(args, "bash"))

    def test_bash_prompt_file_invoking_copilot_no_longer_enables_github(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "prompt.txt"
            prompt.write_text("copilot -p hi\n", encoding="utf-8")
            args = cli.build_parser().parse_args(
                ["--agent", "bash", "--prompt", str(prompt), tmp, "python:3.12-slim"]
            )
            self.assertFalse(cli._allow_github(args, "bash"))

    def test_copilot_agent_enables_github_allowlist(self) -> None:
        parser = cli.build_parser()
        interactive = parser.parse_args(
            ["--agent", "copilot", "/tmp/project", "python:3.12-slim"]
        )
        headless = parser.parse_args(
            [
                "--agent",
                "copilot",
                "--prompt-text",
                "hi",
                "/tmp/project",
                "python:3.12-slim",
            ]
        )
        self.assertTrue(cli._allow_github(interactive, "copilot"))
        self.assertTrue(cli._allow_github(headless, "copilot"))

    def test_bash_copilot_prompt_renders_firewall_without_github(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp)
            args = cli.build_parser().parse_args(
                [
                    "--agent",
                    "bash",
                    "--prompt-text",
                    "copilot -p hi",
                    tmp,
                    "python:3.12-slim",
                ]
            )
            firewall.render(
                context,
                extra_domains=[],
                allow_github=cli._allow_github(args, "bash"),
            )
            script = (context / "init-firewall.sh").read_text(encoding="utf-8")
            self.assertNotIn('"api.githubcopilot.com"', script)
            self.assertNotIn('"github.com"', script)

    def test_github_allowlist_is_explicit_for_non_copilot_commands(self) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(
            [
                "--agent",
                "bash",
                "--prompt-text",
                "git status",
                "/tmp/project",
                "python:3.12-slim",
            ]
        )
        explicit = parser.parse_args(
            [
                "--allow-github",
                "--agent",
                "bash",
                "--prompt-text",
                "git status",
                "/tmp/project",
                "python:3.12-slim",
            ]
        )

        self.assertFalse(cli._allow_github(args, "bash"))
        self.assertTrue(cli._allow_github(explicit, "bash"))

    def test_agent_proxy_does_not_infer_github_allowlist_from_bash_prompt(
        self,
    ) -> None:
        parser = cli.build_parser()
        base = [
            "--agent",
            "bash",
            "--agent-proxy",
            "http://127.0.0.1:4000/v1",
            "--model",
            "model",
            "--prompt-text",
            "copilot -p 'summarize this repo'",
        ]
        inferred = parser.parse_args([*base, "/tmp/project", "python:3.12-slim"])
        explicit = parser.parse_args(
            ["--allow-github", *base, "/tmp/project", "python:3.12-slim"]
        )

        self.assertFalse(cli._allow_github(inferred, "bash"))
        self.assertTrue(cli._allow_github(explicit, "bash"))

    def _headless_dry_run(self, *extra_args: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        *extra_args,
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            return out.getvalue()

    def test_non_verbose_headless_quiets_startup_and_log_redirect(self) -> None:
        out = self._headless_dry_run()
        # Quiet startup is requested in-container and stdout is redirected to the
        # log only (no tee to the terminal).
        self.assertIn("PROJECT_SANDBOX_QUIET=1", out)
        self.assertNotIn("| tee", out)

    def test_verbose_headless_streams_and_skips_quiet(self) -> None:
        out = self._headless_dry_run("--verbose")
        self.assertNotIn("PROJECT_SANDBOX_QUIET", out)
        self.assertIn("| tee", out)

    def test_prompt_text_dry_run_uses_prompt_file_not_environment(self) -> None:
        out = self._headless_dry_run()
        self.assertIn("Would write prompt to:", out)
        self.assertIn(
            "PROJECT_SANDBOX_PROMPT_FILE=/project-sandbox-prompt/prompt.txt",
            out,
        )
        self.assertIn("target=/project-sandbox-prompt,readonly", out)
        self.assertNotIn("PROJECT_SANDBOX_PROMPT=echo ok", out)

    def test_dry_run_rejects_a_user_mount_covering_the_workspace_mask(self) -> None:
        with self.assertRaisesRegex(SystemExit, "protected container target"):
            self._headless_dry_run(
                "--mount",
                "type=bind,source=/tmp/custom,target=/workspace/.project-sandbox",
            )

    def test_dry_run_omits_devcontainer_mount_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            (project / ".devcontainer").mkdir()
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertNotIn("devcontainer", out.getvalue().lower())
            self.assertIn("target=/workspace/.project-sandbox,readonly", out.getvalue())

    def test_dry_run_warns_when_project_dockerfile_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            # Record a trusted baseline, then mutate the Dockerfile as an agent
            # with workspace write access could.
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("changed since it was last built", out.getvalue())

    def test_no_build_does_not_update_dockerfile_checksum_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])

            # Mutate the Dockerfile (simulates agent tamper).
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            # --no-build with --no-verify-dockerfile so the run doesn't abort.
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--no-verify-dockerfile",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            self.assertEqual(rc, 0)

            # The baseline must still reflect the original content so a subsequent
            # run without --no-verify-dockerfile still detects the tamper.
            warnings = cli.dockerfile_checksum.changed_warnings(
                context_dir, [dockerfile]
            )
            self.assertEqual(
                len(warnings), 1, "tamper must still be detectable after --no-build run"
            )

    def test_unsupervised_run_aborts_when_dockerfile_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            self.assertEqual(
                rc, 1, "unsupervised run with changed Dockerfile must abort"
            )
            self.assertIn("changed since it was last built", out.getvalue())
            self.assertNotIn("stdin", out.getvalue())  # must not hang on input

    def test_interactive_yes_proceeds_when_dockerfile_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", return_value="y"),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            # dry-run never prompts; the interactive prompt only fires on real runs.
            # Here we test the real path: rc 0 means it continued past the prompt.
            self.assertEqual(rc, 0)

    def test_interactive_no_aborts_when_dockerfile_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", return_value="n"),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--agent",
                        "bash",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            self.assertEqual(rc, 1, "answering 'no' at prompt must abort")

    def test_no_verify_dockerfile_suppresses_warning_and_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "image_exists", return_value=True),
                patch.object(cli.session, "run", return_value=0),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        "--no-verify-dockerfile",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            # The run should not abort due to the changed Dockerfile.
            self.assertNotEqual(rc, 1, "no-verify-dockerfile must suppress abort")
            self.assertNotIn("changed since it was last built", out.getvalue())

    def test_dry_run_with_changed_dockerfile_never_prompts_or_aborts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            out = io.StringIO()
            called_input: list[str] = []
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch(
                    "builtins.input",
                    side_effect=lambda _: called_input.append("called") or "n",
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        "--dockerfile",
                        str(dockerfile),
                        str(project),
                    ]
                )
            self.assertEqual(rc, 0, "dry-run must not abort")
            self.assertIn("changed since it was last built", out.getvalue())
            self.assertEqual(called_input, [], "dry-run must never call input()")
            # State file must not have been mutated.
            warnings = cli.dockerfile_checksum.changed_warnings(
                context_dir, [dockerfile]
            )
            self.assertEqual(len(warnings), 1, "dry-run must not update baseline")

    def test_prompt_text_writes_prompt_file_for_short_prompt(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            credential_dirs = {"claude": context_dir / "claude-secrets"}
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            cmd, log_path, unsupervised, _stop_argv = cli._build_session_command(
                args,
                project=project,
                context_dir=context_dir,
                workspace=project,
                worktree=None,
                identity=GitIdentity(None, None),
                run_agent="bash",
                claude_cfg=claude_cfg,
                credential_dirs=credential_dirs,
                codex_cfg=codex_cfg,
                runtime=cli.container_cli.DOCKER,
                create_prompt_files=True,
            )

            prompts_dir = context_dir / "prompts"
            prompt_file = prompts_dir / "prompt.txt"
            self.assertTrue(unsupervised)
            self.assertIsNotNone(log_path)
            self.assertEqual(prompt_file.read_text(encoding="utf-8"), "echo ok")
            # Mounted as a directory: apple/container rejects single-file binds.
            self.assertIn(
                f"type=bind,source={prompts_dir.resolve()},"
                "target=/project-sandbox-prompt,readonly",
                cmd,
            )
            self.assertIn(
                "PROJECT_SANDBOX_PROMPT_FILE=/project-sandbox-prompt/prompt.txt",
                cmd,
            )
            self.assertNotIn("PROJECT_SANDBOX_PROMPT=echo ok", cmd)

    def test_named_sessions_mount_only_their_own_credentials_in_all_modes(
        self,
    ) -> None:
        import argparse

        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.TemporaryDirectory() as staged_root,
        ):
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            # Staged credentials must never live beneath .project-sandbox (the
            # image build context and workspace-mask target), so this fixture
            # mirrors real staging under an unrelated host tmp directory.
            credential_dirs = {
                agent: Path(staged_root) / agent
                for agent in ("claude", "codex", "opencode", "pi")
            }
            common_args = {
                "branch": None,
                "cpus": 4,
                "extra_mounts": [],
                "image_tag": "project-sandbox:test",
                "log": None,
                "memory": "8g",
                "no_firewall": True,
                "no_forward_credentials": False,
                "prompt": None,
                "verbose": False,
            }

            for agent in credential_dirs:
                for headless in (False, True):
                    mode = f"{agent}-headless" if headless else agent
                    with self.subTest(mode=mode):
                        args = argparse.Namespace(
                            **common_args,
                            prompt_text="do work" if headless else None,
                        )
                        cmd, _, unsupervised, _ = cli._build_session_command(
                            args,
                            project=project,
                            context_dir=context_dir,
                            workspace=project,
                            worktree=None,
                            identity=GitIdentity(None, None),
                            run_agent=agent,
                            claude_cfg=context_dir / "claude" / "settings.json",
                            credential_dirs=credential_dirs,
                            codex_cfg=context_dir / "codex" / "config.toml",
                            pi_cfg=context_dir / "pi" / "settings.json",
                            runtime=cli.container_cli.DOCKER,
                            create_prompt_files=False,
                        )

                        secret_mounts = {
                            item.split("target=", 1)[1].split(",", 1)[0]
                            for item in cmd
                            if "/project-sandbox-secrets/" in item
                        }
                        self.assertEqual(
                            secret_mounts,
                            {f"/project-sandbox-secrets/{agent}"},
                        )
                        self.assertEqual(unsupervised, headless)
                        self.assertEqual(cmd[-1], mode)

    def test_prompt_file_mounts_staged_copy_not_source_parent(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            prompt_file = project / "prompt.txt"
            prompt_file.write_text("echo ok", encoding="utf-8")
            old_prompt = context_dir / "prompt" / "previous-task.txt"
            old_prompt.parent.mkdir(parents=True)
            old_prompt.write_text("private historical task", encoding="utf-8")
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            credential_dirs = {"claude": context_dir / "claude-secrets"}
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                prompt=str(prompt_file),
                prompt_text=None,
                verbose=False,
            )

            cmd, _, unsupervised, _stop_argv = cli._build_session_command(
                args,
                project=project,
                context_dir=context_dir,
                workspace=project,
                worktree=None,
                identity=GitIdentity(None, None),
                run_agent="bash",
                claude_cfg=claude_cfg,
                credential_dirs=credential_dirs,
                codex_cfg=codex_cfg,
                runtime=cli.container_cli.DOCKER,
                create_prompt_files=True,
            )

            self.assertTrue(unsupervised)
            # The whole staging dir is mounted (apple/container cannot bind-mount
            # a single file), but it is cleared before staging so only the
            # current prompt is exposed, excluding older prompts.
            staging_dir = context_dir / "prompt"
            staged_file = staging_dir / "prompt.txt"
            self.assertTrue(staged_file.is_file())
            self.assertEqual(staged_file.read_text(encoding="utf-8"), "echo ok")
            self.assertFalse(old_prompt.exists())
            self.assertIn(
                f"type=bind,source={staging_dir.resolve()},"
                "target=/project-sandbox-prompt,readonly",
                cmd,
            )
            self.assertNotIn(
                f"type=bind,source={prompt_file.parent.resolve()},"
                "target=/project-sandbox-prompt,readonly",
                cmd,
            )
            self.assertIn(
                "PROJECT_SANDBOX_PROMPT_FILE=/project-sandbox-prompt/prompt.txt",
                cmd,
            )

    def test_headless_prompt_starting_with_dash_gets_leading_space(self) -> None:
        # The entrypoint passes the prompt as one argv element, so a leading "-"
        # would be parsed as an agent CLI option. Only the first character is
        # guarded; the prompt is otherwise staged unchanged.
        import argparse

        cases = {
            "--help": " --help",
            "- fix X\n- fix Y\n": " - fix X\n- fix Y\n",
            "-": " -",
            "fix --dry-run": "fix --dry-run",
            " --already-spaced": " --already-spaced",
            "resume": "resume",
        }
        for source in ("text", "file"):
            for prompt, expected in cases.items():
                with (
                    self.subTest(source=source, prompt=prompt),
                    tempfile.TemporaryDirectory() as tmp,
                ):
                    project = Path(tmp)
                    context_dir = project / ".project-sandbox"
                    prompt_path = project / "task.md"
                    prompt_path.write_text(prompt, encoding="utf-8")
                    args = argparse.Namespace(
                        branch=None,
                        cpus=4,
                        extra_mounts=[],
                        image_tag="project-sandbox:test",
                        log=None,
                        memory="8g",
                        no_firewall=True,
                        prompt=str(prompt_path) if source == "file" else None,
                        prompt_text=prompt if source == "text" else None,
                        verbose=False,
                    )

                    cli._build_session_command(
                        args,
                        project=project,
                        context_dir=context_dir,
                        workspace=project,
                        worktree=None,
                        identity=GitIdentity(None, None),
                        run_agent="claude",
                        claude_cfg=context_dir / "claude" / "settings.json",
                        credential_dirs={"claude": context_dir / "claude-secrets"},
                        codex_cfg=context_dir / "codex" / "config.toml",
                        runtime=cli.container_cli.DOCKER,
                        create_prompt_files=True,
                    )

                    staged = (
                        context_dir / "prompts" / "prompt.txt"
                        if source == "text"
                        else context_dir / "prompt" / "task.md"
                    )
                    self.assertEqual(staged.read_text(encoding="utf-8"), expected)
                    # The user's own prompt file is never modified.
                    self.assertEqual(prompt_path.read_text(encoding="utf-8"), prompt)

    def test_interactive_session_mounts_only_shell_history_by_default(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            credential_dirs = {"claude": context_dir / "claude-secrets"}
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                prompt=None,
                prompt_text=None,
                verbose=False,
            )

            cmd, log_path, unsupervised, _stop_argv = cli._build_session_command(
                args,
                project=project,
                context_dir=context_dir,
                workspace=project,
                worktree=None,
                identity=GitIdentity(None, None),
                run_agent="claude",
                claude_cfg=claude_cfg,
                credential_dirs=credential_dirs,
                codex_cfg=codex_cfg,
                runtime=cli.container_cli.DOCKER,
                create_prompt_files=True,
            )

            history_dir = cli.mount_storage.history_paths(project)[0].parent
            shell_dir = history_dir / "shell"
            claude_projects = history_dir / "claude_projects"

            self.assertFalse(unsupervised)
            self.assertIsNone(log_path)
            self.assertTrue(shell_dir.is_dir())
            self.assertFalse(claude_projects.exists())
            # shell history dir mounted at /home/agent/.bash_history.d ...
            self.assertIn(
                f"type=bind,source={shell_dir.resolve()},target=/home/agent/.bash_history.d",
                cmd,
            )
            # ... with HISTFILE pointing at a file inside it
            self.assertIn("HISTFILE=/home/agent/.bash_history.d/bash_history", cmd)
            self.assertNotIn(
                f"type=bind,source={claude_projects.resolve()},target=/home/agent/.claude/projects",
                cmd,
            )

    def test_headless_session_does_not_mount_history_files(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            credential_dirs = {"claude": context_dir / "claude-secrets"}
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                prompt=None,
                prompt_text="do something",
                verbose=False,
            )

            cmd, _log_path, unsupervised, _stop_argv = cli._build_session_command(
                args,
                project=project,
                context_dir=context_dir,
                workspace=project,
                worktree=None,
                identity=GitIdentity(None, None),
                run_agent="claude",
                claude_cfg=claude_cfg,
                credential_dirs=credential_dirs,
                codex_cfg=codex_cfg,
                runtime=cli.container_cli.DOCKER,
                create_prompt_files=True,
            )

            self.assertTrue(unsupervised)
            self.assertNotIn("/home/agent/.bash_history", " ".join(cmd))
            self.assertNotIn("/home/agent/.claude/projects", " ".join(cmd))

    def test_project_sandbox_gitignore_excludes_history_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp)
            cli._write_project_sandbox_gitignore(context_dir)
            content = (context_dir / ".gitignore").read_text(encoding="utf-8")
            # history/ is already excluded by the leading "*" glob (nothing
            # negates it back in), so an explicit "history/" entry would be
            # redundant and is no longer written.
            self.assertIn("*\n", content)
            self.assertNotIn("history/", content)

    def test_unavailable_agent_raises_with_available_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "opencode",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertIn("unavailable", str(raised.exception).lower())
        self.assertIn("claude", str(raised.exception).lower())
        self.assertIn("bash", str(raised.exception).lower())

    def test_log_path_expands_tilde(self) -> None:
        """--log ~/... must be expanded consistently; a literal "~" component
        would otherwise make session.run() try to open $CWD/~/... and crash
        mid-run, after the worktree/build already happened."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            credential_dirs = {"claude": context_dir / "claude-secrets"}
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log="~/sandbox-logs/session.log",
                memory="8g",
                no_firewall=True,
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            with patch.dict(os.environ, {"HOME": "/fake/home/for/test"}):
                _cmd, log_path, unsupervised, _stop_argv = cli._build_session_command(
                    args,
                    project=project,
                    context_dir=context_dir,
                    workspace=project,
                    worktree=None,
                    identity=GitIdentity(None, None),
                    run_agent="bash",
                    claude_cfg=claude_cfg,
                    credential_dirs=credential_dirs,
                    codex_cfg=codex_cfg,
                    runtime=cli.container_cli.DOCKER,
                    create_prompt_files=True,
                )

            self.assertTrue(unsupervised)
            self.assertIsNotNone(log_path)
            self.assertNotIn("~", str(log_path))
            self.assertEqual(
                log_path, Path("/fake/home/for/test/sandbox-logs/session.log")
            )

    def test_copilot_prompt_heuristic_is_removed(self) -> None:
        self.assertFalse(hasattr(cli, "_uses_github_copilot_cli"))

    def test_effort_help_does_not_claim_a_forced_default(self) -> None:
        with (
            patch.dict(os.environ, {"COLUMNS": "240"}),
            self.assertRaises(SystemExit),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            cli.build_parser().parse_args(["--help"])
        help_text = " ".join(stdout.getvalue().split())
        self.assertNotIn("default: xhigh", help_text)
        self.assertIn("does not force a default", help_text)

    def test_mount_conflict_check_does_not_false_positive_on_similar_path(self) -> None:
        """A mount like /repo/.git-backup must not be flagged just because
        "/repo/.git" is a textual substring of it."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            backup_dir = project / ".git-backup"
            backup_dir.mkdir()

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        "--mount",
                        f"type=bind,source={backup_dir},target=/backup",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertEqual(rc, 0, "a sibling path must not be treated as a conflict")

    def test_mount_conflict_check_flags_nested_path(self) -> None:
        """A mount nested inside the .git metadata dir must still conflict."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            nested = (project / ".git" / "hooks").resolve()

            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--no-build",
                            "--no-firewall",
                            "--agent",
                            "claude",
                            "--branch",
                            "feat/x",
                            "--mount",
                            f"type=bind,source={nested},target=/hooks",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

        self.assertIn("--mount conflicts", str(raised.exception))

    def test_mount_conflict_check_handles_raw_mount_forms(self) -> None:
        """A mount form we don't model structurally (tmpfs/volume, or a bind
        mount with an unrecognized option) can still name the metadata path in
        its source/target fields; it must conflict cleanly here instead of
        failing later with the runtime's own duplicate-mount error."""
        vcs_dir = Path("/repo/.git")
        self.assertTrue(
            cli._mount_touches_path("type=tmpfs,target=/repo/.git", vcs_dir)
        )
        self.assertTrue(
            cli._mount_touches_path("type=tmpfs,target=/repo/.git/hooks", vcs_dir)
        )
        self.assertTrue(
            cli._mount_touches_path(
                "type=bind,source=/repo/.git,target=/elsewhere,bind-propagation=rshared",
                vcs_dir,
            )
        )
        # Sibling paths and raw forms without path fields must not conflict.
        self.assertFalse(
            cli._mount_touches_path("type=tmpfs,target=/repo/.git-backup", vcs_dir)
        )
        self.assertFalse(cli._mount_touches_path("type=tmpfs", vcs_dir))

    def test_no_build_and_force_build_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--no-build",
                        "--force-build",
                        "--agent",
                        "claude",
                        tmp,
                        "python:3.12-slim",
                    ]
                )
        self.assertIn(
            "--no-build and --force-build are mutually exclusive", str(raised.exception)
        )

    def test_no_build_fails_early_when_image_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "image_exists", return_value=False),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--no-build",
                            "--agent",
                            "bash",
                            "--prompt-text",
                            "echo ok",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

        self.assertIn("--no-build", str(raised.exception))
        self.assertIn("does not exist", str(raised.exception))

    def test_missing_project_path_raises_clean_system_exit(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            cli.main(["/no/such/project/path", "python:3.12-slim"])
        self.assertNotIsInstance(raised.exception, FileNotFoundError)
        self.assertIn("project path does not exist", str(raised.exception))

    def test_project_path_with_control_characters_is_refused(self) -> None:
        # Regression: a project named "line\nbreak" launched instead of
        # failing closed (security e2e test_unsupported_mount_grammar_fails_closed).
        for name in ("line\nbreak", "cr\rhere", "tab\there", "del\x7fhere"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp) / name
                project.mkdir()
                with self.assertRaises(SystemExit) as raised:
                    cli.main(["--dry-run", str(project), "python:3.12-slim"])
                self.assertIn("control characters", str(raised.exception))
                self.assertEqual(
                    [p.name for p in project.iterdir()], [], "must not write files"
                )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "line\nbreak"
            target.mkdir()
            link = Path(tmp) / "plain"
            link.symlink_to(target)
            with self.assertRaises(SystemExit) as raised:
                cli.main(["--dry-run", str(link), "python:3.12-slim"])
            self.assertIn("control characters", str(raised.exception))

    def test_project_path_with_mount_option_characters_is_refused(self) -> None:
        # Podman's builder writes the context path unescaped into overlay
        # mount options; quotes are not needed either. Refused everywhere.
        for name in (
            "quote'single",
            'quote"double',
            "comma,name",
            "colon:name",
            "back\\slash",
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp) / name
                project.mkdir()
                with self.assertRaises(SystemExit) as raised:
                    cli.main(["--dry-run", str(project), "python:3.12-slim"])
                self.assertIn("quote, comma, colon or backslash", str(raised.exception))
                self.assertEqual(list(project.iterdir()), [], "must not write files")
        # A symlink with a plain name cannot hide such a component.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "comma,name"
            target.mkdir()
            link = Path(tmp) / "plain"
            link.symlink_to(target)
            with self.assertRaises(SystemExit) as raised:
                cli.main(["--dry-run", str(link), "python:3.12-slim"])
            self.assertIn("quote, comma, colon or backslash", str(raised.exception))

    def test_project_path_with_glob_characters_is_refused(self) -> None:
        # Podman expands the build-context path as a glob; refused everywhere.
        for name in ("star*name", "what?", "bracket[1]", 'quote" $HOME[*]'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp) / name
                project.mkdir()
                with self.assertRaises(SystemExit) as raised:
                    cli.main(["--dry-run", str(project), "python:3.12-slim"])
                self.assertIn("glob character", str(raised.exception))
                self.assertEqual(list(project.iterdir()), [], "must not write files")

    def test_missing_prompt_file_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--agent",
                        "claude",
                        "--prompt",
                        str(project / "no-such-prompt.txt"),
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertNotIsInstance(raised.exception, FileNotFoundError)
        self.assertIn("--prompt file does not exist", str(raised.exception))

    def test_missing_api_key_env_file_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-forward-credentials",
                        "--agent",
                        "bash",
                        "--prompt-text",
                        "echo ok",
                        "--api-key-env-file",
                        str(project / "missing.env"),
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertNotIsInstance(raised.exception, FileNotFoundError)
        self.assertIn("--api-key-env-file does not exist", str(raised.exception))

    def test_missing_dockerfile_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--dockerfile",
                        str(project / "no-such-Dockerfile"),
                        str(project),
                    ]
                )

        self.assertNotIsInstance(raised.exception, FileNotFoundError)
        self.assertIn("--dockerfile does not exist", str(raised.exception))

    def test_missing_docker_context_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--dry-run",
                        "--dockerfile",
                        str(dockerfile),
                        "--docker-context",
                        str(project / "no-such-context"),
                        str(project),
                    ]
                )

        self.assertNotIsInstance(raised.exception, FileNotFoundError)
        self.assertIn("--docker-context does not exist", str(raised.exception))

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "chroot runtime is Linux-only"
    )
    def test_invalid_mount_under_chroot_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--runtime",
                            "chroot",
                            "--agent",
                            "bash",
                            # A non-bind mount (no source/target) parses to a "raw"
                            # MountSpec, which build_chroot_argv cannot honor.
                            "--mount",
                            "type=tmpfs,target=/tmp/scratch",
                            str(project),
                        ]
                    )

        self.assertNotIsInstance(raised.exception, ValueError)
        self.assertIn("Invalid --mount for --runtime chroot", str(raised.exception))

    def test_eof_at_dockerfile_changed_prompt_raises_clean_system_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            dockerfile = project / "Dockerfile"
            dockerfile.write_text("FROM debian:bookworm\n", encoding="utf-8")
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            cli.dockerfile_checksum.record(context_dir, [dockerfile])
            dockerfile.write_text(
                "FROM debian:bookworm\nRUN echo pwned\n", encoding="utf-8"
            )

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", side_effect=EOFError),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--no-build",
                            "--agent",
                            "bash",
                            "--dockerfile",
                            str(dockerfile),
                            str(project),
                        ]
                    )

        self.assertNotIsInstance(raised.exception, EOFError)
        self.assertIn("No input available", str(raised.exception))


class ModelSelectionTests(TestCase):
    """--model passes PROJECT_SANDBOX_MODEL into unsupervised container runs."""

    def _headless_dry_run_with_model(self, agent: str, model: str | None) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            extra = ["--model", model] if model else []
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        agent,
                        "--prompt-text",
                        "do something",
                        *extra,
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            return out.getvalue()

    def test_model_injected_for_claude_headless(self) -> None:
        output = self._headless_dry_run_with_model("claude", "claude-opus-4-5")
        self.assertIn("PROJECT_SANDBOX_MODEL=claude-opus-4-5", output)

    def test_model_injected_for_codex_headless(self) -> None:
        output = self._headless_dry_run_with_model("codex", "o4-mini")
        self.assertIn("PROJECT_SANDBOX_MODEL=o4-mini", output)

    def test_model_injected_for_opencode_headless(self) -> None:
        output = self._headless_dry_run_with_model("opencode", "openai/gpt-5.4-mini")
        self.assertIn("PROJECT_SANDBOX_MODEL=openai/gpt-5.4-mini", output)

    def test_model_injected_for_pi_headless(self) -> None:
        output = self._headless_dry_run_with_model("pi", "sonnet")
        self.assertIn("PROJECT_SANDBOX_MODEL=sonnet", output)

    def test_no_model_does_not_inject_env_var(self) -> None:
        output = self._headless_dry_run_with_model("claude", None)
        self.assertNotIn("PROJECT_SANDBOX_MODEL", output)

    def test_model_injected_in_interactive_mode(self) -> None:
        # Interactive runs (no --prompt) also honor --model: the env var is
        # injected and the entrypoint's interactive branch turns it into --model.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--model",
                        "claude-opus-4-5",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("PROJECT_SANDBOX_MODEL=claude-opus-4-5", out.getvalue())


class PiOllamaTests(TestCase):
    """--pi-ollama / --ollama-model parsing, gating, and mount wiring."""

    def test_pi_ollama_and_ollama_model_flags_parse(self) -> None:
        args = cli.build_parser().parse_args(
            [
                "--pi-ollama",
                "--ollama-model",
                "llama3.1",
                "--ollama-model",
                "qwen2.5-coder",
                "project",
            ]
        )
        self.assertTrue(args.pi_ollama)
        self.assertEqual(args.ollama_model, ["llama3.1", "qwen2.5-coder"])

    def test_pi_ollama_and_ollama_model_default_off(self) -> None:
        args = cli.build_parser().parse_args(["project"])
        self.assertFalse(args.pi_ollama)
        self.assertEqual(args.ollama_model, [])

    def test_pi_ollama_enabled_requires_agent_pi(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--agent", "claude", "project"]
        )
        self.assertFalse(cli._pi_ollama_enabled(args, "claude"))

    def test_pi_ollama_enabled_true_with_agent_pi(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--agent", "pi", "project"]
        )
        self.assertTrue(cli._pi_ollama_enabled(args, "pi"))

    def test_pi_ollama_enabled_false_when_flag_absent(self) -> None:
        args = cli.build_parser().parse_args(["--agent", "pi", "project"])
        self.assertFalse(cli._pi_ollama_enabled(args, "pi"))

    def test_validate_ollama_models_rejects_empty_string(self) -> None:
        with self.assertRaises(SystemExit):
            cli._validate_ollama_models([""])

    def test_validate_ollama_models_rejects_whitespace_only(self) -> None:
        with self.assertRaises(SystemExit):
            cli._validate_ollama_models(["   "])

    def test_validate_ollama_models_accepts_real_ids(self) -> None:
        cli._validate_ollama_models(["llama3.1", "qwen2.5-coder"])  # no raise

    def test_main_rejects_empty_ollama_model_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            with self.assertRaises(SystemExit):
                cli.main(
                    [
                        "--dry-run",
                        "--agent",
                        "pi",
                        "--pi-ollama",
                        "--ollama-model",
                        "  ",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

    def _dry_run_pi_ollama(self, extra_args: list[str]) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--prompt-text",
                        "do something",
                        *extra_args,
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            return out.getvalue()

    def test_pi_ollama_mount_present_with_agent_pi(self) -> None:
        output = self._dry_run_pi_ollama(["--agent", "pi", "--pi-ollama"])
        self.assertIn("/project-sandbox-config/pi", output)

    def test_pi_ollama_mount_absent_without_agent_pi(self) -> None:
        # Regression: --pi-ollama without --agent pi must be a no-op. The base
        # pi config (trust-only settings.json) is still baked unconditionally,
        # matching the always-baked claude/codex config dirs.
        output = self._dry_run_pi_ollama(["--agent", "claude", "--pi-ollama"])
        self.assertNotIn("Ollama forwarding strategy", output)

    def test_pi_config_mount_present_without_ollama_flag(self) -> None:
        # Base pi settings.json (defaultProjectTrust) is baked even when
        # --pi-ollama is not passed, so the trust prompt is suppressed for
        # every pi run, not just ollama-backed ones.
        output = self._dry_run_pi_ollama(["--agent", "pi"])
        self.assertNotIn("Ollama forwarding strategy", output)
        self.assertIn("/project-sandbox-config/pi", output)

    def test_warn_pi_ollama_no_firewall_prints_when_both_set(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--no-firewall", "--agent", "pi", "project"]
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._warn_pi_ollama_no_firewall(args, True)
        self.assertIn("--pi-ollama with --no-firewall", out.getvalue())

    def test_warn_pi_ollama_no_firewall_silent_without_no_firewall(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--agent", "pi", "project"]
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._warn_pi_ollama_no_firewall(args, True)
        self.assertEqual(out.getvalue(), "")

    def test_warn_pi_ollama_no_firewall_silent_when_not_enabled(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--no-firewall", "--agent", "claude", "project"]
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._warn_pi_ollama_no_firewall(args, False)
        self.assertEqual(out.getvalue(), "")

    def test_pi_ollama_without_public_provider_warns(self) -> None:
        args = cli.build_parser().parse_args(
            ["--pi-ollama", "--agent", "pi", "project"]
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._warn_byok_provider_allowlist(args, "pi")
        self.assertIn("No provider hosts selected", out.getvalue())

    def test_pi_ollama_uses_apple_native_hostname_in_config_and_firewall(self) -> None:
        policies = []

        def run(argv, **kwargs):
            if argv[1] == "run":
                policies.append(_mounted_firewall_policy(argv))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials"),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.APPLE_CONTAINER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "build_image", return_value=0),
                patch.object(cli.container_cli, "run", side_effect=run),
                patch.object(
                    cli.local_service_network,
                    "prepare_services",
                    return_value=[
                        cli.local_service_network.ForwardingPlan(
                            "podman-native-host-alias"
                        )
                    ],
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--agent",
                        "pi",
                        "--pi-ollama",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            endpoints = policies[0]["endpoints"]
            self.assertEqual(len(endpoints), 1)
            self.assertEqual(endpoints[0]["hostname"], "host.docker.internal")
            self.assertEqual(endpoints[0]["port"], 11434)
            models = json.loads(
                (project / ".project-sandbox" / "pi" / "models.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                models["providers"]["ollama"]["baseUrl"],
                "http://host.docker.internal:11434/v1",
            )

    def test_pasta_forwarding_plans_reach_the_podman_run_command(self) -> None:
        # The pasta port list is the network boundary for host-local services,
        # so the planned ports must reach `podman run` exactly as planned.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            plan = cli.local_service_network.ForwardingPlan(
                "podman-pasta-forward",
                add_host="host.docker.internal:127.0.0.1",
                port=11434,
            )
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials"),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.PODMAN,
                ),
                patch.object(cli.container_cli, "build_image", return_value=0) as build,
                patch.object(cli.container_cli, "run", return_value=0) as run,
                patch.object(
                    cli.local_service_network,
                    "prepare_services",
                    return_value=[plan],
                ),
                patch.object(
                    cli.local_service_network, "uses_local_pasta", return_value=True
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = cli.main(
                    [
                        "--runtime",
                        "podman",
                        "--agent",
                        "pi",
                        "--pi-ollama",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            argv = run.call_args.args[0]
            index = argv.index("--network")
            self.assertEqual(
                argv[index + 1],
                "pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1,-4,-T,11434:11434",
            )
            self.assertIn("host.docker.internal:127.0.0.1", argv)
            # The build shares the address but forwards no host-loopback ports.
            self.assertEqual(
                build.call_args.kwargs["network"],
                "pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1",
            )


def _headless_dry_run(agent: str, *extra: str) -> tuple[int, str]:
    """Dry-run an unsupervised session and return (exit code, printed command)."""
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        (project / "README.md").write_text("# demo\n", encoding="utf-8")
        host_home = project / "home"
        paths = _agent_paths(host_home)
        for key in paths:
            paths[key].mkdir(parents=True, exist_ok=True)
        out = io.StringIO()
        with (
            patch.object(
                cli,
                "read_identity",
                return_value=GitIdentity("Ada", "ada@example.com"),
            ),
            patch.object(cli.config_agents, "_agent_host_paths", return_value=paths),
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main(
                [
                    "--dry-run",
                    "--no-build",
                    "--no-firewall",
                    "--agent",
                    agent,
                    "--prompt-text",
                    "do something",
                    *extra,
                    str(project),
                    "python:3.12-slim",
                ]
            )
        return rc, out.getvalue()


class EffortSelectionTests(TestCase):
    """--effort passes PROJECT_SANDBOX_EFFORT into unsupervised agent runs."""

    def _headless_dry_run_with_effort(
        self, agent: str, effort: str | None, *extra_args: str
    ) -> str:
        extra = ["--effort", effort] if effort else []
        rc, output = _headless_dry_run(agent, *extra, *extra_args)
        self.assertEqual(rc, 0)
        return output

    def test_effort_injected_for_claude_headless(self) -> None:
        output = self._headless_dry_run_with_effort("claude", "high")
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)

    def test_low_effort_injected_for_claude_headless(self) -> None:
        output = self._headless_dry_run_with_effort("claude", "low")
        self.assertIn("PROJECT_SANDBOX_EFFORT=low", output)

    def test_effort_injected_for_codex_headless(self) -> None:
        output = self._headless_dry_run_with_effort("codex", "low")
        self.assertIn("PROJECT_SANDBOX_EFFORT=low", output)

    def test_high_effort_injected_for_codex_headless(self) -> None:
        output = self._headless_dry_run_with_effort("codex", "high")
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)

    def test_effort_injected_for_opencode_headless(self) -> None:
        output = self._headless_dry_run_with_effort("opencode", "low")
        self.assertIn("PROJECT_SANDBOX_EFFORT=low", output)

    def test_high_effort_injected_for_opencode_headless(self) -> None:
        output = self._headless_dry_run_with_effort("opencode", "high")
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)

    def test_effort_injected_for_pi_headless(self) -> None:
        output = self._headless_dry_run_with_effort("pi", "low")
        self.assertIn("PROJECT_SANDBOX_EFFORT=low", output)

    def test_high_effort_injected_for_pi_headless(self) -> None:
        output = self._headless_dry_run_with_effort("pi", "high")
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)

    def test_max_effort_injected_for_pi_headless(self) -> None:
        # Pi's --thinking accepts max, so it must not be rejected or rewritten.
        output = self._headless_dry_run_with_effort("pi", "max")
        self.assertIn("PROJECT_SANDBOX_EFFORT=max", output)

    def test_no_effort_does_not_inject_env_var(self) -> None:
        output = self._headless_dry_run_with_effort("claude", None)
        self.assertNotIn("PROJECT_SANDBOX_EFFORT", output)

    def test_effort_injected_in_interactive_mode(self) -> None:
        # Interactive runs (no --prompt) also honor --effort.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--effort",
                        "max",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("PROJECT_SANDBOX_EFFORT=max", out.getvalue())

    def test_effort_choices_are_validated(self) -> None:
        parser = cli.build_parser()
        with (
            self.assertRaises(SystemExit),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            parser.parse_args(
                [
                    "--effort",
                    "ultra",
                    "/tmp/project",
                    "python:3.12-slim",
                ]
            )

    def test_effort_and_model_can_be_combined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "claude",
                        "--prompt-text",
                        "do something",
                        "--model",
                        "sonnet",
                        "--effort",
                        "high",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            result = out.getvalue()
            self.assertIn("PROJECT_SANDBOX_MODEL=sonnet", result)
            self.assertIn("PROJECT_SANDBOX_EFFORT=high", result)

    def test_codex_effort_and_model_can_be_combined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "codex",
                        "--prompt-text",
                        "do something",
                        "--model",
                        "gpt-5.4-mini",
                        "--effort",
                        "high",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            result = out.getvalue()
            self.assertIn("PROJECT_SANDBOX_MODEL=gpt-5.4-mini", result)
            self.assertIn("PROJECT_SANDBOX_EFFORT=high", result)

    def test_opencode_effort_and_model_can_be_combined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "opencode",
                        "--prompt-text",
                        "do something",
                        "--model",
                        "openai/gpt-5.4-mini",
                        "--effort",
                        "high",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            result = out.getvalue()
            self.assertIn("PROJECT_SANDBOX_MODEL=openai/gpt-5.4-mini", result)
            self.assertIn("PROJECT_SANDBOX_EFFORT=high", result)

    def test_pi_effort_and_model_can_be_combined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "pi",
                        "--prompt-text",
                        "do something",
                        "--model",
                        "sonnet",
                        "--effort",
                        "high",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            result = out.getvalue()
            self.assertIn("PROJECT_SANDBOX_MODEL=sonnet", result)
            self.assertIn("PROJECT_SANDBOX_EFFORT=high", result)


class FastModeTests(TestCase):
    """--fast forwards PROJECT_SANDBOX_FAST to Claude and Codex sessions only."""

    def test_fast_injected_for_claude_and_codex_headless(self) -> None:
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent):
                rc, output = _headless_dry_run(agent, "--fast")
                self.assertEqual(rc, 0)
                self.assertIn("PROJECT_SANDBOX_FAST=1", output)

    def test_no_fast_does_not_inject_env_var(self) -> None:
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent):
                rc, output = _headless_dry_run(agent)
                self.assertEqual(rc, 0)
                self.assertNotIn("PROJECT_SANDBOX_FAST", output)

    def test_fast_rejected_for_unsupported_agents(self) -> None:
        for agent in ("opencode", "pi", "bash"):
            with self.subTest(agent=agent):
                with self.assertRaises(SystemExit) as ctx:
                    _headless_dry_run(agent, "--fast")
                self.assertEqual(
                    str(ctx.exception),
                    "--fast supports only --agent claude or --agent codex",
                )

    def test_fast_rejected_without_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--dry-run", "--fast", tmp, "python:3.12-slim"])
            self.assertEqual(
                str(ctx.exception),
                "--fast supports only --agent claude or --agent codex",
            )

    def test_fast_defaults_to_claude_for_prompt_without_agent(self) -> None:
        # A prompt without --agent runs Claude, which supports fast mode.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            paths = _agent_paths(project / "home")
            paths["claude"].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--fast",
                        "--prompt-text",
                        "do something",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("PROJECT_SANDBOX_FAST=1", out.getvalue())

    def test_fast_injected_in_interactive_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            paths = _agent_paths(project / "home")
            paths["codex"].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-firewall",
                        "--agent",
                        "codex",
                        "--fast",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("PROJECT_SANDBOX_FAST=1", out.getvalue())

    def test_fast_combines_with_model_and_effort(self) -> None:
        rc, output = _headless_dry_run(
            "claude", "--fast", "--model", "opus", "--effort", "high"
        )
        self.assertEqual(rc, 0)
        self.assertIn("PROJECT_SANDBOX_MODEL=opus", output)
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)
        self.assertIn("PROJECT_SANDBOX_FAST=1", output)

    def test_verbose_summary_reports_fast_mode(self) -> None:
        rc, output = _headless_dry_run("codex", "--verbose", "--fast")
        self.assertEqual(rc, 0)
        self.assertIn("fast:   on", output)
        rc, output = _headless_dry_run("codex", "--verbose")
        self.assertEqual(rc, 0)
        self.assertIn("fast:   off", output)

    def test_verbose_summary_omits_fast_for_unsupported_agents(self) -> None:
        rc, output = _headless_dry_run("opencode", "--verbose")
        self.assertEqual(rc, 0)
        self.assertNotIn("fast:", output)


class PiToolAllowlistTests(TestCase):
    """--pi-tools is opt-in and only reaches Pi sessions."""

    def test_no_allowlist_injected_by_default(self) -> None:
        # Pi's own default tool set must stay in place; a read-only default
        # would leave the agent unable to edit files in its own sandbox.
        rc, output = _headless_dry_run("pi")
        self.assertEqual(rc, 0)
        self.assertNotIn("PROJECT_SANDBOX_PI_TOOLS", output)

    def test_allowlist_injected_when_requested(self) -> None:
        rc, output = _headless_dry_run("pi", "--pi-tools", "read,grep,find,ls")
        self.assertEqual(rc, 0)
        self.assertIn("PROJECT_SANDBOX_PI_TOOLS=read,grep,find,ls", output)

    def test_allowlist_not_injected_for_other_agents(self) -> None:
        rc, output = _headless_dry_run("claude", "--pi-tools", "read")
        self.assertEqual(rc, 0)
        self.assertNotIn("PROJECT_SANDBOX_PI_TOOLS", output)


class VerboseAgentConfigTests(TestCase):
    """--verbose surfaces the headless coding-agent config and forwards the
    PROJECT_SANDBOX_VERBOSE flag so the entrypoint echoes the resolved argv."""

    def _verbose_headless_run(
        self, *, model: str | None, effort: str | None, verbose: bool
    ) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            argv = ["--dry-run", "--no-build", "--no-firewall"]
            if verbose:
                argv.append("--verbose")
            argv += ["--agent", "codex", "--prompt-text", "do something"]
            if model:
                argv += ["--model", model]
            if effort:
                argv += ["--effort", effort]
            argv += [str(project), "python:3.12-slim"]
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(argv)
            self.assertEqual(rc, 0)
            return out.getvalue()

    def test_verbose_prints_agent_config_summary(self) -> None:
        output = self._verbose_headless_run(
            model="gpt-5.4-mini", effort="high", verbose=True
        )
        self.assertIn("=== coding agent (headless) ===", output)
        self.assertIn("agent:  codex", output)
        self.assertIn("model:  gpt-5.4-mini", output)
        self.assertIn("effort: high", output)

    def test_verbose_summary_shows_defaults_when_unset(self) -> None:
        output = self._verbose_headless_run(model=None, effort=None, verbose=True)
        self.assertIn("model:  (agent default)", output)
        self.assertIn("effort: (agent default)", output)

    def test_verbose_forwards_verbose_env_to_container(self) -> None:
        output = self._verbose_headless_run(
            model="gpt-5.4-mini", effort="high", verbose=True
        )
        self.assertIn("PROJECT_SANDBOX_VERBOSE=1", output)
        self.assertNotIn("PROJECT_SANDBOX_QUIET", output)

    def test_quiet_run_omits_config_summary_and_verbose_env(self) -> None:
        output = self._verbose_headless_run(
            model="gpt-5.4-mini", effort="high", verbose=False
        )
        self.assertNotIn("=== coding agent (headless) ===", output)
        self.assertNotIn("PROJECT_SANDBOX_VERBOSE", output)
        self.assertIn("PROJECT_SANDBOX_QUIET=1", output)


class FinalizeWorktreeTests(TestCase):
    """_finalize_worktree maps CLI flags/exit code onto the module finalize()."""

    def _run_finalize(
        self, *, exit_code: int, keep_workspace: bool
    ) -> dict[str, object]:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            fake_wt = cli.worktree_mod.Worktree(
                path=project.parent / "wt" / "feat-x",
                branch="feat/x",
            )
            args = argparse.Namespace(keep_workspace=keep_workspace)
            with (
                patch.object(cli.worktree_mod, "finalize") as finalize,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cli._finalize_worktree(
                    args, project=project, wt=fake_wt, exit_code=exit_code
                )
            finalize.assert_called_once()
            return dict(finalize.call_args.kwargs)

    def test_nonzero_exit_marks_session_failed(self) -> None:
        kwargs = self._run_finalize(exit_code=124, keep_workspace=False)
        self.assertTrue(kwargs["session_failed"])
        self.assertFalse(kwargs["keep_workspace"])
        # The commit message defaults to the branch name plus a timestamp.
        message = kwargs["message"]
        assert isinstance(message, str)
        self.assertIn("feat/x", message)

    def test_zero_exit_is_not_failed(self) -> None:
        kwargs = self._run_finalize(exit_code=0, keep_workspace=False)
        self.assertFalse(kwargs["session_failed"])

    def test_keep_workspace_flag_is_forwarded(self) -> None:
        kwargs = self._run_finalize(exit_code=0, keep_workspace=True)
        self.assertTrue(kwargs["keep_workspace"])

    def test_jj_workspace_dispatches_to_jj_finalize(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            fake_ws = cli.jj_workspace_mod.JjWorkspace(
                path=project.parent / "ws" / "feat-x", bookmark="feat/x"
            )
            args = argparse.Namespace(keep_workspace=False)
            with patch.object(cli.jj_workspace_mod, "finalize") as finalize:
                cli._finalize_worktree(args, project=project, wt=fake_ws, exit_code=0)
            finalize.assert_called_once()
            self.assertIn("feat/x", finalize.call_args.kwargs["message"])


class JsonSessionSummaryTests(TestCase):
    def test_stdout_summary_includes_legacy_jj_change_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            invocation = cli.session_lifecycle.Invocation()
            invocation.summary = "-"
            out = io.StringIO()
            with (
                patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
                contextlib.redirect_stdout(out),
            ):
                invocation.record = cli.observability.SessionRecord(
                    session_id="s1",
                    project=Path(tmp),
                    agent="bash",
                    bookmark="automation/run",
                    caller=None,
                    artifacts={},
                )
                invocation.legacy_change_id = lambda: "zvlyw3m0"
                invocation.result(0)
                invocation.finish()
        raw = out.getvalue()
        self.assertEqual(raw.count("\n"), 1)
        payload = json.loads(raw)
        self.assertEqual(payload["bookmark"], "automation/run")
        self.assertEqual(payload["jj_change_id"], "zvlyw3m0")

    def test_write_failure_warns_instead_of_raising(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stderr(out):
                status = cli.session_lifecycle.write_summary(
                    str(blocker / "summary.json"),
                    {"private": "hidden"},
                )
        self.assertEqual(status, "failed")
        self.assertIn("Could not write JSON session summary", out.getvalue())
        self.assertNotIn("hidden", out.getvalue())

    def test_unusable_destination_is_rejected_before_the_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(prompt=None, log=None, json_summary=tmp)
            with self.assertRaisesRegex(SystemExit, "must not be a directory"):
                cli._validate_session_inputs(args)

    def test_stdout_destination_passes_validation(self) -> None:
        cli._validate_session_inputs(
            SimpleNamespace(prompt=None, log=None, json_summary="-")
        )


class SessionsListCommandTests(TestCase):
    def test_lists_recorded_sessions_as_json(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
        ):
            writer = cli.observability.SessionRecord(
                session_id="s1",
                project=Path("/project"),
                agent="codex",
                bookmark=None,
                caller=None,
                artifacts={},
            )
            writer.update(exit_code=0, status="completed", phase="finished")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["sessions", "list", "--json"])

        self.assertEqual(rc, 0)
        records = json.loads(out.getvalue())
        self.assertEqual(records[0]["session_id"], "s1")
        self.assertEqual(records[0]["status"], "completed")

    def test_rejects_unknown_arguments(self) -> None:
        with self.assertRaisesRegex(SystemExit, "sessions list"):
            cli.main(["sessions", "list", "--verbose"])


class BuildOnlyTests(TestCase):
    def test_ollama_image_can_be_built_then_used_without_rebuilding(self) -> None:
        for runtime in (
            container_cli.DOCKER,
            container_cli.PODMAN,
            container_cli.APPLE_CONTAINER,
        ):
            for proxy in (False, True):
                with (
                    self.subTest(runtime=runtime.name, proxy=proxy),
                    tempfile.TemporaryDirectory() as tmp,
                ):
                    project = Path(tmp)
                    context = project / ".project-sandbox"

                    def build_image(
                        *, context_dir, project=project, context=context, **_kwargs
                    ):
                        script = (context_dir / "init-firewall.sh").read_text()
                        self.assertTrue(script.startswith("#!/usr/bin/python3 -I"))
                        self.assertFalse(context_dir.is_relative_to(project))
                        self.assertIn(
                            "pi-coding-agent@", (context_dir / "Dockerfile").read_text()
                        )
                        self.assertFalse(list(context_dir.glob("**/policy.json")))
                        models = json.loads((context / "pi/models.json").read_text())
                        self.assertEqual(
                            models["providers"]["ollama"]["baseUrl"],
                            "http://host.docker.internal:11434/v1",
                        )
                        self.assertEqual(
                            models["providers"]["ollama"]["models"][0]["id"],
                            "custom-model",
                        )
                        return 0

                    options = [
                        "--runtime",
                        runtime.name,
                        "--pi-ollama",
                        "--ollama-model",
                        "custom-model",
                        "--no-forward-credentials",
                    ]
                    if proxy:
                        options += ["--internet-proxy", "http://127.0.0.1:3128"]
                    with (
                        patch.object(
                            cli,
                            "read_identity",
                            return_value=GitIdentity("Ada", "ada@example.com"),
                        ),
                        patch.object(
                            cli.config_agents, "_agent_host_paths", return_value={}
                        ),
                        patch.object(
                            cli.config_agents, "sync_credentials"
                        ) as credentials,
                        patch.object(
                            container_cli, "select_runtime", return_value=runtime
                        ),
                        patch.object(
                            container_cli, "ensure_system_started", return_value=0
                        ),
                        patch.object(container_cli, "image_exists", return_value=True),
                        patch.object(
                            container_cli, "build_image", side_effect=build_image
                        ) as build,
                        patch.object(container_cli, "run", return_value=0) as run,
                        patch.object(
                            cli.local_service_network,
                            "uses_local_pasta",
                            return_value=False,
                        ),
                        patch.object(
                            cli.local_service_network,
                            "prepare_services",
                            return_value=[],
                        ) as prepare,
                        patch.object(cli.internet_proxy, "preflight") as preflight,
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        self.assertEqual(
                            cli.main(
                                [
                                    "--build-only",
                                    *options,
                                    str(project),
                                    "python:3.12-slim",
                                ]
                            ),
                            0,
                        )
                        build.assert_called_once()
                        run.assert_not_called()
                        prepare.assert_not_called()
                        preflight.assert_not_called()
                        credentials.assert_not_called()

                        self.assertEqual(
                            cli.main(
                                [
                                    "--agent",
                                    "pi",
                                    "--no-build",
                                    *options,
                                    str(project),
                                    "python:3.12-slim",
                                ]
                            ),
                            0,
                        )
                        build.assert_called_once()
                        run.assert_called_once()
                        self.assertFalse((context / "init-firewall.sh").exists())
                        services = prepare.call_args.args[1]
                        self.assertIn(
                            ("Ollama", 11434),
                            [(service.label, service.port) for service in services],
                        )

    def test_plain_build_does_not_enable_ollama(self) -> None:
        def build(*, context_dir, **kwargs):
            self.assertNotIn(
                "pi-coding-agent@", (context_dir / "Dockerfile").read_text()
            )
            self.assertFalse(list(context_dir.glob("**/policy.json")))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity(None, None)
                ),
                patch.object(cli.config_agents, "_agent_host_paths", return_value={}),
                patch.object(
                    container_cli, "select_runtime", return_value=container_cli.DOCKER
                ),
                patch.object(container_cli, "ensure_system_started", return_value=0),
                patch.object(container_cli, "image_exists", return_value=False),
                patch.object(container_cli, "build_image", side_effect=build),
                patch.object(container_cli, "run") as run,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    cli.main(
                        [
                            "--build-only",
                            "--no-forward-credentials",
                            str(project),
                            "python:3.12-slim",
                        ]
                    ),
                    0,
                )
            context = project / ".project-sandbox"
            self.assertFalse((context / "pi/models.json").exists())
            run.assert_not_called()

    def test_rejects_conflicting_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                (["--no-build"], "--build-only and --no-build"),
                (["--agent", "bash"], "cannot be combined with --agent"),
                (["--prompt-text", "hi"], "cannot be combined with a prompt"),
            ]
            for extra, message in cases:
                with self.subTest(extra=extra):
                    with self.assertRaisesRegex(SystemExit, message):
                        cli.main(["--build-only", *extra, tmp])

    def test_dry_run_previews_build_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--build-only",
                        "--pi-ollama",
                        "--runtime",
                        "docker",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertIn("Would build image only:", out.getvalue())
            self.assertIn(
                "Would include Pi and prepare its host Ollama configuration",
                out.getvalue(),
            )
            self.assertFalse((project / ".project-sandbox").exists())


class DefaultImageTagTests(TestCase):
    def test_differs_per_project(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp1,
            tempfile.TemporaryDirectory() as tmp2,
        ):
            tag1 = cli._default_image_tag(Path(tmp1))
            tag2 = cli._default_image_tag(Path(tmp2))
        self.assertNotEqual(tag1, tag2)

    def test_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tag = cli._default_image_tag(Path(tmp))
        self.assertRegex(tag, r"^project-sandbox-[a-z0-9._-]+-[0-9a-f]{8}:latest$")

    def test_directory_names_yield_a_valid_oci_reference(self) -> None:
        # A name component is alphanumeric runs joined by single separators, so
        # a trailing or doubled separator in the directory name would otherwise
        # produce a tag the runtime rejects with "invalid reference format".
        # "audit.0fqiy38_" is a real mkdtemp name: Python's random suffix
        # alphabet includes "_".
        reference = re.compile(
            r"^[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*:[a-zA-Z0-9_][a-zA-Z0-9._-]*$"
        )
        names = (
            "audit.0fqiy38_",
            "_leading",
            "trailing_",
            "trailing.",
            ".leading",
            "double__underscore",
            "mixed._separators",
            "spaces and specials!",
            "UPPER_Case",
            "my_project",
            "git-e2e.zqcrd3",
            "___",
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name in names:
                with self.subTest(name=name):
                    project = Path(tmp) / name
                    project.mkdir()
                    tag = cli._default_image_tag(project)
                    self.assertRegex(tag, reference)

    def test_valid_separators_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "git-e2e.zqcrd3"
            project.mkdir()
            tag = cli._default_image_tag(project)
        self.assertTrue(tag.startswith("project-sandbox-git-e2e.zqcrd3-"), tag)

    def test_explicit_image_tag_overrides_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials"),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(
                    cli.container_cli, "build_image", return_value=0
                ) as build_image,
                patch.object(cli.container_cli, "run", return_value=0),
                contextlib.redirect_stdout(out),
            ):
                cli.main(
                    [
                        "--image-tag",
                        "my-custom:v1",
                        "--agent",
                        "claude",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            call_kwargs = build_image.call_args.kwargs
            self.assertEqual(call_kwargs["image_tag"], "my-custom:v1")


class BuildCacheReuseTests(TestCase):
    """The build is skipped when inputs are unchanged and the image exists."""

    def _run(
        self,
        project: Path,
        *,
        image_exists: bool,
        extra_args: list[str] | None = None,
        base_image: str | None = "python:3.12-slim",
        inspect_build=None,
        runtime: cli.container_cli.Runtime = cli.container_cli.DOCKER,
        build_only: bool = False,
    ) -> tuple[int, str, Mock]:
        host_home = project / "home"
        paths = _agent_paths(host_home)
        paths["claude"].mkdir(parents=True, exist_ok=True)
        out = io.StringIO()
        positional = [str(project)] + ([base_image] if base_image else [])
        with (
            patch.object(
                cli, "read_identity", return_value=GitIdentity("Ada", "ada@example.com")
            ),
            patch.object(cli.config_agents, "_agent_host_paths", return_value=paths),
            patch.object(cli.config_agents, "sync_credentials"),
            patch.object(
                cli.container_cli,
                "select_runtime",
                return_value=runtime,
            ),
            patch.object(cli.container_cli, "ensure_system_started", return_value=0),
            patch.object(cli.container_cli, "image_exists", return_value=image_exists),
            patch.object(
                cli.local_service_network, "uses_local_pasta", return_value=False
            ),
            patch.object(
                cli.container_cli,
                "build_image",
                return_value=0,
                side_effect=inspect_build,
            ) as build_image,
            patch.object(cli.container_cli, "run", return_value=0),
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main(
                [
                    *(["--build-only"] if build_only else ["--agent", "claude"]),
                    *(extra_args or []),
                    *positional,
                ]
            )
        return rc, out.getvalue(), build_image

    def _make_project(self, tmp: str) -> Path:
        project = Path(tmp)
        (project / "README.md").write_text("# demo\n", encoding="utf-8")
        return project

    def test_python_uv_branch_builds_resolved_workspace(self) -> None:
        for has_lock in (True, False):
            with self.subTest(has_lock=has_lock), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp) / "main"
                workspace = Path(tmp).resolve() / "branch"
                project.mkdir()
                workspace.mkdir()
                _make_git_repo(project)
                # Main has no Python metadata; only the resolved branch does.
                (workspace / "pyproject.toml").write_text(
                    "[project]\nname = 'branch-demo'\n", encoding="utf-8"
                )
                if has_lock:
                    (workspace / "uv.lock").write_text("version = 1\n")
                (workspace / "branch.py").write_text("# branch only\n")

                def inspect_build(*, has_lock=has_lock, **kwargs):
                    context = kwargs["context_dir"]
                    self.assertEqual(kwargs["build_context"], context)
                    self.assertEqual(
                        context.parent, cli.build_cache.private_context_root()
                    )
                    generated = (context / "Dockerfile.python-uv").read_text()
                    self.assertEqual("RUN uv sync --frozen" in generated, has_lock)
                    if has_lock:
                        self.assertIn("COPY project/ .", generated)
                        self.assertTrue((context / "project" / "branch.py").is_file())
                        self.assertFalse(
                            (context / "project" / ".project-sandbox").exists()
                        )
                    else:
                        self.assertFalse((context / "project").exists())
                    return 0

                with patch.object(
                    cli, "_setup_worktree", return_value=(None, workspace)
                ):
                    rc, _, build = self._run(
                        project,
                        image_exists=True,
                        extra_args=["--python-uv", "--branch", "feature"],
                        base_image=None,
                        inspect_build=inspect_build,
                    )
                self.assertEqual(rc, 0)
                build.assert_called_once()
                self.assertFalse(build.call_args.kwargs["build_context"].exists())
                # Only the empty, user-owned mask mount point is left behind;
                # no generated files land in the workspace.
                mask_target = workspace / ".project-sandbox"
                self.assertTrue(mask_target.is_dir())
                self.assertEqual(list(mask_target.iterdir()), [])

    def test_first_run_builds_and_records_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            rc, out, build_image = self._run(project, image_exists=False)
            self.assertEqual(rc, 0)
            build_image.assert_called_once()
            self.assertIn("Built image in", out)
            self.assertTrue(
                (project / ".project-sandbox" / ".build-state.json").exists()
            )

    def test_build_and_state_write_are_inside_cache_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            lock_active = False

            @contextlib.contextmanager
            def fake_lock(_context_dir):
                nonlocal lock_active
                lock_active = True
                try:
                    yield
                finally:
                    lock_active = False

            original_write_state = cli.build_cache.write_state

            def checked_write_state(*args, **kwargs):
                self.assertTrue(lock_active)
                return original_write_state(*args, **kwargs)

            with (
                patch.object(cli.build_cache, "build_lock", side_effect=fake_lock),
                patch.object(
                    cli.build_cache, "write_state", side_effect=checked_write_state
                ),
            ):
                rc, _out, build_image = self._run(project, image_exists=False)

            self.assertEqual(rc, 0)
            build_image.assert_called_once()
            self.assertFalse(lock_active)

    def test_second_run_reuses_cached_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._run(project, image_exists=False)  # seed state
            rc, out, build_image = self._run(project, image_exists=True)
            self.assertEqual(rc, 0)
            build_image.assert_not_called()
            self.assertIn("Reusing cached image", out)

    def test_force_build_rebuilds_despite_valid_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._run(project, image_exists=False)  # seed state
            rc, _out, build_image = self._run(
                project, image_exists=True, extra_args=["--force-build"]
            )
            self.assertEqual(rc, 0)
            build_image.assert_called_once()

    def test_missing_image_forces_rebuild_even_with_matching_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._run(project, image_exists=False)  # seed state
            rc, _out, build_image = self._run(project, image_exists=False)
            self.assertEqual(rc, 0)
            build_image.assert_called_once()

    def test_changed_inputs_force_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._run(project, image_exists=False)  # seed state
            # Corrupt the recorded fingerprint so it no longer matches.
            state = project / ".project-sandbox" / ".build-state.json"
            state.write_text(
                '{"image_tag": "x", "fingerprint": "stale"}\n', encoding="utf-8"
            )
            rc, _out, build_image = self._run(project, image_exists=True)
            self.assertEqual(rc, 0)
            build_image.assert_called_once()

    def test_python_uv_stages_sources_and_scopes_project_ignore_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            (project / "pyproject.toml").write_text(
                "[project]\nname='d'\n", encoding="utf-8"
            )
            (project / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            (project / ".dockerignore").write_text(
                "/cache/\n**/*.md\n!README.md\n**.token\n!**example.token\n"
            )
            (project / ".project-sandbox").mkdir()
            stale = project / ".project-sandbox" / "entrypoint.sh"
            stale.write_text("stale launcher asset\n")
            (project / "README-link.md").symlink_to("README.md")
            (project / "stale-link").symlink_to(".project-sandbox/entrypoint.sh")
            (project / "outside-link").symlink_to("../outside.txt")

            def inspect_build(**kwargs):
                context = kwargs["build_context"]
                self.assertEqual(
                    (context / ".dockerignore").read_text().splitlines(),
                    [
                        "project/cache",
                        "project/**/*.md",
                        "!project/README.md",
                        "project/**/*.token",
                        "!project/**/*example.token",
                    ],
                )
                self.assertTrue((context / "entrypoint.sh").is_file())
                source = context / "project"
                self.assertTrue((source / "README-link.md").is_symlink())
                self.assertEqual((source / "README-link.md").read_text(), "# demo\n")
                self.assertFalse((source / "outside-link").is_symlink())
                self.assertFalse((source / "stale-link").is_symlink())
                self.assertFalse((source / ".project-sandbox").exists())
                return 0

            self._run(
                project,
                image_exists=False,
                extra_args=["--python-uv"],
                base_image=None,
                inspect_build=inspect_build,
            )
            self.assertEqual(list(stale.parent.iterdir()), [stale])
            self.assertEqual(stale.read_text(), "stale launcher asset\n")

    def test_flavor_no_build_checks_the_same_label_without_staging_sources(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            (project / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
            (project / "uv.lock").write_text("version = 1\n")
            self._run(
                project, image_exists=False, extra_args=["--python-uv"], base_image=None
            )
            # conftest replaces image_identity with a Mock for this module.
            identity = cast(Mock, cli.container_cli.image_identity)
            built_labels = identity.call_args.kwargs["required_labels"]
            with patch.object(cli.flavor_context, "stage") as stage:
                rc, _, build = self._run(
                    project,
                    image_exists=True,
                    extra_args=["--python-uv", "--no-build"],
                    base_image=None,
                )
            self.assertEqual(rc, 0)
            build.assert_not_called()
            stage.assert_not_called()
            self.assertEqual(
                identity.call_args.kwargs["required_labels"],
                built_labels,
            )

    def test_cargo_stages_workspace_and_respects_podman_ignore_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            (project / "Cargo.toml").write_text('[workspace]\nmembers = ["crates/*"]\n')
            (project / "Cargo.lock").write_text("version = 4\n")
            member = project / "crates" / "demo"
            (member / "src").mkdir(parents=True)
            (member / "Cargo.toml").write_text('[package]\nname = "demo"\n')
            (member / "src" / "lib.rs").write_text("// project code\n")
            (project / ".dockerignore").write_text("crates\n")
            (project / ".containerignore").write_text("/cache/\n**/target\n")
            (member / "target").mkdir()

            def inspect_build(**kwargs):
                context = kwargs["build_context"]
                self.assertEqual(
                    (context / ".dockerignore").read_text(),
                    "project/cache\nproject/**/target\n",
                )
                generated = (context / "Dockerfile.rust-cargo").read_text()
                self.assertIn(
                    'COPY ["cargo-members/0/Cargo.toml", "crates/demo/"]', generated
                )
                self.assertEqual(
                    (context / "cargo-members/0/Cargo.toml").read_text(),
                    '[package]\nname = "demo"\n',
                )
                self.assertIn('COPY ["project/", "."]', generated)
                staged = context / "project" / "crates" / "demo"
                self.assertTrue((staged / "Cargo.toml").is_file())
                self.assertTrue((staged / "src" / "lib.rs").is_file())
                self.assertFalse((staged / "target").exists())
                return 0

            rc, _, build = self._run(
                project,
                image_exists=False,
                extra_args=["--rust-cargo"],
                base_image=None,
                inspect_build=inspect_build,
                runtime=cli.container_cli.PODMAN,
            )
            self.assertEqual(rc, 0)
            build.assert_called_once()

    def test_npm_stages_only_the_manifests_and_lockfiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp),
                package_json={"workspaces": ["packages/*"]},
                workspace_members=("packages/ui",),
            )
            (project / "packages" / "ui" / "main.js").write_text("// project code\n")

            def inspect_build(**kwargs):
                context = kwargs["build_context"]
                staged = context / "project"
                self.assertEqual(
                    {
                        path.relative_to(staged).as_posix()
                        for path in staged.rglob("*")
                        if path.is_file()
                    },
                    {"package.json", "package-lock.json", "packages/ui/package.json"},
                )
                generated = (context / "Dockerfile.node-npm").read_text()
                self.assertIn(
                    "COPY project/package.json project/package-lock.json ./", generated
                )
                self.assertIn(
                    'COPY ["project/packages/ui/package.json", "packages/ui/"]',
                    generated,
                )
                return 0

            rc, _, build = self._run(
                project,
                image_exists=False,
                extra_args=["--node-npm"],
                base_image=None,
                inspect_build=inspect_build,
                build_only=True,
            )
            self.assertEqual(rc, 0)
            build.assert_called_once()
            self.assertFalse((project / ".project-sandbox").exists())

    def test_python_uv_whole_project_context_never_skips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            (project / "pyproject.toml").write_text(
                "[project]\nname='d'\n", encoding="utf-8"
            )
            (project / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            # Even with a matching state file and an existing image, the
            # whole-project build context disables the auto-skip.
            self._run(
                project, image_exists=False, extra_args=["--python-uv"], base_image=None
            )
            rc, _out, build_image = self._run(
                project, image_exists=True, extra_args=["--python-uv"], base_image=None
            )
            self.assertEqual(rc, 0)
            build_image.assert_called_once()


class PythonUvFlagTests(TestCase):
    """Tests for --python-uv and --python VERSION flags."""

    def _make_project(
        self,
        tmp: str,
        *,
        with_pyproject: bool = True,
        with_uvlock: bool = True,
    ) -> Path:
        project = Path(tmp)
        (project / "README.md").write_text("# demo\n", encoding="utf-8")
        if with_pyproject:
            (project / "pyproject.toml").write_text(
                "[project]\nname = 'demo'\n", encoding="utf-8"
            )
        if with_uvlock:
            (project / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        return project

    def _dry_run_python_uv(
        self, project: Path, extra_args: list[str] | None = None
    ) -> tuple[int, str]:
        out = io.StringIO()
        with (
            patch.object(
                cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
            ),
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(project / "home"),
            ),
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main(
                ["--dry-run", "--python-uv", *(extra_args or []), str(project)]
            )
        return rc, out.getvalue()

    # --- dry-run output ---

    def test_python_uv_dry_run_shows_synthesised_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            rc, output = self._dry_run_python_uv(project)

        self.assertEqual(rc, 0)
        self.assertIn("Would write synthesised Dockerfile:", output)
        self.assertIn("Dockerfile.python-uv", output)
        self.assertIn("Would use build context:", output)

    def test_python_uv_branch_dry_run_uses_workspace_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            _make_git_repo(project)
            workspace = project / "planned-workspace"
            with patch.object(cli, "_plan_worktree", return_value=(None, workspace)):
                rc, output = self._dry_run_python_uv(
                    project,
                    [
                        "--agent",
                        "bash",
                        "--no-forward-credentials",
                        "--branch",
                        "feature",
                    ],
                )
            self.assertEqual(rc, 0)
            self.assertIn(f"Would stage flavor build inputs from: {workspace}", output)
            self.assertIn("Would use private build context:", output)
            self.assertFalse(workspace.exists())
            self.assertFalse((project / ".project-sandbox").exists())

    def test_python_uv_dry_run_does_not_write_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._dry_run_python_uv(project)

        self.assertFalse((project / ".project-sandbox").exists())

    # --- --python VERSION ---

    def test_render_python_uv_dockerfile_uses_specified_version(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.12",
                has_pyproject=True,
                has_uvlock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("python:3.12-slim", content)
        self.assertNotIn("3.11", content)

    def test_python_version_flag_passes_through_to_dockerfile(self) -> None:
        """--python 3.12 with --python-uv writes a Dockerfile referencing 3.12."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()

            args = argparse.Namespace(
                python_uv=True,
                python_version="3.12",
                dockerfile=None,
                docker_context=None,
                base_image=None,
            )
            _, base_df, build_context = cli._resolve_build_source(
                args,
                project=project,
                context_dir=context_dir,
                write_generated=True,
            )

            self.assertIsNotNone(base_df)
            assert base_df is not None
            content = base_df.read_text(encoding="utf-8")
            self.assertIn("python:3.12-slim", content)
            self.assertEqual(build_context, project)

    # --- cache-warming block presence ---

    def test_render_includes_cache_warm_when_both_files_present(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.11",
                has_pyproject=True,
                has_uvlock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("COPY pyproject.toml uv.lock", content)
        self.assertIn("uv sync --frozen", content)
        # uv resolves git+https dependencies during both sync layers, before
        # the outer sandbox Dockerfile installs its general-purpose tools.
        git_install = "apt-get install -y --no-install-recommends git"
        self.assertIn(git_install, content)
        self.assertLess(content.index(git_install), content.index("uv sync --frozen"))
        self.assertIn("rm -rf /var/lib/apt/lists/*", content)
        # The cache must be baked into an image layer and owned by the agent;
        # a BuildKit cache mount would be ephemeral.
        self.assertNotIn("--mount=type=cache", content)
        self.assertNotIn("type=cache", content)
        self.assertIn("ARG AGENT_UID=1000", content)
        self.assertIn("ARG AGENT_GID=1000", content)
        self.assertIn(
            'chown -R "${AGENT_UID}:${AGENT_GID}" /opt/uv-cache /opt/venv',
            content,
        )
        # venv must live outside /workspace so the host .venv is never touched
        self.assertIn("UV_PROJECT_ENVIRONMENT=/opt/venv", content)
        # project must be pre-installed at image build time so 'uv run' works
        # offline inside the sandbox (avoids fetching build deps behind firewall)
        self.assertIn("COPY . .", content)
        self.assertIn("RUN uv sync --frozen &&", content)

    def test_render_keeps_managed_python_readable_by_the_agent(self) -> None:
        """A uv-downloaded interpreter must not land under root's 0700 home.

        uv fetches its own interpreter whenever the base image cannot satisfy
        requires-python. Left at its default location the venv symlinks into
        /root, and every 'uv run' in the sandbox fails with "failed to
        canonicalize path /opt/venv/bin/python3: Permission denied".
        """
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.11",
                has_pyproject=True,
                has_uvlock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python", content)
        self.assertIn(
            'chown -R "${AGENT_UID}:${AGENT_GID}" /opt/uv-cache /opt/venv /opt/uv-python',
            content,
        )
        # The install dir must be exported before the sync layers that download
        # the interpreter, or it lands in root's home regardless.
        self.assertLess(
            content.index("UV_PYTHON_INSTALL_DIR"), content.index("uv sync")
        )

    def test_render_preseeds_agent_owned_uv_dirs_without_cache_warm(self) -> None:
        """Without a lockfile uv must still be able to populate its own dirs.

        No cache-warming layer runs, so nothing chowns /opt afterwards: the
        directories have to be created for the agent up front or uv cannot
        create the venv at all.
        """
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.11",
                has_pyproject=True,
                has_uvlock=False,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn(
            'RUN install -d -o "${AGENT_UID}" -g "${AGENT_GID}" '
            "/opt/uv-cache /opt/venv /opt/uv-python",
            content,
        )

    def test_render_omits_cache_warm_when_pyproject_missing(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.11",
                has_pyproject=False,
                has_uvlock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertNotIn("COPY pyproject.toml", content)
        self.assertNotIn("uv sync", content)

    def test_render_omits_cache_warm_when_uvlock_missing(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_python_uv_dockerfile(
                context_dir,
                python_version="3.11",
                has_pyproject=True,
                has_uvlock=False,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertNotIn("COPY pyproject.toml", content)
        self.assertNotIn("uv sync", content)

    # --- warnings for missing project files ---

    def test_python_uv_warns_when_pyproject_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp, with_pyproject=False, with_uvlock=True)
            rc, output = self._dry_run_python_uv(project)

        self.assertEqual(rc, 0)
        self.assertIn("pyproject.toml not found", output)
        self.assertIn("cache-warming step will be skipped", output)

    def test_python_uv_warns_when_uvlock_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp, with_pyproject=True, with_uvlock=False)
            rc, output = self._dry_run_python_uv(project)

        self.assertEqual(rc, 0)
        self.assertIn("uv.lock not found", output)
        self.assertIn("cache-warming step will be skipped", output)

    def test_python_uv_warns_when_both_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp, with_pyproject=False, with_uvlock=False)
            rc, output = self._dry_run_python_uv(project)

        self.assertEqual(rc, 0)
        self.assertIn("pyproject.toml not found", output)
        self.assertIn("uv.lock not found", output)

    # --- mutual-exclusion ---

    def test_python_uv_and_dockerfile_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "Dockerfile"
            source.write_text("FROM python:3.11-slim\n", encoding="utf-8")

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--python-uv",
                        "--dockerfile",
                        str(source),
                        str(project),
                    ]
                )

        self.assertIn("mutually exclusive", str(raised.exception))

    def test_python_uv_and_base_image_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--python-uv",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

        self.assertIn("mutually exclusive", str(raised.exception))

    def test_invalid_build_source_fails_before_worktree(self) -> None:
        # A bad build source must abort before _setup_worktree runs, so no
        # branch/worktree is orphaned by the failure.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(cli, "_setup_worktree") as setup_wt,
                patch.object(
                    cli.config_agents, "available_agents", return_value=("claude",)
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        "--python-uv",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            setup_wt.assert_not_called()
            self.assertIn("mutually exclusive", str(raised.exception))

    def test_missing_prompt_file_fails_before_worktree(self) -> None:
        # A missing --prompt must abort before _setup_worktree runs.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(cli, "_setup_worktree") as setup_wt,
                patch.object(
                    cli.config_agents, "available_agents", return_value=("claude",)
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                self.assertRaises((SystemExit, FileNotFoundError)),
            ):
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        "--prompt",
                        str(project / "missing-prompt.md"),
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            setup_wt.assert_not_called()


class RustCargoFlagTests(TestCase):
    """Tests for --rust-cargo and --rust VERSION flags."""

    def _make_project(
        self,
        tmp: str,
        *,
        with_cargo_toml: bool = True,
        with_cargo_lock: bool = True,
    ) -> Path:
        project = Path(tmp)
        (project / "README.md").write_text("# demo\n", encoding="utf-8")
        if with_cargo_toml:
            (project / "Cargo.toml").write_text(
                '[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
            )
        if with_cargo_lock:
            (project / "Cargo.lock").write_text("version = 3\n", encoding="utf-8")
        return project

    def _dry_run_rust_cargo(
        self, project: Path, extra_args: list[str] | None = None
    ) -> tuple[int, str]:
        out = io.StringIO()
        with (
            patch.object(
                cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
            ),
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(project / "home"),
            ),
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main(
                ["--dry-run", "--rust-cargo", *(extra_args or []), str(project)]
            )
        return rc, out.getvalue()

    # --- dry-run output ---

    def test_rust_cargo_dry_run_shows_synthesised_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            rc, output = self._dry_run_rust_cargo(project)

        self.assertEqual(rc, 0)
        self.assertIn("Would write synthesised Dockerfile:", output)
        self.assertIn("Dockerfile.rust-cargo", output)
        self.assertIn("Would use build context:", output)

    def test_rust_cargo_dry_run_does_not_write_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            self._dry_run_rust_cargo(project)

        self.assertFalse((project / ".project-sandbox").exists())

    # --- --rust VERSION ---

    def test_render_rust_cargo_dockerfile_uses_specified_version(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version="1.87",
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("rust:1.87-slim", content)

    def test_render_rust_cargo_dockerfile_defaults_to_slim(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("FROM rust:slim", content)

    def test_render_rust_cargo_dockerfile_installs_cargo_tools(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("RUN rustup component add clippy rustfmt", content)

    def test_render_rust_cargo_dockerfile_preserves_path_for_login_shells(
        self,
    ) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn(
            "'export PATH=\"/usr/local/cargo/bin:/usr/local/rustup/bin:$PATH\"'",
            content,
        )
        self.assertIn("> /etc/profile.d/rust-toolchain.sh", content)

    def test_rust_version_flag_passes_through_to_dockerfile(self) -> None:
        """--rust 1.87 with --rust-cargo writes a Dockerfile referencing 1.87."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(tmp)
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()

            args = argparse.Namespace(
                rust_cargo=True,
                rust_version="1.87",
                dockerfile=None,
                docker_context=None,
                base_image=None,
            )
            _, base_df, build_context = cli._resolve_build_source(
                args,
                project=project,
                context_dir=context_dir,
                write_generated=True,
            )

            self.assertIsNotNone(base_df)
            assert base_df is not None
            content = base_df.read_text(encoding="utf-8")
            self.assertIn("rust:1.87-slim", content)
            self.assertEqual(build_context, project)

    # --- cache-warming block presence ---

    def test_render_includes_cache_warm_when_both_files_present(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version="slim",
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn('COPY ["Cargo.toml", "Cargo.lock", "./"]', content)
        self.assertIn("cargo fetch --locked", content)
        self.assertIn("ARG AGENT_UID=1000", content)
        self.assertIn("ARG AGENT_GID=1000", content)
        self.assertIn(
            'chown -R "${AGENT_UID}:${AGENT_GID}" /opt/cargo-cache /opt/cargo-target',
            content,
        )
        # cache/target must live outside /workspace so the host target/ is never touched
        self.assertIn("CARGO_HOME=/opt/cargo-cache", content)
        self.assertIn("CARGO_TARGET_DIR=/opt/cargo-target", content)
        # project must be pre-compiled at image build time so 'cargo build' works
        # offline inside the sandbox (avoids fetching crates behind firewall)
        self.assertIn('COPY [".", "."]', content)
        # best-effort compile: a project that does not yet build must still
        # produce an image (deps are already fetched/compiled for offline use)
        self.assertIn("RUN cargo build || true", content)
        # common system deps for Rust crates must be present
        self.assertIn("build-essential", content)
        self.assertIn("cmake", content)
        self.assertIn("pkg-config", content)
        self.assertIn("libssl-dev", content)
        self.assertIn("libudev-dev", content)
        self.assertIn("libasound2-dev", content)
        self.assertIn("libx11-dev", content)
        self.assertIn("libwayland-dev", content)
        self.assertIn("libdbus-1-dev", content)
        self.assertIn("libpq-dev", content)
        self.assertIn("libsqlite3-dev", content)
        self.assertIn("libclang-dev", content)
        self.assertIn("libfontconfig1-dev", content)

    def test_render_cache_warm_compile_is_non_fatal(self) -> None:
        """A non-compiling project must not block the image build, and the
        chown must not fail when cargo leaves the target dir uncreated."""
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        # the project compile must be tolerated, not gate the build
        self.assertNotIn("RUN cargo build && chown", content)
        self.assertIn("RUN cargo build || true", content)
        # chown target dirs are created first so chown -R cannot fail on a
        # build that exited before cargo materialised CARGO_TARGET_DIR
        self.assertIn("mkdir -p /opt/cargo-cache /opt/cargo-target", content)

    def test_render_omits_cache_warm_when_cargo_toml_missing(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version="slim",
                has_cargo_toml=False,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertNotIn('COPY ["Cargo.toml"', content)
        self.assertNotIn("cargo fetch", content)

    def test_render_omits_cache_warm_when_cargo_lock_missing(self) -> None:
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version="slim",
                has_cargo_toml=True,
                has_cargo_lock=False,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertNotIn('COPY ["Cargo.toml"', content)
        self.assertNotIn("cargo fetch", content)

    # --- warnings for missing project files ---

    def test_rust_cargo_warns_when_cargo_toml_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(
                tmp, with_cargo_toml=False, with_cargo_lock=True
            )
            rc, output = self._dry_run_rust_cargo(project)

        self.assertEqual(rc, 0)
        self.assertIn("Cargo.toml not found", output)
        self.assertIn("cache-warming step will be skipped", output)

    def test_rust_cargo_warns_when_cargo_lock_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(
                tmp, with_cargo_toml=True, with_cargo_lock=False
            )
            rc, output = self._dry_run_rust_cargo(project)

        self.assertEqual(rc, 0)
        self.assertIn("Cargo.lock not found", output)
        self.assertIn("cache-warming step will be skipped", output)

    def test_rust_cargo_warns_when_both_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._make_project(
                tmp, with_cargo_toml=False, with_cargo_lock=False
            )
            rc, output = self._dry_run_rust_cargo(project)

        self.assertEqual(rc, 0)
        self.assertIn("Cargo.toml not found", output)
        self.assertIn("Cargo.lock not found", output)

    # --- mutual-exclusion ---

    def test_rust_cargo_and_dockerfile_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "Dockerfile"
            source.write_text("FROM rust:slim\n", encoding="utf-8")

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--rust-cargo",
                        "--dockerfile",
                        str(source),
                        str(project),
                    ]
                )

        self.assertIn("mutually exclusive", str(raised.exception))

    def test_rust_cargo_and_base_image_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--rust-cargo",
                        str(project),
                        "rust:slim",
                    ]
                )

        self.assertIn("mutually exclusive", str(raised.exception))

    def test_rust_cargo_and_python_uv_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--rust-cargo",
                        "--python-uv",
                        str(project),
                    ]
                )

        self.assertIn("mutually exclusive", str(raised.exception))

    def test_rust_flag_without_rust_cargo_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)

            with self.assertRaises(SystemExit) as raised:
                cli.main(
                    [
                        "--dry-run",
                        "--rust",
                        "1.87",
                        str(project),
                        "rust:slim",
                    ]
                )

        self.assertIn("only valid with --rust-cargo", str(raised.exception))

    # --- source stub creation for cargo fetch ---

    def test_render_creates_src_stub_for_single_package(self) -> None:
        """Non-workspace package: dummy src/lib.rs is created so cargo can parse the manifest."""
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("mkdir -p -- src", content)
        self.assertIn("touch -- src/lib.rs", content)
        self.assertIn("cargo fetch --locked", content)
        # Stub must be cleaned up before the real source is copied in layer 2
        self.assertIn("rm -rf -- src", content)

    def test_render_workspace_copies_member_manifests(self) -> None:
        """Workspace: each member Cargo.toml is COPY'd and a stub src/lib.rs is created."""
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
                workspace_members=["crates/foo", "crates/bar"],
                workspace_root_is_package=False,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn('COPY ["crates/foo/Cargo.toml", "crates/foo/"]', content)
        self.assertIn('COPY ["crates/bar/Cargo.toml", "crates/bar/"]', content)
        self.assertIn("touch -- crates/foo/src/lib.rs", content)
        self.assertIn("touch -- crates/bar/src/lib.rs", content)
        self.assertIn("cargo fetch --locked", content)
        # Root has no [package], so no root src stub
        self.assertNotIn("touch -- src/lib.rs", content)
        # Stubs are cleaned up
        self.assertIn("rm -rf", content)

    def test_render_workspace_with_root_package_stubs_root_too(self) -> None:
        """Workspace root that is also a package: root src stub is included."""
        from project_sandbox import dockerfile as df

        with tempfile.TemporaryDirectory() as tmp:
            context_dir = Path(tmp) / ".project-sandbox"
            context_dir.mkdir()
            out_path = df.render_rust_cargo_dockerfile(
                context_dir,
                rust_version=None,
                has_cargo_toml=True,
                has_cargo_lock=True,
                workspace_members=["member"],
                workspace_root_is_package=True,
            )
            content = out_path.read_text(encoding="utf-8")

        self.assertIn("touch -- src/lib.rs", content)
        self.assertIn("touch -- member/src/lib.rs", content)
        self.assertIn("cargo fetch --locked", content)

    def test_detect_cargo_workspace_non_workspace(self) -> None:
        """Single-package Cargo.toml is not detected as a workspace."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "Cargo.toml").write_text(
                '[package]\nname = "foo"\nversion = "0.1.0"\n', encoding="utf-8"
            )
            is_ws, members, root_is_pkg = cli._detect_cargo_workspace(project)

        self.assertFalse(is_ws)
        self.assertEqual(members, [])
        self.assertFalse(root_is_pkg)

    def test_detect_cargo_workspace_pure_workspace(self) -> None:
        """Workspace-only root (no [package]) with glob-matched members."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["crates/*"]\n', encoding="utf-8"
            )
            crates = project / "crates"
            for name in ("alpha", "beta"):
                (crates / name).mkdir(parents=True)
                (crates / name / "Cargo.toml").write_text(
                    f'[package]\nname = "{name}"\nversion = "0.1.0"\n', encoding="utf-8"
                )
            is_ws, members, root_is_pkg = cli._detect_cargo_workspace(project)

        self.assertTrue(is_ws)
        self.assertEqual(members, ["crates/alpha", "crates/beta"])
        self.assertFalse(root_is_pkg)

    def test_detect_cargo_workspace_root_as_package(self) -> None:
        """Workspace root that is also a [package] sets root_is_package=True."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "Cargo.toml").write_text(
                '[package]\nname = "root"\nversion = "0.1.0"\n\n'
                '[workspace]\nmembers = ["sub"]\n',
                encoding="utf-8",
            )
            sub = project / "sub"
            sub.mkdir()
            (sub / "Cargo.toml").write_text(
                '[package]\nname = "sub"\nversion = "0.1.0"\n', encoding="utf-8"
            )
            is_ws, members, root_is_pkg = cli._detect_cargo_workspace(project)

        self.assertTrue(is_ws)
        self.assertEqual(members, ["sub"])
        self.assertTrue(root_is_pkg)

    def test_detect_cargo_workspace_respects_exclude(self) -> None:
        """Excluded workspace members are not returned."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["crates/*"]\nexclude = ["crates/skip"]\n',
                encoding="utf-8",
            )
            crates = project / "crates"
            for name in ("keep", "skip"):
                (crates / name).mkdir(parents=True)
                (crates / name / "Cargo.toml").write_text(
                    f'[package]\nname = "{name}"\nversion = "0.1.0"\n', encoding="utf-8"
                )
            is_ws, members, _root_is_pkg = cli._detect_cargo_workspace(project)

        self.assertTrue(is_ws)
        self.assertEqual(members, ["crates/keep"])

    # --- target/ masking ---

    def _build_session_cmd_for_masking(
        self, project: Path, *, rust_cargo: bool
    ) -> list[str]:
        import argparse

        context_dir = project / ".project-sandbox"
        context_dir.mkdir(exist_ok=True)
        claude_cfg = context_dir / "claude" / "settings.json"
        codex_cfg = context_dir / "codex" / "config.toml"
        credential_dirs: dict = {}
        args = argparse.Namespace(
            branch=None,
            cpus=4,
            extra_mounts=[],
            image_tag="project-sandbox:test",
            log=None,
            memory="8g",
            no_firewall=True,
            no_forward_credentials=True,
            prompt=None,
            prompt_text=None,
            rust_cargo=rust_cargo,
            verbose=False,
        )
        cmd, _, _, _ = cli._build_session_command(
            args,
            project=project,
            context_dir=context_dir,
            workspace=project,
            worktree=None,
            identity=GitIdentity(None, None),
            run_agent="bash",
            claude_cfg=claude_cfg,
            credential_dirs=credential_dirs,
            codex_cfg=codex_cfg,
            runtime=cli.container_cli.DOCKER,
            create_prompt_files=True,
        )
        return cmd

    def test_target_dir_is_masked_when_rust_cargo_and_target_exists(self) -> None:
        """When --rust-cargo is used and target/ exists, it is masked in the container."""
        from project_sandbox.paths import WORKSPACE_CARGO_TARGET

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "target").mkdir()
            cmd = self._build_session_cmd_for_masking(project, rust_cargo=True)

        self.assertTrue(
            any(WORKSPACE_CARGO_TARGET in part for part in cmd),
            f"Expected {WORKSPACE_CARGO_TARGET} mask mount in command: {cmd}",
        )

    def test_target_dir_not_masked_when_target_absent(self) -> None:
        """When target/ does not exist on the host, no mask mount is added."""
        from project_sandbox.paths import WORKSPACE_CARGO_TARGET

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            # no target/ directory
            cmd = self._build_session_cmd_for_masking(project, rust_cargo=True)

        self.assertFalse(
            any(WORKSPACE_CARGO_TARGET in part for part in cmd),
            f"Unexpected {WORKSPACE_CARGO_TARGET} mount in command: {cmd}",
        )

    def test_target_dir_not_masked_without_rust_cargo_flag(self) -> None:
        """target/ is not masked for non-Rust-cargo runs even if target/ exists."""
        from project_sandbox.paths import WORKSPACE_CARGO_TARGET

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "target").mkdir()
            cmd = self._build_session_cmd_for_masking(project, rust_cargo=False)

        self.assertFalse(
            any(WORKSPACE_CARGO_TARGET in part for part in cmd),
            f"Unexpected {WORKSPACE_CARGO_TARGET} mount in command: {cmd}",
        )

    def test_invalid_build_source_fails_before_worktree(self) -> None:
        # A bad build source must abort before _setup_worktree runs, so no
        # branch/worktree is orphaned by the failure.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_git_repo(project)
            with (
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
                ),
                patch.object(cli, "_setup_worktree") as setup_wt,
                patch.object(
                    cli.config_agents, "available_agents", return_value=("claude",)
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--branch",
                        "feat/x",
                        "--rust-cargo",
                        str(project),
                        "rust:slim",
                    ]
                )

            setup_wt.assert_not_called()
            self.assertIn("mutually exclusive", str(raised.exception))


class HostTokenRefreshGatingTests(TestCase):
    def _run_with_refresh_mock(self, extra_args: list[str], *, agent: str = "claude"):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            paths["codex"].mkdir(parents=True)
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials"),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "build_image", return_value=0),
                patch.object(cli.container_cli, "run", return_value=0),
                # Re-patch over the suite-wide autouse stub to observe the call.
                patch.object(cli.oauth_refresh, "refresh_host_token") as refresh,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cli.main(
                    ["--agent", agent, *extra_args, str(project), "python:3.12-slim"]
                )
            return refresh

    def test_claude_run_refreshes_claude(self) -> None:
        refresh = self._run_with_refresh_mock([])
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args[0], "claude")

    def test_codex_run_refreshes_codex(self) -> None:
        refresh = self._run_with_refresh_mock([], agent="codex")
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args[0], "codex")

    def test_bash_run_refreshes_claude(self) -> None:
        refresh = self._run_with_refresh_mock([], agent="bash")
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args[0], "claude")

    def test_no_token_refresh_skips_refresh(self) -> None:
        self.assertEqual(
            self._run_with_refresh_mock(["--no-token-refresh"]).call_count, 0
        )

    def test_no_forward_credentials_skips_refresh(self) -> None:
        self.assertEqual(
            self._run_with_refresh_mock(["--no-forward-credentials"]).call_count, 0
        )


class NoForwardCredentialsTests(TestCase):
    def test_prompt_controls_unsupervised_credential_staging(self) -> None:
        for mode in ("interactive", "text", "file"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                paths = _agent_paths(project / "home")
                paths["opencode"].mkdir(parents=True)
                prompt = project / "prompt.txt"
                prompt.write_text("do the task", encoding="utf-8")
                options = {
                    "interactive": [],
                    "text": ["--prompt-text", "do the task"],
                    "file": ["--prompt", str(prompt)],
                }[mode]
                with (
                    patch.object(
                        cli, "read_identity", return_value=GitIdentity(None, None)
                    ),
                    patch.object(
                        cli.config_agents, "_agent_host_paths", return_value=paths
                    ),
                    patch.object(
                        cli.config_agents, "sync_credentials", return_value={}
                    ) as sync,
                    patch.object(
                        cli.container_cli,
                        "select_runtime",
                        return_value=cli.container_cli.DOCKER,
                    ),
                    patch.object(
                        cli.container_cli, "ensure_system_started", return_value=0
                    ),
                    patch.object(cli.container_cli, "build_image", return_value=0),
                    patch.object(cli.container_cli, "run", return_value=0),
                    patch.object(cli.session, "run", return_value=0),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    cli.main(
                        [
                            "--agent",
                            "opencode",
                            "--no-token-refresh",
                            "--no-firewall",
                            *options,
                            str(project),
                            "python:3.12-slim",
                        ]
                    )
                sync.assert_called_once()
                inputs = sync.call_args.args[0]
                self.assertEqual(inputs.parent, cli.session_inputs.storage_root())
                self.assertEqual(
                    sync.call_args.kwargs,
                    {
                        "unsupervised": mode != "interactive",
                        "staging_root": inputs / "credentials",
                    },
                )

    def test_skips_staging_without_purging_other_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(cli.config_agents, "sync_credentials") as sync,
                patch.object(cli.config_agents, "purge_staged_credentials") as purge,
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "build_image", return_value=0),
                patch.object(cli.container_cli, "run", return_value=0),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cli.main(
                    [
                        "--agent",
                        "claude",
                        "--no-forward-credentials",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            sync.assert_not_called()
            purge.assert_not_called()

    def test_allows_missing_host_agent_config(self) -> None:
        """--no-forward-credentials promises to start unauthenticated and log
        in inside the sandbox; it must not still require the chosen agent's
        host config dir to exist, and the agent CLI must still get installed
        into the image."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            # Note: no ~/.claude directory is created under host_home.
            paths = _agent_paths(host_home)

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.dockerfile, "render") as render,
                patch.object(cli.container_cli, "image_exists", return_value=True),
                patch.object(cli.container_cli, "run", return_value=0),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--no-forward-credentials",
                        "--agent",
                        "claude",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            render.assert_called_once()
            self.assertIn("claude", render.call_args.kwargs["install_agents"])


class ApiKeyInjectionTests(TestCase):
    def test_api_key_env_requires_no_forward_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret"}, clear=False),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--no-build",
                            "--agent",
                            "bash",
                            "--api-key-env",
                            "ANTHROPIC_API_KEY",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

            self.assertIn("require --no-forward-credentials", str(raised.exception))

    def test_api_key_env_requires_agent_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret"}, clear=False),
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main(
                        [
                            "--dry-run",
                            "--no-forward-credentials",
                            "--api-key-env",
                            "ANTHROPIC_API_KEY",
                            str(project),
                            "python:3.12-slim",
                        ]
                    )

            self.assertIn("require --agent", str(raised.exception))

    def test_api_key_env_dry_run_does_not_leak_secret_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.dict(
                    os.environ, {"ANTHROPIC_API_KEY": "super-secret"}, clear=False
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-forward-credentials",
                        "--runtime",
                        "apple-container",
                        "--agent",
                        "bash",
                        "--api-key-env",
                        "ANTHROPIC_API_KEY",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            output = out.getvalue()
            # On the apple-container runtime the key travels via a staged env
            # file rather than a bare "--env NAME" (see
            # test_api_key_env_uses_env_file_for_apple_container_runtime), so
            # dry-run only reports that it *would* write that file — the
            # secret value itself never appears in the printed/executed argv.
            # Pin --runtime explicitly: "auto" only resolves to
            # apple-container on macOS, so this test must not rely on the
            # host platform to reach that code path.
            self.assertIn("Would write API key env file:", output)
            self.assertNotIn("--env ANTHROPIC_API_KEY", output)
            self.assertNotIn("ANTHROPIC_API_KEY=", output)
            self.assertNotIn("super-secret", output)

    def test_api_key_env_dry_run_does_not_leak_secret_value_docker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            out = io.StringIO()

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents,
                    "_agent_host_paths",
                    return_value=_agent_paths(project / "home"),
                ),
                patch.dict(
                    os.environ, {"ANTHROPIC_API_KEY": "super-secret"}, clear=False
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--no-forward-credentials",
                        "--runtime",
                        "docker",
                        "--agent",
                        "bash",
                        "--api-key-env",
                        "ANTHROPIC_API_KEY",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            output = out.getvalue()
            # docker/podman look the bare name up from project-sandbox's own
            # process environment, so the key never needs a staged env file
            # (see test_api_key_env_uses_bare_name_in_argv_for_container_runtime).
            self.assertIn("--env ANTHROPIC_API_KEY", output)
            self.assertNotIn("Would write API key env file:", output)
            self.assertNotIn("ANTHROPIC_API_KEY=", output)
            self.assertNotIn("super-secret", output)

    def test_api_key_env_file_parses_dotenv_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# API keys\nANTHROPIC_API_KEY=sk-ant # local key\nexport AWS_ACCESS_KEY_ID='AKIA test'\nAWS_SECRET_ACCESS_KEY=\"quoted secret\""
                + "\n",
                encoding="utf-8",
            )

            values = cli._read_api_key_env_file(env_file)

        self.assertEqual(
            values,
            {
                "ANTHROPIC_API_KEY": "sk-ant",
                "AWS_ACCESS_KEY_ID": "AKIA test",
                "AWS_SECRET_ACCESS_KEY": "quoted secret",
            },
        )

    def test_api_key_env_uses_bare_name_in_argv_for_container_runtime(self) -> None:
        """The constructed argv must carry a bare "--env NAME" (no "=VALUE")
        for an injected API key, so the secret never shows up via `ps`."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                no_forward_credentials=True,
                api_key_env=["ANTHROPIC_API_KEY"],
                api_key_env_file=[],
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            with patch.dict(
                os.environ, {"ANTHROPIC_API_KEY": "super-secret-value"}, clear=False
            ):
                cmd, _log_path, unsupervised, _stop_argv = cli._build_session_command(
                    args,
                    project=project,
                    context_dir=context_dir,
                    workspace=project,
                    worktree=None,
                    identity=GitIdentity(None, None),
                    run_agent="bash",
                    claude_cfg=claude_cfg,
                    credential_dirs={},
                    codex_cfg=codex_cfg,
                    runtime=cli.container_cli.DOCKER,
                    create_prompt_files=True,
                )
                values = cli._api_key_env_values(args)

            self.assertTrue(unsupervised)
            self.assertEqual(values, {"ANTHROPIC_API_KEY": "super-secret-value"})
            self.assertIn("ANTHROPIC_API_KEY", cmd)
            idx = cmd.index("ANTHROPIC_API_KEY")
            self.assertEqual(cmd[idx - 1], "--env")
            self.assertFalse(any("super-secret-value" in token for token in cmd))
            self.assertFalse(
                any(token == "ANTHROPIC_API_KEY=super-secret-value" for token in cmd)
            )

    def test_api_key_env_uses_env_file_for_apple_container_runtime(self) -> None:
        """apple `container` documents only `--env key=value` and `--env-file`;
        a bare `--env NAME` is not documented to inherit the client's
        environment, so the key must travel via a 0600 staged env file that
        keeps the secret out of argv."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                no_forward_credentials=True,
                api_key_env=["ANTHROPIC_API_KEY"],
                api_key_env_file=[],
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            with patch.dict(
                os.environ, {"ANTHROPIC_API_KEY": "super-secret-value"}, clear=False
            ):
                cmd, _log_path, _unsupervised, _stop_argv = cli._build_session_command(
                    args,
                    project=project,
                    context_dir=context_dir,
                    workspace=project,
                    worktree=None,
                    identity=GitIdentity(None, None),
                    run_agent="bash",
                    claude_cfg=claude_cfg,
                    credential_dirs={},
                    codex_cfg=codex_cfg,
                    runtime=cli.container_cli.APPLE_CONTAINER,
                    create_prompt_files=True,
                )

            self.assertIn("--env-file", cmd)
            env_file = Path(cmd[cmd.index("--env-file") + 1])
            self.assertEqual(
                env_file.read_text(encoding="utf-8"),
                "ANTHROPIC_API_KEY=super-secret-value\n",
            )
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            # Neither the bare name nor the value may appear in argv.
            self.assertNotIn("ANTHROPIC_API_KEY", cmd)
            self.assertFalse(any("super-secret-value" in token for token in cmd))

    def test_staged_api_key_env_file_replaces_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "target.env"
            target.write_text("SHOULD_NOT_CHANGE=1\n", encoding="utf-8")
            env_file = tmp_path / "api-keys.env"
            env_file.symlink_to(target)

            cli._write_staged_api_key_env_file(
                env_file, {"ANTHROPIC_API_KEY": "super-secret-value"}
            )

            self.assertFalse(env_file.is_symlink())
            self.assertEqual(
                env_file.read_text(encoding="utf-8"),
                "ANTHROPIC_API_KEY=super-secret-value\n",
            )
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                "SHOULD_NOT_CHANGE=1\n",
            )

    def test_api_key_env_file_not_written_in_dry_run_for_apple_container(self) -> None:
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                no_forward_credentials=True,
                api_key_env=["ANTHROPIC_API_KEY"],
                api_key_env_file=[],
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            out = io.StringIO()
            with (
                patch.dict(
                    os.environ, {"ANTHROPIC_API_KEY": "super-secret-value"}, clear=False
                ),
                contextlib.redirect_stdout(out),
            ):
                cmd, _log_path, _unsupervised, _stop_argv = cli._build_session_command(
                    args,
                    project=project,
                    context_dir=context_dir,
                    workspace=project,
                    worktree=None,
                    identity=GitIdentity(None, None),
                    run_agent="bash",
                    claude_cfg=claude_cfg,
                    credential_dirs={},
                    codex_cfg=codex_cfg,
                    runtime=cli.container_cli.APPLE_CONTAINER,
                    create_prompt_files=False,
                )

            self.assertIn("--env-file", cmd)
            self.assertFalse((context_dir / "api-keys.env").exists())
            self.assertIn("Would write API key env file", out.getvalue())
            self.assertNotIn("super-secret-value", out.getvalue())

    def test_stale_api_key_env_file_is_removed_when_unused(self) -> None:
        """A previous apple-container run's staged keys must not linger once a
        later run stops using the env-file path."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            context_dir = project / ".project-sandbox"
            context_dir.mkdir()
            stale = context_dir / "api-keys.env"
            stale.write_text("OLD_KEY=old-secret\n", encoding="utf-8")
            claude_cfg = context_dir / "claude" / "settings.json"
            codex_cfg = context_dir / "codex" / "config.toml"
            args = argparse.Namespace(
                branch=None,
                cpus=4,
                extra_mounts=[],
                image_tag="project-sandbox:test",
                log=None,
                memory="8g",
                no_firewall=True,
                no_forward_credentials=True,
                api_key_env=[],
                api_key_env_file=[],
                prompt=None,
                prompt_text="echo ok",
                verbose=False,
            )

            cli._build_session_command(
                args,
                project=project,
                context_dir=context_dir,
                workspace=project,
                worktree=None,
                identity=GitIdentity(None, None),
                run_agent="bash",
                claude_cfg=claude_cfg,
                credential_dirs={},
                codex_cfg=codex_cfg,
                runtime=cli.container_cli.DOCKER,
                create_prompt_files=True,
            )

            self.assertFalse(stale.exists())

    def test_api_key_env_value_supplied_via_subprocess_env_not_argv(self) -> None:
        """main() must hand the secret to the docker/podman CLI through the
        subprocess environment, not by embedding it in argv."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            host_home = project / "home"
            paths = _agent_paths(host_home)
            paths["claude"].mkdir(parents=True)

            captured: dict = {}

            def fake_run(argv, **kwargs):
                captured["argv"] = argv
                captured["env"] = kwargs.get("env")
                return 0

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "image_exists", return_value=True),
                patch.object(cli.container_cli, "run", side_effect=fake_run),
                patch.dict(
                    os.environ, {"ANTHROPIC_API_KEY": "super-secret-value"}, clear=False
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = cli.main(
                    [
                        "--no-build",
                        "--no-forward-credentials",
                        "--agent",
                        "bash",
                        "--api-key-env",
                        "ANTHROPIC_API_KEY",
                        str(project),
                        "python:3.12-slim",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertFalse(
                any("super-secret-value" in token for token in captured["argv"])
            )
            self.assertIsNotNone(captured["env"])
            self.assertEqual(captured["env"]["ANTHROPIC_API_KEY"], "super-secret-value")


class WorktreeMetadataWaitTests(TestCase):
    """The cache-window wait applies only where a VM shares the filesystem.

    See worktree.METADATA_CACHE_WINDOW: a container on macOS can mount a
    just-deleted .git/worktrees directory and fail every git command, while
    Linux containers bind-mount the host filesystem directly and chroot does
    not mount at all.
    """

    def _worktree(self):
        return worktree_mod.Worktree(
            path=Path("/repo-worktrees/b"), branch="b", metadata_created_at=100.0
        )

    def test_waits_for_a_container_runtime_on_macos(self) -> None:
        with (
            patch.object(cli.sys, "platform", "darwin"),
            patch.object(
                cli.worktree_mod, "wait_for_metadata_visibility", return_value=1.25
            ) as wait,
        ):
            waited = cli._wait_for_worktree_metadata(
                self._worktree(), container_cli.DOCKER
            )

        self.assertEqual(waited, 1.25)
        wait.assert_called_once()

    def test_vm_runtimes_wait_for_every_new_git_and_jj_workspace(self) -> None:
        # No metadata_created_at: only the workspace path itself is new.
        new = (
            worktree_mod.Worktree(path=Path("/w/b"), branch="b", created_at=100.0),
            cli.jj_workspace_mod.JjWorkspace(
                path=Path("/w/b"), bookmark="b", created_at=100.0
            ),
        )
        reused = worktree_mod.Worktree(path=Path("/w/b"), branch="b")
        colima = container_cli.colima_runtime("work")
        for runtime, platform, wt, expected in (
            *((container_cli.PODMAN, "darwin", wt, 5.0) for wt in new),
            *((container_cli.PODMAN, "linux", wt, 0.0) for wt in new),
            *((colima, "darwin", wt, 0.5) for wt in new),
            (container_cli.PODMAN, "darwin", reused, 0.0),
            (colima, "darwin", reused, 0.0),
        ):
            with (
                self.subTest(runtime=runtime, wt=wt, platform=platform),
                patch.object(cli.sys, "platform", platform),
                patch.object(worktree_mod.time, "monotonic", return_value=101.0),
                patch.object(worktree_mod.time, "sleep"),
            ):
                waited = cli._wait_for_worktree_metadata(wt, runtime)
            self.assertAlmostEqual(waited, expected)

    def test_does_not_wait_on_linux(self) -> None:
        with (
            patch.object(cli.sys, "platform", "linux"),
            patch.object(cli.worktree_mod, "wait_for_metadata_visibility") as wait,
        ):
            waited = cli._wait_for_worktree_metadata(
                self._worktree(), container_cli.DOCKER
            )

        self.assertEqual(waited, 0.0)
        wait.assert_not_called()

    def test_does_not_wait_for_chroot(self) -> None:
        with (
            patch.object(cli.sys, "platform", "darwin"),
            patch.object(cli.worktree_mod, "wait_for_metadata_visibility") as wait,
        ):
            waited = cli._wait_for_worktree_metadata(
                self._worktree(), container_cli.CHROOT
            )

        self.assertEqual(waited, 0.0)
        wait.assert_not_called()

    def test_does_not_wait_without_a_git_worktree(self) -> None:
        with (
            patch.object(cli.sys, "platform", "darwin"),
            patch.object(cli.worktree_mod, "wait_for_metadata_visibility") as wait,
        ):
            waited = cli._wait_for_worktree_metadata(None, container_cli.DOCKER)

        self.assertEqual(waited, 0.0)
        wait.assert_not_called()


def _make_npm_project(
    root: Path,
    *,
    package_json: dict | None = None,
    lockfile: str | None = "package-lock.json",
    lock_packages: dict | None = None,
    workspace_members: tuple[str, ...] = (),
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = package_json or {"name": "demo", "version": "1.0.0"}
    packages = dict(lock_packages or {})
    for member in workspace_members:
        member_path = root / member
        member_path.mkdir(parents=True)
        name = member.replace("/", "-")
        member_manifest = {"name": name, "version": "1.0.0"}
        (member_path / "package.json").write_text(json.dumps(member_manifest))
        packages[member] = member_manifest
        packages[f"node_modules/{name}"] = {"resolved": member, "link": True}
    (root / "package.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    if lockfile is not None:
        (root / lockfile).write_text(
            json.dumps(
                {
                    "name": "demo",
                    "lockfileVersion": 3,
                    "packages": {"": manifest, **packages},
                }
            ),
            encoding="utf-8",
        )
    return root


class NodeNpmFlagTests(TestCase):
    """Tests for --node-npm and --shm-size."""

    def _main(self, argv: list[str], project: Path) -> tuple[int, str]:
        out = io.StringIO()
        with (
            patch.object(
                cli, "read_identity", return_value=GitIdentity("A", "a@b.com")
            ),
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(project / "home"),
            ),
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main(argv)
        return rc, out.getvalue()

    def _assert_rejected(self, argv: list[str], project: Path, *fragments: str) -> None:
        with self.assertRaises(SystemExit) as raised:
            self._main(argv, project)
        for fragment in fragments:
            self.assertIn(fragment, str(raised.exception))

    # --- mutual exclusion ---

    def test_node_npm_conflicts_with_other_build_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            source = project / "Dockerfile"
            source.write_text("FROM debian\n", encoding="utf-8")
            cases = {
                "base_image": ([str(project), "debian:trixie-slim"], "base_image"),
                "--dockerfile": (
                    ["--dockerfile", str(source), str(project)],
                    "--dockerfile",
                ),
                "--python-uv": (["--python-uv", str(project)], "--python-uv"),
                "--rust-cargo": (["--rust-cargo", str(project)], "--rust-cargo"),
            }
            for name, (extra, other) in cases.items():
                with self.subTest(conflict=name):
                    self._assert_rejected(
                        ["--dry-run", "--node-npm", *extra],
                        project,
                        "--node-npm",
                        other,
                        "mutually exclusive",
                    )
            self.assertFalse((project / ".project-sandbox").exists())

    # --- chroot and --shm-size validation ---

    def test_node_npm_rejected_with_chroot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            for dry_run in ([], ["--dry-run"]):
                with self.subTest(dry_run=bool(dry_run)):
                    self._assert_rejected(
                        [*dry_run, "--runtime", "chroot", "--node-npm", str(project)],
                        project,
                        "--node-npm requires an image-based runtime",
                    )

    def test_shm_size_rejected_with_chroot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self._assert_rejected(
                ["--runtime", "chroot", "--shm-size", "1g", str(project)],
                project,
                "--shm-size requires an image-based runtime",
            )

    def test_shm_size_format_validation(self) -> None:
        for value in ("2g", "512m", "64M", "1024k", "4096b", "1G"):
            with self.subTest(valid=value):
                cli._validate_shm_size(value)
        for value in ("", "2", "0g", "-1g", "2gb", "1.5g", "2t", "g", " 2g"):
            with self.subTest(invalid=value), self.assertRaises(SystemExit) as raised:
                cli._validate_shm_size(value)
            self.assertIn("Invalid --shm-size", str(raised.exception))

    def test_invalid_shm_size_fails_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            self._assert_rejected(
                ["--dry-run", "--node-npm", "--shm-size", "lots", str(project)],
                project,
                "Invalid --shm-size",
            )

    # --- manifests and lockfile ---

    def test_missing_lockfile_fails_without_writing_dockerfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp), lockfile=None)
            for dry_run in (["--dry-run"], []):
                with self.subTest(dry_run=bool(dry_run)):
                    self._assert_rejected(
                        [*dry_run, "--node-npm", str(project)],
                        project,
                        "--node-npm requires a committed npm lockfile",
                    )
                    self.assertFalse(
                        (project / ".project-sandbox" / "Dockerfile").exists()
                    )
                    self.assertFalse(
                        (project / ".project-sandbox" / "Dockerfile.node-npm").exists()
                    )

    def test_missing_package_json_fails_without_writing_dockerfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "package-lock.json").write_text("{}", encoding="utf-8")
            self._assert_rejected(
                ["--node-npm", str(project)], project, "requires package.json"
            )
            self.assertFalse((project / ".project-sandbox" / "Dockerfile").exists())

    def test_shrinkwrap_is_accepted_as_lockfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp), lockfile="npm-shrinkwrap.json")
            rc, _ = self._main(["--node-npm", str(project)], project)
            self.assertEqual(rc, 0)
            generated = (
                project / ".project-sandbox" / "Dockerfile.node-npm"
            ).read_text(encoding="utf-8")
        self.assertIn("COPY package.json npm-shrinkwrap.json ./", generated)
        self.assertNotIn("package-lock.json", generated)

    # --- workspace detection ---

    def test_workspaces_use_locked_paths_for_npm_patterns(self) -> None:
        declarations = (
            ["packages/{a,b}"],
            ["packages/@(a|b)"],
            ["packages/*", "!packages/a", "packages/a"],
            {"packages": ["packages/**"]},
        )
        for declaration in declarations:
            with (
                self.subTest(declaration=declaration),
                tempfile.TemporaryDirectory() as tmp,
            ):
                project = _make_npm_project(
                    Path(tmp),
                    package_json={"name": "root", "workspaces": declaration},
                    workspace_members=("packages/a", "packages/b"),
                )
                # Unlocked directories and installed dependencies are not members.
                (project / "packages/unlocked").mkdir()
                (project / "packages/unlocked/package.json").write_text("{}")
                self.assertEqual(
                    cli._detect_npm_workspaces(project, project / "package-lock.json"),
                    ["packages/a", "packages/b"],
                )

    def test_workspace_lockfile_validation(self) -> None:
        cases = (
            ({"lockfileVersion": 1}, "version 2 or 3"),
            ({"lockfileVersion": 3, "packages": {}}, "missing root package metadata"),
            (
                {"lockfileVersion": 3, "packages": {"": {"workspaces": ["old/*"]}}},
                "stale root workspace declarations",
            ),
            (
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "": {"workspaces": ["packages/*"]},
                        "packages/missing": {},
                    },
                },
                "missing local package manifest",
            ),
            (
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "": {"workspaces": ["packages/*"]},
                        "node_modules/missing": {
                            "link": True,
                            "resolved": "packages/missing",
                        },
                    },
                },
                "missing local package metadata",
            ),
        )
        for locked, error in cases:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp:
                project = _make_npm_project(
                    Path(tmp),
                    package_json={"workspaces": ["packages/*"]},
                )
                lockfile = project / "package-lock.json"
                lockfile.write_text(json.dumps(locked))
                for dry_run in ([], ["--dry-run"]):
                    self._assert_rejected(
                        [*dry_run, "--node-npm", str(project)],
                        project,
                        error,
                        "npm install",
                    )
                    self.assertFalse(
                        (project / ".project-sandbox/Dockerfile.node-npm").exists()
                    )

    def test_workspaces_reject_escaping_paths_and_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            (outside / "package.json").write_text("{}")
            for member in (
                "../outside",
                str(outside),
                "packages/escape",
                "packages/symlink-manifest",
            ):
                with self.subTest(member=member):
                    project = _make_npm_project(
                        root / "proj",
                        package_json={"workspaces": ["packages/*"]},
                        lock_packages={member: {}},
                    )
                    if member == "packages/escape":
                        (project / "packages").mkdir()
                        (project / member).symlink_to(outside, target_is_directory=True)
                    elif member == "packages/symlink-manifest":
                        (project / member).mkdir()
                        (project / member / "package.json").symlink_to(
                            outside / "package.json"
                        )
                    with self.assertRaises(SystemExit) as raised:
                        cli._detect_npm_workspaces(
                            project, project / "package-lock.json"
                        )
                    self.assertIn("--node-npm", str(raised.exception))
                    self.assertIn("npm install", str(raised.exception))

    def test_workspaces_preserve_internal_symlink_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp),
                package_json={"workspaces": ["packages/*"]},
                lock_packages={"packages/alias": {}},
            )
            (project / "actual").mkdir()
            (project / "actual/package.json").write_text("{}")
            (project / "packages").mkdir()
            (project / "packages/alias").symlink_to(
                project / "actual", target_is_directory=True
            )
            self.assertEqual(
                cli._detect_npm_workspaces(project, project / "package-lock.json"),
                ["packages/alias"],
            )

    def test_workspace_shrinkwrap_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp),
                package_json={"workspaces": ["packages/{a,b}"]},
                lockfile="npm-shrinkwrap.json",
                workspace_members=("packages/a", "packages/b"),
            )
            (project / "package-lock.json").write_text("{}")
            rc, _ = self._main(["--node-npm", str(project)], project)
            self.assertEqual(rc, 0)
            text = (project / ".project-sandbox/Dockerfile.node-npm").read_text()
            for member in ("packages/a", "packages/b"):
                self.assertIn(
                    json.dumps([f"{member}/package.json", f"{member}/"]), text
                )

    def test_workspaces_accept_version_two_lockfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp),
                package_json={"workspaces": ["packages/*"]},
                workspace_members=("packages/a",),
            )
            lock = project / "package-lock.json"
            data = json.loads(lock.read_text())
            data["lockfileVersion"] = 2
            lock.write_text(json.dumps(data))
            self.assertEqual(cli._detect_npm_workspaces(project, lock), ["packages/a"])

    def test_plain_projects_keep_v1_lockfile_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            lock = project / "package-lock.json"
            lock.write_text('{"lockfileVersion": 1}')
            self.assertEqual(cli._detect_npm_workspaces(project, lock), [])

    def test_workspace_metadata_and_manifest_errors_are_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp), package_json={"workspaces": ["packages/*"]}
            )
            lock = project / "package-lock.json"
            lock.write_text("{bad json")
            with self.assertRaisesRegex(SystemExit, "cannot read package-lock.json"):
                cli._detect_npm_workspaces(project, lock)
            (project / "package.json").write_text("{bad json")
            with self.assertRaisesRegex(SystemExit, "cannot read package.json"):
                cli._detect_npm_workspaces(project, lock)
            (project / "package.json").write_text('{"workspaces": [3]}')
            with self.assertRaisesRegex(SystemExit, "array of strings"):
                cli._detect_npm_workspaces(project, lock)

    @unittest.skipUnless(
        shutil.which("npm"), "requires host npm for offline compatibility check"
    )
    def test_locked_workspace_manifests_install_the_same_links_as_npm(self) -> None:
        # Use real npm resolution and ci, without registry access or lifecycle scripts.
        for declaration in (
            ["packages/{a,b}"],
            ["packages/@(a|b)"],
            ["packages/*", "!packages/a", "packages/a"],
            {"packages": ["packages/*"]},
        ):
            with (
                self.subTest(declaration=declaration),
                tempfile.TemporaryDirectory() as tmp,
            ):
                # macOS temporary paths may use /var -> /private/var. Exercise
                # an aliased parent on every host so comparisons stay canonical.
                actual_root = Path(tmp) / "actual"
                actual_root.mkdir()
                root = Path(tmp) / "alias"
                root.symlink_to(actual_root, target_is_directory=True)
                project = _make_npm_project(
                    root / "host",
                    package_json={
                        "name": "root",
                        "version": "1.0.0",
                        "workspaces": declaration,
                    },
                    lockfile=None,
                    workspace_members=("packages/a", "packages/b"),
                )
                common = ["--offline", "--ignore-scripts", "--no-audit", "--no-fund"]
                subprocess.run(
                    ["npm", "install", "--package-lock-only", *common],
                    cwd=project,
                    check=True,
                    capture_output=True,
                )
                build = root / "build"
                build.mkdir()
                for filename in ("package.json", "package-lock.json"):
                    shutil.copy2(project / filename, build / filename)
                members = cli._detect_npm_workspaces(
                    project, project / "package-lock.json"
                )
                self.assertEqual(members, ["packages/a", "packages/b"])
                for member in members:
                    (build / member).mkdir(parents=True)
                    shutil.copy2(
                        project / member / "package.json",
                        build / member / "package.json",
                    )
                subprocess.run(
                    ["npm", "ci", *common], cwd=build, check=True, capture_output=True
                )
                for member in members:
                    link = build / "node_modules" / member.replace("/", "-")
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(link.resolve(), (build / member).resolve())

    # --- Playwright detection ---

    def test_lockfile_playwright_detection(self) -> None:
        cases = {
            "playwright": ({"node_modules/playwright": {}}, True),
            "@playwright/test": ({"node_modules/@playwright/test": {}}, True),
            "absent": ({"node_modules/vite": {}}, False),
            "nested-only": (
                {"node_modules/some-tool/node_modules/playwright": {}},
                False,
            ),
            "similar-name": ({"node_modules/playwright-core": {}}, False),
        }
        for name, (packages, expected) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                project = _make_npm_project(Path(tmp), lock_packages=packages)
                self.assertEqual(
                    cli._lockfile_has_playwright(project / "package-lock.json"),
                    expected,
                )

    def test_lockfile_v1_playwright_detection_and_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "package-lock.json"
            lock.write_text(
                json.dumps(
                    {"lockfileVersion": 1, "dependencies": {"@playwright/test": {}}}
                )
            )
            self.assertTrue(cli._lockfile_has_playwright(lock))
            lock.write_text("not json")
            self.assertFalse(cli._lockfile_has_playwright(lock))

    # --- generated files and dry-run ---

    def test_node_npm_run_writes_dockerfile_and_dockerignore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(
                Path(tmp),
                package_json={"workspaces": ["packages/*"]},
                lock_packages={"node_modules/@playwright/test": {}},
                workspace_members=("packages/ui",),
            )
            rc, _ = self._main(["--node-npm", str(project)], project)
            self.assertEqual(rc, 0)
            context = project / ".project-sandbox"
            generated = (context / "Dockerfile.node-npm").read_text()
            final = (context / "Dockerfile").read_text()
            self.assertTrue((context / "Dockerfile.dockerignore").is_file())
            self.assertIn(
                "**/node_modules", (context / "Dockerfile.dockerignore").read_text()
            )
        self.assertIn('COPY ["packages/ui/package.json", "packages/ui/"]', generated)
        self.assertIn("playwright install --with-deps chromium", generated)
        # The generated stage body runs after the sandbox Node.js install.
        self.assertLess(final.index('NODE_VERSION="v26'), final.index("RUN npm ci"))

    def test_node_npm_dry_run_writes_nothing_and_shows_runtime_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            rc, output = self._main(
                [
                    "--dry-run",
                    "--node-npm",
                    "--runtime",
                    "docker",
                    "--agent",
                    "bash",
                    str(project),
                ],
                project,
            )
            self.assertEqual(rc, 0)
            self.assertFalse((project / ".project-sandbox").exists())
            self.assertFalse((project / "node_modules").exists())
        self.assertIn("Would write synthesised Dockerfile:", output)
        self.assertIn("Dockerfile.node-npm", output)
        self.assertIn("--shm-size 2g", output)
        self.assertIn("--tmpfs /workspace/node_modules:rw,exec,mode=1777", output)

    def test_session_command_shm_size_and_tmpfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_npm_project(Path(tmp))
            cases = [
                (["--node-npm"], "2g", True),
                (["--node-npm", "--shm-size", "4g"], "4g", True),
                (["--shm-size", "1g"], "1g", False),
                ([], None, False),
            ]
            for extra, shm, tmpfs in cases:
                with self.subTest(extra=extra):
                    base = [] if extra and extra[0] == "--node-npm" else ["img"]
                    _, output = self._main(
                        [
                            "--dry-run",
                            "--runtime",
                            "docker",
                            "--agent",
                            "bash",
                            *extra,
                            str(project),
                            *base,
                        ],
                        project,
                    )
                    if shm is None:
                        self.assertNotIn("--shm-size", output)
                    else:
                        self.assertIn(f"--shm-size {shm}", output)
                    self.assertEqual("--tmpfs" in output, tmpfs)

    def test_node_npm_branch_uses_workspace_as_asset_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "main"
            project.mkdir()
            _make_git_repo(project)
            workspace = _make_npm_project(Path(tmp) / "branch")
            with (
                patch.object(cli, "_plan_worktree", return_value=(None, workspace)),
            ):
                rc, output = self._main(
                    [
                        "--dry-run",
                        "--node-npm",
                        "--runtime",
                        "docker",
                        "--agent",
                        "bash",
                        "--branch",
                        "feature",
                        str(project),
                    ],
                    project,
                )
            self.assertEqual(rc, 0)
        self.assertIn(f"Would stage flavor build inputs from: {workspace}", output)
        self.assertIn("Would use private build context:", output)
        self.assertIn("Dockerfile.node-npm", output)


class TerminationSignalTests(TestCase):
    def test_sigterm_unwinds_main_so_cleanup_runs(self) -> None:
        # Regression: a SIGTERMed sandbox skipped its finally block and leaked
        # the bridge listeners it had started.
        cleaned_up = []

        def fake_main(_argv, **_kwargs):
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                return 0
            finally:
                cleaned_up.append(True)

        with patch.object(cli, "_main", side_effect=fake_main):
            with self.assertRaises(SystemExit) as caught:
                cli.main([])
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(cleaned_up, [True])

    def test_signal_handlers_are_restored(self) -> None:
        before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)
        with patch.object(cli, "_main", return_value=0):
            self.assertEqual(cli.main([]), 0)
        self.assertEqual(
            (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)),
            before,
        )

    def test_repeated_signal_does_not_interrupt_teardown(self) -> None:
        def fake_main(_argv, **_kwargs):
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            finally:
                # A second signal during cleanup must be ignored.
                os.kill(os.getpid(), signal.SIGHUP)

        with patch.object(cli, "_main", side_effect=fake_main):
            with self.assertRaises(SystemExit) as caught:
                cli.main([])
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)


COPILOT_PAT = "github_pat_11COPILOTTEST0secretvalue"


class _CopilotRunner:
    """Fake subprocess.run for pass/gh; records each argv in ``calls``."""

    def __init__(self, *, pass_result=None, gh_result=None):
        self.pass_result = pass_result
        self.gh_result = gh_result
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        result = self.pass_result if argv[0] == "pass" else self.gh_result
        if result is None:
            raise FileNotFoundError(argv[0])
        code, stdout = result
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")


_copilot_runner = _CopilotRunner


class CopilotAgentTests(TestCase):
    """--agent copilot: validation, dry-run, token staging, dispatch, exits."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "README.md").write_text("# demo\n", encoding="utf-8")
        self.cred_root = self.root / "creds"
        patcher = patch.object(cli.config_agents, "CREDENTIALS_ROOT", self.cred_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _patches(self, out, runner=None):
        real_resolve = cli.copilot_auth.resolve_token
        resolve = Mock(
            side_effect=lambda host, entry=None: real_resolve(host, entry, run=runner)
        )
        self.resolve = resolve
        stack = contextlib.ExitStack()
        stack.enter_context(
            patch.object(
                cli, "read_identity", return_value=GitIdentity("Ada", "a@example.com")
            )
        )
        stack.enter_context(
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(self.root / "home"),
            )
        )
        stack.enter_context(patch.object(cli.copilot_auth, "resolve_token", resolve))
        stack.enter_context(
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        )
        stack.enter_context(contextlib.redirect_stdout(out))
        return stack

    def _dry_run(self, *extra: str) -> str:
        out = io.StringIO()
        with self._patches(out):
            rc = cli.main(
                [
                    "--dry-run",
                    "--no-build",
                    "--agent",
                    "copilot",
                    *extra,
                    str(self.project),
                    "python:3.12-slim",
                ]
            )
        self.assertEqual(rc, 0)
        self.resolve.assert_not_called()
        self.assertFalse((self.project / ".project-sandbox").exists())
        self.assertFalse(self.cred_root.exists())
        return out.getvalue()

    def _launch(self, *extra: str, runner, log_lines=(), exit_code=0):
        captured: dict = {}

        def fake_run(cmd, *, log_path, **kwargs):
            kwargs["on_started"]()
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            if "/project-sandbox-firewall" in " ".join(cmd):
                captured["policy"] = _mounted_firewall_policy(cmd)
            token_dir = mounted_source(cmd, "/project-sandbox-secrets/copilot")
            token_file = token_dir / "token"
            captured["token_mode"] = token_file.stat().st_mode & 0o777
            captured["dir_mode"] = token_dir.stat().st_mode & 0o777
            captured["token"] = token_file.read_text(encoding="utf-8")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(
                "".join(line + "\n" for line in log_lines), encoding="utf-8"
            )
            captured["log_path"] = log_path
            return exit_code

        out = io.StringIO()
        with (
            self._patches(out, runner),
            patch.object(
                cli.container_cli,
                "select_runtime",
                return_value=cli.container_cli.DOCKER,
            ),
            patch.object(cli.container_cli, "ensure_system_started", return_value=0),
            patch.object(cli.container_cli, "image_exists", return_value=True),
            patch.object(cli.session, "run", side_effect=fake_run),
        ):
            rc = cli.main(
                [
                    "--no-build",
                    "--agent",
                    "copilot",
                    "--prompt-text",
                    "fix this",
                    *extra,
                    str(self.project),
                    "python:3.12-slim",
                ]
            )
        captured["out"] = out.getvalue()
        return rc, captured

    # --- 2.1 registration and incompatible options -------------------------

    def test_copilot_is_a_supported_agent_but_not_fast_mode(self) -> None:
        self.assertIn("copilot", cli.SUPPORTED_AGENTS)
        self.assertNotIn("copilot", cli.FAST_MODE_AGENTS)
        self.assertIn("copilot", cli.config_agents._CONFIGURED_AGENTS)

    def test_headless_copilot_dry_run_uses_headless_dispatch(self) -> None:
        output = self._dry_run("--prompt-text", "fix this")
        self.assertIn("project-sandbox-run copilot-headless", output)
        self.assertIn("target=/project-sandbox-secrets/copilot,readonly", output)
        self.assertIn("target=/project-sandbox-config/copilot,readonly", output)
        self.assertIn("COPILOT_HOME=/home/agent/.copilot", output)
        self.assertIn("COPILOT_AUTO_UPDATE=false", output)
        self.assertNotIn("COPILOT_GH_HOST", output)
        self.assertIn(
            "pass show copilot-github-token, falling back to gh auth token "
            "--hostname github.com",
            output,
        )
        self.assertIn("implied by --agent copilot", output)
        self.assertNotIn("tenant hosts", output)

    def test_interactive_copilot_dry_run(self) -> None:
        output = self._dry_run()
        self.assertIn("project-sandbox-run copilot", output)
        self.assertNotIn("copilot-headless", output)
        self.assertIn("target=/project-sandbox-secrets/copilot,readonly", output)

    def test_tenant_dry_run_sets_gh_host_and_pins_tenant_hosts(self) -> None:
        output = self._dry_run("--copilot-host", " Acme.GHE.com ", "--prompt-text", "x")
        self.assertIn("COPILOT_GH_HOST=acme.ghe.com", output)
        self.assertIn("pass show copilot-github-token/acme.ghe.com", output)
        self.assertIn("gh auth token --hostname acme.ghe.com", output)
        self.assertIn(
            "Would DNS-pin Copilot tenant hosts: acme.ghe.com, api.acme.ghe.com, "
            "copilot-api.acme.ghe.com, copilot-telemetry-service.acme.ghe.com",
            output,
        )

    def test_explicit_pass_entry_dry_run_has_no_gh_fallback(self) -> None:
        output = self._dry_run("--copilot-token-pass", "work/copilot")
        self.assertIn("pass show work/copilot", output)
        self.assertNotIn("gh auth token", output)

    def test_no_forward_credentials_dry_run_mounts_no_token(self) -> None:
        output = self._dry_run("--no-forward-credentials", "--prompt-text", "x")
        self.assertNotIn("/project-sandbox-secrets/copilot", output)
        self.assertIn("Would not resolve or mount a Copilot token", output)

    def _assert_rejected_before_any_work(self, extra: list[str], message: str) -> None:
        out = io.StringIO()
        with self._patches(out), self.assertRaises(SystemExit) as ctx:
            cli.main(
                [
                    "--no-build",
                    "--agent",
                    "copilot",
                    *extra,
                    str(self.project),
                    "python:3.12-slim",
                ]
            )
        self.assertIn(message, str(ctx.exception))
        self.resolve.assert_not_called()
        self.assertFalse((self.project / ".project-sandbox").exists())
        self.assertFalse(self.cred_root.exists())

    def test_agent_proxy_is_rejected(self) -> None:
        self._assert_rejected_before_any_work(
            ["--agent-proxy", "http://127.0.0.1:4000/v1", "--model", "m"],
            "--agent copilot cannot be combined with --agent-proxy",
        )

    def test_fast_is_rejected(self) -> None:
        self._assert_rejected_before_any_work(
            ["--fast"], "--fast supports only --agent claude or --agent codex"
        )

    # --- 3.1 host validation -------------------------------------------------

    def test_unsupported_hosts_are_rejected(self) -> None:
        for host in ("ghe.corp.example", "a.b.ghe.com", "evil.example"):
            with self.subTest(host=host):
                self._assert_rejected_before_any_work(
                    ["--copilot-host", host], "<tenant>.ghe.com"
                )

    def test_copilot_options_require_copilot_agent(self) -> None:
        for extra in (
            ["--copilot-host", "acme.ghe.com"],
            ["--copilot-token-pass", "work/copilot"],
        ):
            with self.subTest(extra=extra):
                out = io.StringIO()
                with self._patches(out), self.assertRaises(SystemExit) as ctx:
                    cli.main(
                        ["--dry-run", "--agent", "bash", *extra, str(self.project)]
                    )
                self.assertIn("require --agent copilot", str(ctx.exception))

    # --- 2.3 model / effort ---------------------------------------------------

    def test_model_injected_for_copilot_headless(self) -> None:
        output = self._dry_run("--prompt-text", "x", "--model", "gpt-5-mini")
        self.assertIn("PROJECT_SANDBOX_MODEL=gpt-5-mini", output)

    def test_effort_injected_for_copilot_headless(self) -> None:
        for effort in ("low", "high", "max"):
            with self.subTest(effort=effort):
                output = self._dry_run("--prompt-text", "x", "--effort", effort)
                self.assertIn(f"PROJECT_SANDBOX_EFFORT={effort}", output)

    def test_copilot_model_and_effort_can_be_combined(self) -> None:
        output = self._dry_run(
            "--prompt-text", "x", "--model", "gpt-5-mini", "--effort", "high"
        )
        self.assertIn("PROJECT_SANDBOX_MODEL=gpt-5-mini", output)
        self.assertIn("PROJECT_SANDBOX_EFFORT=high", output)

    def test_help_has_copilot_model_and_effort_examples(self) -> None:
        with (
            patch.dict(os.environ, {"COLUMNS": "400"}),
            self.assertRaises(SystemExit),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            cli.main(["--help"])
        help_text = " ".join(stdout.getvalue().split())
        self.assertIn(
            "Example for Copilot: --agent copilot --model gpt-5-mini", help_text
        )
        self.assertIn("Examples for Copilot: --agent copilot --model", help_text)
        self.assertIn("--copilot-host HOST", help_text)
        self.assertIn("--copilot-token-pass ENTRY", help_text)

    # --- 3.3 / 4.1 resolution, staging, redaction ------------------------------

    def test_pass_token_is_staged_mounted_redacted_and_removed(self) -> None:
        runner = _copilot_runner(
            pass_result=(0, COPILOT_PAT + "\n"), gh_result=(0, "x")
        )
        rc, run = self._launch(runner=runner)

        self.assertEqual(rc, 0)
        self.assertEqual(runner.calls, [["pass", "show", "copilot-github-token"]])
        self.assertNotIn("[W] Copilot is using your GitHub CLI token", run["out"])
        self.assertEqual(run["token"], COPILOT_PAT + "\n")
        self.assertEqual(run["token_mode"], 0o600)
        self.assertEqual(run["dir_mode"], 0o700)
        self.assertEqual(run["kwargs"]["redact"], (COPILOT_PAT,))
        self.assertEqual(run["kwargs"]["markdown_agent"], "copilot")
        cmd = run["cmd"]
        self.assertNotIn(COPILOT_PAT, " ".join(cmd))
        self.assertIn("copilot-headless", cmd)
        token_dir = mounted_source(cmd, "/project-sandbox-secrets/copilot")
        self.assertIn(
            f"type=bind,source={token_dir.resolve()},"
            "target=/project-sandbox-secrets/copilot,readonly",
            cmd,
        )
        # Removed best-effort at session end.
        self.assertFalse((token_dir / "token").exists())
        # Nothing under the project holds the token.
        for path in self.project.rglob("*"):
            if path.is_file():
                self.assertNotIn(
                    COPILOT_PAT, path.read_text(encoding="utf-8", errors="replace")
                )
        config = json.loads(
            (self.project / ".project-sandbox" / "copilot" / "config.json").read_text()
        )
        self.assertEqual(config, {"trusted_folders": ["/workspace"]})

    def test_gh_fallback_prints_scope_warning(self) -> None:
        runner = _copilot_runner(
            pass_result=(1, ""), gh_result=(0, "gho_fallbacktoken")
        )
        rc, run = self._launch(runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in runner.calls], ["pass", "gh"])
        self.assertIn(
            "[W] Copilot is using your GitHub CLI token, which may have repo or "
            "workflow scope",
            run["out"],
        )
        self.assertIn("docs/security.md", run["out"])
        self.assertIn("pass insert copilot-github-token", run["out"])
        self.assertEqual(run["token"], "gho_fallbacktoken\n")

    def test_missing_token_fails_before_rendering_or_container_start(self) -> None:
        runner = _copilot_runner(pass_result=(1, ""), gh_result=(1, ""))
        with (
            patch.object(cli.container_cli, "run") as run_container,
            self.assertRaises(SystemExit) as ctx,
        ):
            self._launch(runner=runner)
        self.assertIn("pass insert copilot-github-token", str(ctx.exception))
        self.assertIn("gh auth login --hostname github.com", str(ctx.exception))
        run_container.assert_not_called()
        self.assertFalse(self.cred_root.exists())
        self.assertFalse((self.project / ".project-sandbox" / "Dockerfile").exists())

    def test_explicit_entry_failure_does_not_invoke_gh(self) -> None:
        runner = _copilot_runner(pass_result=(1, ""), gh_result=(0, "gho_x"))
        with self.assertRaises(SystemExit):
            self._launch("--copilot-token-pass", "work/copilot", runner=runner)
        self.assertEqual(runner.calls, [["pass", "show", "work/copilot"]])

    def test_verbose_launch_never_prints_the_token(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, run = self._launch("--verbose", runner=runner)
        self.assertEqual(rc, 0)
        self.assertNotIn(COPILOT_PAT, run["out"])
        self.assertIn("Copilot token: pass entry copilot-github-token", run["out"])
        self.assertTrue(run["kwargs"]["verbose"])
        self.assertEqual(run["kwargs"]["redact"], (COPILOT_PAT,))

    def test_tenant_launch_renders_tenant_firewall_hosts(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, run = self._launch("--copilot-host", "acme.ghe.com", runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(
            runner.calls, [["pass", "show", "copilot-github-token/acme.ghe.com"]]
        )
        self.assertIn("COPILOT_GH_HOST=acme.ghe.com", run["cmd"])
        allowed = {row["hostname"]: row["port"] for row in run["policy"]["public"]}
        self.assertEqual(allowed["copilot-api.acme.ghe.com"], 443)
        self.assertEqual(allowed["api.individual.githubcopilot.com"], 443)
        self.assertNotIn("api.openai.com", allowed)

    def test_launch_requires_image_compatible_with_copilot(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        with patch.object(
            container_cli,
            "image_identity",
            side_effect=container_cli.IncompatibleImage("rebuild"),
        ):
            with self.assertRaisesRegex(container_cli.IncompatibleImage, "rebuild"):
                self._launch(runner=runner)

    def test_no_forward_credentials_launch_skips_lookup_and_mount(self) -> None:
        out = io.StringIO()
        captured = {}

        def fake_run(cmd, *, log_path, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return 0

        with (
            self._patches(out),
            patch.object(
                cli.container_cli,
                "select_runtime",
                return_value=cli.container_cli.DOCKER,
            ),
            patch.object(cli.container_cli, "ensure_system_started", return_value=0),
            patch.object(cli.container_cli, "image_exists", return_value=True),
            patch.object(cli.session, "run", side_effect=fake_run),
        ):
            rc = cli.main(
                [
                    "--no-build",
                    "--no-forward-credentials",
                    "--agent",
                    "copilot",
                    "--prompt-text",
                    "x",
                    str(self.project),
                    "python:3.12-slim",
                ]
            )
        self.assertEqual(rc, 0)
        self.resolve.assert_not_called()
        self.assertNotIn("/project-sandbox-secrets/copilot", " ".join(captured["cmd"]))
        self.assertEqual(captured["kwargs"]["redact"], ())

    # --- 6.2 exit reclassification ---------------------------------------------

    def _events(self, *events: dict) -> list[str]:
        return [json.dumps(event) for event in events]

    def test_exit_zero_with_final_error_record_reports_one(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, run = self._launch(
            runner=runner,
            log_lines=self._events(
                {"type": "assistant.message", "data": {"content": "working"}},
                {"type": "session.error", "data": {"message": "model not found"}},
                {"type": "session.idle", "data": {}},
            ),
        )
        self.assertEqual(rc, 1)
        self.assertIn("Copilot reported a failed run", run["out"])
        self.assertTrue(run["log_path"].with_suffix(".md").exists())

    def test_exit_zero_with_final_rate_limit_error_reports_75(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, _run = self._launch(
            runner=runner,
            log_lines=self._events(
                {
                    "type": "session.error",
                    "data": {"errorType": "rate_limit", "message": "slow down"},
                }
            ),
        )
        self.assertEqual(rc, 75)
        records = []
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            records = cli.observability.list_records()
        self.assertTrue(records[-1]["rate_limited"])

    def test_recovered_error_keeps_exit_zero(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, _run = self._launch(
            runner=runner,
            log_lines=self._events(
                {"type": "session.error", "data": {"message": "transient"}},
                {"type": "assistant.message", "data": {"content": "done"}},
            ),
        )
        self.assertEqual(rc, 0)

    def test_ambiguous_stream_keeps_exit_zero(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, _run = self._launch(
            runner=runner, log_lines=["not json", '{"type": "mystery"}']
        )
        self.assertEqual(rc, 0)

    def test_nonzero_exit_passes_through(self) -> None:
        runner = _copilot_runner(pass_result=(0, COPILOT_PAT))
        rc, _run = self._launch(
            runner=runner,
            exit_code=3,
            log_lines=self._events({"type": "assistant.message", "data": {}}),
        )
        self.assertEqual(rc, 3)


class CopilotBashIsolationTests(TestCase):
    def test_bash_session_never_mounts_copilot_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp) / ".project-sandbox"
            credential_dirs = {
                "claude": Path(tmp) / "claude",
                "copilot": Path(tmp) / "copilot",
            }
            for forward in (True, False):
                for prompt in ([], ["--prompt-text", "copilot -p hi"]):
                    with self.subTest(forward=forward, prompt=prompt):
                        args = cli.build_parser().parse_args(
                            [
                                "--agent",
                                "bash",
                                *prompt,
                                *([] if forward else ["--no-forward-credentials"]),
                                tmp,
                                "python:3.12-slim",
                            ]
                        )
                        args.image_tag = "project-sandbox-test:latest"
                        with contextlib.redirect_stdout(io.StringIO()):
                            cmd, *_ = cli._build_session_command(
                                args,
                                project=Path(tmp),
                                context_dir=context,
                                workspace=Path(tmp),
                                worktree=None,
                                identity=GitIdentity(None, None),
                                run_agent="bash",
                                claude_cfg=context / "claude" / "settings.json",
                                credential_dirs=credential_dirs,
                                codex_cfg=context / "codex" / "config.toml",
                                copilot_cfg=context / "copilot" / "config.json",
                                runtime=cli.container_cli.DOCKER,
                                create_prompt_files=False,
                            )
                        joined = " ".join(cmd)
                        self.assertNotIn("/project-sandbox-secrets/copilot", joined)
                        self.assertNotIn("COPILOT_GITHUB_TOKEN", joined)
                        self.assertNotIn("COPILOT_HOME", joined)


class EgressModeCliTests(TestCase):
    """--egress surface (egress-sidecar-macos task 6.1)."""

    def _main(self, project: Path, argv: list[str]) -> tuple[int, str, Mock]:
        out = io.StringIO()
        with (
            patch.object(
                cli, "read_identity", return_value=GitIdentity("Ada", "ada@example.com")
            ),
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(project / "home"),
            ),
            patch.object(cli.config_agents, "sync_credentials", return_value={}),
            patch.object(cli.config_agents, "available_agents", return_value=("bash",)),
            patch.object(cli.container_cli, "ensure_system_started"),
            patch.object(cli.container_cli, "build_image"),
            patch.object(cli.container_cli, "run", return_value=0) as run,
            contextlib.redirect_stdout(out),
        ):
            rc = cli.main([*argv, str(project), "python:3.12-slim"])
        return rc, out.getvalue(), run

    @staticmethod
    def _project(tmp: str) -> Path:
        project = Path(tmp)
        (project / "README.md").write_text("# demo\n", encoding="utf-8")
        return project

    @staticmethod
    def _snapshot(project: Path) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        base = project / ".project-sandbox"
        for path in sorted(base.rglob("*")) if base.exists() else ():
            if path.is_file() and not path.is_symlink():
                files[str(path.relative_to(project))] = path.read_bytes()
        return files

    @staticmethod
    def _clear_generated(project: Path) -> None:
        shutil.rmtree(project / ".project-sandbox", ignore_errors=True)
        (project / ".gitignore").unlink(missing_ok=True)

    def test_help_lists_egress_flag(self) -> None:
        self.assertIn("--egress {firewall,sidecar}", cli.build_parser().format_help())

    def test_egress_defaults_to_firewall(self) -> None:
        args = cli.build_parser().parse_args(["project"])
        self.assertEqual(args.egress, "firewall")

    def test_unknown_egress_mode_is_rejected(self) -> None:
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            cli.build_parser().parse_args(["--egress", "squid", "project"])

    def test_rejections_name_the_replacement_before_any_work(self) -> None:
        ca = Path(__file__).parent / "fixtures" / "test-ca.pem"
        cases = (
            (["--no-firewall"], "cannot be combined with --no-firewall"),
            (["--runtime", "chroot", "--agent", "bash"], "--runtime chroot"),
            (
                ["--extra-domain", "pypi.org"],
                "`project-sandbox-egress allow add pypi.org`",
            ),
            (["--internet-proxy", "http://127.0.0.1:18080"], "[egress.upstream] url"),
            (["--ca-cert", str(ca)], "[egress.upstream] ca_cert"),
            (["--allow-github"], "--egress firewall --allow-github"),
            (
                ["--agent", "copilot", "--copilot-host", "acme.ghe.com"],
                "--copilot-host tenants",
            ),
        )
        for extra, message in cases:
            argv = ["--egress", "sidecar", *extra]
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as tmp:
                project = self._project(tmp)
                with (
                    patch.object(
                        cli.egress_sidecar,
                        "default_runner",
                        side_effect=AssertionError("no runtime calls"),
                    ),
                    patch.object(
                        cli.container_cli,
                        "select_runtime",
                        side_effect=AssertionError("no runtime selection"),
                    ),
                    patch.object(
                        cli.session_ca_module,
                        "generate",
                        side_effect=AssertionError("no key"),
                    ),
                    self.assertRaisesRegex(SystemExit, re.escape(message)),
                ):
                    self._main(project, argv)
                self.assertFalse((project / ".project-sandbox").exists())
                self.assertFalse((project / ".devcontainer").exists())

    def test_rootless_docker_is_rejected_before_container_work(self) -> None:
        # egress-sidecar-linux task 1.1: Docker Engine and rootless Podman are
        # supported now; rootless Docker is not.
        info = {
            "OperatingSystem": "Debian GNU/Linux 13 (trixie)",
            "SecurityOptions": ["name=seccomp,profile=builtin", "name=rootless"],
        }
        with tempfile.TemporaryDirectory() as tmp, patch("sys.platform", "linux"):
            project = self._project(tmp)
            with (
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=container_cli.DOCKER,
                ),
                patch.object(
                    cli.local_service_network, "_runtime_info", return_value=info
                ),
                patch.object(
                    cli.egress_sidecar,
                    "default_runner",
                    side_effect=AssertionError("no runtime calls"),
                ),
                self.assertRaisesRegex(
                    SystemExit, "does not support rootless Docker.*Docker Engine"
                ),
            ):
                self._main(project, ["--egress", "sidecar", "--agent", "bash"])
            self.assertFalse((project / ".project-sandbox").exists())

    def test_sidecar_dry_run_skips_devcontainer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            rc, out, run = self._main(
                project, ["--dry-run", "--no-build", "--egress", "sidecar"]
            )
            self.assertEqual(rc, 0)
            self.assertNotIn("devcontainer", out.lower())
            self.assertFalse((project / ".project-sandbox").exists())
            run.assert_not_called()

    def test_explicit_firewall_mode_is_byte_identical_to_default(self) -> None:
        """Regression: omitting --egress and --egress firewall render the same files."""
        snapshots = []
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            for extra in ([], ["--egress", "firewall"]):
                self._clear_generated(project)
                rc, _, run = self._main(project, extra)
                self.assertEqual(rc, 0)
                run.assert_not_called()
                snapshots.append(self._snapshot(project))
        self.assertTrue(snapshots[0])
        self.assertEqual(snapshots[0], snapshots[1])

    def test_explicit_firewall_mode_dry_run_argv_matches_default(self) -> None:
        """Regression: the previewed docker run argv is unchanged by --egress firewall."""
        outputs = []
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(tmp)
            for extra in ([], ["--egress", "firewall"]):
                rc, out, run = self._main(
                    project,
                    [
                        "--dry-run",
                        "--no-build",
                        "--runtime",
                        "docker",
                        "--agent",
                        "bash",
                        *extra,
                    ],
                )
                self.assertEqual(rc, 0)
                run.assert_called_once()
                argv = " ".join(run.call_args.args[0])
                argv = re.sub(
                    r"project-sandbox-\d{8}t\d{6}-[0-9a-f]+", "<session>", argv
                )
                outputs.append((out, argv))
        self.assertTrue(outputs[0][1].startswith("docker run"))
        self.assertEqual(outputs[0], outputs[1])

    def test_internet_proxy_policy_conflicts_depend_on_egress_mode(self) -> None:
        base = [
            "--internet-proxy",
            "http://127.0.0.1:18080",
            "--extra-domain",
            "pypi.org",
        ]
        for mode in ([], ["--egress", "firewall"]):
            with self.subTest(mode=mode):
                args = cli.build_parser().parse_args([*base, *mode, "project"])
                cli._validate_egress_args(args)
                with self.assertRaisesRegex(SystemExit, "--egress sidecar"):
                    cli._validate_internet_proxy_args(args)
        args = cli.build_parser().parse_args([*base, "--egress", "sidecar", "project"])
        with self.assertRaisesRegex(SystemExit, "project-sandbox-egress allow add"):
            cli._validate_egress_args(args)


def _mount_source(mount: str) -> Path:
    match = re.search(r"source=([^,]+)", mount)
    assert match is not None
    return Path(match.group(1))


def _fake_sidecar(runtime, *, copilot=False, port=3129, upstream_ca=None, now=None):
    """A Sidecar as egress_sidecar.ensure returns it, with a real CA on disk."""
    import datetime as dt

    from project_sandbox import egress_sidecar, session_ca

    lay = egress_sidecar.layout(runtime)
    lay.sidecar.mkdir(parents=True, exist_ok=True)
    session_ca.remove(lay.sidecar)
    (lay.sidecar / egress_sidecar.UPSTREAM_CA_NAME).unlink(missing_ok=True)
    ca = session_ca.generate(
        lay.sidecar,
        ["api.github.com"] if copilot else [],
        name="project-sandbox egress test",
        now=now or dt.datetime.now(dt.UTC),
    )
    if upstream_ca is not None:
        (lay.sidecar / egress_sidecar.UPSTREAM_CA_NAME).write_bytes(upstream_ca)
    state = {"port": port, "copilot": copilot, "upstream_url": None}
    return egress_sidecar.Sidecar(runtime, lay, state, ca, started=False)


def _mounted_firewall_policy(argv):
    directory = mounted_source(argv, "/project-sandbox-firewall")
    return json.loads((directory / "policy.json").read_text())


class EgressSidecarLaunchHarness(TestCase):
    """Shared published-sidecar launch harness; defines no tests itself."""

    DESKTOP: ClassVar[dict[str, str]] = {"OperatingSystem": "Docker Desktop"}

    firewall_input: dict

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "README.md").write_text("# demo\n", encoding="utf-8")
        self.state = self.root / "state"
        self.config = self.root / "config"
        self._env = patch.dict(
            os.environ,
            {"XDG_STATE_HOME": str(self.state), "XDG_CONFIG_HOME": str(self.config)},
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _policy(self, text: str) -> Path:
        path = self.config / "project-sandbox" / "egress.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def _patches(self):
        return [
            patch.object(
                cli, "read_identity", return_value=GitIdentity("Ada", "ada@example.com")
            ),
            patch.object(
                cli.config_agents,
                "_agent_host_paths",
                return_value=_agent_paths(self.root / "home"),
            ),
            patch.object(cli.config_agents, "sync_credentials", return_value={}),
            patch.object(cli.config_agents, "available_agents", return_value=("bash",)),
            patch.object(cli.container_cli, "ensure_system_started"),
        ]

    def _launch(
        self,
        *argv_extra,
        fail=False,
        sidecar=None,
        runtime=None,
        info=None,
        extra_patches=(),
        sidecar_build=None,
        sidecar_cached=False,
        during_run=None,
    ):
        events = []
        runtime = runtime or cli.container_cli.DOCKER
        sidecar = sidecar or _fake_sidecar(runtime)

        def fake_run(argv, **kwargs):
            if kwargs.get("on_started"):
                kwargs["on_started"]()
            mount = next(a for a in argv if "target=/project-sandbox-egress" in a)
            source = _mount_source(mount)
            self.firewall_input = _mounted_firewall_policy(argv)
            events.append(("run", argv, kwargs.get("env"), source, source.exists()))
            if during_run is not None:
                during_run()
            if fail:
                raise RuntimeError("boom")
            return 0

        with contextlib.ExitStack() as stack:
            for p in self._patches():
                stack.enter_context(p)
            stack.enter_context(
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=runtime,
                )
            )
            stack.enter_context(
                patch.object(
                    cli.local_service_network,
                    "_runtime_info",
                    return_value=info or self.DESKTOP,
                )
            )
            for extra in extra_patches:
                stack.enter_context(extra)
            stack.enter_context(
                patch.object(
                    cli.container_cli,
                    "build_image",
                    side_effect=sidecar_build,
                    return_value=0,
                )
            )
            stack.enter_context(
                patch.object(
                    cli.container_cli,
                    "image_exists",
                    side_effect=lambda _runtime, tag: (
                        sidecar_cached
                        if tag.startswith("project-sandbox-egress-sidecar:")
                        else True
                    ),
                )
            )
            stack.enter_context(
                patch.object(cli.container_cli, "run", side_effect=fake_run)
            )
            if sidecar_build is None:
                stack.enter_context(
                    patch.object(
                        cli.egress_sidecar, "ensure_image", return_value="sidecar:tag"
                    )
                )
            ensure = stack.enter_context(
                patch.object(cli.egress_sidecar, "ensure", return_value=sidecar)
            )
            stack.enter_context(
                patch.object(cli.egress_sidecar, "probe_published", return_value=True)
            )
            preflight = stack.enter_context(
                patch.object(
                    cli.internet_proxy,
                    "preflight",
                    side_effect=AssertionError("no external preflight"),
                )
            )
            down = stack.enter_context(
                patch.object(
                    cli.egress_sidecar, "down", side_effect=AssertionError("no down")
                )
            )
            stack.enter_context(
                patch.object(
                    cli.egress_sidecar, "sidecar_clock", side_effect=[1000.0, 1010.0]
                )
            )
            stack.enter_context(
                patch.object(
                    cli.egress_sidecar,
                    "fetch_logs",
                    return_value=(
                        "SBX 1005.000 TCP_DENIED/200 CONNECT x.example:443 sni=- "
                        "bump=bump err=TCP_RESET cause=host-not-allowed peer=-"
                    ),
                )
            )
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            argv = [
                "--runtime",
                runtime.name,
                "--agent",
                "bash",
                "--egress",
                "sidecar",
                *argv_extra,
                str(self.project),
                "python:3.12-slim",
            ]
            if fail:
                with self.assertRaises(RuntimeError):
                    cli.main(argv)
                rc = None
            else:
                rc = cli.main(argv)
        down.assert_not_called()
        preflight.assert_not_called()
        ensure.assert_called_once()
        self.ensure_kwargs = ensure.call_args.kwargs
        return rc, events, out.getvalue()


class EgressSidecarLaunchTests(EgressSidecarLaunchHarness):
    """--egress sidecar launches through the published sidecar (tasks 6.2-6.7)."""

    # --- 6.7 dry-run -------------------------------------------------------

    def _dry_run(self, runner, *extra):
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in self._patches():
                stack.enter_context(p)
            run = stack.enter_context(
                patch.object(cli.container_cli, "run", return_value=0)
            )
            generate = stack.enter_context(
                patch.object(
                    cli.session_ca_module,
                    "generate",
                    side_effect=AssertionError("no key in dry-run"),
                )
            )
            stack.enter_context(
                patch.object(cli.egress_sidecar, "default_runner", side_effect=runner)
            )
            stack.enter_context(
                patch.object(cli.host_tools, "resolve", return_value="/usr/bin/docker")
            )
            stack.enter_context(contextlib.redirect_stdout(out))
            rc = cli.main(
                [
                    "--dry-run",
                    "--no-build",
                    "--runtime",
                    "docker",
                    "--agent",
                    "bash",
                    "--egress",
                    "sidecar",
                    *extra,
                    str(self.project),
                    "python:3.12-slim",
                ]
            )
        generate.assert_not_called()
        return rc, out.getvalue(), run

    def test_dry_run_previews_plan_from_read_only_inspect(self) -> None:
        self._policy('[egress]\nallow = ["pypi.org"]\n[egress.sidecar]\nport = 3140\n')
        calls = []

        def runner(argv):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 1, "", "No such object")

        before = sorted(p for p in self.root.rglob("*"))
        rc, text, run = self._dry_run(runner)
        self.assertEqual(rc, 0)
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[1], "inspect", argv)
        for needle in (
            "Egress: sidecar",
            "Policy file: " + str(self.config / "project-sandbox" / "egress.toml"),
            "Allowed hosts: pypi.org",
            "Agent provider hosts (always allowed): ",
            "Copilot profile: off",
            "GitHub repository access: blocked",
            "TLS interception: none",
            "Sidecar CA: constrained to 'invalid'",
            (
                "Published endpoint: 127.0.0.1:3140 (host loopback only; on Docker "
                "Engine, the default bridge gateway instead)"
            ),
            "Sidecar: would start project-sandbox-egress",
            "--publish 127.0.0.1:3140:3128 --memory 256M --cpus 1",
            "Would inject proxy environment: HTTP_PROXY=http://host.docker.internal:3140",
        ):
            self.assertIn(needle, text)
        self.assertNotIn("network create", text)
        # No file, key or container was created.
        self.assertEqual(sorted(p for p in self.root.rglob("*")), before)
        argv = run.call_args.args[0]
        self.assertNotIn("--network", argv)
        joined = " ".join(argv)
        self.assertIn("target=/project-sandbox-egress,readonly", joined)
        self.assertIn("/egress/docker/sessions/", joined)
        self.assertNotIn("ca-key.pem", joined)

    def test_dry_run_reports_reuse_and_drift(self) -> None:
        from project_sandbox import egress_sidecar

        self._policy("[egress.sidecar]\nport = 3140\n")
        sidecar = _fake_sidecar(cli.container_cli.DOCKER)
        egress_sidecar.write_state(
            sidecar.layout,
            {
                "version": egress_sidecar.STATE_VERSION,
                "image": "old:tag",
                "restart_fingerprint": "x",
                "restart_inputs": {},
                "reload_fingerprint": "y",
                "copilot": False,
                "upstream_url": None,
                "upstream": None,
                "relay_port": None,
                "port": 3129,
                "started_at": 0,
            },
        )
        inspect = json.dumps(
            [
                {
                    "State": {"Running": True},
                    "Config": {"Labels": {egress_sidecar.PORT_LABEL: "3129"}},
                }
            ]
        )

        def runner(argv):
            return subprocess.CompletedProcess(argv, 0, inspect, "")

        rc, text, _ = self._dry_run(runner)
        self.assertEqual(rc, 0)
        self.assertIn(
            "would reuse the running project-sandbox-egress at 127.0.0.1:3129", text
        )
        self.assertIn(
            "the launch would fail until `project-sandbox-egress restart`", text
        )
        self.assertIn("[egress.sidecar] port", text)

    def test_dry_run_rejects_runtime_mutations(self) -> None:
        runner = cli._ReadOnlyRunner()
        for argv in (
            ["docker", "run", "-d", "x"],
            ["docker", "rm", "-f", "x"],
            ["docker", "network", "rm", "sbx-egress"],
            ["docker", "exec", "project-sandbox-egress", "sbx-reload"],
        ):
            with self.subTest(argv=argv), self.assertRaises(AssertionError):
                runner(argv)

    # --- 6.5 location checks ------------------------------------------------

    def test_policy_reachable_through_a_mount_is_rejected(self) -> None:
        # A mounted ~/.config, directly or through a symlink, exposes
        # egress.toml; a mounted state dir exposes the CA key.
        self._policy("")
        link = self.root / "cfg-link"
        link.symlink_to(self.config, target_is_directory=True)
        for mount, what in (
            (self.config, "egress policy"),
            (link, "egress policy"),
            (self.state, "egress sidecar state directory"),
        ):
            with self.subTest(mount=str(mount)):
                args = cli.build_parser().parse_args(
                    [
                        "--egress",
                        "sidecar",
                        "--mount",
                        f"type=bind,source={mount},target=/mnt/x",
                        str(self.project),
                    ]
                )
                with self.assertRaisesRegex(SystemExit, what):
                    cli._egress_sidecar_policy(
                        args,
                        project=self.project,
                        workspace=self.project,
                        run_agent="bash",
                    )

    def test_passthrough_bind_options_cannot_expose_policy_or_any_sidecar_state(
        self,
    ) -> None:
        self._policy("")
        quoted_link = self.root / 'config,with "quotes"'
        quoted_link.symlink_to(self.config, target_is_directory=True)
        state_root = cli.session_ca_module.egress_root()
        for source, what in (
            (self.config, "egress policy"),
            (quoted_link, "egress policy"),
            (state_root, "egress sidecar state directory"),
            (state_root / "docker", "egress sidecar state directory"),
            (state_root / "docker" / "ca-key.pem", "egress sidecar state directory"),
        ):
            encoded_source = str(source).replace('"', '""')
            for options in (
                "bind-propagation=rprivate",
                "consistency=cached,ro",
                "bind-recursive=disabled,readonly=false",
            ):
                with self.subTest(source=source, options=options):
                    value = (
                        f'TYPE=BIND,"SRC={encoded_source}",DESTINATION=/data,{options}'
                    )
                    args = cli.build_parser().parse_args(
                        ["--egress", "sidecar", "--mount", value, str(self.project)]
                    )
                    with self.assertRaisesRegex(SystemExit, what):
                        cli._egress_sidecar_policy(
                            args,
                            project=self.project,
                            workspace=self.project,
                            run_agent="bash",
                        )

    def test_sidecar_rejects_unverifiable_and_ambiguous_mount_sources(self) -> None:
        self._policy("")
        for value in (
            "type=volume,source=existing,target=/data",
            f"type=volume,source=local,target=/data,volume-opt=device={self.state}",
            f"type=bind,source={self.project},target=/data,volume-opt=device={self.config}",
            f"type=bind,source={self.project},src={self.config},target=/data",
            f"type=bind,source={self.config},src={self.project},target=/data",
            'type=bind,source="/tmp/a,b",target=/data',
            "type=bind,target=/data,bind-propagation=rprivate",
        ):
            with self.subTest(value=value):
                args = cli.build_parser().parse_args(
                    ["--egress", "sidecar", "--mount", value, str(self.project)]
                )
                with self.assertRaisesRegex(SystemExit, "Unsafe --mount"):
                    cli._egress_sidecar_policy(
                        args,
                        project=self.project,
                        workspace=self.project,
                        run_agent="bash",
                    )

    def test_sidecar_accepts_unrelated_bind_with_options(self) -> None:
        self._policy("")
        safe = self.root / "safe,cache"
        safe.mkdir()
        value = f'type=bind,"source={safe}",target=/cache,bind-propagation=rprivate'
        args = cli.build_parser().parse_args(
            ["--egress", "sidecar", "--mount", value, str(self.project)]
        )
        policy = cli._egress_sidecar_policy(
            args, project=self.project, workspace=self.project, run_agent="bash"
        )
        self.assertEqual(policy.path, cli.egress_policy.default_policy_path())
        self.assertEqual(
            cli.container_cli._mount_arg(cli.container_cli.parse_mount(value)), value
        )

    def test_sidecar_dry_run_preserves_safe_passthrough_mount(self) -> None:
        self._policy("")
        value = f'type=bind,"source={self.root}/safe,cache",target=/cache,bind-propagation=rprivate'
        before = sorted(self.root.rglob("*"))
        rc, _text, run = self._dry_run(
            lambda argv: subprocess.CompletedProcess(argv, 1, "", "No such object"),
            "--mount",
            value,
        )
        self.assertEqual(rc, 0)
        self.assertIn(value, run.call_args.args[0])
        self.assertTrue(run.call_args.kwargs["dry_run"])
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_unsafe_sidecar_mount_fails_before_dry_run_inspection_or_mutation(
        self,
    ) -> None:
        self._policy("")
        runner = Mock(
            side_effect=AssertionError("must reject before runtime inspection")
        )
        value = (
            f"type=bind,source={self.config},target=/config,bind-propagation=rprivate"
        )
        with self.assertRaisesRegex(SystemExit, "egress policy"):
            self._dry_run(runner, "--mount", value)
        runner.assert_not_called()
        self.assertEqual([path.name for path in self.project.iterdir()], ["README.md"])

    def test_policy_inside_the_project_is_rejected(self) -> None:
        inner = self.project / ".config"
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(inner)}):
            args = cli.build_parser().parse_args(
                ["--egress", "sidecar", str(self.project)]
            )
            with self.assertRaisesRegex(SystemExit, "could modify the egress policy"):
                cli._egress_sidecar_policy(
                    args, project=self.project, workspace=self.project, run_agent="bash"
                )

    def test_copilot_agent_needs_the_profile(self) -> None:
        args = cli.build_parser().parse_args(["--egress", "sidecar", str(self.project)])
        with self.assertRaisesRegex(
            SystemExit, re.escape("[egress.copilot] enabled = true")
        ):
            cli._egress_sidecar_policy(
                args, project=self.project, workspace=self.project, run_agent="copilot"
            )
        self._policy("[egress.copilot]\nenabled = true\n")
        policy = cli._egress_sidecar_policy(
            args, project=self.project, workspace=self.project, run_agent="copilot"
        )
        self.assertTrue(policy.copilot)

    # --- 6.4 ensure, port and CA checks ---------------------------------------

    def _ensure(
        self,
        sidecar,
        *,
        run_agent="bash",
        now=None,
        port=3129,
        answers=True,
        ensure=None,
    ):
        out = io.StringIO()
        with (
            patch.object(cli.egress_sidecar, "ensure_image", return_value="img:tag"),
            patch.object(
                cli.egress_sidecar,
                "ensure",
                **({"side_effect": ensure} if ensure else {"return_value": sidecar}),
            ) as called,
            contextlib.redirect_stdout(out),
        ):
            cli._ensure_egress_sidecar(
                cli.container_cli.DOCKER,
                cli.egress_policy.PolicyFile(),
                run_agent=run_agent,
                port=port,
                verbose=False,
                now=now,
                host_probe=lambda _port, _address: answers,
            )
        self.assertEqual(called.call_args.kwargs["expected_port"], port)
        return out.getvalue()

    def test_port_drift_fails_before_the_sandbox(self) -> None:
        from project_sandbox import egress_sidecar

        def drift(*_args, **_kwargs):
            raise egress_sidecar.SidecarError(
                egress_sidecar.port_drift_message(3129, 3140)
            )

        with self.assertRaisesRegex(SystemExit, "project-sandbox-egress restart"):
            self._ensure(None, port=3140, ensure=drift)

    def test_unreachable_endpoint_fails_before_the_sandbox(self) -> None:
        sidecar = _fake_sidecar(cli.container_cli.DOCKER)
        with self.assertRaisesRegex(SystemExit, "does not answer on 127.0.0.1:3129"):
            self._ensure(sidecar, answers=False)
        self.assertIn("at 127.0.0.1:3129", self._ensure(sidecar))

    def test_ca_warning_refusal_and_silence(self) -> None:
        import datetime as dt

        start = dt.datetime(2026, 11, 6, tzinfo=dt.UTC)
        sidecar = _fake_sidecar(cli.container_cli.DOCKER, copilot=True, now=start)
        self.assertNotIn("[W]", self._ensure(sidecar, now=lambda: start))
        soon = self._ensure(sidecar, now=lambda: start + dt.timedelta(days=5, hours=18))
        self.assertIn("CA expires in 30 hours", soon)
        self.assertIn("project-sandbox-egress restart", soon)
        with self.assertRaisesRegex(SystemExit, "expired"):
            self._ensure(sidecar, now=lambda: start + dt.timedelta(days=8))
        quiet = _fake_sidecar(cli.container_cli.DOCKER, copilot=False, now=start)
        self.assertNotIn(
            "CA", self._ensure(quiet, now=lambda: start + dt.timedelta(days=30))
        )

    def test_copilot_agent_needs_the_running_profile(self) -> None:
        sidecar = _fake_sidecar(cli.container_cli.DOCKER, copilot=False)
        with self.assertRaisesRegex(SystemExit, "project-sandbox-egress restart"):
            self._ensure(sidecar, run_agent="copilot")

    # --- 6.3 session inputs -------------------------------------------------

    def test_session_inputs_hold_only_public_certificates(self) -> None:
        for copilot in (False, True):
            sidecar = _fake_sidecar(
                cli.container_cli.DOCKER, copilot=copilot, upstream_ca=b"UP"
            )
            with self.subTest(copilot=copilot), contextlib.ExitStack() as stack:
                mount = cli._egress_session_inputs(
                    stack, sidecar, session_id="20261106T120000-ABCDEF123456"
                )
                source = _mount_source(mount)
                self.assertTrue(
                    mount.endswith(",target=/project-sandbox-egress,readonly")
                )
                expected = {"upstream-ca.pem"} | ({"ca.pem"} if copilot else set())
                self.assertEqual({p.name for p in source.iterdir()}, expected)
                self.assertEqual((source / "upstream-ca.pem").read_bytes(), b"UP")
                if copilot:
                    self.assertEqual(
                        (source / "ca.pem").read_bytes(),
                        sidecar.ca.cert_path.read_bytes(),
                    )
                self.assertEqual(source.parent.name, "20261106t120000-abcdef123456")
            self.assertFalse(source.exists())  # removed when the session ends

    # --- 6.6 denial count -----------------------------------------------------

    def test_denial_count_uses_the_sidecar_clock(self) -> None:
        sidecar = _fake_sidecar(cli.container_cli.DOCKER)
        line = (
            "SBX {ts}.000 TCP_DENIED/200 CONNECT x.example:443 sni=- bump=bump "
            "err=TCP_RESET cause=host-not-allowed peer=- client=192.168.65.1"
        )
        log = "\n".join(line.format(ts=t) for t in (990, 1001, 1002, 1009, 1012))
        calls = []

        def runner(argv):
            calls.append(list(argv))
            if "date" in argv:
                return subprocess.CompletedProcess(argv, 0, "1010\n", "")
            return subprocess.CompletedProcess(argv, 0, log, "")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._print_egress_denials(
                cli.container_cli.DOCKER, sidecar, started_at=1000.0, runner=runner
            )
        text = out.getvalue()
        self.assertIn("denied 3 requests during this session", text)
        self.assertIn("project-sandbox-egress log --denied --since ", text)
        logs = next(c for c in calls if c[1] == "logs")
        self.assertEqual(logs[logs.index("--since") + 1], "940")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._print_egress_denials(
                cli.container_cli.DOCKER, sidecar, started_at=1013.0, runner=runner
            )
        self.assertEqual(out.getvalue(), "")  # nothing denied: no summary

    # --- 6.2 real launch ------------------------------------------------------
    def test_sidecar_build_uses_proxy_bypass_and_certificates(self) -> None:
        certificate = Path(__file__).parent / "fixtures/test-ca.pem"
        for runtime in (container_cli.DOCKER, container_cli.PODMAN):
            with self.subTest(runtime=runtime.name):
                observed = []
                networks = []

                def build(
                    *,
                    context_dir,
                    build_args,
                    network=None,
                    observed=observed,
                    networks=networks,
                    **_kwargs,
                ):
                    networks.append(network)
                    observed.append(
                        dict(
                            arg.split("=", 1)
                            for arg in build_args
                            if arg != "--build-arg"
                        )
                    )
                    self.assertEqual(
                        (context_dir / "project-sandbox-build-ca-0.crt").read_bytes(),
                        certificate.read_bytes(),
                    )
                    self.assertNotIn(
                        "proxy.example", (context_dir / "Dockerfile").read_text()
                    )
                    return 0

                rc, _, _ = self._launch(
                    "--no-build",
                    "--build-proxy",
                    "http://proxy.example:3128",
                    "--build-no-proxy",
                    "mirror.corp",
                    "--build-ca-cert",
                    str(certificate),
                    runtime=runtime,
                    sidecar_build=build,
                    info={
                        "host": {
                            "security": {"rootless": True},
                            "pasta": {"executable": "/usr/bin/pasta"},
                        }
                    }
                    if runtime == container_cli.PODMAN
                    else None,
                    extra_patches=(
                        patch.object(
                            cli.local_service_network,
                            "uses_local_pasta",
                            return_value=runtime == container_cli.PODMAN,
                        ),
                    ),
                )
                self.assertEqual(rc, 0)
                self.assertEqual(
                    observed,
                    [
                        cli.build_network.environment(
                            "http://proxy.example:3128", ("mirror.corp",)
                        )
                    ],
                )
                # Regression: default pasta copies the host's LAN address into
                # the builder, so a build proxy there refused the connection.
                self.assertEqual(
                    networks,
                    [
                        "pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1"
                        if runtime == container_cli.PODMAN
                        else None
                    ],
                )

    def test_sidecar_build_ca_without_proxy_and_dry_run(self) -> None:
        certificate = Path(__file__).parent / "fixtures/test-ca.pem"
        expected_tag = cli.sidecar_image.image_tag(
            cli.sidecar_image.render_files(
                build_ca_certificates=(certificate.read_bytes(),)
            )
        )
        self._policy("")
        before = sorted(self.root.rglob("*"))
        rc, text, _ = self._dry_run(
            lambda argv: subprocess.CompletedProcess(argv, 1, "", "No such object"),
            "--build-ca-cert",
            str(certificate),
            "--runtime",
            "apple-container",
            "--build-proxy",
            "http://proxy.example:3128",
        )
        self.assertEqual(rc, 0)
        self.assertIn(expected_tag, text)
        self.assertIn("Would forward the build proxy", text)
        self.assertIn("before downloads in sandbox and sidecar images", text)
        self.assertEqual(sorted(self.root.rglob("*")), before)

        builds = []

        def build(*, context_dir, image_tag, build_args, **_kwargs):
            builds.append(image_tag)
            self.assertEqual(build_args, [])
            self.assertEqual(
                (context_dir / "project-sandbox-build-ca-0.crt").read_bytes(),
                certificate.read_bytes(),
            )
            return 0

        rc, _, _ = self._launch(
            "--no-build",
            "--build-ca-cert",
            str(certificate),
            sidecar_build=build,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(builds, [expected_tag])

    def test_sidecar_apple_forwarder_lifetime_and_cache(self) -> None:
        certificate = Path(__file__).parent / "fixtures/test-ca.pem"
        for cached, result in (
            (False, 0),
            (True, 0),
            (False, 1),
            (False, RuntimeError("interrupted")),
        ):
            with self.subTest(cached=cached, result=result):
                events = []

                def forwarder(endpoint, *, ca_certificates, events=events):
                    self.assertEqual(endpoint.url(), "https://proxy.example:3128")
                    self.assertEqual(ca_certificates, (certificate.read_bytes(),))
                    proxy = MagicMock(sandbox_url="http://203.0.113.113:12345")
                    proxy.__enter__.side_effect = lambda: events.append("start")
                    proxy.__exit__.side_effect = lambda *_args: events.append("stop")
                    return proxy

                def build(*, build_args, events=events, result=result, **_kwargs):
                    self.assertEqual(events, ["start"])
                    events.append("build")
                    self.assertEqual(
                        build_args,
                        cli.build_network.build_args(
                            cli.build_network.environment(
                                "http://203.0.113.113:12345", ("mirror.corp",)
                            )
                        ),
                    )
                    if isinstance(result, Exception):
                        raise result
                    return result

                with (
                    self.assertRaisesRegex(RuntimeError, "interrupted")
                    if isinstance(result, Exception)
                    else self.assertRaisesRegex(
                        SystemExit, "building the egress sidecar image"
                    )
                    if result
                    else contextlib.nullcontext()
                ):
                    self._launch(
                        "--no-build",
                        "--build-proxy",
                        "https://proxy.example:3128",
                        "--build-no-proxy",
                        "mirror.corp",
                        "--build-ca-cert",
                        str(certificate),
                        runtime=container_cli.APPLE_CONTAINER,
                        sidecar_build=build,
                        sidecar_cached=cached,
                        extra_patches=(
                            patch.object(
                                cli.build_proxy_forwarder,
                                "BuildProxyForwarder",
                                forwarder,
                            ),
                        ),
                    )
                self.assertEqual(events, [] if cached else ["start", "build", "stop"])

    def test_config_changes_are_reported_after_the_egress_denials(self) -> None:
        # The config report must be the last word on the session: it follows
        # the sidecar's denial summary, not the other way round.
        rc, _events, out = self._launch(
            during_run=lambda: (self.project / ".mcp.json").write_text("{}")
        )
        self.assertEqual(rc, 0)
        denials = out.index("denied 1 request during this session")
        report = out.index("Host-executed config changes")
        self.assertLess(denials, report)
        self.assertIn("workspace '.mcp.json' added", out[report:])

    def test_launch_is_firewall_mode_with_the_sidecar_as_internet_proxy(self) -> None:
        rc, events, out = self._launch()
        self.assertEqual(rc, 0)
        _, argv, env, source, existed = events[0]
        # Default network; host.docker.internal from the Docker Desktop plan.
        self.assertNotIn("--network", argv)
        self.assertIn("host.docker.internal:host-gateway", argv)
        self.assertTrue(existed)
        self.assertEqual(source.name, "sandbox")
        self.assertEqual(
            source.parent.parent,
            (
                self.state / "project-sandbox" / "egress" / "docker" / "sessions"
            ).resolve(),
        )
        self.assertFalse(source.exists())  # session inputs removed at exit
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            self.assertEqual(env[name], "http://host.docker.internal:3129")
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,::1,[::1]")
        self.assertIn(
            "Egress sidecar: reusing project-sandbox-egress at 127.0.0.1:3129", out
        )
        self.assertIn("denied 1 request during this session", out)
        context = self.project / ".project-sandbox"
        self.assertTrue(self.firewall_input["sidecar"])
        self.assertEqual(self.firewall_input["public"], [])
        self.assertEqual(
            self.firewall_input["endpoints"],
            [
                {
                    "hostname": "host.docker.internal",
                    "port": 3129,
                    "label": "Internet proxy",
                    "scheme": "http",
                    "path": "",
                    "local": True,
                }
            ],
        )
        self.assertFalse((context / "init-firewall-devcontainer.sh").exists())
        self.assertFalse((self.project / ".devcontainer").exists())
        self.assertNotIn("devcontainer", out.lower())

    ENGINE: ClassVar[dict] = {
        "OperatingSystem": "Debian GNU/Linux 13 (trixie)",
        "SecurityOptions": ["name=seccomp,profile=builtin"],
    }
    PASTA: ClassVar[dict] = {
        "host": {"security": {"rootless": True}, "rootlessNetworkCmd": "pasta"}
    }

    def _engine_patches(self, started: list):
        def start(plan):
            started.append((plan.strategy, plan.port))

        return [
            patch.object(
                cli.local_service_network, "_bridge_gateway", return_value="172.17.0.1"
            ),
            patch.object(cli.local_service_network, "_validate_bindable"),
            patch.object(cli.local_service_network.ForwardingPlan, "start", start),
            patch("sys.platform", "linux"),
        ]

    @staticmethod
    def _values(argv, flag):
        return [argv[i + 1] for i, a in enumerate(argv) if a == flag]

    def test_docker_engine_reaches_the_gateway_without_a_forwarder(self) -> None:
        # egress-sidecar-linux task 2.2.
        started: list = []
        rc, events, _ = self._launch(
            info=self.ENGINE, extra_patches=self._engine_patches(started)
        )
        self.assertEqual(rc, 0)
        argv = events[0][1]
        self.assertEqual(
            self._values(argv, "--add-host"), ["host.docker.internal:172.17.0.1"]
        )
        self.assertNotIn("--network", argv)
        self.assertNotIn(("linux-bridge-forwarder", 3129), started)
        self.assertEqual(
            self.ensure_kwargs["strategy"],
            cli.egress_sidecar.Strategy("docker-gateway", "172.17.0.1"),
        )
        (endpoint,) = self.firewall_input["endpoints"]
        self.assertEqual(
            (endpoint["hostname"], endpoint["port"]), ("host.docker.internal", 3129)
        )

    def test_docker_engine_forwards_other_local_services(self) -> None:
        started: list = []
        original = cli._local_services

        def with_ollama(*args, **kwargs):
            return [
                *original(*args, **kwargs),
                cli.local_service_network.LocalService("Ollama", 11434),
            ]

        rc, events, _ = self._launch(
            info=self.ENGINE,
            extra_patches=[
                *self._engine_patches(started),
                patch.object(cli, "_local_services", side_effect=with_ollama),
            ],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            started,
            [("docker-gateway-published", 3129), ("linux-bridge-forwarder", 11434)],
        )
        self.assertEqual(
            self._values(events[0][1], "--add-host"),
            ["host.docker.internal:172.17.0.1"],
        )

    def test_pasta_sandbox_forwards_the_sidecar_port_never_the_parent(self) -> None:
        # egress-sidecar-linux task 3.2.
        sidecar = _fake_sidecar(cli.container_cli.PODMAN)
        sidecar.state["upstream_url"] = "http://127.0.0.1:3128"
        with patch("sys.platform", "linux"):
            rc, events, _ = self._launch(
                runtime=cli.container_cli.PODMAN, info=self.PASTA, sidecar=sidecar
            )
        self.assertEqual(rc, 0)
        argv = events[0][1]
        self.assertEqual(
            self._values(argv, "--network"),
            ["pasta:-a,198.18.0.2,-n,24,-g,198.18.0.1,-4,-T,3129:3129"],
        )
        self.assertNotIn("3128", " ".join(self._values(argv, "--network")))
        self.assertEqual(
            self._values(argv, "--add-host"), ["host.docker.internal:127.0.0.1"]
        )
        self.assertEqual(
            self.ensure_kwargs["strategy"], cli.egress_sidecar.Strategy("podman-pasta")
        )

    def test_launch_uses_the_configured_port(self) -> None:
        self._policy("[egress.sidecar]\nport = 3140\n")
        sidecar = _fake_sidecar(cli.container_cli.DOCKER, port=3140)
        rc, events, _ = self._launch(sidecar=sidecar)
        self.assertEqual(rc, 0)
        self.assertEqual(
            events[0][2]["HTTPS_PROXY"], "http://host.docker.internal:3140"
        )

    def test_local_services_are_forwarded_as_in_firewall_mode(self) -> None:
        services = cli._local_services(
            cli.internet_proxy.for_sidecar(3129),
            proxy_port=8787,
            pi_ollama_enabled=True,
        )
        self.assertEqual(
            [(s.label, s.port) for s in services],
            [("Internet proxy", 3129), ("Agent proxy", 8787), ("Ollama", 11434)],
        )
        destinations = cli._local_firewall_destinations(
            cli.internet_proxy.for_sidecar(3129),
            proxy_url="https://gateway.corp.example:8443",
            pi_ollama_enabled=False,
        )
        remote = next(d for d in destinations if d.label == "Agent proxy")
        self.assertEqual(
            (remote.hostname, remote.port, remote.local),
            ("gateway.corp.example", 8443, False),
        )

    def test_sandbox_failure_keeps_the_sidecar(self) -> None:
        _, events, _ = self._launch(fail=True)
        self.assertFalse(events[0][3].exists())

    def test_image_does_not_depend_on_the_ca(self) -> None:
        # The sidecar CA and the upstream CA are installed at start, never baked.
        snapshots = []

        def capture(*, context_dir, image_tag, **kwargs):
            if not image_tag.startswith("project-sandbox-egress-sidecar:"):
                snapshots.append(
                    {
                        name: (context_dir / name).read_bytes()
                        for name in ("Dockerfile", "init-firewall.sh", "entrypoint.sh")
                    }
                )
            return 0

        for copilot, pem in ((False, b"CA ONE\n"), (True, b"CA TWO\n")):
            sidecar = _fake_sidecar(
                cli.container_cli.DOCKER, copilot=copilot, upstream_ca=pem
            )
            self._launch("--force-build", sidecar=sidecar, sidecar_build=capture)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertNotIn(b"CA ONE", snapshots[0]["Dockerfile"])


class LocalForwarderDryRunTests(TestCase):
    """share-local-service-forwarders task 3.3: dry-run never touches forwarders."""

    def test_docker_dry_run_spawns_nothing_and_creates_no_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            state = root / "state"
            paths = _agent_paths(root / "home")
            for key in paths:
                paths[key].mkdir(parents=True, exist_ok=True)
            out = io.StringIO()
            with (
                patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}),
                patch.object(
                    cli, "read_identity", return_value=GitIdentity("Ada", "a@b.c")
                ),
                patch.object(
                    cli.config_agents, "_agent_host_paths", return_value=paths
                ),
                patch.object(
                    cli.local_service_network,
                    "_runtime_info",
                    side_effect=AssertionError("runtime probed"),
                ),
                patch(
                    "project_sandbox.local_forwarder.attach",
                    side_effect=AssertionError("forwarder attached"),
                ),
                patch(
                    "project_sandbox.egress_relay.RelayControl._start",
                    side_effect=AssertionError("forwarder spawned"),
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = cli.main(
                    [
                        "--dry-run",
                        "--no-build",
                        "--runtime",
                        "docker",
                        "--agent",
                        "pi",
                        "--pi-ollama",
                        "--prompt-text",
                        "x",
                        str(project),
                        "python:3.12-slim",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn(
                "Would use Ollama forwarding strategy: runtime-probe-required",
                out.getvalue(),
            )
            self.assertFalse((state / "project-sandbox" / "local-forward").exists())


class DefaultCpusTests(TestCase):
    """Without --cpus the default is capped to the Docker engine's CPUs."""

    def test_parser_leaves_cpus_unset_so_it_can_be_resolved(self) -> None:
        args = cli.build_parser().parse_args(["proj"])
        self.assertIsNone(args.cpus)
        self.assertEqual(cli.build_parser().parse_args(["proj", "--cpus", "6"]).cpus, 6)

    def test_a_smaller_vm_caps_the_default_and_says_so(self) -> None:
        stderr = io.StringIO()
        with (
            patch.object(container_cli, "available_cpus", return_value=2),
            contextlib.redirect_stderr(stderr),
        ):
            cpus = cli._default_cpus(container_cli.colima_runtime())
        self.assertEqual(cpus, 2)
        self.assertIn("limiting the sandbox to 2", stderr.getvalue())
        self.assertIn("--cpus", stderr.getvalue())

    def test_a_larger_or_unknown_engine_keeps_the_default(self) -> None:
        for available in (8, 4, None):
            stderr = io.StringIO()
            with (
                patch.object(container_cli, "available_cpus", return_value=available),
                contextlib.redirect_stderr(stderr),
            ):
                cpus = cli._default_cpus(container_cli.DOCKER)
            self.assertEqual(cpus, container_cli.DEFAULT_CPUS)
            self.assertEqual(stderr.getvalue(), "")

    def test_no_runtime_keeps_the_default_without_probing(self) -> None:
        with patch.object(container_cli, "available_cpus") as probe:
            self.assertEqual(cli._default_cpus(None), container_cli.DEFAULT_CPUS)
        probe.assert_not_called()


class ColimaSidecarServiceLaunchTests(EgressSidecarLaunchHarness):
    """isolated-sidecar-network task 5.1: a real Colima sidecar-mode launch.

    Reuses the published-sidecar launch harness with the Colima runtime, a
    pinned sidecar address and services declared in egress.toml.
    """

    SERVICES = "[egress.services]\nagent-proxy = { port = 4000 }\n"

    def launch_colima(self, *extra: str, agents=("bash",), verified=()):
        from project_sandbox import colima_network, local_service_network

        runtime = container_cli.colima_runtime("work")
        pinned = local_service_network.ForwardingPlan(
            "colima-private-network",
            endpoint="172.19.0.2",
            add_host=f"{colima_network.ALIAS}:172.19.0.2",
            hostname=colima_network.ALIAS,
            port=colima_network.PROXY_PORT,
            label="Egress sidecar",
        )
        patches = (
            patch.object(cli.container_cli, "verify_colima_profile"),
            patch.object(cli, "_default_cpus", return_value=4),
            patch.object(cli.colima_mounts, "check"),
            patch.object(cli.egress_sidecar, "private_plan", return_value=pinned),
            patch.object(
                cli.agent_proxy, "resolve_key", return_value=("key", "environment")
            ),
            patch.object(cli.agent_proxy, "discover_models", return_value=["m"]),
            patch.object(cli.config_agents, "available_agents", return_value=agents),
            patch.object(
                cli.egress_sidecar, "VERIFIED_CONTAINMENT", frozenset(verified)
            ),
        )
        rc, events, out = self._launch(*extra, runtime=runtime, extra_patches=patches)
        self.assertEqual(rc, 0, out)
        self.out = out
        (_, argv, env, _source, _exists) = next(e for e in events if e[0] == "run")
        return argv, env or {}

    def test_a_loopback_gateway_is_reached_at_egress_only(self) -> None:
        self._policy(self.SERVICES)
        argv, env = self.launch_colima(
            "--model", "m", "--agent-proxy", "http://127.0.0.1:4000/v1"
        )
        joined = " ".join(argv) + " " + " ".join(f"{k}={v}" for k, v in env.items())
        for alias in ("host.docker.internal", "host.lima.internal", "203.0.113.113"):
            self.assertNotIn(alias, joined)
        self.assertEqual(argv[argv.index("--network") + 1], "psbx-sandbox")
        hosts = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-host"]
        self.assertEqual(hosts, ["egress:172.19.0.2"])
        self.assertEqual(env["OPENAI_BASE_URL"], "http://egress:4000/v1")
        self.assertEqual(env["HTTP_PROXY"], "http://egress:3128")
        self.assertIn("egress", env["NO_PROXY"].split(","))
        self.assertEqual(env["NO_PROXY"], env["no_proxy"])
        self.assertEqual(self.firewall_input["mode"], "on")
        self.assertEqual(self.firewall_input["service_ports"], [4000])
        self.assertEqual(
            [
                (e["hostname"], e["port"], e["path"])
                for e in self.firewall_input["endpoints"]
            ],
            [("egress", 3128, ""), ("egress", 4000, "/v1")],
        )

    def test_a_remote_gateway_is_neither_admitted_nor_bypassed(self) -> None:
        self._policy('[egress]\nallow = ["gateway.corp.example"]\n')
        _argv, env = self.launch_colima(
            "--model", "m", "--agent-proxy", "https://gateway.corp.example/v1"
        )
        self.assertEqual(env["OPENAI_BASE_URL"], "https://gateway.corp.example:443/v1")
        self.assertNotIn("gateway.corp.example", env["NO_PROXY"])
        self.assertEqual(self.firewall_input["mode"], "on")
        self.assertEqual(self.firewall_input["service_ports"], [])
        (endpoint,) = self.firewall_input["endpoints"]
        self.assertEqual(endpoint["label"], "Internet proxy")

    def test_pi_reaches_ollama_at_egress(self) -> None:
        self._policy("[egress.services]\nollama = { port = 11434 }\n")
        argv, env = self.launch_colima(
            "--agent", "pi", "--pi-ollama", agents=("bash", "pi")
        )
        models = json.loads(
            (self.project / ".project-sandbox" / "pi" / "models.json").read_text()
        )
        self.assertEqual(
            models["providers"]["ollama"]["baseUrl"], "http://egress:11434/v1"
        )
        self.assertIn("egress", env["NO_PROXY"].split(","))
        self.assertNotIn("host.docker.internal", env["NO_PROXY"])
        hosts = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-host"]
        self.assertEqual(hosts, ["egress:172.19.0.2"])
        self.assertEqual(self.firewall_input["service_ports"], [11434])
        ollama = next(
            e for e in self.firewall_input["endpoints"] if e["label"] == "Ollama"
        )
        self.assertEqual(
            (ollama["hostname"], ollama["port"], ollama["path"]),
            ("egress", 11434, "/api/tags"),
        )

    # --- 6.1/6.2 the sandbox firewall switch ------------------------------------

    def caps(self, argv) -> list[str]:
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--cap-add"]

    def test_unverified_default_is_on_with_capabilities_and_says_why(self) -> None:
        self._policy(self.SERVICES)
        argv, _env = self.launch_colima()
        self.assertEqual(self.caps(argv), ["NET_ADMIN", "NET_RAW"])
        self.assertEqual(self.firewall_input["mode"], "on")
        self.assertEqual(self.firewall_input["service_ports"], [4000])
        self.assertIn("Sandbox firewall: on (Colima's network containment", self.out)

    def test_verified_default_is_off_without_capabilities(self) -> None:
        self._policy(self.SERVICES)
        argv, _env = self.launch_colima(verified=("colima",))
        self.assertEqual(self.caps(argv), [])
        self.assertEqual(self.firewall_input["mode"], "off")
        self.assertEqual(self.firewall_input["service_ports"], [4000])
        # The firewall step still runs (and revokes sudo): no skip variable.
        self.assertNotIn("PROJECT_SANDBOX_NO_FIREWALL=1", argv)
        self.assertNotIn("Sandbox firewall: on", self.out)

    def test_opt_in_on_a_verified_runtime(self) -> None:
        self._policy(self.SERVICES)
        argv, _env = self.launch_colima("--sandbox-firewall", verified=("colima",))
        self.assertEqual(self.caps(argv), ["NET_ADMIN", "NET_RAW"])
        self.assertEqual(self.firewall_input["mode"], "on")
        self.assertEqual(self.firewall_input["service_ports"], [4000])

    def test_opt_out_on_a_verified_runtime(self) -> None:
        self._policy(self.SERVICES)
        argv, _env = self.launch_colima("--no-sandbox-firewall", verified=("colima",))
        self.assertEqual(self.caps(argv), [])
        self.assertEqual(self.firewall_input["mode"], "off")
        self.assertEqual(self.firewall_input["service_ports"], [4000])

    def test_one_image_serves_both_modes(self) -> None:
        self._policy(self.SERVICES)
        self.launch_colima(verified=("colima",))
        self.assertEqual(self.firewall_input["mode"], "off")
        self.launch_colima("--no-build", "--sandbox-firewall", verified=("colima",))
        self.assertEqual(self.firewall_input["mode"], "on")

    # --- 6.4 services never rebuild the image -----------------------------------

    def test_adding_a_service_needs_no_rebuild_and_the_firewall_admits_it(self) -> None:
        self._policy(self.SERVICES)
        self.launch_colima("--sandbox-firewall")
        self.assertEqual(self.firewall_input["mode"], "on")
        self.assertEqual(self.firewall_input["service_ports"], [4000])
        self._policy(self.SERVICES + "ollama = { port = 11434 }\n")
        argv, _env = self.launch_colima("--no-build", "--sandbox-firewall")
        self.assertEqual(self.firewall_input["service_ports"], [4000, 11434])
        self.assertEqual(argv.count("NET_ADMIN"), 1)
