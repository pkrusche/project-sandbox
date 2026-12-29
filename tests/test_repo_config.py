import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from container_test_support import container_temp_dir

from project_sandbox import (
    cli,
    config_watch,
    container_cli,
    doctor,
    host_locks,
    jj_workspace,
    mount_storage,
    repo_config,
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(
        mount_storage, "storage_root", lambda: tmp_path / "state/mounts"
    )
    monkeypatch.setattr(host_locks, "locks_root", lambda: tmp_path / "state/locks")
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    (root / ".git/config").write_text("[core]\n\thooksPath = .husky\n")
    (root / ".jj/repo").mkdir(parents=True)
    (root / ".jj/repo/config-id").write_bytes(b"original-id")
    return root


def test_overlapping_sessions_reuse_one_config_baseline(project):
    config = project / ".git/config"
    original = config.read_bytes()
    one = repo_config.Protection(project, project, "one", container_cli.CHROOT)
    two = repo_config.Protection(project, project, "two", container_cli.CHROOT)
    one.start()
    config.write_text("[core]\n\tsshCommand = modified\n")
    two.start()
    try:
        early, safe = one.finish()
        assert not safe
        assert early == [
            {
                "tree": "git",
                "kind": "modified",
                "path": "config",
                "exec_keys": ["core.sshcommand"],
            }
        ]
        assert config.read_bytes() != original
        last, safe = two.finish()
        assert safe
        assert config.read_bytes() == original
        assert Path(last[0]["quarantine"]).read_text().endswith("modified\n")
    finally:
        one.finish()
        two.finish()


def test_restore_symlink_removed_jj_pointer_and_new_config(project, tmp_path):
    config = project / ".git/config"
    original = config.read_bytes()
    outside = tmp_path / "outside"
    outside.write_bytes(b"external")
    entry = project / ".git/worktrees/branch"
    entry.mkdir(parents=True)
    config_worktree = entry / "config.worktree"
    config_id = project / ".jj/repo/config-id"
    legacy_config = project / ".jj/repo/config.toml"
    legacy_config.write_bytes(b"original")
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    config.unlink()
    config.symlink_to(outside)
    config_id.unlink()
    legacy_config.write_bytes(b"edited")
    config_worktree.write_text("[core]\n\tfsmonitor = /unused\n")
    changes, safe = protection.finish()
    assert safe
    assert config.read_bytes() == original and not config.is_symlink()
    assert outside.read_bytes() == b"external"
    assert config_id.read_bytes() == b"original-id"
    assert legacy_config.read_bytes() == b"original"
    assert not config_worktree.exists()
    by_path = {change["path"]: change for change in changes}
    assert Path(by_path["config"]["quarantine"]).is_symlink()
    assert Path(by_path["repo/config.toml"]["quarantine"]).read_bytes() == b"edited"
    assert by_path["worktrees/branch/config.worktree"]["exec_keys"] == [
        "core.fsmonitor"
    ]


def test_legacy_jj_config_added_during_session_is_quarantined(project):
    path = project / ".jj/repo/config.toml"
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    path.write_bytes(b"new")
    changes, _ = protection.finish()
    assert not path.exists()
    assert changes[0]["path"] == "repo/config.toml"
    assert changes[0]["kind"] == "added"
    assert Path(changes[0]["quarantine"]).read_bytes() == b"new"


def _jj_user_config_link(project, tmp_path):
    """Mirror jj 0.3x+, which links the legacy path to its per-user repo config."""
    user_config = tmp_path / "jj-user/repos/abc/config.toml"
    user_config.parent.mkdir(parents=True)
    user_config.write_bytes(b"[ui]\n")
    link = project / ".jj/repo/config.toml"
    link.symlink_to(user_config)
    return link, user_config


def test_jj_legacy_config_symlink_is_baselined(project, tmp_path):
    link, user_config = _jj_user_config_link(project, tmp_path)
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    changes, safe = protection.finish()
    assert safe and changes == []
    assert link.is_symlink() and link.readlink() == user_config


def test_jj_legacy_config_symlink_replaced_during_session_is_restored(
    project, tmp_path
):
    link, user_config = _jj_user_config_link(project, tmp_path)
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    link.unlink()
    link.write_bytes(b"[ui]\npager = evil\n")
    changes, _ = protection.finish()
    assert link.is_symlink() and link.readlink() == user_config
    assert user_config.read_bytes() == b"[ui]\n"
    assert changes[0]["path"] == "repo/config.toml"
    assert changes[0]["kind"] == "changed type"
    assert Path(changes[0]["quarantine"]).read_bytes() == b"[ui]\npager = evil\n"


def test_jj_legacy_config_symlink_retargeted_during_session_is_restored(
    project, tmp_path
):
    link, user_config = _jj_user_config_link(project, tmp_path)
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    link.unlink()
    link.symlink_to(tmp_path / "elsewhere.toml")
    changes, _ = protection.finish()
    assert link.readlink() == user_config
    assert changes[0]["kind"] == "modified"


def test_symlinked_git_config_is_still_refused(project, tmp_path):
    config = project / ".git/config"
    config.unlink()
    config.symlink_to(tmp_path / "outside")
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    with pytest.raises(ValueError, match="regular, single-link file"):
        protection.start()
    assert repo_config.read_git_config(project) is None


def test_jj_legacy_config_symlink_is_not_bound(project, tmp_path):
    _jj_user_config_link(project, tmp_path)
    targets = {
        mount.target
        for mount in repo_config.mounts(
            project, (), bind_files=True, create=True, user_mounts=[]
        )
    }
    assert "/workspace/.jj/repo/config-id" in targets
    assert "/workspace/.jj/repo/config.toml" not in targets


def test_recover_reaps_abandoned_lease(project):
    config = project / ".git/config"
    original = config.read_bytes()
    protection = repo_config.Protection(
        project, project, "killed", container_cli.CHROOT
    )
    protection.start()
    config.write_text("[core]\n\tfsmonitor = false\n")
    protection.lease.close()
    assert repo_config.recover(project)[0]["quarantine"].endswith(
        ".project-sandbox-killed"
    )
    assert config.read_bytes() == original
    assert repo_config.recover(project) == []


def test_repo_config_root_must_be_private(project, tmp_path):
    # Create the ancestor explicitly: mkdir(parents=True) applies the host
    # umask, and a group-writable ancestor fails an earlier check.
    (tmp_path / "state").mkdir(mode=0o700)
    root = tmp_path / "state/repo-config"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    state_path = repo_config._state_path(project)
    with pytest.raises(ValueError, match=r"repo-config: expected owner .* mode 0700"):
        repo_config._save(state_path, {})
    assert not state_path.exists()
    root.chmod(0o700)
    repo_config._save(state_path, {})
    root.chmod(0o755)
    with pytest.raises(ValueError, match=r"repo-config: expected owner .* mode 0700"):
        repo_config._read_state(state_path)


@pytest.mark.parametrize("backend", ["git", "jj"])
def test_doctor_recovers_main_repo_from_linked_workspace(
    project, tmp_path, monkeypatch, backend
):
    workspace = tmp_path / "workspaces/task"
    subdir = workspace / "src"
    subdir.mkdir(parents=True)
    if backend == "git":
        entry = project / ".git/worktrees/task"
        entry.mkdir(parents=True)
        (entry / "commondir").write_text("../..\n")
        gitfile = workspace / ".git"
        gitfile.write_text(f"gitdir: {os.path.relpath(entry, workspace)}\n")
        (entry / "gitdir").write_text(os.path.relpath(gitfile, entry))
    else:
        pointer = workspace / ".jj/repo"
        pointer.parent.mkdir()
        pointer.write_text(os.path.relpath(project / ".jj/repo", pointer.parent))

    protection = repo_config.Protection(
        project, workspace, "ended", container_cli.CHROOT
    )
    protection.start()
    config = project / ".git/config"
    original = config.read_bytes()
    config.write_text("[core]\n\tfsmonitor = false\n")
    protection.lease.close()
    monkeypatch.chdir(subdir)
    monkeypatch.setattr(doctor, "_run", lambda _: None)
    checks = doctor.run_checks()
    assert config.read_bytes() == original
    assert any(
        check.name == "repository config recovery" and check.status == doctor.INFO
        for check in checks
    )


@pytest.mark.parametrize("native_bind", [True, False])
def test_mounts_anchor_metadata_before_protected_children(project, native_bind):
    mount_list = repo_config.mounts(
        project, (), bind_files=native_bind, create=True, user_mounts=[]
    )
    model = {mount.target: (i, mount.readonly) for i, mount in enumerate(mount_list)}
    assert model["/workspace/.git"][1] is False
    assert model["/workspace/.git"][0] < model["/workspace/.git/hooks"][0]
    assert model["/workspace/.git/hooks"][1] is True
    assert model["/workspace/.git/info"][1] is True
    assert model["/workspace/.jj/repo"][0] > model["/workspace/.jj"][0]
    assert ("/workspace/.git/config" in model) is native_bind
    if native_bind:
        assert model["/workspace/.jj/repo/config-id"][1] is True


def test_watched_paths_and_all_change_kinds(project, tmp_path, monkeypatch):
    hooks = project / ".husky"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text("original")
    vscode = project / ".vscode"
    vscode.mkdir()
    task = vscode / "tasks.json"
    task.write_text("{}")
    (project / ".mcp.json").touch()
    paths = config_watch.watched_paths(project, (project / ".git/config").read_bytes())
    before = config_watch.manifest(project, paths)
    hook.write_text("changed")
    task.unlink()
    task.symlink_to(tmp_path / "missing")
    (project / ".mcp.json").unlink()
    (project / "opencode.json").touch()
    (project / ".agents").mkdir()
    (project / ".agents/hooks.json").touch()
    after = config_watch.manifest(project, paths)
    assert {
        change["path"]: change["kind"]
        for change in config_watch.difference(before, after)
    } == {
        ".husky/pre-commit": "modified",
        ".vscode/tasks.json": "changed type",
        ".mcp.json": "removed",
        "opencode.json": "added",
        ".agents": "added",
        ".agents/hooks.json": "added",
    }
    assert ".husky" not in config_watch.watched_paths(
        project, f'[core]\n\thooksPath = "{tmp_path / "other"}"\n'.encode()
    )
    monkeypatch.setattr(config_watch, "MAX_ENTRIES", 1)
    capped = config_watch.manifest(project, paths)
    assert config_watch.difference(capped, config_watch.manifest(project, paths)) == []
    hook.write_text("changed again")
    assert config_watch.difference(capped, config_watch.manifest(project, paths)) == [
        {"tree": "workspace", "path": ".husky", "kind": "changed (not enumerated)"}
    ]


@pytest.mark.parametrize("had_config", [True, False])
def test_watched_config_detects_symlinked_ancestor(project, tmp_path, had_config):
    relative = ".vscode/settings.json"
    watched = project / relative
    if had_config:
        watched.parent.mkdir()
        watched.write_text("old")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / watched.name).write_text("external")
    before = config_watch.manifest(project, (relative,))
    if had_config:
        shutil.rmtree(watched.parent)
    watched.parent.symlink_to(outside, target_is_directory=True)
    after = config_watch.manifest(project, (relative,))
    assert config_watch.difference(before, after) == [
        {
            "path": relative,
            "tree": "workspace",
            "kind": "changed type" if had_config else "added",
        }
    ]
    (outside / watched.name).write_text("external edit")
    assert config_watch.manifest(project, (relative,)) == after


