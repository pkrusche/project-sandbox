import base64
import io
import json
import os
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from project_sandbox import agy_auth, cli, config_agents, dockerfile, transcript

TOKEN = "antigravity-oauth-token"
LOGIN = '{"token":{"access_token":"private-access","refresh_token":"private-refresh"}}'


class AntigravityTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.source = self.home / ".gemini/antigravity-cli"
        self.source.mkdir(parents=True)
        self.staged = self.root / "credentials/agy"

    def stage(self, target=None):
        login = agy_auth.read_login(self.home)
        if login is not None:
            agy_auth.stage_login(login, target or self.staged)
        return login

    def test_detect_and_install_pinned_linux_release(self):
        self.assertIn("agy", config_agents.available_agents(self.home))
        for agents in (("agy",), ("claude", "bash")):
            path = dockerfile.render(
                self.root, base_image="debian", install_agents=agents
            )
            text = path.read_text()
            if "agy" in agents:
                self.assertRegex(text, r'AGY_VERSION="[0-9]+\.[0-9]+\.[0-9]+"')
                self.assertIn('AGY_ARCH="x64"', text)
                self.assertIn('AGY_ARCH="arm64"', text)
                block = text.split("AGY_VERSION=", 1)[1]
                self.assertEqual(block.count('AGY_SHA256="'), 2)
                self.assertLess(block.index("sha256sum -c -"), block.index("tar -xzf"))
                self.assertIn("/usr/local/bin/agy", block)
                self.assertIn("AGY_CLI_DISABLE_AUTO_UPDATE=true", block)
            else:
                self.assertNotIn("AGY_VERSION", text)

    def test_legacy_file_login_is_private_and_excludes_unrelated_state(self):
        for name in ("settings.json", "mcp_oauth_tokens.json", TOKEN + "-unified"):
            (self.source / name).write_text("unrelated")
        (self.source / TOKEN).write_text(LOGIN)
        with patch.object(agy_auth, "_keyring_login", return_value=None):
            login = self.stage()
        assert login is not None
        self.assertEqual(login.secrets, ("private-access", "private-refresh"))
        self.assertEqual(list(self.staged.iterdir()), [self.staged / TOKEN])
        self.assertEqual((self.staged / TOKEN).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.staged / TOKEN).read_text(), LOGIN)

    def test_symlinked_home_and_config_directories_are_followed(self):
        real = self.source.parent
        for case in ("home", "gemini"):
            with self.subTest(case=case):
                home = self.root / f"linked-{case}"
                if case == "home":
                    home.symlink_to(self.home)
                else:
                    home.mkdir()
                    (home / ".gemini").symlink_to(real)
                token = self.source / TOKEN
                with patch.object(agy_auth, "_keyring_login", return_value=None):
                    token.unlink(missing_ok=True)
                    self.assertIsNone(agy_auth.read_login(home))
                    token.write_text(LOGIN)
                    login = agy_auth.read_login(home)
                assert login is not None
                self.assertEqual(login.raw, LOGIN)

    def test_unified_file_login_never_falls_back_to_legacy_account(self):
        marker = TOKEN + "-unified-session"
        (self.source / marker).touch()
        (self.source / TOKEN).write_text(LOGIN)
        with patch.object(agy_auth, "_keyring_login") as lookup:
            self.assertIsNone(self.stage())
            self.assertFalse(self.staged.exists())
            (self.source / (TOKEN + "-unified")).write_text(LOGIN)
            self.stage()
            lookup.assert_not_called()
        self.assertEqual(
            {p.name for p in self.staged.iterdir()}, {marker, TOKEN + "-unified"}
        )

    def test_unified_keyring_login_becomes_container_file_login(self):
        (self.source.parent / "antigravity-unified-session").touch()
        for system in ("darwin", "linux"):
            with self.subTest(system=system):
                raw = LOGIN.encode()
                if system == "darwin":
                    raw = b"go-keyring-base64:" + base64.b64encode(raw)
                with (
                    patch.object(agy_auth, "sys", Mock(platform=system)),
                    patch.object(
                        agy_auth.host_tools,
                        "run",
                        return_value=subprocess.CompletedProcess([], 0, raw),
                    ) as run,
                ):
                    target = self.staged / system
                    self.stage(target)
                self.assertIn("antigravity-unified", run.call_args.args[0])
                self.assertIn("gemini", run.call_args.args[0])
                self.assertEqual((target / (TOKEN + "-unified")).read_text(), LOGIN)
                self.assertTrue((target / (TOKEN + "-unified-session")).exists())

    def test_refuses_linked_and_invalid_credentials_without_printing_them(self):
        other = self.root / "outside"
        other.write_text(LOGIN)
        path = self.source / TOKEN
        path.symlink_to(other)
        with patch.object(agy_auth, "_keyring_login", return_value=None):
            with self.assertRaisesRegex(SystemExit, "Cannot safely read"):
                self.stage()
            path.unlink()
            path.write_text("private-broken-json")
            with self.assertRaises(SystemExit) as raised:
                self.stage()
        self.assertNotIn("private-broken-json", str(raised.exception))
        self.assertFalse(self.staged.exists())

    def test_pass_unavailable_or_empty_never_uses_metadata_as_key(self):
        for result in (
            FileNotFoundError(),
            subprocess.TimeoutExpired("pass", 120),
            subprocess.CompletedProcess([], 1, "error message"),
            subprocess.CompletedProcess([], 0, ""),
            subprocess.CompletedProcess([], 0, "  \nlogin: metadata"),
        ):
            with (
                self.subTest(result=result),
                patch.object(agy_auth, "host_tools") as tools,
            ):
                tools.run.side_effect = [result]
                self.assertIsNone(agy_auth.read_pass_key())

    def test_invalid_pass_key_is_not_printed(self):
        with patch.object(agy_auth, "host_tools") as tools:
            tools.run.return_value = subprocess.CompletedProcess([], 0, "private key")
            with self.assertRaisesRegex(SystemExit, "gemini-api-key") as raised:
                agy_auth.read_pass_key()
        self.assertNotIn("private", str(raised.exception))

    def test_custom_pass_entry_reads_named_entry_and_reports_it_on_error(self):
        with patch.object(agy_auth, "host_tools") as tools:
            tools.run.return_value = subprocess.CompletedProcess(
                [], 0, "secret-key\nlogin: me\n"
            )
            login = agy_auth.read_pass_key("work/gemini-key")
        tools.run.assert_called_once_with(
            ["pass", "show", "work/gemini-key"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert login is not None
        self.assertEqual(login, agy_auth.Login("secret-key", "gemini", ("secret-key",)))
        with patch.object(agy_auth, "host_tools") as tools:
            tools.run.return_value = subprocess.CompletedProcess([], 0, "bad key")
            with self.assertRaisesRegex(SystemExit, "work/gemini-key") as raised:
                agy_auth.read_pass_key("work/gemini-key")
        self.assertNotIn("bad", str(raised.exception))

    def test_agy_api_key_pass_skips_oauth_and_fails_if_missing(self):
        args = cli.build_parser().parse_args(
            [
                "--agent",
                "agy",
                "--agy-api-key-pass",
                "work/gemini-key",
                str(self.root),
                "debian",
            ]
        )
        cli._validate_agy_args(args, "agy")
        expected = agy_auth.Login("secret-key", "gemini", ("secret-key",))
        with (
            patch.object(
                agy_auth,
                "read_login",
                return_value=agy_auth.Login(LOGIN, "oauth", ("tok",)),
            ) as read_login,
            patch.object(agy_auth, "read_pass_key", return_value=expected) as read_pass,
            redirect_stdout(io.StringIO()) as output,
        ):
            login = cli._resolve_agy_login(args, "agy")
        read_login.assert_not_called()
        read_pass.assert_called_once_with("work/gemini-key")
        self.assertEqual(login, expected)
        self.assertIn("work/gemini-key", output.getvalue())

        with (
            patch.object(agy_auth, "read_login") as read_login,
            patch.object(agy_auth, "read_pass_key", return_value=None),
        ):
            with self.assertRaisesRegex(SystemExit, "work/gemini-key"):
                cli._resolve_agy_login(args, "agy")
        read_login.assert_not_called()

    def test_agy_api_key_pass_validation_rejects_invalid_combinations(self):
        parser = cli.build_parser()
        cases = (
            (["--agent", "claude", "--agy-api-key-pass", "gemini-api-key"], "claude"),
            (["--agy-api-key-pass", "gemini-api-key"], None),
            (
                [
                    "--agent",
                    "agy",
                    "--no-forward-credentials",
                    "--agy-api-key-pass",
                    "gemini-api-key",
                ],
                "agy",
            ),
            (["--agent", "agy", "--agy-api-key-pass", "  "], "agy"),
            (["--agent", "agy", "--agy-api-key-pass=-bad"], "agy"),
        )
        for flags, run_agent in cases:
            with self.subTest(flags=flags):
                args = parser.parse_args([*flags, str(self.root), "debian"])
                with self.assertRaises(SystemExit):
                    cli._validate_agy_args(args, run_agent)

    def test_agy_api_key_pass_dry_run_previews_named_entry(self):
        project = self.root / "project"
        project.mkdir()
        with (
            patch.object(agy_auth, "read_login") as read,
            patch.object(agy_auth, "read_pass_key") as lookup,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(
                cli._main(
                    [
                        "--agent",
                        "agy",
                        "--agy-api-key-pass",
                        "work/gemini-key",
                        "--dry-run",
                        "--runtime",
                        "docker",
                        str(project),
                        "debian",
                    ]
                ),
                0,
            )
        read.assert_not_called()
        lookup.assert_not_called()
        self.assertIn("pass show work/gemini-key", output.getvalue())
        self.assertIn("skipping host OAuth login", output.getvalue())
        self.assertEqual(list(project.iterdir()), [])

    def test_entrypoint_both_modes(self):
        script = dockerfile.render_entrypoint(self.root)
        config_dir = self.root / "config/agy"
        config_dir.mkdir(parents=True)
        paths = config_agents.render(self.root / "config")
        script.write_text(
            script.read_text()
            .replace("/project-sandbox-secrets/agy", str(self.staged))
            .replace("/project-sandbox-config/agy", str(paths["agy"].parent))
        )
        stub = self.root / "agy"
        stub.write_text(
            "#!/bin/sh\n"
            'if [ "${GEMINI_API_KEY:-}" = "mounted-key" ]; then echo mounted; fi\n'
            'printf "%s\\n" "$AGY_CLI_FORCE_FILE_TOKEN_STORAGE" "$@"\n'
        )
        stub.chmod(0o755)
        prompt = self.root / "prompt"
        prompt.write_text("A prompt with spaces")
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.root}:/usr/bin:/bin",
            "PROJECT_SANDBOX_NO_FIREWALL": "1",
            "PROJECT_SANDBOX_MODEL": "A model",
            "PROJECT_SANDBOX_EFFORT": "high",
            "PROJECT_SANDBOX_PROMPT_FILE": str(prompt),
        }

        def launch(mode):
            return subprocess.run(
                ["/bin/sh", str(script), "project-sandbox-run", mode],
                env=env,
                capture_output=True,
                check=True,
                text=True,
            ).stdout.splitlines()

        flags = ["1", "--no-server", "--model", "A model", "--effort", "high"]
        env["GEMINI_API_KEY"] = "not-in-argv"
        self.assertEqual(
            launch("agy-headless"),
            flags
            + [
                "--settings",
                '{"modelProvider":"gemini"}',
                "-p",
                prompt.read_text(),
                "--output-format",
                "stream-json",
                "--dangerously-skip-permissions",
            ],
        )
        del env["GEMINI_API_KEY"]
        self.staged.mkdir(parents=True)
        key_file = self.staged / "gemini-api-key"
        key_file.write_text("mounted-key")
        self.assertEqual(
            launch("agy"),
            ["mounted", *flags, "--settings", '{"modelProvider":"gemini"}'],
        )
        key_file.unlink()
        (self.staged / TOKEN).write_text(LOGIN)
        self.assertEqual(launch("agy"), flags)
        self.assertEqual((self.source / TOKEN).read_text(), LOGIN)
        self.assertEqual((self.source / TOKEN).stat().st_mode & 0o777, 0o600)
        seeded_settings = self.source / "settings.json"
        self.assertEqual(seeded_settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads(seeded_settings.read_text()),
            json.loads(paths["agy"].read_text()),
        )
        seeded_onboarding = self.source / "cache/onboarding.json"
        self.assertEqual(seeded_onboarding.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads(seeded_onboarding.read_text()),
            json.loads((paths["agy"].parent / "onboarding.json").read_text()),
        )

    def test_renders_agy_settings_with_trust_colors_and_auto_approval(self):
        paths = config_agents.render(self.root / "config")
        self.assertEqual(paths["agy"], self.root / "config/agy/settings.json")
        settings = json.loads(paths["agy"].read_text(encoding="utf-8"))
        self.assertEqual(settings["trustedWorkspaces"], ["/workspace"])
        self.assertEqual(settings["colorScheme"], "terminal")
        self.assertEqual(settings["agentMode"], "accept-edits")
        self.assertEqual(settings["toolPermission"], "always-proceed")
        self.assertEqual(settings["artifactReviewPolicy"], "always-proceed")
        self.assertTrue(settings["allowNonWorkspaceAccess"])
        self.assertFalse(settings["enableTerminalSandbox"])
        self.assertFalse(settings["showFeedbackSurvey"])
        onboarding_path = paths["agy"].parent / "onboarding.json"
        onboarding = json.loads(onboarding_path.read_text(encoding="utf-8"))
        self.assertEqual(
            onboarding,
            {
                "consumerOnboardingComplete": True,
                "enterpriseOnboardingComplete": True,
                "onboardingComplete": True,
            },
        )

    def test_default_dry_run_previews_pass_without_reading_credentials(self):
        project = self.root / "project"
        project.mkdir()
        with (
            patch.object(agy_auth, "read_login") as read,
            patch.object(agy_auth, "read_pass_key") as lookup,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(
                cli._main(
                    [
                        "--agent",
                        "agy",
                        "--dry-run",
                        "--runtime",
                        "docker",
                        str(project),
                        "debian",
                    ]
                ),
                0,
            )
        read.assert_not_called()
        lookup.assert_not_called()
        self.assertIn("pass show gemini-api-key", output.getvalue())
        self.assertIn("target=/project-sandbox-config/agy,readonly", output.getvalue())
        self.assertEqual(list(project.iterdir()), [])

    def test_alias_and_key_dry_run_never_read_credentials(self):
        project = self.root / "project"
        project.mkdir()
        with (
            patch.object(agy_auth, "read_login") as read,
            patch.dict(os.environ, {"GEMINI_API_KEY": "private-key"}),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(
                cli._main(
                    [
                        "--agent",
                        "antigravity",
                        "--dry-run",
                        "--runtime",
                        "docker",
                        "--prompt-text",
                        "Hi",
                        "--no-forward-credentials",
                        "--api-key-env",
                        "GEMINI_API_KEY",
                        str(project),
                        "debian",
                    ]
                ),
                0,
            )
        read.assert_not_called()
        self.assertEqual(list(project.iterdir()), [])
        self.assertIn("project-sandbox-run agy-headless", output.getvalue())
        self.assertIn("--env GEMINI_API_KEY", output.getvalue())
        self.assertNotIn("/project-sandbox-secrets/", output.getvalue())
        self.assertNotIn("private-key", output.getvalue())

    def test_live_and_saved_transcript_render_tools_and_result_once(self):
        events = [
            {"event": "init", "init": {"model": "demo"}},
            {
                "event": "step_update",
                "step_update": {
                    "state": "DONE",
                    "tool_name": "run_command",
                    "tool_info": {
                        "parameters": {"CommandLine": "pwd"},
                        "output": "/workspace",
                    },
                },
            },
            {"event": "step_update", "step_update": {"text_delta": "reply"}},
            {"event": "result", "result": {"status": "SUCCESS", "response": "reply"}},
        ]
        lines = [json.dumps(event) + "\n" for event in events]
        log = self.root / "session.log"
        log.write_text("preamble\n" + "".join(lines))
        live = transcript.LiveMarkdown("agy")
        saved = transcript.log_to_markdown(log, "agy")
        assert saved is not None
        for text in (saved.read_text(), "".join(live.feed(line) for line in lines)):
            self.assertEqual(text.count("reply"), 1)
            for detail in ("demo", "run_command", "pwd", "/workspace", "SUCCESS"):
                self.assertIn(detail, text)
        self.assertIn(
            "bad model",
            live.feed(
                '{"event":"result","result":{"status":"ERROR","error":"bad model"}}'
            ),
        )
