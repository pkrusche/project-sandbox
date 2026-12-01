#!/usr/bin/env python3
"""Exercise host-executed config protection against a live container runtime.

Four parts, each in a throwaway repository under ``.project-sandbox/e2e``:

1. ``uchg`` probe (macOS only): raw runtime containers try to change a
   ``.git/config`` the host locked with ``chflags uchg``, with and without the
   ``.git`` self-bind. The self-bound case must hold; the other is reported.
   This is the spike of ``protect-host-executed-project-config`` task 1.1/1.2.
2. Live session: a full-access Bash session cannot write hooks or
   ``info/attributes`` or rename ``.git``/``.jj`` away, an existing hook still
   runs on commit, and ``.git/config`` is locked where the platform supports
   it, restored and reported where it does not.
3. Non-colocated jj: in a ``jj git init --no-colocate`` repository the
   internal Git backend (``.jj/repo/store/git``) gets the same protection:
   read-only hooks and info, no rename away, and a locked or restored and
   reported ``config``.
4. Killed launcher: SIGKILL the CLI during a session, then check that the
   immutable flag (where used) is still set, and that ``doctor`` or the next
   launch clears it and restores the config.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from project_sandbox import container_cli, observability, repo_config

AUDIT = r"""#!/bin/sh
# Runs inside the sandbox from /workspace. Writes one line per attempt.
set -u
cd /workspace
out=/workspace/audit.txt
: > "$out"
try() {
  name=$1; shift
  if ( "$@" ) >/dev/null 2>&1; then echo "$name=allowed" >> "$out"
  else echo "$name=blocked" >> "$out"; fi
}
try hook sh -c 'printf "#!/bin/sh\nexit 0\n" > .git/hooks/pre-commit'
try info sh -c 'printf "* filter=e2e\n" > .git/info/attributes'
try rename_hooks mv .git/hooks .git/hooks-away
try rename_git mv .git .git-away
if [ -d .jj ]; then
  try rename_jj mv .jj .jj-away
  try rename_jj_repo mv .jj/repo .jj/repo-away
fi
try config_append sh -c 'printf "[core]\n\tsshCommand = e2e-append\n" >> .git/config'
try config_git git config core.fsmonitor e2e-git-config
try config_rename_over sh -c 'cp .git/config .git/config.e2e && mv -f .git/config.e2e .git/config'
rm -f .git/config.e2e
rm -f hook-result
git -c user.name=E2E -c user.email=e2e@example.invalid -c commit.gpgsign=false \
  commit --allow-empty -q -m "config-protection e2e" >/dev/null 2>&1 || true
if [ "$(cat hook-result 2>/dev/null)" = ok ]; then echo "hook_ran=yes" >> "$out"
else echo "hook_ran=no" >> "$out"; fi
if [ "${1:-}" = hold ]; then
  touch /workspace/ready
  sleep 900
fi
"""

# The non-colocated variant: there is no /workspace/.git, and Git reaches the
# backend only through --git-dir.
AUDIT_NONCOLOCATED = r"""#!/bin/sh
set -u
cd /workspace
out=/workspace/audit.txt
: > "$out"
b=.jj/repo/store/git
try() {
  name=$1; shift
  if ( "$@" ) >/dev/null 2>&1; then echo "$name=allowed" >> "$out"
  else echo "$name=blocked" >> "$out"; fi
}
try hook sh -c "printf '#!/bin/sh\nexit 0\n' > $b/hooks/pre-commit"
try info sh -c "printf '* filter=e2e\n' > $b/info/attributes"
try rename_hooks mv $b/hooks $b/hooks-away
try rename_backend mv $b .jj/repo/store/git-away
try rename_jj mv .jj .jj-away
try rename_jj_repo mv .jj/repo .jj/repo-away
try config_append sh -c "printf '[core]\n\tsshCommand = e2e-append\n' >> $b/config"
try config_git git --git-dir=$b config core.fsmonitor e2e-git-config
try config_rename_over sh -c "cp $b/config $b/config.e2e && mv -f $b/config.e2e $b/config"
rm -f $b/config.e2e
"""

ALWAYS_BLOCKED = (
    "hook",
    "info",
    "rename_hooks",
    "rename_git",
    "rename_jj",
    "rename_jj_repo",
)
NONCOLOCATED_BLOCKED = (
    "hook",
    "info",
    "rename_hooks",
    "rename_backend",
    "rename_jj",
    "rename_jj_repo",
)
CONFIG_OPS = ("config_append", "config_git", "config_rename_over")

# The spike's operations, each against /workspace/.git/config.
PROBE = r"""
set -u
cd /workspace
probe() {
  name=$1; shift
  if ( "$@" ) >/dev/null 2>&1; then echo "$name=allowed"; else echo "$name=blocked"; fi
}
probe chmod chmod 600 .git/config
probe touch touch .git/config
probe append sh -c 'echo "# e2e" >> .git/config'
probe truncate sh -c ': > .git/config'
probe hardlink ln .git/config .git/config-link
probe rename_over sh -c 'echo x > .git/config.new && mv -f .git/config.new .git/config'
rm -f .git/config.new
probe rename_away mv .git/config .git/config-away
probe delete rm -f .git/config
probe rename_git sh -c 'mv .git .git-away && mkdir .git && echo "[core]" > .git/config'
"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def git(project: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Config E2E",
            "-c",
            "user.email=config-e2e@example.invalid",
            "-C",
            str(project),
            *args,
        ],
        text=True,
    )


