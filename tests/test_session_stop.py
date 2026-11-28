"""Verify native stop against a local Docker API stand-in."""

import contextlib
import io
import json
import os
import socketserver
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from project_sandbox import container_cli, observability, session_stop

_CONTAINER = "a" * 64
_EXEC = "b" * 64
_UNRELATED = "c" * 64
_SESSION = "a-session"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        engine = self.server
        assert isinstance(engine, _Engine)
        if self.path.startswith("/containers/json?"):
            engine.reply_count += 1
            items = []
            if engine.present:
                items = [
                    {
                        "Id": _CONTAINER,
                        "Labels": {session_stop.LABEL: engine.label},
                        "State": "running",
                    }
                ]
            self._send(200, items)
        elif self.path == f"/exec/{_EXEC}/json":
            self._send(
                200,
                {
                    "ContainerID": engine.exec_target,
                    "Running": False,
                    "ExitCode": 0 if engine.signals else None,
                },
            )
        else:
            self._send(404)

    def do_POST(self) -> None:
        engine = self.server
        assert isinstance(engine, _Engine)
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        if self.path == f"/containers/{_CONTAINER}/exec":
            engine.preparations.append(body)
            self._send(201, {"Id": _EXEC})
        elif self.path == f"/exec/{_EXEC}/start":
            engine.signals.append(body)
            if engine.on_signal is not None:
                engine.on_signal()
            if engine.exits_on_request:
                engine.present = False
            self._send(200)
        else:
            self._send(404)

    def _send(self, status: int, document=None) -> None:
        data = json.dumps(document).encode() if document is not None else b""
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *_args) -> None:
        pass


class _Engine(socketserver.UnixStreamServer):
    def __init__(self, path: Path):
        self.present = True
        self.exits_on_request = True
        self.label = _SESSION
        self.exec_target = _CONTAINER
        self.preparations: list[dict] = []
        self.signals: list[dict] = []
        self.reply_count = 0
        self.on_signal: Callable[[], None] | None = None
        super().__init__(str(path), _Handler)


class NativeStopTests(TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        state = patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.socket = root / "docker.sock"
        self.engine = _Engine(self.socket)
        self.addCleanup(self.engine.server_close)
        thread = threading.Thread(
            target=self.engine.serve_forever, kwargs={"poll_interval": 0.02}
        )
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.engine.shutdown)
        with patch.dict(
            os.environ, {"DOCKER_HOST": f"unix://{self.socket}", "DOCKER_CONTEXT": ""}
        ):
            self.endpoint = session_stop.launch_endpoint(container_cli.DOCKER)
        self.assertIsNotNone(self.endpoint)

    def _write(self, *, orphan: bool = False) -> observability.SessionRecord:
        record = observability.SessionRecord(
            session_id=_SESSION,
            project=Path("/project"),
            agent="bash",
            caller="ignored-by-stop",
            bookmark="work",
            artifacts={},
        )
        record.update(
            phase="executing",
            runtime="docker",
            runtime_endpoint=self.endpoint,
            runtime_launch_attempted=True,
        )
        control = dict(record.data)
        if orphan:
            control["process_identity"] = {"boot_id": None, "start_token": "different"}
        session_stop.publish(control)
        return record

    def _stop(self) -> int:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            patch.object(session_stop, "_WAIT_SECONDS", 0.5),
        ):
            return session_stop.stop(_SESSION)

    def test_orphan_stop_is_confirmed_and_concurrent_requests_signal_once(self) -> None:
        record = self._write(orphan=True)
        assert record.path is not None
        before = record.path.read_bytes()
        with (
            contextlib.redirect_stdout(io.StringIO()),
            ThreadPoolExecutor(max_workers=3) as pool,
        ):
            results = list(pool.map(session_stop.stop, [_SESSION] * 3))
        self.assertEqual(results, [0, 0, 0])
        self.assertEqual(
            self.engine.preparations, [{"Cmd": ["/bin/sh", "-c", "kill -TERM 1"]}]
        )
        self.assertEqual(self.engine.signals, [{"Detach": True}])
        self.assertEqual(self._stop(), 0)
        self.assertEqual(record.path.read_bytes(), before)

    def test_unrelated_label_or_target_does_not_receive_signal(self) -> None:
        self._write()
        self.engine.label = "another-session"
        self.assertEqual(self._stop(), 1)
        self.assertEqual(self.engine.preparations, [])
        self.engine.label = _SESSION
        self.engine.exec_target = _UNRELATED
        self.assertEqual(self._stop(), 1)
        self.assertEqual(len(self.engine.preparations), 1)
        self.assertEqual(self.engine.signals, [])

    def test_pending_request_never_escalates_and_runtime_loss_is_unresolved(
        self,
    ) -> None:
        self._write()
        self.engine.exits_on_request = False
        self.assertEqual(self._stop(), 3)
        self.assertEqual(self._stop(), 3)
        self.assertEqual(len(self.engine.signals), 1)
        self.socket.rename(self.socket.with_suffix(".disconnected"))
        self.assertEqual(self._stop(), 1)

    def test_pid_reuse_without_verified_runtime_does_not_request_stop(self) -> None:
        record = self._write(orphan=True)
        session_stop.publish(
            {
                **record.data,
                "runtime_endpoint": None,
                "phase": "preparing",
                "runtime_launch_attempted": False,
                "process_identity": {"boot_id": None, "start_token": "different"},
            }
        )
        self.assertEqual(self._stop(), 1)
        self.assertFalse(session_stop.requested(_SESSION))
        self.assertEqual(self.engine.reply_count, 0)

    def test_public_registry_cannot_supply_a_stop_target(self) -> None:
        record = self._write()
        control = session_stop._control_root() / f"{_SESSION}.json"
        control.unlink()
        record.update(phase="finished", runtime_launch_attempted=False)
        self.assertEqual(self._stop(), 1)
        self.assertEqual(self.engine.reply_count, 0)
