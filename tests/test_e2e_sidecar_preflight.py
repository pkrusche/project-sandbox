"""Runtime-free tests for scripts/e2e-sidecar-preflight.py."""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from project_sandbox import egress_sidecar


def _load():
    path = Path(__file__).parents[1] / "scripts" / "e2e-sidecar-preflight.py"
    spec = importlib.util.spec_from_file_location("e2e_sidecar_preflight", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


preflight = _load()


def _docker_record(running: bool, port: str | None) -> str:
    labels = {} if port is None else {egress_sidecar.PORT_LABEL: port}
    return json.dumps([{"State": {"Running": running}, "Config": {"Labels": labels}}])


def _apple_record(running: bool, port: str) -> str:
    return json.dumps(
        [
            {
                "status": {"state": "running" if running else "stopped"},
                "configuration": {"labels": {egress_sidecar.PORT_LABEL: port}},
            }
        ]
    )


class PortHoldersTests(unittest.TestCase):
    def holders(
        self, answers: dict[str, str], on_path=("container", "docker", "podman")
    ):
        calls = []

        def runner(argv):
            calls.append(list(argv))
            text = answers.get(argv[0], "")
            return subprocess.CompletedProcess(list(argv), 0 if text else 1, text, "")

        found = preflight.port_holders(
            runner, which=lambda binary: binary if binary in on_path else None
        )
        return found, calls

    def test_finds_a_running_sidecar_of_any_runtime(self):
        found, _ = self.holders(
            {
                "container": _apple_record(False, "3129"),
                "docker": "",
                "podman": _docker_record(True, "3129"),
            }
        )
        self.assertEqual(found, ["podman"])

    def test_ignores_other_ports_and_unpublished_sidecars(self):
        found, _ = self.holders(
            {
                "docker": _docker_record(True, "4000"),
                "podman": _docker_record(True, None),
            }
        )
        self.assertEqual(found, [])

    def test_skips_runtimes_not_on_path(self):
        found, calls = self.holders(
            {"container": _apple_record(True, "3129")}, on_path=("docker",)
        )
        self.assertEqual(found, [])
        self.assertEqual([argv[0] for argv in calls], ["docker"])

    def test_a_hung_or_missing_binary_is_not_a_holder(self):
        with mock.patch.object(
            preflight.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["docker"], 30),
        ):
            result = preflight.default_runner(["docker", "inspect"])
        self.assertEqual(result.returncode, 1)
        self.assertIsNone(
            egress_sidecar.inspect(preflight.RUNTIMES[1], lambda a: result)
        )


class CheckTests(unittest.TestCase):
    def test_another_runtimes_sidecar_blocks_the_run(self):
        # Regression: a podman sidecar left by a stopped run held 3129, and the
        # apple-container egress-sidecar, copilot-egress and security suites failed.
        errors = preflight.check(
            ["apple-container", "docker", "podman"], ["podman"], port_free=False
        )
        text = "\n".join(errors)
        self.assertIn("the podman egress sidecar holds 127.0.0.1:3129", text)
        self.assertIn("of apple-container, docker cannot publish", text)
        self.assertIn("uv run project-sandbox-egress down --runtime podman", text)

    def test_unselected_runtimes_sidecar_blocks_the_run(self):
        errors = preflight.check(["docker"], ["apple-container"], port_free=False)
        self.assertIn("--runtime apple-container", "\n".join(errors))

    def test_the_only_selected_runtimes_own_sidecar_is_replaced_by_its_run(self):
        self.assertEqual(preflight.check(["podman"], ["podman"], port_free=False), [])

    def test_a_foreign_listener_blocks_the_run(self):
        errors = preflight.check(["docker"], [], port_free=False)
        self.assertIn("something other than an egress sidecar", errors[0])

    def test_a_free_port_passes(self):
        self.assertEqual(preflight.check(["docker", "podman"], [], port_free=True), [])


class MainTests(unittest.TestCase):
    def run_main(self, holders, port_free):
        with (
            mock.patch.object(preflight, "port_holders", return_value=holders),
            mock.patch.object(egress_sidecar, "port_free", return_value=port_free),
            mock.patch("sys.stdout") as out,
            mock.patch("sys.stderr") as err,
        ):
            code = preflight.main(["--runtime", "docker", "--runtime", "podman"])
        written = lambda stream: "".join(c.args[0] for c in stream.write.call_args_list)
        return code, written(out), written(err)

    def test_conflict_exits_nonzero_with_the_remedy(self):
        code, _, err = self.run_main(["podman"], False)
        self.assertEqual(code, 1)
        self.assertIn("FAIL  egress sidecar port", err)
        self.assertIn("down --runtime podman", err)

    def test_free_port_exits_zero(self):
        code, out, _ = self.run_main([], True)
        self.assertEqual(code, 0)
        self.assertIn("OK    egress sidecar port 127.0.0.1:3129 is usable", out)


if __name__ == "__main__":
    unittest.main()
