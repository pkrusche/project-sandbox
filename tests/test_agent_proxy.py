import contextlib
import importlib.util
import io
import json
import os
import subprocess
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import Mock, patch

from runtime_inputs import mounted_source

from project_sandbox import agent_proxy, cli, config_agents
from project_sandbox.git_identity import GitIdentity


def _load_checker():
    path = Path(__file__).parents[1] / "scripts" / "check-agent-proxy.py"
    spec = importlib.util.spec_from_file_location("check_agent_proxy", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AgentProxyTests(unittest.TestCase):
    def test_url_validation_and_rewrite_preserve_port_and_path(self) -> None:
        self.assertEqual(
            agent_proxy.forwarded_url("http://127.0.0.1:4567/v1"),
            "http://host.docker.internal:4567/v1",
        )
        self.assertEqual(agent_proxy.HOSTNAME, cli.local_service_network.HOSTNAME)
        self.assertEqual(
            agent_proxy.forwarded_url(
                "http://127.0.0.1:4567/v1", hostname="host.docker.internal"
            ),
            "http://host.docker.internal:4567/v1",
        )
        for value in (
            "https://127.0.0.1:4000/v1",
            "http://0.0.0.0:4000/v1",
            "http://127.0.0.1:0/v1",
            "http://127.0.0.1:65536/v1",
        ):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                agent_proxy.validate_url(value)

    @patch("project_sandbox.agent_proxy.host_tools.run")
    def test_key_resolution_is_pass_first_then_environment_then_raw(
        self, run: Mock
    ) -> None:
        run.return_value = Mock(returncode=0, stdout="pass-key\n")
        with patch.dict(os.environ, {"TEST_GATEWAY_KEY": "env-key"}):
            self.assertEqual(
                agent_proxy.resolve_key("TEST_GATEWAY_KEY", "raw-key"),
                ("pass-key", "pass"),
            )
        run.return_value = Mock(returncode=1, stdout="")
        with patch.dict(os.environ, {"TEST_GATEWAY_KEY": "env-key"}):
            self.assertEqual(
                agent_proxy.resolve_key("TEST_GATEWAY_KEY", "raw-key"),
                ("env-key", "environment"),
            )
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                agent_proxy.resolve_key("TEST_GATEWAY_KEY", "raw-key"),
                ("raw-key", "command line"),
            )

    @patch("project_sandbox.agent_proxy.urllib.request.build_opener")
    def test_discovery_preserves_order_and_deduplicates(
        self, build_opener: Mock
    ) -> None:
        response = Mock()
        response.__enter__ = Mock(
            return_value=io.StringIO(
                json.dumps({"data": [{"id": "b"}, {"id": "a"}, {"id": "b"}]})
            )
        )
        response.__exit__ = Mock(return_value=False)
        opener = build_opener.return_value
        opener.open.return_value = response
        self.assertEqual(
            agent_proxy.discover_models("http://127.0.0.1:4000/v1", "secret"),
            ["b", "a"],
        )
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertIsInstance(
            build_opener.call_args.args[-1], agent_proxy._NoRedirectHandler
        )

    def test_discovery_failures_have_safe_actionable_diagnostics(self) -> None:
        key = "private-bearer-key"
        cases = [
            (
                "unauthorized",
                urllib.error.HTTPError(
                    "http://localhost", 401, key, Message(), io.BytesIO(key.encode())
                ),
                None,
                "rejected the gateway key",
            ),
            (
                "forbidden",
                urllib.error.HTTPError(
                    "http://localhost", 403, key, Message(), io.BytesIO(key.encode())
                ),
                None,
                "rejected the gateway key",
            ),
            (
                "server error",
                urllib.error.HTTPError(
                    "http://localhost", 503, key, Message(), io.BytesIO(key.encode())
                ),
                None,
                "HTTP 503",
            ),
            (
                "listener unavailable",
                urllib.error.URLError(key),
                None,
                "check gateway connectivity and TLS certificate trust/name",
            ),
            (
                "connection refused",
                ConnectionRefusedError(key),
                None,
                "check gateway connectivity and TLS certificate trust/name",
            ),
            (
                "timeout",
                TimeoutError(key),
                None,
                "check gateway connectivity and TLS certificate trust/name",
            ),
            ("invalid JSON", None, "{" + key, "malformed model catalog"),
            ("invalid encoding", None, b"\xff", "malformed model catalog"),
        ]
        for payload in ({}, [], {"data": []}, {"data": None}, {"data": {}}):
            cases.append(
                (
                    repr(payload),
                    None,
                    json.dumps(payload),
                    "empty or malformed model catalog",
                )
            )
        for item in ({}, {"id": ""}, {"id": "  "}, {"id": None}, {"id": 1}, [], key):
            cases.append(
                (repr(item), None, json.dumps({"data": [item]}), "malformed model ID")
            )
        for name, error, body, diagnostic in cases:
            with self.subTest(name=name):
                response = (
                    io.BytesIO(body)
                    if isinstance(body, bytes)
                    else io.StringIO(body or "")
                )
                out, err = io.StringIO(), io.StringIO()
                with (
                    patch.object(agent_proxy.urllib.request, "build_opener") as build,
                    contextlib.redirect_stdout(out),
                    contextlib.redirect_stderr(err),
                ):
                    build.return_value.open.side_effect = error
                    build.return_value.open.return_value = response
                    with self.assertRaises(SystemExit) as raised:
                        agent_proxy.discover_models(
                            "http://127.0.0.1:4000/v1", key, timeout=0.5
                        )
                self.assertIn(diagnostic, str(raised.exception))
                self.assertNotIn(
                    key, str(raised.exception) + out.getvalue() + err.getvalue()
                )
                self.assertEqual(
                    build.return_value.open.call_args.kwargs["timeout"], 0.5
                )

    def test_key_resolution_handles_missing_pass_timeout_and_missing_credentials(
        self,
    ) -> None:
        for error in (
            FileNotFoundError("pass"),
            subprocess.TimeoutExpired(["pass"], 10),
        ):
            for env, raw, expected in (
                (
                    {"TEST_GATEWAY_KEY": " env-key "},
                    "raw-key",
                    ("env-key", "environment"),
                ),
                ({}, " raw-key ", ("raw-key", "command line")),
                ({}, None, None),
            ):
                with (
                    self.subTest(error=type(error).__name__, expected=expected),
                    patch.dict(os.environ, env, clear=True),
                    patch.object(agent_proxy.host_tools, "run", side_effect=error),
                ):
                    if expected is None:
                        with self.assertRaisesRegex(
                            SystemExit, "No gateway key found.*--agent-proxy-key"
                        ):
                            agent_proxy.resolve_key("TEST_GATEWAY_KEY", raw)
                    else:
                        self.assertEqual(
                            agent_proxy.resolve_key("TEST_GATEWAY_KEY", raw), expected
                        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                agent_proxy.host_tools,
                "run",
                return_value=Mock(returncode=1, stdout=""),
            ),
            self.assertRaisesRegex(SystemExit, "No gateway key found"),
        ):
            agent_proxy.resolve_key("TEST_GATEWAY_KEY", None)

    def test_discovery_does_not_forward_credentials_across_redirects(self) -> None:
        handler = agent_proxy._NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(
                Mock(),
                Mock(),
                302,
                "Found",
                {},
                "http://example.com/models",
            )
        )

    def test_agent_renderers_include_complete_catalog_and_key(self) -> None:
        session_id = "20261128T160000-123456abcdef"
        for selected in ("pi", "opencode"):
            with self.subTest(selected=selected), TemporaryDirectory() as tmp:
                root = Path(tmp)
                paths = config_agents.render(
                    root,
                    agent_proxy=(
                        "http://proxy:4000/v1",
                        ["b", "a"],
                        "gateway-key",
                        selected,
                    ),
                    session_id=session_id,
                )
                config = (
                    root
                    / selected
                    / ("models.json" if selected == "pi" else "opencode.json")
                ).read_text()
                self.assertIn("gateway-key", config)
                self.assertLess(config.index('"b"'), config.index('"a"'))
                parsed = json.loads(config)
                if selected == "opencode":
                    provider = parsed["provider"]["agent-proxy"]
                    headers = provider["options"]["headers"]
                    self.assertEqual(
                        provider["models"]["b"]["provider"],
                        {"npm": "@ai-sdk/openai"},
                    )
                else:
                    headers = parsed["providers"]["agent-proxy"]["headers"]
                self.assertEqual(headers, {"x-project-sandbox-session-id": session_id})
                self.assertEqual(paths[selected].parent, root / selected)

    def test_pi_agent_proxy_uses_responses_api_by_default(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_agents.render(
                root,
                agent_proxy=(
                    "http://proxy:4000/v1",
                    ["model"],
                    "gateway-key",
                    "pi",
                ),
            )

            config = json.loads((root / "pi" / "models.json").read_text())
            self.assertEqual(
                config["providers"]["agent-proxy"]["api"], "openai-responses"
            )
            # Unknown models fall back to pi's own (conservative) defaults.
            self.assertEqual(
                config["providers"]["agent-proxy"]["models"], [{"id": "model"}]
            )

    def test_pi_agent_proxy_routes_models_by_family_with_real_limits(self) -> None:
        models = [
            "gpt-6-luna",
            "gpt-6.2-astra",
            "claude-opus-5-5",
            "claude-haiku-4-5",
            "gemini-4-argon",
            "gemini-4-hydrogen",
            "google/gemini-4-neon",
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_agents.render(
                root,
                agent_proxy=("http://proxy:4000/v1", models, "gateway-key", "pi"),
            )

            provider = json.loads((root / "pi" / "models.json").read_text())[
                "providers"
            ]["agent-proxy"]
            entries = {entry["id"]: entry for entry in provider["models"]}

        self.assertEqual(provider["api"], "openai-responses")
        self.assertEqual(list(entries), models)
        # OpenAI models use the provider default (Responses); Claude and Gemini
        # are not translated on /v1/responses by agentgateway (Gemini comes back
        # as empty text), so they must use chat completions.
        expected = {
            "gpt-6-luna": (None, 272_000, 128_000),
            "gpt-6.2-astra": (None, 272_000, 128_000),
            "claude-opus-5-5": ("openai-completions", 1_000_000, 128_000),
            "claude-haiku-4-5": ("openai-completions", 200_000, 64_000),
            "gemini-4-argon": ("openai-completions", 1_048_576, 32_768),
            "gemini-4-hydrogen": ("openai-completions", 1_048_576, 65_536),
            "google/gemini-4-neon": ("openai-completions", 1_048_576, 65_536),
        }
        for model, (api, context_window, max_tokens) in expected.items():
            with self.subTest(model=model):
                entry = entries[model]
                self.assertEqual(entry.get("api"), api)
                self.assertEqual(entry["contextWindow"], context_window)
                self.assertEqual(entry["maxTokens"], max_tokens)

    def test_opencode_agent_proxy_uses_responses_api_sdk(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_agents.render(
                root,
                agent_proxy=(
                    "http://proxy:4000/v1",
                    ["model"],
                    "gateway-key",
                    "opencode",
                ),
            )

            config = json.loads((root / "opencode" / "opencode.json").read_text())
            model = config["provider"]["agent-proxy"]["models"]["model"]
            self.assertEqual(
                model, {"name": "model", "provider": {"npm": "@ai-sdk/openai"}}
            )

    def test_opencode_agent_proxy_routes_models_by_family_with_real_limits(
        self,
    ) -> None:
        models = ["gpt-6-luna", "claude-haiku-5-5", "gemini-4-hydrogen"]
        session_id = "20261128T160000-123456abcdef"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_agents.render(
                root,
                agent_proxy=("http://proxy:4000/v1", models, "gateway-key", "opencode"),
                session_id=session_id,
            )

            provider = json.loads((root / "opencode" / "opencode.json").read_text())[
                "provider"
            ]["agent-proxy"]

        self.assertEqual(provider["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(
            provider["options"]["headers"], {"x-project-sandbox-session-id": session_id}
        )
        entries = provider["models"]
        # Responses only for OpenAI; Claude and Gemini keep the chat-completions
        # provider package because agentgateway does not serve them on Responses.
        self.assertEqual(entries["gpt-6-luna"]["provider"], {"npm": "@ai-sdk/openai"})
        self.assertNotIn("provider", entries["claude-haiku-5-5"])
        self.assertNotIn("provider", entries["gemini-4-hydrogen"])
        self.assertEqual(
            {model: entry["limit"] for model, entry in entries.items()},
            {
                "gpt-6-luna": {"context": 272_000, "output": 128_000},
                "claude-haiku-5-5": {"context": 1_000_000, "output": 128_000},
                "gemini-4-hydrogen": {"context": 1_048_576, "output": 65_536},
            },
        )

    def test_render_removes_stale_proxy_configs_and_only_stages_selected_agent(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            session_id = "20261128T160000-123456abcdef"
            pi_proxy = root / "pi" / "models.json"
            opencode_proxy = root / "opencode" / "opencode.json"

            config_agents.render(
                root,
                agent_proxy=("http://proxy:4000/v1", ["model"], "old-key", "pi"),
                session_id=session_id,
            )
            self.assertTrue(pi_proxy.exists())

            config_agents.render(
                root,
                agent_proxy=(
                    "http://proxy:4000/v1",
                    ["model"],
                    "new-key",
                    "opencode",
                ),
            )
            self.assertFalse(pi_proxy.exists())
            self.assertTrue(opencode_proxy.exists())

            files = config_agents.render(root, session_id=session_id)
            self.assertFalse(pi_proxy.exists())
            self.assertFalse(opencode_proxy.exists())
            for path in files.values():
                self.assertNotIn("x-project-sandbox-session-id", path.read_text())
            config_agents.render(root, pi_ollama=True, session_id=session_id)
            self.assertNotIn("x-project-sandbox-session-id", pi_proxy.read_text())

    def test_proxy_key_is_staged_only_after_image_build(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            context = project / ".project-sandbox"
            secret_file = context / "pi" / "models.json"

            def build_image(**_kwargs) -> int:
                self.assertFalse(secret_file.exists())
                return 0

            def run(_command, **_kwargs) -> int:
                self.assertFalse(secret_file.exists())
                private_secret = (
                    mounted_source(_command, "/project-sandbox-config/pi")
                    / "models.json"
                )
                self.assertIn("gateway-key", private_secret.read_text(encoding="utf-8"))
                self.assertIn("PROJECT_SANDBOX_MODEL=agent-proxy/model", _command)
                return 0

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.DOCKER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "build_image", side_effect=build_image),
                patch.object(cli.container_cli, "run", side_effect=run),
                patch.object(
                    cli.local_service_network,
                    "prepare_services",
                    return_value=[
                        cli.local_service_network.ForwardingPlan(
                            "docker-desktop-host-alias"
                        )
                    ],
                ),
                patch.object(
                    cli.agent_proxy,
                    "resolve_key",
                    return_value=("gateway-key", "environment"),
                ),
                patch.object(
                    cli.agent_proxy, "discover_models", return_value=["model"]
                ),
            ):
                self.assertEqual(
                    cli.main(
                        [
                            "--agent",
                            "pi",
                            "--agent-proxy",
                            "http://127.0.0.1:4000/v1",
                            "--model",
                            "model",
                            str(project),
                            "python:3.12-slim",
                        ]
                    ),
                    0,
                )
            self.assertFalse(secret_file.exists())

    def test_bash_proxy_environment_is_available_interactively_and_headless(
        self,
    ) -> None:
        for headless in (False, True):
            with self.subTest(headless=headless), TemporaryDirectory() as tmp:
                project = Path(tmp) / "project"
                project.mkdir()
                captured: dict[str, object] = {}
                output = io.StringIO()

                def run(command, _captured=captured, _project=project, **kwargs) -> int:
                    kwargs["on_started"]()
                    _captured["command"] = command
                    _captured["env"] = kwargs.get("env")
                    session_id = kwargs["env"]["AGENTGATEWAY_SESSION_ID"]
                    headers = {"x-project-sandbox-session-id": session_id}
                    pi_models = json.loads(
                        (
                            mounted_source(command, "/project-sandbox-config/pi")
                            / "models.json"
                        ).read_text()
                    )
                    pi_settings = json.loads(
                        (
                            mounted_source(command, "/project-sandbox-config/pi")
                            / "settings.json"
                        ).read_text()
                    )
                    opencode = json.loads(
                        (
                            mounted_source(command, "/project-sandbox-config/opencode")
                            / "opencode.json"
                        ).read_text()
                    )
                    self.assertEqual(
                        pi_models["providers"]["agent-proxy"]["apiKey"],
                        "gateway-key",
                    )
                    self.assertEqual(
                        pi_models["providers"]["agent-proxy"]["headers"], headers
                    )
                    self.assertEqual(pi_settings["defaultModel"], "model")
                    self.assertEqual(
                        opencode["provider"]["agent-proxy"]["options"]["apiKey"],
                        "gateway-key",
                    )
                    self.assertEqual(
                        opencode["provider"]["agent-proxy"]["options"]["headers"],
                        headers,
                    )
                    self.assertEqual(
                        opencode["provider"]["agent-proxy"]["models"]["model"][
                            "provider"
                        ],
                        {"npm": "@ai-sdk/openai"},
                    )
                    self.assertEqual(opencode["model"], "agent-proxy/model")
                    return 0

                args = [
                    "--agent",
                    "bash",
                    "--agent-proxy",
                    "http://127.0.0.1:4000/v1",
                    "--model",
                    "model",
                    "--no-build",
                    "--verbose",
                ]
                if headless:
                    args += ["--prompt-text", "true"]
                args += [str(project), "python:3.12-slim"]

                with (
                    patch.dict(os.environ, {"XDG_STATE_HOME": tmp}),
                    contextlib.redirect_stdout(output),
                    patch.object(
                        cli,
                        "read_identity",
                        return_value=GitIdentity("Ada", "ada@example.com"),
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
                    patch.object(cli.container_cli, "run", side_effect=run),
                    patch.object(cli.session, "run", side_effect=run),
                    patch.object(
                        cli.local_service_network,
                        "prepare_services",
                        return_value=[
                            cli.local_service_network.ForwardingPlan(
                                "docker-desktop-host-alias"
                            )
                        ],
                    ),
                    patch.object(
                        cli.agent_proxy,
                        "resolve_key",
                        return_value=("gateway-key", "environment"),
                    ),
                    patch.object(
                        cli.agent_proxy, "discover_models", return_value=["model"]
                    ),
                ):
                    self.assertEqual(cli.main(args), 0)
                    [record] = cli.observability.list_records()
                    session_id = record["session_id"]

                name = cli.observability.container_name(session_id)
                self.assertEqual(record["container_name"], name)
                self.assertIs(record["agent_proxy_session_header"], True)
                self.assertEqual(record["status"], "completed")
                self.assertIn(f"Session: {session_id}\n", output.getvalue())
                self.assertIn(f"uv run agw sessions {session_id}", output.getvalue())

                self.assertEqual(
                    captured["env"],
                    {
                        "OPENAI_BASE_URL": ("http://host.docker.internal:4000/v1"),
                        "OPENAI_API_KEY": "gateway-key",
                        "OPENAI_MODEL": "model",
                        "AGENTGATEWAY_SESSION_ID": session_id,
                    },
                )
                command = cast(list[str], captured["command"])
                self.assertIsInstance(command, list)
                self.assertNotIn("gateway-key", command)
                self.assertEqual(command[command.index("--name") + 1], name)
                for variable in (
                    "OPENAI_BASE_URL",
                    "OPENAI_API_KEY",
                    "OPENAI_MODEL",
                    "AGENTGATEWAY_SESSION_ID",
                ):
                    self.assertIn(variable, command)
                self.assertIn("target=/project-sandbox-config/pi", " ".join(command))
                self.assertIn(
                    "target=/project-sandbox-config/opencode", " ".join(command)
                )
                self.assertFalse(
                    (project / ".project-sandbox" / "pi" / "models.json").exists()
                )
                self.assertFalse(
                    (
                        project / ".project-sandbox" / "opencode" / "opencode.json"
                    ).exists()
                )

    def test_bash_proxy_renderer_preconfigures_pi_and_opencode(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_agents.render(
                root,
                agent_proxy=(
                    "http://proxy:4000/v1",
                    ["other", "selected"],
                    "gateway-key",
                    "bash",
                ),
                agent_proxy_model="selected",
            )

            pi_models = json.loads((root / "pi" / "models.json").read_text())
            pi_settings = json.loads((root / "pi" / "settings.json").read_text())
            opencode = json.loads((root / "opencode" / "opencode.json").read_text())
            self.assertEqual(
                pi_models["providers"]["agent-proxy"]["apiKey"], "gateway-key"
            )
            self.assertEqual(pi_settings["defaultProvider"], "agent-proxy")
            self.assertEqual(pi_settings["defaultModel"], "selected")
            self.assertEqual(
                opencode["provider"]["agent-proxy"]["options"]["apiKey"],
                "gateway-key",
            )
            self.assertEqual(
                opencode["provider"]["agent-proxy"]["models"]["selected"]["provider"],
                {"npm": "@ai-sdk/openai"},
            )
            self.assertEqual(opencode["model"], "agent-proxy/selected")

    def test_bash_proxy_dry_run_previews_only_redacted_environment_names(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            output = io.StringIO()
            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(cli.agent_proxy, "resolve_key") as resolve_key,
                patch.object(cli.agent_proxy, "discover_models") as discover_models,
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(
                    cli.main(
                        [
                            "--dry-run",
                            "--no-build",
                            "--runtime",
                            "docker",
                            "--agent",
                            "bash",
                            "--agent-proxy",
                            "http://127.0.0.1:4000/v1",
                            "--agent-proxy-key",
                            "raw-secret",
                            "--model",
                            "model",
                            str(project),
                            "python:3.12-slim",
                        ]
                    ),
                    0,
                )
            text = output.getvalue()
            self.assertIn("OPENAI_BASE_URL, OPENAI_API_KEY, OPENAI_MODEL", text)
            self.assertIn("AGENTGATEWAY_SESSION_ID", text)
            self.assertNotIn("raw-secret", text)
            resolve_key.assert_not_called()
            discover_models.assert_not_called()

    def test_bash_proxy_apple_env_file_is_private_and_removed(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            env_file = None

            def run(command, **_kwargs) -> int:
                nonlocal env_file
                self.assertIn("--env-file", command)
                env_file = Path(command[command.index("--env-file") + 1])
                self.assertFalse(env_file.is_relative_to(project))
                self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
                self.assertIn("OPENAI_API_KEY=gateway-key", env_file.read_text())
                self.assertRegex(env_file.read_text(), r"AGENTGATEWAY_SESSION_ID=\S+")
                self.assertNotIn("gateway-key", command)
                return 0

            with (
                patch.object(
                    cli,
                    "read_identity",
                    return_value=GitIdentity("Ada", "ada@example.com"),
                ),
                patch.object(
                    cli.container_cli,
                    "select_runtime",
                    return_value=cli.container_cli.APPLE_CONTAINER,
                ),
                patch.object(
                    cli.container_cli, "ensure_system_started", return_value=0
                ),
                patch.object(cli.container_cli, "image_exists", return_value=True),
                patch.object(cli.container_cli, "run", side_effect=run),
                patch.object(
                    cli.local_service_network,
                    "prepare_services",
                    return_value=[
                        cli.local_service_network.ForwardingPlan(
                            "apple-configured-host-alias", label="Agent proxy"
                        )
                    ],
                ),
                patch.object(
                    cli.agent_proxy,
                    "resolve_key",
                    return_value=("gateway-key", "environment"),
                ),
                patch.object(
                    cli.agent_proxy, "discover_models", return_value=["model"]
                ),
            ):
                self.assertEqual(
                    cli.main(
                        [
                            "--agent",
                            "bash",
                            "--agent-proxy",
                            "http://127.0.0.1:4000/v1",
                            "--model",
                            "model",
                            "--no-build",
                            str(project),
                            "python:3.12-slim",
                        ]
                    ),
                    0,
                )
            assert env_file is not None
            self.assertFalse(env_file.exists())

    def test_checker_runs_both_agents_and_requires_both_to_pass(self) -> None:
        checker = _load_checker()
        # The real checkout's .project-sandbox is read-only in a sandbox.
        root = Path(self.enterContext(TemporaryDirectory()))
        checker.__file__ = str(root / "scripts/check-agent-proxy.py")
        with (
            patch.object(
                checker.agent_proxy,
                "resolve_key",
                return_value=("secret", "environment"),
            ),
            patch.object(
                checker.agent_proxy, "discover_models", return_value=["gpt-6-luna"]
            ),
            patch.object(checker, "run_agent", side_effect=[True, True]) as run,
        ):
            self.assertEqual(checker.main([]), 0)
            self.assertEqual(
                [call.args[2] for call in run.call_args_list], ["pi", "opencode"]
            )
        with (
            patch.object(
                checker.agent_proxy,
                "resolve_key",
                return_value=("secret", "environment"),
            ),
            patch.object(
                checker.agent_proxy, "discover_models", return_value=["gpt-6-luna"]
            ),
            patch.object(checker, "run_agent", side_effect=[True, False]),
        ):
            self.assertEqual(checker.main([]), 1)

    def test_checker_requires_a_gateway_usage_row_for_the_sandbox_session(self) -> None:
        checker = _load_checker()
        session_id = "20261128T160000-123456abcdef"
        no_rows = f"No request-log rows for session {session_id}.\n"
        for gateway_output, expected in (
            (f"Session {session_id}\n", True),
            (no_rows, False),
        ):
            with self.subTest(expected=expected), TemporaryDirectory() as tmp:
                root = Path(tmp)
                args = checker.parser().parse_args(["--agentgateway-dir", tmp])

                def run(command, _root=root, _gateway_output=gateway_output, **kwargs):
                    if command[0] == "uv":
                        self.assertEqual(
                            command, ["uv", "run", "agw", "sessions", session_id]
                        )
                        self.assertEqual(kwargs["cwd"], _root)
                        return subprocess.CompletedProcess(
                            command, 0, _gateway_output, ""
                        )
                    summary = Path(command[command.index("--json-summary") + 1])
                    summary.write_text(json.dumps({"session_id": session_id}))
                    return subprocess.CompletedProcess(command, 0, "", "")

                with (
                    patch.object(checker.subprocess, "run", side_effect=run) as mocked,
                    patch.object(checker, "check_reply", return_value=[]),
                    patch.object(checker.time, "monotonic", side_effect=[0, 31]),
                ):
                    self.assertEqual(
                        checker.run_agent(
                            root,
                            root,
                            "pi",
                            "model",
                            "MARKER",
                            args,
                            {args.key_env: "secret"},
                        ),
                        expected,
                    )
                self.assertEqual(mocked.call_count, 2)

    def _run_checker_agent(
        self, agent: str, marker: str, events: list[dict], argv=(), returncode=0
    ):
        """Run checker.run_agent with a fake session that writes ``events``."""
        checker = _load_checker()
        args = checker.parser().parse_args(list(argv))
        env = {args.key_env: "secret"}
        stderr = io.StringIO()

        def run(command, **kwargs):
            log = Path(command[command.index("--log") + 1])
            log.write_text(
                "[i] firewall ready\n"
                + "".join(json.dumps(event) + "\n" for event in events),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(
                command,
                returncode,
                "".join(f"line {i}\n" for i in range(50)),
                "boom: key secret rejected\n" if returncode else "",
            )

        with (
            TemporaryDirectory() as tmp,
            patch.object(checker.subprocess, "run", side_effect=run) as mocked,
            contextlib.redirect_stderr(stderr),
        ):
            ok = checker.run_agent(
                Path(tmp), Path(tmp), agent, "model", marker, args, env
            )
        return ok, mocked.call_args.args[0], stderr.getvalue()

    @staticmethod
    def _pi_events(prompt: str, reply: str, stop: str = "stop") -> list[dict]:
        # Pi echoes the user prompt, which contains the marker.
        return [
            {"type": "message_end", "message": {"role": "user", "content": prompt}},
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": reply}],
                    "stopReason": stop,
                    "rawStopReason": "end_turn",
                },
            },
        ]

    @staticmethod
    def _opencode_events(reply: str, reason: str = "stop") -> list[dict]:
        return [
            {"type": "step_start", "part": {"messageID": "msg_a"}},
            # Text from another message (e.g. an echoed prompt) is not the reply.
            {
                "type": "text",
                "part": {"id": "p0", "messageID": "msg_u", "text": "MARKER"},
            },
            {
                "type": "text",
                "part": {"id": "p1", "messageID": "msg_a", "text": reply},
            },
            {
                "type": "step_finish",
                "part": {"messageID": "msg_a", "reason": reason},
            },
        ]

    def test_checker_propagates_custom_key_environment_name(self) -> None:
        ok, command, _stderr = self._run_checker_agent(
            "pi",
            "CUSTOM_MARKER",
            self._pi_events("say CUSTOM_MARKER", "CUSTOM_MARKER"),
            argv=["--key-env", "CUSTOM_GATEWAY_KEY"],
        )
        self.assertTrue(ok)
        self.assertEqual(
            command[command.index("--agent-proxy-key-env") + 1],
            "CUSTOM_GATEWAY_KEY",
        )

    def test_checker_passes_runtime_to_sandbox(self) -> None:
        _ok, command, _stderr = self._run_checker_agent(
            "pi", "MARKER", [], argv=["--runtime", "docker"]
        )
        self.assertEqual(command[command.index("--runtime") + 1], "docker")

    def test_checker_pi_empty_reply_fails_despite_prompt_echo(self) -> None:
        # Regression: the marker in Pi's echoed prompt used to satisfy the check.
        ok, _command, stderr = self._run_checker_agent(
            "pi", "MARKER", self._pi_events("Reply with exactly MARKER", "")
        )
        self.assertFalse(ok)
        self.assertIn("FAIL pi: reply text lacks MARKER: '<empty>'", stderr)

    def test_checker_pi_requires_normal_stop(self) -> None:
        ok, _command, stderr = self._run_checker_agent(
            "pi", "MARKER", self._pi_events("x", "MARKER", stop="length")
        )
        self.assertFalse(ok)
        self.assertIn("stop reason='length' end_turn", stderr)

    def test_checker_opencode_reads_final_assistant_message(self) -> None:
        ok, _command, _stderr = self._run_checker_agent(
            "opencode", "MARKER", self._opencode_events("MARKER")
        )
        self.assertTrue(ok)

        ok, _command, stderr = self._run_checker_agent(
            "opencode", "MARKER", self._opencode_events("")
        )
        self.assertFalse(ok)
        self.assertIn("FAIL opencode: reply text lacks MARKER", stderr)

    def test_checker_opencode_error_event_fails(self) -> None:
        events = [
            {
                "type": "error",
                "error": {"name": "APIError", "data": {"message": "bad gateway"}},
            }
        ]
        ok, _command, stderr = self._run_checker_agent("opencode", "MARKER", events)
        self.assertFalse(ok)
        self.assertIn("stop reason=None bad gateway", stderr)

    def test_checker_missing_log_fails(self) -> None:
        ok, _command, stderr = self._run_checker_agent("opencode", "MARKER", [])
        self.assertFalse(ok)
        self.assertIn("no final assistant reply in the session log", stderr)

    def test_checker_failure_shows_redacted_output_tail(self) -> None:
        ok, _command, text = self._run_checker_agent(
            "pi", "MARKER", [], argv=["--output-tail", "3"], returncode=1
        )

        self.assertFalse(ok)
        self.assertIn("FAIL pi: exit=1; no final assistant reply", text)
        self.assertIn("  pi| line 48", text)
        self.assertIn(f"  pi| boom: key {agent_proxy.REDACTED} rejected", text)
        self.assertNotIn("line 47", text)
        self.assertNotIn("secret", text)


if __name__ == "__main__":
    unittest.main()