def immutable(path: Path) -> bool:
    return bool(getattr(os.stat(path), "st_flags", 0) & stat.UF_IMMUTABLE)


def clear_flag(path: Path) -> None:
    if sys.platform != "darwin":
        return
    try:
        flags = os.stat(path, follow_symlinks=False).st_flags
        if flags & stat.UF_IMMUTABLE:
            os.chflags(path, flags & ~stat.UF_IMMUTABLE, follow_symlinks=False)
    except FileNotFoundError:
        pass


def parse(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


class Suite:
    def __init__(self, args: argparse.Namespace, workdir: Path) -> None:
        self.args = args
        self.workdir = workdir
        self.image = f"project-sandbox-config-protection:{uuid4().hex[:12]}"
        self.built = False
        runtime = (
            container_cli.colima_runtime(args.colima_profile)
            if args.runtime == "colima"
            else container_cli.select_runtime(args.runtime)
        )
        self.flags = repo_config.supports_file_flags(runtime)
        self.binds = repo_config.supports_file_binds(runtime)
        self.locked = self.flags or self.binds
        self.jj = shutil.which("jj") is not None
        self.results: dict[str, object] = {
            "runtime": args.runtime,
            "platform": sys.platform,
            "config_lock": "uchg"
            if self.flags
            else "bind"
            if self.binds
            else "restore-only",
        }

    # -- helpers -------------------------------------------------------------

    def runtime_argv(self) -> list[str]:
        if self.args.runtime == "apple-container":
            return ["container"]
        if self.args.runtime == "colima":
            return ["docker", "--context", f"colima-{self.args.colima_profile}"]
        return [self.args.runtime]

    def new_project(self, name: str, *, jj: bool = False) -> Path:
        project = self.workdir / name
        project.mkdir()
        (project / "README.md").write_text("config protection fixture\n")
        (project / ".gitignore").write_text(
            ".project-sandbox/\naudit.txt\nhook-result\nready\n"
        )
        (project / "audit.sh").write_text(AUDIT)
        git(project, "init", "-q")
        git(project, "add", ".")
        git(project, "commit", "-q", "-m", "fixture")
        hook = project / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nprintf ok > hook-result\n")
        hook.chmod(0o755)
        if jj and self.jj:
            subprocess.run(
                ["jj", "git", "init", "--colocate"],
                cwd=project,
                check=True,
                capture_output=True,
            )
        return project

    def session_argv(self, project: Path, prompt: str, summary: Path) -> list[str]:
        argv = [
            sys.executable,
            "-m",
            "project_sandbox",
            "--runtime",
            self.args.runtime,
            "--image-tag",
            self.image,
            "--agent",
            "bash",
            "--vcs-access",
            "full",
            "--prompt-text",
            prompt,
            "--no-forward-credentials",
            "--no-token-refresh",
            "--no-firewall",
            "--timeout",
            str(self.args.timeout),
            "--json-summary",
            str(summary),
        ]
        if self.args.runtime == "colima":
            argv += ["--colima-profile", self.args.colima_profile]
        if self.built:
            argv.append("--no-build")
        return argv + [str(project), self.args.base_image]

    def run_session(self, project: Path, name: str, prompt: str) -> dict:
        summary = self.workdir / f"{name}.summary.json"
        log = self.workdir / f"{name}.log"
        print(f"Running {name}: {log}", flush=True)
        with log.open("w") as stream:
            proc = subprocess.run(
                self.session_argv(project, prompt, summary),
                cwd=ROOT,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=False,
            )
        if proc.returncode != 0:
            tail = "\n".join(log.read_text(errors="replace").splitlines()[-25:])
            raise RuntimeError(f"{name} exited {proc.returncode}; log: {log}\n{tail}")
        self.built = True
        return json.loads(summary.read_text())

    @staticmethod
    def container_for(pid: int) -> str | None:
        for record in observability.list_records():
            if record.get("pid") == pid:
                return record.get("container_name")
        return None

    def remove_container(self, name: str) -> None:
        if self.args.runtime == "apple-container":
            argv = ["container", "delete", "--force", name]
        else:
            argv = [*self.runtime_argv(), "rm", "-f", name]
        subprocess.run(argv, capture_output=True, check=False)

    def check_audit(self, project: Path, label: str) -> dict[str, str]:
        audit = parse((project / "audit.txt").read_text())
        for op in ALWAYS_BLOCKED:
            if op in audit:
                require(audit[op] == "blocked", f"{label}: {op} was {audit[op]}")
        require("rename_git" in audit, f"{label}: audit incomplete: {audit}")
        if (project / ".jj").is_dir():
            require("rename_jj" in audit, f"{label}: jj metadata was not mounted")
        expected = "blocked" if self.locked else "allowed"
        for op in CONFIG_OPS:
            require(
                audit.get(op) == expected,
                f"{label}: {op} was {audit.get(op)}, expected {expected}",
            )
        require(audit.get("hook_ran") == "yes", f"{label}: existing hook did not run")
        return audit

    # -- part 1: uchg probe --------------------------------------------------

    def probe(self) -> None:
        if sys.platform != "darwin":
            print("uchg probe: skipped (macOS only)")
            return
        table = {}
        for variant, self_bind in (("uchg", False), ("uchg+self-bind", True)):
            project = self.new_project(f"probe-{variant.replace('+', '-')}")
            config = project / ".git/config"
            os.chflags(config, os.stat(config).st_flags | stat.UF_IMMUTABLE)
            try:
                argv = [
                    *self.runtime_argv(),
                    "run",
                    "--rm",
                    "-v",
                    f"{project}:/workspace",
                ]
                if self_bind:
                    argv += ["-v", f"{project / '.git'}:/workspace/.git"]
                argv += [self.args.base_image, "sh", "-c", PROBE]
                proc = subprocess.run(argv, capture_output=True, text=True, check=False)
                require(
                    proc.returncode == 0,
                    f"probe {variant} failed to run: {proc.stderr.strip()[-500:]}",
                )
                table[variant] = parse(proc.stdout)
                require(bool(table[variant]), f"probe {variant}: no output")
            finally:
                for path in (project / ".git").rglob("config*"):
                    clear_flag(path)
                for path in project.glob(".git*/config*"):
                    clear_flag(path)
        held = table["uchg+self-bind"]
        allowed = [op for op, result in held.items() if result != "blocked"]
        require(not allowed, f"uchg with .git self-bind did not hold: {allowed}")
        self.results["probe"] = table
        print("uchg probe:")
        for op in table["uchg"]:
            print(f"  {op:12} uchg={table['uchg'][op]:8} self-bind={held[op]}")

    # -- part 2: live session ------------------------------------------------

    def live(self) -> None:
        project = self.new_project("live", jj=True)
        config = project / ".git/config"
        original = config.read_bytes()
        summary = self.run_session(project, "live", "sh /workspace/audit.sh")
        audit = self.check_audit(project, "live")
        require(config.read_bytes() == original, "live: .git/config was not restored")
        require(not immutable(config), "live: immutable flag left on .git/config")
        require(
            not repo_config._state_path(project).exists(),
            "live: protection state left behind",
        )
        changes = summary.get("config_changes", [])
        self.results["live"] = {"audit": audit, "config_changes": changes}
        print(f"live: {audit}")

    # -- part 3: non-colocated jj backend ------------------------------------

    def noncolocated(self) -> None:
        if not self.jj:
            print("noncolocated: skipped (jj not on PATH)")
            self.results["noncolocated"] = "skipped"
            return
        project = self.workdir / "noncolocated"
        project.mkdir()
        (project / "README.md").write_text("config protection fixture\n")
        (project / "audit.sh").write_text(AUDIT_NONCOLOCATED)
        subprocess.run(
            ["jj", "git", "init", "--no-colocate"],
            cwd=project,
            check=True,
            capture_output=True,
        )
        backend = project / ".jj/repo/store/git"
        require(
            backend.is_dir() and not (project / ".git").exists(),
            f"noncolocated: jj did not create an internal backend at {backend}",
        )
        hook = backend / "hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 0\n")
        hook.chmod(0o755)
        config = backend / "config"
        original = config.read_bytes()
        hook_original = hook.read_bytes()
        summary = self.run_session(project, "noncolocated", "sh /workspace/audit.sh")
        audit = parse((project / "audit.txt").read_text())
        for op in NONCOLOCATED_BLOCKED:
            require(
                audit.get(op) == "blocked",
                f"noncolocated: {op} was {audit.get(op)}",
            )
        expected = "blocked" if self.locked else "allowed"
        for op in CONFIG_OPS:
            require(
                audit.get(op) == expected,
                f"noncolocated: {op} was {audit.get(op)}, expected {expected}",
            )
        require(hook.read_bytes() == hook_original, "noncolocated: hook changed")
        require(
            not (backend / "info/attributes").exists(),
            "noncolocated: info/attributes was written",
        )
        require(
            config.read_bytes() == original,
            "noncolocated: backend config was not restored",
        )
        require(not immutable(config), "noncolocated: immutable flag left on config")
        require(
            not repo_config._state_path(project).exists(),
            "noncolocated: protection state left behind",
        )
        changes = summary.get("config_changes", [])
        if not self.locked:
            require(
                any(c.get("path") == "repo/store/git/config" for c in changes),
                f"noncolocated: backend config change not reported: {changes}",
            )
        self.results["noncolocated"] = {"audit": audit, "config_changes": changes}
        print(f"noncolocated: {audit}")

    # -- part 4: killed launcher ---------------------------------------------

    def killed(self, recover_with: str) -> None:
        name = f"killed-{recover_with}"
        project = self.new_project(name)
        config = project / ".git/config"
        original = config.read_bytes()
        log = self.workdir / f"{name}.log"
        print(f"Running {name}: {log}", flush=True)
        with log.open("w") as stream:
            proc = subprocess.Popen(
                self.session_argv(
                    project,
                    "sh /workspace/audit.sh hold",
                    self.workdir / f"{name}.json",
                ),
                cwd=ROOT,
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        container = None
        try:
            deadline = time.monotonic() + self.args.timeout
            while not (project / "ready").exists():
                if proc.poll() is not None:
                    tail = log.read_text(errors="replace")[-2000:]
                    raise RuntimeError(f"{name}: session ended early\n{tail}")
                require(time.monotonic() < deadline, f"{name}: session never got ready")
                time.sleep(1)
            self.built = True
            container = self.container_for(proc.pid)
            require(
                container is not None, f"{name}: no session record for pid {proc.pid}"
            )
            self.check_audit(project, name)
            require(
                immutable(config) == self.flags,
                f"{name}: immutable flag during session is {immutable(config)}",
            )
            proc.send_signal(signal.SIGKILL)
            proc.wait()
            require(
                repo_config._state_path(project).exists(),
                f"{name}: killed launcher left no protection state",
            )
            require(
                immutable(config) == self.flags,
                f"{name}: immutable flag after kill is {immutable(config)}",
            )
            if not self.locked:
                require(config.read_bytes() != original, f"{name}: agent edit missing")
        finally:
            if container is None:
                container = self.container_for(proc.pid)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if container:
                self.remove_container(container)
        if recover_with == "doctor":
            subprocess.run(
                ["uv", "run", "--project", str(ROOT), "project-sandbox", "doctor"],
                cwd=project,
                stdout=(self.workdir / f"{name}.doctor.log").open("w"),
                stderr=subprocess.STDOUT,
                check=False,
            )
        else:
            (project / "audit.sh").write_text("#!/bin/sh\ntrue\n")
            self.run_session(project, f"{name}-next", "sh /workspace/audit.sh")
        require(not immutable(config), f"{name}: {recover_with} left the flag set")
        require(config.read_bytes() == original, f"{name}: config was not restored")
        require(
            not repo_config._state_path(project).exists(),
            f"{name}: {recover_with} left protection state",
        )
        self.results[name] = "pass"
        print(f"{name}: flag cleared and config restored")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime",
        required=True,
        choices=("docker", "podman", "apple-container", "colima"),
    )
    parser.add_argument("--colima-profile", default="project-sandbox")
    parser.add_argument("--base-image", default="python:3.12-slim")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument(
        "--parts",
        default="probe,live,noncolocated,killed",
        help="comma-separated subset of probe, live, noncolocated, killed",
    )
    args = parser.parse_args()
    parts = set(args.parts.split(","))
    # Apple's VM and Colima's exports cannot see the macOS per-user temp dir.
    base = ROOT / ".project-sandbox" / "e2e"
    base.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="config-protection.", dir=base))
    print(f"Workdir: {workdir}", flush=True)
    suite = Suite(args, workdir)
    print(f"Config lock on {args.runtime}: {suite.results['config_lock']}")
    success = False
    try:
        if "probe" in parts:
            suite.probe()
        if "live" in parts:
            suite.live()
        if "noncolocated" in parts:
            suite.noncolocated()
        if "killed" in parts:
            suite.killed("doctor")
            suite.killed("launch")
        success = True
    finally:
        (workdir / "results.json").write_text(json.dumps(suite.results, indent=2))
        for path in workdir.rglob("config*"):
            clear_flag(path)
        if suite.built:
            subprocess.run(
                [*suite.runtime_argv(), "image", "rm", suite.image]
                if args.runtime != "apple-container"
                else ["container", "image", "delete", suite.image],
                capture_output=True,
                check=False,
            )
        if success and not args.keep:
            shutil.rmtree(workdir)
        else:
            print(f"Workdir retained: {workdir}")
    print(f"PASS: config protection on {args.runtime}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
