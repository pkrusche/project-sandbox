"""Regression: unit tests must not pin the host's real Docker endpoint."""

import os
import socket
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from project_sandbox import container_cli, session_stop


class HostRuntimeEndpointTests(TestCase):
    def test_launch_endpoint_ignores_reachable_host_socket(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "docker.sock"
            server = socket.socket(socket.AF_UNIX)
            self.addCleanup(server.close)
            server.bind(str(path))
            with patch.dict(
                os.environ, {"DOCKER_HOST": f"unix://{path}", "DOCKER_CONTEXT": ""}
            ):
                self.assertIsNone(session_stop.launch_endpoint(container_cli.DOCKER))
