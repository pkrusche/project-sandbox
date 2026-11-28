import datetime as dt
import os
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from project_sandbox import generated_files, transcript

REDACTED = "[REDACTED]"


def merged_env(env: dict[str, str] | None) -> dict[str, str] | None:
    """Return a subprocess env with ``env`` layered on top of the current
    process environment, or None (inherit as-is) when there is nothing to add.

    Lets a caller hand a child process a secret value without it ever
    appearing in argv (where it would be visible via `ps`/process listings):
    pass a bare name in argv and supply the value here, in the child's
    environment.
    """
    if not env:
        return None
    return {**os.environ, **env}


def default_log_path(
    project: Path, branch: str | None, agent: str, *, create: bool = True
) -> Path:
    now = dt.datetime.now().astimezone()
    # Include microseconds so two same-agent sessions started within the same
    # second do not resolve to the same log file (which run() opens with "w").
    ts = now.strftime("%Y%m%d-%H%M%S-%f")
    stem = f"{agent}-{branch.replace('/', '-') if branch else 'main'}-{ts}"
    log_dir = project / ".project-sandbox" / "sessions"
    if create:
        generated_files.ensure_dir(log_dir)
    return log_dir / f"{stem}.log"


def run(
    argv: list[str],
    *,
    log_path: Path,
    timeout: int | None = None,
    container_stop_argv: list[str] | None = None,
    dry_run: bool = False,
    verbose: bool = False,
    markdown_agent: str | None = None,
    env: dict[str, str] | None = None,
    redact: Sequence[str] = (),
    on_started: Callable[[], None] | None = None,
    on_stopping: Callable[[str], None] | None = None,
    on_poll: Callable[[], bool] | None = None,
    on_cleanup_error: Callable[[str], None] | None = None,
) -> int:
    """Run a headless session, teeing its output into ``log_path``.

    Every value in ``redact`` (e.g. a resolved Copilot token) is replaced by
    ``[REDACTED]`` before a line reaches the log file or the console.
    """
    if dry_run:
        redirect = "2>&1 | tee" if verbose else ">"
        print(shlex.join(argv), redirect, shlex.quote(str(log_path)))
        if timeout:
            print(f"# timeout: {timeout}s")
        return 0

    with generated_files.open_log(log_path) as handle:
        # start_new_session puts the child in its own process group so a timeout
        # can signal the whole group (the `container` CLI and anything it spawns),
        # not just the immediate child.
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
            # Merge in any extra values (e.g. injected API keys) rather than
            # baking them into argv; see merged_env.
            env=merged_env(env),
        )
        assert proc.stdout is not None
        output_thread = threading.Thread(
            target=_tee_output,
            args=(proc.stdout, handle, verbose, markdown_agent, tuple(redact)),
            daemon=True,
        )
        output_thread.start()
        try:
            if on_started is not None:
                on_started()
            return wait(proc, timeout=timeout, on_poll=on_poll)
        except subprocess.TimeoutExpired:
            if on_stopping is not None:
                on_stopping("timeout")
            _terminate_process_group(
                proc,
                container_stop_argv=container_stop_argv,
                on_cleanup_error=on_cleanup_error,
            )
            return 124
        except BaseException as exc:
            if on_stopping is not None and isinstance(
                exc, (SystemExit, KeyboardInterrupt)
            ):
                on_stopping("interrupted")
            # A KeyboardInterrupt (or any other parent-side exception) must not
            # leave the named headless container running. Tear down the process
            # group before re-raising.
            if proc.poll() is None:
                _terminate_process_group(
                    proc,
                    container_stop_argv=container_stop_argv,
                    on_cleanup_error=on_cleanup_error,
                )
            raise
        finally:
            output_thread.join(timeout=5)
            proc.stdout.close()


def wait(
    proc: subprocess.Popen,
    *,
    timeout: float | None = None,
    on_poll: Callable[[], bool] | None = None,
) -> int:
    if on_poll is None:
        return proc.wait(timeout=timeout)
    deadline = time.monotonic() + timeout if timeout is not None else None
    while True:
        if on_poll():
            # Let a native stop finish gracefully without timeout escalation.
            deadline = None
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            return proc.wait(timeout=0)
        try:
            return proc.wait(
                timeout=0.25 if remaining is None else min(0.25, remaining)
            )
        except subprocess.TimeoutExpired:
            continue


def _terminate_process_group(
    proc: "subprocess.Popen",
    *,
    container_stop_argv: list[str] | None = None,
    on_cleanup_error: Callable[[str], None] | None = None,
) -> None:
    """Terminate proc's process group (SIGTERM, then SIGKILL), falling back to
    signaling just the child if the group lookup or kill fails.

    When container_stop_argv is given, it is run first to ask the container
    runtime to stop the named container directly. This is the reliable path:
    the runtime sends SIGTERM to the container's PID 1 and, after a short
    grace period, force-kills it — causing the 'container run' / 'docker run'
    CLI to exit on its own, so the subsequent SIGTERM to the process group
    is usually a no-op and the 30 s SIGKILL grace is never reached.
    """
    if container_stop_argv:
        stop_container(container_stop_argv, on_cleanup_error=on_cleanup_error)

    try:
        pgid: int | None = os.getpgid(proc.pid)
    except (ProcessLookupError, OSError):
        pgid = None

    _signal_group_or_child(proc, pgid, signal.SIGTERM)
    try:
        proc.wait(timeout=30)
        return
    except subprocess.TimeoutExpired:
        pass
    _signal_group_or_child(proc, pgid, signal.SIGKILL)
    proc.wait()


def stop_container(
    argv: list[str],
    *,
    on_cleanup_error: Callable[[str], None] | None = None,
) -> None:
    try:
        result = subprocess.run(argv, timeout=15, check=False, capture_output=True)
        if result.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    if on_cleanup_error is not None:
        on_cleanup_error("stop runtime container")


def _signal_group_or_child(
    proc: "subprocess.Popen", pgid: int | None, sig: int
) -> None:
    if pgid is not None:
        try:
            os.killpg(pgid, sig)
            return
        except (ProcessLookupError, OSError):
            pass
    try:
        proc.send_signal(sig)
    except (ProcessLookupError, OSError):
        pass


def redact_text(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def _tee_output(
    stream,
    handle,
    verbose: bool = True,
    markdown_agent: str | None = None,
    redact: Sequence[str] = (),
) -> None:
    formatter = transcript.LiveMarkdown(markdown_agent) if markdown_agent else None
    for line in stream:
        line = redact_text(line, redact)
        handle.write(line)
        handle.flush()
        if formatter is not None:
            rendered = formatter.feed(line, preserve_plain=verbose)
            if rendered:
                print(rendered, end="", flush=True)
        elif verbose:
            print(line, end="", flush=True)


def count_lines(path: Path) -> int:
    """Count lines in a file without loading it all into memory.

    A trailing unterminated line (no final newline) is still counted, matching
    the behavior of iterating over the file's lines.
    """
    try:
        with path.open("rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0