def _kinds(before, after):
    return {c["path"]: c["kind"] for c in config_watch.difference(before, after)}


@pytest.mark.parametrize("grow", [True, False])
def test_crossing_enumeration_limit_reports_only_the_root(project, monkeypatch, grow):
    codex = project / ".codex"
    codex.mkdir()
    for index in range(3 if grow else 6):
        (codex / f"file{index}").write_text("x")
    monkeypatch.setattr(config_watch, "MAX_ENTRIES", 5)
    before = config_watch.manifest(project, (".codex",))
    for index in range(3, 6):
        path = codex / f"file{index}"
        if grow:
            path.write_text("x")
        else:
            path.unlink()
    after = config_watch.manifest(project, (".codex",))
    assert _kinds(before, after) == {".codex": "changed (not enumerated)"}


def test_summary_limit_is_reported_as_unverified(project, monkeypatch):
    codex = project / ".codex"
    codex.mkdir()
    for index in range(4):
        (codex / f"file{index}").write_text("x")
    monkeypatch.setattr(config_watch, "MAX_ENTRIES", 1)
    monkeypatch.setattr(config_watch, "MAX_SUMMARY_ENTRIES", 2)
    capped = config_watch.manifest(project, (".codex",))
    assert capped == {".codex": ("not enumerated", 0, "")}
    assert _kinds(capped, capped) == {".codex": "changed (not enumerated)"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read mode 000 entries")
def test_unreadable_watched_entry_collapses_children(project):
    codex = project / ".codex"
    (codex / "nested").mkdir(parents=True)
    (codex / "nested/config.toml").write_text("x")
    before = config_watch.manifest(project, (".codex",))
    (codex / "nested").chmod(0)
    try:
        after = config_watch.manifest(project, (".codex",))
        assert after == {".codex": ("unreadable", 0, "")}
        assert _kinds(before, after) == {".codex": "changed (unreadable)"}
        assert _kinds(after, config_watch.manifest(project, (".codex",))) == {}
    finally:
        (codex / "nested").chmod(0o755)


@pytest.mark.parametrize("had_config", [True, False])
def test_file_replacing_watched_ancestor_is_reported(project, had_config):
    relative = ".claude/settings.json"
    claude = project / ".claude"
    if had_config:
        claude.mkdir()
        (claude / "settings.json").write_text("{}")
    before = config_watch.manifest(project, (relative,))
    if had_config:
        shutil.rmtree(claude)
    claude.write_text("not a directory")
    after = config_watch.manifest(project, (relative,))
    assert _kinds(before, after) == {
        relative: "changed type" if had_config else "added"
    }


def test_special_files_are_recorded_without_opening(project):
    codex = project / ".codex"
    codex.mkdir()
    os.mkfifo(codex / "pipe")
    before = config_watch.manifest(project, (".codex",))
    assert before[".codex/pipe"][0].startswith("special")
    (codex / "pipe").unlink()
    (codex / "pipe").write_text("now a file")
    after = config_watch.manifest(project, (".codex",))
    assert _kinds(before, after) == {".codex/pipe": "changed type"}


def test_malformed_git_config_has_no_entries():
    assert config_watch.git_config(b"[core\n\thooksPath = x\n") == {}
    assert config_watch.watched_paths(Path("/tmp"), b"[broken") == (
        config_watch.WATCHED_PATHS
    )


def test_watched_hooks_path_accepts_workspace_alias(project, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    workspace = alias / project.name
    for hooks in (".husky", str(workspace / ".husky"), str(project / ".husky")):
        config = f'[core]\n\thooksPath = "{hooks}"\n'.encode()
        assert ".husky" in config_watch.watched_paths(workspace, config)


@pytest.mark.parametrize("pattern", config_watch.EXEC_KEYS)
def test_executable_key_families(pattern):
    key = pattern.replace("*", "name")
    assert config_watch.executable_keys({key: ["a"]}) == [key]
    assert config_watch.executable_keys(
        {"alias.ordinary": ["status"], "alias.shell": ["!echo"]}
    ) == ["alias.shell"]


@pytest.mark.skipif(
    os.environ.get("PROJECT_SANDBOX_CONTAINER_TESTS") != "1",
    reason="requires the opt-in container runtime and image build",
)
def test_container_keeps_existing_hooks_but_blocks_metadata_edits():
    runtime = os.environ.get("PROJECT_SANDBOX_TEST_RUNTIME", "docker")
    binary = {"apple-container": "container", "chroot": "unshare"}.get(runtime, runtime)
    if not shutil.which(binary):
        pytest.skip(f"{binary} is unavailable")
    with (
        tempfile.TemporaryDirectory(prefix="config-protection-")
        if runtime == "chroot"
        else container_temp_dir("config-protection-")
    ) as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        state = root / "state"
        state.mkdir(mode=0o700)
        env = {
            **os.environ,
            "XDG_STATE_HOME": str(state),
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        subprocess.run(["git", "-C", str(project), "init"], check=True, env=env)
        hook = project / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nprintf ok > hook-result\n")
        hook.chmod(0o755)
        summary = root / "summary.json"
        prompt = """
set -eu
if (printf unexpected > .git/hooks/pre-commit) 2>/dev/null; then exit 3; fi
if (printf unexpected > .git/info/attributes) 2>/dev/null; then exit 4; fi
git -c user.name=Fixture -c user.email=fixture@example.invalid commit --allow-empty -m fixture
test "$(cat hook-result)" = ok
printf '{}' > .mcp.json
"""
        subprocess.run(
            [
                sys.executable,
                "-m",
                "project_sandbox",
                "--runtime",
                runtime,
                "--agent",
                "bash",
                "--no-firewall",
                "--no-forward-credentials",
                "--prompt-text",
                prompt,
                "--json-summary",
                str(summary),
                str(project),
                *(["python:3.12-slim"] if runtime != "chroot" else []),
            ],
            check=True,
            env=env,
        )
        assert json.loads(summary.read_text())["config_changes"] == [
            {"tree": "workspace", "path": ".mcp.json", "kind": "added"}
        ]


def test_immutable_flag_is_recorded_before_setting_and_cleared_on_recovery(
    project, monkeypatch
):
    path = project / ".git/config"
    info = path.stat()
    flags = SimpleNamespace(
        st_flags=0,
        st_dev=info.st_dev,
        st_ino=info.st_ino,
        st_mode=info.st_mode,
        st_nlink=info.st_nlink,
    )
    transitions = []

    @contextlib.contextmanager
    def flag_file(_path):
        yield 9, flags

    def fchflags(fd, requested):
        assert fd == 9
        state = repo_config._read_state(repo_config._state_path(project))
        assert state["flags"][str(path)] == [info.st_dev, info.st_ino]
        flags.st_flags = requested
        transitions.append(requested)

    monkeypatch.setattr(repo_config, "_flag_file", flag_file)
    monkeypatch.setattr(repo_config, "_fchflags", fchflags)
    real_stat = repo_config.os.stat

    def stat_with_flags(value, **kwargs):
        if value == path.name and kwargs.get("dir_fd") is not None:
            return flags
        return real_stat(value, **kwargs)

    # The platform reports the flag only on macOS. Simulate that stat result
    # for this inode while keeping real lease and baseline files.
    protection = repo_config.Protection(
        project, project, "killed", container_cli.CHROOT
    )
    protection.start()
    state_path = repo_config._state_path(project)
    assert repo_config._set_flags(
        state_path, repo_config._read_state(state_path), [path]
    )
    protection.lease.close()
    with monkeypatch.context() as patch:
        patch.setattr(repo_config.os, "stat", stat_with_flags)
        assert repo_config.recover(project) == []
    assert transitions == [repo_config.stat.UF_IMMUTABLE, 0]
    assert not state_path.exists()


@pytest.mark.skipif(
    os.environ.get("PROJECT_SANDBOX_CONTAINER_TESTS") != "1"
    or os.environ.get("PROJECT_SANDBOX_TEST_RUNTIME") != "chroot",
    reason="opt-in live test uses the restore-only chroot runtime",
)
@pytest.mark.parametrize(
    ("method", "code"), [("exit", 0), ("timeout", 124), ("interrupt", 130)]
)
def test_live_restore_only_paths(project, tmp_path, method, code):
    if not shutil.which("unshare"):
        pytest.skip("requires unshare")
    config = project / ".git/config"
    original = config.read_bytes()
    ready = project / "ready"
    report = tmp_path / "report.json"
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    args = [
        sys.executable,
        "-m",
        "project_sandbox",
        "--runtime",
        "chroot",
        "--agent",
        "bash",
        "--no-forward-credentials",
        "--json-summary",
        str(report),
        "--prompt-text",
        "printf '[core]\\n\\tsshCommand = changed\\n' > .git/config; "
        "printf '{}' > .mcp.json; touch ready; "
        + ("exec sleep 30" if method != "exit" else "exit 0"),
    ]
    if method == "timeout":
        args.extend(("--timeout", "2"))
    child = subprocess.Popen(
        [*args, str(project)], env={**os.environ, "XDG_STATE_HOME": str(state)}
    )
    try:
        if method == "interrupt":
            deadline = time.monotonic() + 10
            while (
                not ready.exists()
                and child.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert ready.exists()
            child.send_signal(signal.SIGINT)
        assert child.wait(timeout=15) == (
            -signal.SIGINT if method == "interrupt" else code
        )
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert config.read_bytes() == original
    result = json.loads(report.read_text())
    assert result["exit_code"] == code
    assert {change["path"] for change in result["config_changes"]} == {
        "config",
        ".mcp.json",
    }


def test_overlapping_baseline_forgets_workspace_removed_by_host_capture(
    project, tmp_path
):
    workspace = tmp_path / "branch"
    (workspace / ".jj").mkdir(parents=True)
    (workspace / ".jj/workspace-config-id").write_text("branch-config")
    branch = repo_config.Protection(project, workspace, "branch", container_cli.CHROOT)
    main = repo_config.Protection(project, project, "main", container_cli.CHROOT)
    branch.start()
    main.start()
    try:
        assert branch.finish() == ([], True)
        with repo_config.branch_operation(project, removing_workspace=workspace):
            shutil.rmtree(workspace)
        (project / ".jj/repo/config-id").write_text("changed")
        changes, safe = main.finish()
        assert safe
        assert [change["path"] for change in changes] == ["repo/config-id"]
        assert (project / ".jj/repo/config-id").read_bytes() == b"original-id"
    finally:
        branch.finish()
        main.finish()


@pytest.mark.parametrize("backend", ["git", "jj"])
def test_branch_teardown_temporarily_clears_only_workspace_flags(
    project, tmp_path, monkeypatch, backend
):
    workspace = tmp_path / "branch"
    workspace.mkdir()
    entry = None
    if backend == "git":
        entry = project / ".git/worktrees/branch"
        path = entry / "config.worktree"
    else:
        path = workspace / ".jj/workspace-config-id"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("branch config")
    shared = project / ".git/config"
    runtime = container_cli.colima_runtime()
    branch = repo_config.Protection(project, workspace, "branch", runtime)
    main = repo_config.Protection(project, project, "main", runtime)
    branch.start()
    main.start()

    flags = {}
    for config in (path, shared):
        info = config.stat()
        flags[config] = SimpleNamespace(
            st_flags=0, st_dev=info.st_dev, st_ino=info.st_ino
        )

    @contextlib.contextmanager
    def flag_file(config):
        yield config, flags[config]

    real_stat = repo_config.os.stat

    def stat_with_flags(name, **kwargs):
        info = real_stat(name, **kwargs)
        for config, flag in flags.items():
            if name == config.name and (info.st_dev, info.st_ino) == (
                flag.st_dev,
                flag.st_ino,
            ):
                return SimpleNamespace(
                    st_flags=flag.st_flags,
                    **{
                        attr: getattr(info, attr)
                        for attr in ("st_dev", "st_ino", "st_mode", "st_nlink")
                    },
                )
        return info

    monkeypatch.setattr(repo_config, "_flag_file", flag_file)
    monkeypatch.setattr(
        repo_config,
        "_fchflags",
        lambda config, value: setattr(flags[config], "st_flags", value),
    )
    monkeypatch.setattr(repo_config.os, "stat", stat_with_flags)
    state_path = repo_config._state_path(project)
    assert repo_config._set_flags(
        state_path, repo_config._read_state(state_path), [path, shared]
    )
    immutable = repo_config.stat.UF_IMMUTABLE
    try:
        assert branch.finish() == ([], True)
        with (
            pytest.raises(OSError, match="removal failed"),
            repo_config.branch_operation(
                project, removing_workspace=workspace, removing_entry=entry
            ),
        ):
            assert flags[path].st_flags == 0
            assert flags[shared].st_flags == immutable
            raise OSError("removal failed")
        assert flags[path].st_flags == immutable

        with repo_config.branch_operation(
            project, removing_workspace=workspace, removing_entry=entry
        ):
            assert flags[path].st_flags == 0
            assert flags[shared].st_flags == immutable
            shutil.rmtree(workspace)
            if entry is not None:
                shutil.rmtree(entry)
        assert main.finish() == ([], True)
        assert flags[shared].st_flags == 0
    finally:
        branch.finish()
        main.finish()


@pytest.mark.skipif(
    not shutil.which("jj") or not sys.platform.startswith("linux"),
    reason="requires jj and the Linux chroot launch path",
)
def test_prelaunch_failure_retires_discarded_jj_workspace_config(tmp_path, monkeypatch):
    monkeypatch.setattr(
        mount_storage, "storage_root", lambda: tmp_path / "state/mounts"
    )
    project = tmp_path / "standalone"
    subprocess.run(
        ["jj", "git", "init", "--no-colocate", str(project)],
        check=True,
        capture_output=True,
    )
    runtime = container_cli.CHROOT
    main = repo_config.Protection(project, project, "main", runtime)
    main.start()
    workspace = jj_workspace.path_for(project, "task")
    workspace_config = workspace / ".jj/workspace-config-id"
    start = repo_config.Protection.start

    def start_with_workspace_config(protection):
        assert protection.workspace == workspace
        workspace_config.write_text("branch config")
        start(protection)

    def fail_to_launch(*args, **kwargs):
        state = repo_config._read_state(repo_config._state_path(project))
        assert str(workspace_config) in state["files"]
        assert len(state["sessions"]) == 2
        raise SystemExit("simulated launch preparation failure")

    monkeypatch.setattr(
        container_cli, "select_runtime", lambda *_args, **_kwargs: runtime
    )
    monkeypatch.setattr(repo_config.Protection, "start", start_with_workspace_config)
    monkeypatch.setattr(cli, "_build_session_command", fail_to_launch)
    try:
        with pytest.raises(SystemExit, match="simulated launch preparation failure"):
            cli.main(
                [
                    "--runtime",
                    "chroot",
                    "--agent",
                    "bash",
                    "--branch",
                    "task",
                    "--no-forward-credentials",
                    str(project),
                ]
            )
        assert not workspace.exists()
        assert main.finish() == ([], True)
    finally:
        main.finish()


@pytest.fixture
def standalone(project):
    """Turn the fixture into a non-colocated jj repository with an internal backend."""
    shutil.rmtree(project / ".git")
    backend = project / ".jj/repo/store/git"
    backend.mkdir(parents=True)
    (project / ".jj/repo/store/git_target").write_text("git")
    (backend / "config").write_text("[core]\n\tbare = true\n")
    return project


def test_internal_git_backend_of_non_colocated_jj_is_restored(standalone):
    config = standalone / ".jj/repo/store/git/config"
    original = config.read_bytes()
    protection = repo_config.Protection(
        standalone, standalone, "test", container_cli.CHROOT
    )
    protection.start()
    config.write_text("[core]\n\tbare = true\n\tfsmonitor = /tmp/run\n")
    changes, safe = protection.finish()
    assert safe
    assert config.read_bytes() == original
    assert [(c["tree"], c["path"], c["kind"], c["exec_keys"]) for c in changes] == [
        ("git", "repo/store/git/config", "modified", ["core.fsmonitor"])
    ]


@pytest.mark.parametrize("native_bind", [True, False])
def test_internal_git_backend_mounts_in_place_and_for_branches(
    standalone, tmp_path, native_bind
):
    def model(mount_list):
        return {m.target: (i, m.readonly) for i, m in enumerate(mount_list)}

    in_place = model(
        repo_config.mounts(
            standalone, (), bind_files=native_bind, create=True, user_mounts=[]
        )
    )
    base = "/workspace/.jj/repo/store"
    assert in_place["/workspace/.jj/repo"][0] < in_place[base][0]
    assert in_place[base][0] < in_place[f"{base}/git"][0]
    assert in_place[f"{base}/git"][0] < in_place[f"{base}/git/hooks"][0]
    assert in_place[f"{base}/git/hooks"][1] and in_place[f"{base}/git/info"][1]
    assert (f"{base}/git/config" in in_place) is native_bind
    assert (standalone / ".jj/repo/store/git/hooks").is_dir()

    workspace = tmp_path / "branch"
    (workspace / ".jj").mkdir(parents=True)
    store = standalone / ".jj/repo"
    branch = model(
        repo_config.mounts(
            workspace,
            (container_cli.MountSpec(store, str(store)),),
            bind_files=native_bind,
            create=False,
            user_mounts=[],
        )
    )
    assert str(store) not in branch  # The session already mounts the store.
    assert branch[f"{store}/store"][0] < branch[f"{store}/store/git"][0]
    assert branch[f"{store}/store/git/hooks"][1]
    assert (f"{store}/store/git/config" in branch) is native_bind
    with pytest.raises(ValueError, match="overlaps protected repository config"):
        repo_config.mounts(
            workspace,
            (container_cli.MountSpec(store, str(store)),),
            bind_files=native_bind,
            create=False,
            user_mounts=[f"type=bind,source={store}/store/git/hooks,target=/hooks"],
        )


def test_symlinked_internal_git_backend_is_refused(standalone, tmp_path):
    backend = standalone / ".jj/repo/store/git"
    backend.rename(tmp_path / "moved")
    backend.symlink_to(tmp_path / "moved")
    protection = repo_config.Protection(
        standalone, standalone, "test", container_cli.CHROOT
    )
    with pytest.raises(ValueError, match="Symlinked VCS metadata directory"):
        protection.start()


def test_git_branch_mounts_ignore_sibling_jj_directory(project, tmp_path):
    shutil.rmtree(project / ".jj")
    (tmp_path / "elsewhere").mkdir()
    (project / ".jj").symlink_to(tmp_path / "elsewhere")
    workspace = tmp_path / "branch"
    workspace.mkdir()
    (workspace / ".git").write_text("gitdir: unused\n")
    mount_list = repo_config.mounts(
        workspace,
        (container_cli.MountSpec(project / ".git", str(project / ".git")),),
        bind_files=True,
        create=False,
        user_mounts=[],
    )
    assert f"{project}/.git/config" in {m.target for m in mount_list}


def test_exec_keys_report_only_session_changes(project):
    config = project / ".git/config"
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    config.write_text(config.read_text() + "\tsshCommand = ssh -i key\n")
    changes, _ = protection.finish()
    assert changes[0]["exec_keys"] == ["core.sshcommand"]

    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    config.write_text(config.read_text() + "[user]\n\tname = Agent\n")
    changes, _ = protection.finish()
    assert changes[0]["kind"] == "modified"
    assert "exec_keys" not in changes[0]


def test_worktree_config_contributes_hooks_path(project, tmp_path):
    config = project / ".git/config"
    config.write_text("[extensions]\n\tworktreeConfig = true\n")
    (project / ".git/config.worktree").write_text("[core]\n\thooksPath = .hooks\n")
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    try:
        assert ".hooks" in config_watch.watched_paths(project, protection.git_config)
    finally:
        protection.finish()

    workspace = tmp_path / "branch"
    workspace.mkdir()
    entry = project / ".git/worktrees/branch"
    entry.mkdir(parents=True)
    (entry / "config.worktree").write_text("[core]\n\thooksPath = .branch-hooks\n")
    (workspace / ".git").write_text(f"gitdir: {entry}\n")
    protection = repo_config.Protection(
        project, workspace, "branch", container_cli.CHROOT
    )
    protection.start()
    try:
        paths = config_watch.watched_paths(workspace, protection.git_config)
        assert ".branch-hooks" in paths and ".hooks" not in paths
    finally:
        protection.finish()

    config.write_text("[extensions]\n\tworktreeConfig = false\n")
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    try:
        assert protection.git_config == config.read_bytes()
    finally:
        protection.finish()


def test_main_worktree_config_is_restored(project):
    path = project / ".git/config.worktree"
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.start()
    path.write_text("[core]\n\tfsmonitor = /tmp/run\n")
    changes, _ = protection.finish()
    assert not path.exists()
    assert changes[0]["path"] == "config.worktree"
    assert changes[0]["kind"] == "added"


@pytest.mark.parametrize("adopt", [True, False])
def test_git_created_worktree_config_survives_overlapping_session(
    project, tmp_path, adopt
):
    main = repo_config.Protection(project, project, "main", container_cli.CHROOT)
    main.start()
    workspace = tmp_path / "branch"
    entry = project / ".git/worktrees/branch"
    config = entry / "config.worktree"
    with repo_config.branch_operation(project) as adopt_entry:
        # Stand-in for git worktree add writing the entry's config.worktree.
        entry.mkdir(parents=True)
        config.write_text("[core]\n\tsparseCheckout = true\n")
        workspace.mkdir()
        (workspace / ".git").write_text(f"gitdir: {entry}\n")
        if adopt:
            adopt_entry(entry)
    branch = repo_config.Protection(project, workspace, "branch", container_cli.CHROOT)
    branch.start()
    try:
        # Without adoption, Git's own file looks like a session change.
        early, safe = branch.finish()
        assert safe is adopt and bool(early) is not adopt
        changes, _ = main.finish()
        assert config.exists() is adopt
        assert bool(changes) is not adopt
    finally:
        branch.finish()
        main.finish()


def test_partial_flag_failure_rolls_back_earlier_flags(project, monkeypatch):
    first = project / ".git/config"
    second = project / ".jj/repo/config-id"
    flags = {}
    for path in (first, second):
        info = path.stat()
        flags[path] = SimpleNamespace(
            st_flags=0, st_dev=info.st_dev, st_ino=info.st_ino
        )

    @contextlib.contextmanager
    def flag_file(path):
        yield path, flags[path]

    def fchflags(path, value):
        if path == second and value:
            raise OSError(1, "Operation not permitted")
        flags[path].st_flags = value

    real_stat = repo_config.os.stat

    def stat_with_flags(name, **kwargs):
        info = real_stat(name, **kwargs)
        for path, flag in flags.items():
            if name == path.name and (info.st_dev, info.st_ino) == (
                flag.st_dev,
                flag.st_ino,
            ):
                return SimpleNamespace(
                    st_flags=flag.st_flags,
                    **{
                        attr: getattr(info, attr)
                        for attr in ("st_dev", "st_ino", "st_mode", "st_nlink")
                    },
                )
        return info

    monkeypatch.setattr(repo_config, "_flag_file", flag_file)
    monkeypatch.setattr(repo_config, "_fchflags", fchflags)
    monkeypatch.setattr(repo_config.os, "stat", stat_with_flags)
    protection = repo_config.Protection(project, project, "test", container_cli.CHROOT)
    protection.lock_files = True  # As on macOS with Docker or Apple container.
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        protection.start()
    try:
        assert not protection.lock_files
        assert flags[first].st_flags == 0
        state = repo_config._read_state(repo_config._state_path(project))
        assert state["flags"] == {}
        assert "[W] Repository config is restored after the session" in (
            output.getvalue()
        )
    finally:
        protection.finish()


def _session_mounts(project, runtime, *, vcs_access="full", extra_mounts=()):
    from project_sandbox.git_identity import GitIdentity

    context = project / ".project-sandbox"
    context.mkdir(exist_ok=True)
    args = cli.build_parser().parse_args(
        [
            "--no-forward-credentials",
            "--no-build",
            "--vcs-access",
            vcs_access,
            str(project),
            "debian:bookworm",
        ]
    )
    args.image_tag = "project-sandbox:test"
    args.extra_mounts = list(extra_mounts)
    args.prompt_text = None
    masks = None
    if vcs_access == "hidden":
        masks = tempfile.mkdtemp()
        (Path(masks) / "directory").mkdir()
        (Path(masks) / "file").touch()
    protection = (
        repo_config.Protection(project, project, "session", runtime)
        if vcs_access == "full"
        else None
    )
    with contextlib.redirect_stdout(io.StringIO()):
        command = cli._build_session_command(
            args,
            project=project,
            context_dir=context,
            workspace=project,
            worktree=None,
            identity=GitIdentity(None, None),
            run_agent="bash",
            claude_cfg=context / "claude/settings.json",
            credential_dirs={},
            codex_cfg=context / "codex/config.toml",
            runtime=runtime,
            create_prompt_files=True,
            session_id="session",
            vcs_mask_dir=Path(masks) if masks else None,
            config_protection=protection,
        )[0]
    if masks:
        shutil.rmtree(masks)
    return [
        container_cli.parse_mount(command[i + 1])
        for i, arg in enumerate(command)
        if arg == "--mount"
    ]


@pytest.mark.parametrize(
    ("runtime", "native"),
    [
        (container_cli.DOCKER, True),
        (container_cli.PODMAN, True),
        (container_cli.APPLE_CONTAINER, False),
        (container_cli.colima_runtime("fixture"), False),
    ],
    ids=["docker", "podman", "apple", "colima"],
)
@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="native file binds are Linux-only"
)
def test_full_session_argv_protects_metadata_after_workspace(project, runtime, native):
    (project / ".git/HEAD").write_text("ref: refs/heads/main\n")
    (project / ".git/objects").mkdir()
    mounts = _session_mounts(project, runtime)
    targets = [mount.target for mount in mounts]
    workspace = targets.index("/workspace")
    protected = {
        "/workspace/.git": False,
        "/workspace/.git/hooks": True,
        "/workspace/.git/info": True,
        "/workspace/.jj": False,
        "/workspace/.jj/repo": False,
    }
    for target, readonly in protected.items():
        assert targets.index(target) > workspace
        assert mounts[targets.index(target)].readonly is readonly
    assert targets.index("/workspace/.git") < targets.index("/workspace/.git/hooks")
    assert ("/workspace/.git/config" in targets) is native
    assert ("/workspace/.jj/repo/config-id" in targets) is native

    for mode in ("read-only", "hidden"):
        restricted = [
            m.target for m in _session_mounts(project, runtime, vcs_access=mode)
        ]
        assert "/workspace/.git/hooks" not in restricted
        assert "/workspace/.git/config" not in restricted


def test_full_session_argv_rejects_user_mount_overlapping_metadata(project):
    (project / ".git/HEAD").write_text("ref: refs/heads/main\n")
    for mount in (
        f"type=bind,source={project / '.git'},target=/elsewhere",
        f"type=bind,source={project.parent},target=/workspace/.git/hooks",
    ):
        with pytest.raises(SystemExit, match="overlap|conflict|protected"):
            _session_mounts(project, container_cli.DOCKER, extra_mounts=[mount])


@pytest.mark.parametrize("name", [".git", ".jj"])
def test_symlinked_metadata_directory_is_refused(project, tmp_path, name):
    moved = tmp_path / f"moved{name}"
    (project / name).rename(moved)
    (project / name).symlink_to(moved)
    with pytest.raises(ValueError, match="Symlinked VCS metadata directory"):
        repo_config.mounts(project, (), bind_files=True, create=False, user_mounts=[])


@pytest.mark.parametrize("kind", ["hardlink", "fifo"])
def test_unsafe_git_config_is_refused_at_launch(project, tmp_path, kind):
    config = project / ".git/config"
    if kind == "hardlink":
        os.link(config, tmp_path / "alias")
    else:
        config.unlink()
        os.mkfifo(config)
    with pytest.raises(ValueError, match="regular, single-link|Unsafe"):
        repo_config.Protection(project, project, "s", container_cli.DOCKER).start()
    with pytest.raises(ValueError, match="Unsafe repository config bind source"):
        repo_config.mounts(project, (), bind_files=True, create=False, user_mounts=[])


@pytest.mark.parametrize(
    ("platform", "runtime", "locks", "notice"),
    [
        ("linux", container_cli.DOCKER, False, False),
        ("linux", container_cli.PODMAN, False, False),
        ("linux", container_cli.CHROOT, False, True),
        ("darwin", container_cli.colima_runtime("fixture"), True, False),
        ("darwin", container_cli.DOCKER, True, False),
        ("darwin", container_cli.APPLE_CONTAINER, True, False),
    ],
    ids=["docker", "podman", "chroot", "colima", "macos-docker", "macos-apple"],
)
def test_restore_only_notice_matches_runtime(
    project, monkeypatch, capsys, platform, runtime, locks, notice
):
    monkeypatch.setattr(repo_config, "_set_flags", lambda *_args: True)
    protection = repo_config.Protection(project, project, "s", runtime)
    protection.bind_files = repo_config.supports_file_binds(runtime, platform)
    protection.lock_files = repo_config.supports_file_flags(runtime, platform)
    assert protection.lock_files is locks
    protection.start()
    try:
        output = capsys.readouterr().out
        assert ("Repository config is restored after the session" in output) is notice
    finally:
        protection.finish()
