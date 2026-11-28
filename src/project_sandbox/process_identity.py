"""Best-effort identity checks for host launcher processes."""

import ctypes
import functools
import os
import subprocess
import sys
from pathlib import Path


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeError):
        return None


@functools.cache
def _mac_boot_id() -> str | None:
    try:
        result = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() or None if result.returncode == 0 else None


class _BsdInfo(ctypes.Structure):
    # XNU's proc_bsdinfo. Only the process status and start timeval are used.
    _fields_ = [
        ("flags", ctypes.c_uint32),
        ("status", ctypes.c_uint32),
        ("process_fields", ctypes.c_uint32 * 9),
        ("names", ctypes.c_char * 48),
        ("terminal_fields", ctypes.c_uint32 * 6),
        ("start_seconds", ctypes.c_uint64),
        ("start_microseconds", ctypes.c_uint64),
    ]


def _mac_process(pid: int) -> tuple[str | None, bool]:
    try:
        proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    except OSError:
        return None, False
    proc_pidinfo.argtypes = (
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    )
    proc_pidinfo.restype = ctypes.c_int
    info = _BsdInfo()
    size = ctypes.sizeof(info)
    if proc_pidinfo(pid, 3, 0, ctypes.byref(info), size) != size:
        return None, False
    return f"{info.start_seconds}.{info.start_microseconds:06d}", info.status == 5


def probe(pid: int) -> tuple[dict[str, str | None], bool]:
    """Return available tokens and whether the process is absent or a zombie."""
    boot = start = None
    if sys.platform.startswith("linux"):
        boot = _read("/proc/sys/kernel/random/boot_id")
        info = _read(f"/proc/{pid}/stat")
        if info:
            # The executable name is parenthesized and can contain spaces and )s.
            fields = info.rsplit(")", 1)[-1].split()
            if len(fields) > 19:
                start = fields[19]
                if fields[0] in {"Z", "X"}:
                    return {"boot_id": boot, "start_token": start}, True
    elif sys.platform == "darwin":
        boot = _mac_boot_id()
        start, gone = _mac_process(pid)
        if gone:
            return {"boot_id": boot, "start_token": start}, True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return {"boot_id": boot, "start_token": start}, True
    except (OSError, OverflowError, ValueError):
        pass
    return {"boot_id": boot, "start_token": start}, False


def state(pid: object, recorded: object) -> str:
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return "unknown"
    observed, gone = probe(pid)
    if gone:
        return "gone"
    if not isinstance(recorded, dict):
        return "unknown"
    for key, actual in observed.items():
        expected = recorded.get(key)
        if actual and isinstance(expected, str) and expected and expected != actual:
            return "gone"
    if not observed["start_token"] or observed["start_token"] != recorded.get(
        "start_token"
    ):
        return "unknown"
    if recorded.get("boot_id") and not observed["boot_id"]:
        return "unknown"
    return "verified"
