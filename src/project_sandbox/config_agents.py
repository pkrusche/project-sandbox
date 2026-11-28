import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from . import generated_files

# Claude profiles: a profile's settings.json defaultMode IS its .claude.json
# permission posture, so both the rendered settings file and the staged config
# state derive from a single value per profile. This is the one place that
# encodes Claude's permission posture.
CLAUDE_PROFILES = {
    "claude": "bypassPermissions",
    "claude-devcontainer": "auto",
}

_CLAUDE_CONFIG_BASE = {
    "autoUpdaterStatus": "disabled",
    "autoUpdates": False,
    "hasCompletedOnboarding": True,
    "installMethod": "npm",
    "projects": {"/workspace": {"hasTrustDialogAccepted": True}},
}


def _claude_config_state(permission_mode: str) -> dict[str, object]:
    """Build the .claude.json config state for a profile's permission mode.

    Claude Code reads settings keys from settings.json, not from .claude.json;
    the only prompt suppression that belongs here is the "has seen it" state
    Claude Code itself persists in .claude.json. hasSeenAutoDefaultNudge is
    what gates the "Make auto mode your default permission mode?" startup
    dialog, and hasSeenAutoDefaultNotice the matching startup banner. Both are
    set here so the dialog stays suppressed even for a profile where auto mode
    is otherwise reachable; see _claude_settings_json for the settings side.
    """
    state: dict[str, object] = dict(_CLAUDE_CONFIG_BASE)
    state["hasSeenAutoDefaultNudge"] = True
    state["hasSeenAutoDefaultNotice"] = True
    permissions: dict[str, object] = {"defaultMode": permission_mode}
    if permission_mode == "bypassPermissions":
        state["bypassPermissionsModeAccepted"] = True
    state["permissions"] = permissions
    return state


CLAUDE_CREDENTIAL_STATE_KEYS = frozenset(
    (
        "claudeAiOauth",
        "lastOnboardingVersion",
        "oauthAccount",
        "token",
        "userID",
    )
)

CREDENTIALS_ROOT = Path("/tmp")
# Claude Code records the user's acceptance of server-managed settings here;
# without it the sandbox re-prompts with the managed settings dialog each run.
CLAUDE_MANAGED_SETTINGS_CONSENT = "remote-settings-consent.json"

_CONFIGURED_AGENTS = ("claude", "codex", "opencode", "pi", "copilot")
SUPPORTED_CREDENTIAL_AGENTS = frozenset(_CONFIGURED_AGENTS)
# Credential families a bash session must never receive. The Copilot token is a
# GitHub token that can act on GitHub while it is reachable, so it reaches only
# the Copilot process (this deliberately breaks the multi-agent bash convention).
_AGENT_ONLY_CREDENTIALS = frozenset(("copilot",))
COPILOT_TRUSTED_FOLDERS = ("/workspace",)


def allowed_credential_agents(runtime_agent: str) -> frozenset[str]:
    """Return credential families authorized for an effective runtime mode.

    Unknown modes fail closed so adding a new dispatch mode cannot silently
    expose every staged credential.
    """
    base_agent = runtime_agent.removesuffix("-headless")
    if base_agent == "bash":
        return SUPPORTED_CREDENTIAL_AGENTS - _AGENT_ONLY_CREDENTIALS
    if base_agent in SUPPORTED_CREDENTIAL_AGENTS:
        return frozenset((base_agent,))
    return frozenset()


def filter_credential_dirs(
    credential_dirs: dict[str, Path], runtime_agent: str
) -> dict[str, Path]:
    """Filter staged credential paths for a direct execution mode."""
    allowed = allowed_credential_agents(runtime_agent)
    return {name: path for name, path in credential_dirs.items() if name in allowed}


OLLAMA_BASE_URL = "http://host.docker.internal:11434/v1"
_AGENT_PROXY_SESSION_ID_HEADER = "x-project-sandbox-session-id"

DEFAULT_OLLAMA_MODELS: tuple[str, ...] = (
    "qwen2.5-coder",
    "llama3.1",
    "deepseek-coder-v2",
)

# Keep in sync with the pi-coding-agent npm pin in templates/Dockerfile.j2.
_PI_NPM_VERSION_PIN = "1.5.2"

# Gateway model IDs are client-facing aliases, so limits are matched by model
# family. Values follow pi's built-in catalog (models.dev) for the native
# provider. Where a family varies, the smaller value is used: understating
# makes the agent compact earlier, while overstating lets requests overflow
# the model. Unmatched models omit limits and get each agent's defaults.
_PROXY_MODEL_LIMITS: tuple[tuple[re.Pattern[str], int, int], ...] = tuple(
    (re.compile(pattern), context_window, max_tokens)
    for pattern, context_window, max_tokens in (
        (r"gpt-6(\.\d+)?-cyber", 1_050_000, 128_000),
        (r"gpt-6(\.\d+)?(-.+)?", 272_000, 128_000),
        (r"gpt-5\.[4-9](-(luna|sol|terra))?", 272_000, 128_000),
        (r"claude-(opus|sonnet|haiku|fable)-5(-\d+)*", 1_000_000, 128_000),
        (r"claude-(opus|sonnet)-4-[6-9]", 1_000_000, 128_000),
        (r"claude-.+", 200_000, 64_000),
        (r"gemini-4-(hydrogen|neon)", 1_048_576, 65_536),
        (r"gemini-.+", 1_048_576, 32_768),
    )
)

# agentgateway serves OpenAI models natively on /v1/responses but does not
# translate Responses for Anthropic, and its Responses-to-Gemini translation
# returns empty text to the client. Chat completions is the translated path it
# documents for both, so those families use a chat-completions client.
_PROXY_CHAT_COMPLETIONS_FAMILY = re.compile(r"(claude|gemini)-.*")


def _proxy_model_profile(model: str) -> tuple[bool, tuple[int, int] | None]:
    """Return (uses chat completions, (context window, max output) or None)."""
    # Accept provider-qualified aliases such as "google/gemini-4-argon".
    family_id = model.rsplit("/", 1)[-1].lower()
    chat_completions = bool(_PROXY_CHAT_COMPLETIONS_FAMILY.fullmatch(family_id))
    for pattern, context_window, max_tokens in _PROXY_MODEL_LIMITS:
        if pattern.fullmatch(family_id):
            return chat_completions, (context_window, max_tokens)
    return chat_completions, None


def _pi_proxy_model_entry(model: str) -> dict:
    chat_completions, limits = _proxy_model_profile(model)
    entry: dict = {"id": model}
    if chat_completions:
        entry["api"] = "openai-completions"
    if limits:
        entry["contextWindow"], entry["maxTokens"] = limits
    return entry


def _opencode_proxy_model_entry(model: str) -> dict:
    chat_completions, limits = _proxy_model_profile(model)
    entry: dict = {"name": model}
    if not chat_completions:
        # @ai-sdk/openai-compatible (the provider's npm) uses chat completions;
        # @ai-sdk/openai uses the Responses API that OpenAI models need.
        entry["provider"] = {"npm": "@ai-sdk/openai"}
    if limits:
        entry["limit"] = {"context": limits[0], "output": limits[1]}
    return entry


def _agent_host_paths(home: Path) -> dict[str, Path]:
    return {
        "claude": home / ".claude",
        "codex": home / ".codex",
        "opencode": home / ".config" / "opencode",
        "pi": home / ".pi" / "agent",
        # Copilot's token comes from pass/gh, not this dir; it only marks that
        # Copilot has been used on this host (see cli for --agent copilot).
        "copilot": home / ".copilot",
    }


def available_agents(home: Path | None = None) -> tuple[str, ...]:
    """Return agents present on this host. Always includes 'bash'."""
    _home = home or Path.home()
    host_paths = _agent_host_paths(_home)
    present = tuple(
        a
        for a in _CONFIGURED_AGENTS
        if (path := host_paths.get(a)) is not None and path.exists()
    )
    return (*present, "bash")


def render(
    context_dir: Path,
    *,
    pi_ollama: bool = False,
    ollama_models: list[str] | None = None,
    ollama_base_url: str = OLLAMA_BASE_URL,
    agent_proxy: tuple[str, list[str], str, str] | None = None,
    agent_proxy_model: str | None = None,
    session_id: str | None = None,
) -> dict[str, Path]:
    """Render all agent config files and return a dict of written paths."""
    validate_project_dirs(context_dir)
    paths: dict[str, Path] = {}
    for key, permission_mode in CLAUDE_PROFILES.items():
        out_dir = _ensure_project_subdir(context_dir, key)
        out = out_dir / "settings.json"
        generated_files.write_text(
            out, _claude_settings_json(permission_mode), encoding="utf-8"
        )
        paths[key] = out
    for key, approval_policy in (
        ("codex", "never"),
        ("codex-devcontainer", "on-request"),
    ):
        out_dir = _ensure_project_subdir(context_dir, key)
        out = out_dir / "config.toml"
        generated_files.write_text(
            out, _codex_config_toml(approval_policy), encoding="utf-8"
        )
        paths[key] = out
    out_dir = _ensure_project_subdir(context_dir, "pi")
    # These files contain the agent-proxy bearer key.  Remove any copy left by
    # an interrupted prior run before deciding which provider (if any) this
    # render should configure.  In particular, Pi mounts this whole directory
    # for ordinary runs, so retaining a stale models.json would silently admit
    # an old gateway credential into a non-proxy container.
    generated_files.remove(out_dir / "models.json")
    opencode_dir = _ensure_project_subdir(context_dir, "opencode")
    generated_files.remove(opencode_dir / "opencode.json")
    settings_out = out_dir / "settings.json"
    proxy_headers = {_AGENT_PROXY_SESSION_ID_HEADER: session_id} if session_id else {}
    if agent_proxy and agent_proxy[3] in ("pi", "bash"):
        base_url, models, key, _agent = agent_proxy
        models_out = out_dir / "models.json"
        generated_files.write_text(
            models_out,
            _pi_proxy_models_json(base_url, models, key, headers=proxy_headers),
            mode=0o600,
        )
        generated_files.write_text(
            settings_out, _pi_proxy_settings_json(agent_proxy_model), encoding="utf-8"
        )
    elif pi_ollama:
        models = list(ollama_models) if ollama_models else list(DEFAULT_OLLAMA_MODELS)
        models_out = out_dir / "models.json"
        generated_files.write_text(
            models_out,
            _pi_ollama_models_json(models, base_url=ollama_base_url),
            encoding="utf-8",
        )
        generated_files.write_text(
            settings_out, _pi_ollama_settings_json(models[0]), encoding="utf-8"
        )
    else:
        generated_files.write_text(settings_out, _pi_settings_json(), encoding="utf-8")
    paths["pi"] = settings_out
    copilot_dir = _ensure_project_subdir(context_dir, "copilot")
    copilot_out = copilot_dir / "config.json"
    generated_files.write_text(copilot_out, _copilot_config_json(), encoding="utf-8")
    paths["copilot"] = copilot_out
    if agent_proxy and agent_proxy[3] in ("opencode", "bash"):
        base_url, models, key, _agent = agent_proxy
        out = opencode_dir / "opencode.json"
        generated_files.write_text(
            out,
            _opencode_proxy_json(
                base_url,
                models,
                key,
                headers=proxy_headers,
                default_model=agent_proxy_model,
            ),
            mode=0o600,
        )
        paths["opencode"] = out
    return paths


def sync_credentials(
    project_sandbox_dir: Path,
    *,
    home: Path | None = None,
    unsupervised: bool = False,
    staging_root: Path | None = None,
) -> dict[str, Path]:
    """Stage credentials for all agents present on this host.

    Unsupervised sessions exclude OpenCode's host history and runtime state.
    CLI callers supply a private session staging_root; the default location is
    persistent devcontainer storage, which CLI sessions must never purge.

    Returns a dict keyed by agent name:
      "claude", "claude-devcontainer" — always present
      "codex", "opencode", "pi"       — present only if the agent is installed
    """
    _home = home or Path.home()
    host_paths = _agent_host_paths(_home)
    result: dict[str, Path] = {}
    for profile, permission_mode in CLAUDE_PROFILES.items():
        result[profile] = _sync_claude_credentials(
            project_sandbox_dir,
            agent=profile,
            config_state=_claude_config_state(permission_mode),
            home=home,
            staging_root=staging_root,
        )
    if host_paths["codex"].exists():
        result["codex"] = _sync_generic_credentials(
            project_sandbox_dir,
            "codex",
            host_paths["codex"],
            include_files=("auth.json",),
            staging_root=staging_root,
        )
    if host_paths["opencode"].exists():
        result["opencode"] = _sync_opencode_credentials(
            project_sandbox_dir,
            home=_home,
            unsupervised=unsupervised,
            staging_root=staging_root,
        )
    if host_paths["pi"].exists():
        result["pi"] = _sync_generic_credentials(
            project_sandbox_dir,
            "pi",
            host_paths["pi"],
            include_files=("auth.json",),
            staging_root=staging_root,
        )
    return result


def credentials_dir(
    project_sandbox_dir: Path,
    agent: str = "claude",
    *,
    unsupervised: bool = False,
    staging_root: Path | None = None,
) -> Path:
    # An interactive sync must never repopulate a directory mounted by an
    # unsupervised container with host history, even after provisioning finishes.
    if agent == "opencode" and unsupervised:
        agent = "opencode-headless"
    if (
        not agent
        or agent in (".", "..")
        or not all(c.isalnum() or c in "._-" for c in agent)
    ):
        raise ValueError(f"Invalid credential agent name: {agent}")
    if staging_root is not None:
        return staging_root / agent
    key = str(project_sandbox_dir.resolve(strict=False))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    return CREDENTIALS_ROOT / f"project-sandbox-{uid}" / digest / agent


def _claude_settings_json(permission_mode: str) -> str:
    permissions: dict[str, object] = {
        "defaultMode": permission_mode,
        "allow": [],
        "deny": [],
        "ask": [],
    }
    settings: dict[str, object] = {
        "$schema": "https://json.schemastore.org/claude-code-settings.json",
        "permissions": permissions,
        "sandbox": {"enabled": False},
        "env": {
            "IS_SANDBOX": "1",
            "CLAUDE_TELEMETRY_DISABLED": "1",
        },
        "theme": "auto",
        "autoUpdaterStatus": "disabled",
        "includeCoAuthoredBy": False,
    }
    if permission_mode != "auto":
        # The container is the security boundary, so a classifier deciding
        # each tool call adds latency without adding containment. Turning auto
        # mode off also makes it unreachable, which is what suppresses the
        # "Make auto mode your default permission mode?" startup dialog.
        permissions["disableAutoMode"] = "disable"
    if permission_mode == "bypassPermissions":
        # Pre-accept the bypass disclaimer. Claude Code reads this from
        # settings.json; .claude.json's bypassPermissionsModeAccepted is the
        # legacy spelling it migrates from.
        settings["skipDangerousModePermissionPrompt"] = True
    return json.dumps(settings, indent=2) + "\n"


def _codex_config_toml(approval_policy: str) -> str:
    return (
        f'approval_policy = "{approval_policy}"\n'
        'sandbox_mode = "danger-full-access"\n'
        "check_for_update_on_startup = false\n"
        "\n"
        "[sandbox_workspace_write]\n"
        "network_access = true\n"
        "\n"
        '[projects."/workspace"]\n'
        'trust_level = "trusted"\n'
        "\n"
        "[shell_environment_policy]\n"
        # Includes filter inherited values; they cannot extend "core".
        'inherit = "all"\n'
        'include_only = ["HOME", "PATH", "SHELL", "USER", "LOGNAME", '
        '"TMPDIR", "TEMP", "TMP", "SystemRoot", "COMSPEC", "PATHEXT", '
        '"WINDIR", "UV_CACHE_DIR", "UV_OFFLINE", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON_INSTALL_DIR", "GIT_OPTIONAL_LOCKS"]\n'
        "\n"
        "[analytics]\n"
        "enabled = false\n"
        "\n"
        "[feedback]\n"
        "enabled = false\n"
    )


def _copilot_config_json() -> str:
    # Secret-free: the token is never written here or into $COPILOT_HOME.
    config = {"trusted_folders": list(COPILOT_TRUSTED_FOLDERS)}
    return json.dumps(config, indent=2) + "\n"


def _pi_ollama_models_json(
    models: list[str], *, base_url: str = OLLAMA_BASE_URL
) -> str:
    config = {
        "providers": {
            "ollama": {
                "baseUrl": base_url,
                "api": "openai-completions",
                "apiKey": "ollama",
                "models": [{"id": model} for model in models],
            }
        }
    }
    return json.dumps(config, indent=2) + "\n"


def _pi_ollama_settings_json(default_model: str) -> str:
    settings = {
        # The sandbox workspace is a fresh mount every run, so pi would otherwise
        # prompt to trust it; "always" bakes that decision in for non-interactive use.
        "defaultProjectTrust": "always",
        "defaultProvider": "ollama",
        "defaultModel": default_model,
        # Pi has no literal "auto" theme; "light/dark" is its documented syntax
        # for picking a theme from the terminal background and following changes.
        "theme": "light/dark",
        "lastChangelogVersion": _PI_NPM_VERSION_PIN,
    }
    return json.dumps(settings, indent=2) + "\n"


def _pi_proxy_models_json(
    base_url: str, models: list[str], key: str, *, headers: dict[str, str]
) -> str:
    provider: dict[str, object] = {
        "baseUrl": base_url,
        "api": "openai-responses",
        "apiKey": key,
        "models": [_pi_proxy_model_entry(model) for model in models],
    }
    if headers:
        provider["headers"] = headers
    return json.dumps({"providers": {"agent-proxy": provider}}, indent=2) + "\n"


def _pi_proxy_settings_json(default_model: str | None = None) -> str:
    settings = {
        "defaultProjectTrust": "always",
        "defaultProvider": "agent-proxy",
        "theme": "light/dark",
        "lastChangelogVersion": _PI_NPM_VERSION_PIN,
    }
    if default_model:
        settings["defaultModel"] = default_model
    return json.dumps(settings, indent=2) + "\n"


def _opencode_proxy_json(
    base_url: str,
    models: list[str],
    key: str,
    *,
    headers: dict[str, str],
    default_model: str | None = None,
) -> str:
    options: dict[str, str | dict[str, str]] = {"baseURL": base_url, "apiKey": key}
    if headers:
        options["headers"] = headers
    config = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            "agent-proxy": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Agent Proxy",
                "options": options,
                "models": {
                    model: _opencode_proxy_model_entry(model) for model in models
                },
            },
        },
    }
    if default_model:
        config["model"] = f"agent-proxy/{default_model}"
    return json.dumps(config, indent=2) + "\n"


def _pi_settings_json() -> str:
    settings = {"defaultProjectTrust": "always"}
    return json.dumps(settings, indent=2) + "\n"


def _sync_claude_credentials(
    project_sandbox_dir: Path,
    *,
    agent: str,
    config_state: dict,
    home: Path | None,
    staging_root: Path | None = None,
) -> Path:
    use_host_keychain = home is None
    home = home or Path.home()
    out_dir = credentials_dir(project_sandbox_dir, agent, staging_root=staging_root)
    _ensure_private_dir(out_dir)
    if agent == "claude":
        _remove_stale_project_credentials(project_sandbox_dir)
    if not (use_host_keychain and _stage_macos_keychain_credentials(out_dir)):
        copied = _copy_if_file(
            home / ".claude" / ".credentials.json",
            out_dir / ".credentials.json",
        )
        if not copied:
            _remove_if_exists(out_dir / ".credentials.json")
    if not _copy_if_file(
        home / ".claude" / CLAUDE_MANAGED_SETTINGS_CONSENT,
        out_dir / CLAUDE_MANAGED_SETTINGS_CONSENT,
    ):
        _remove_if_exists(out_dir / CLAUDE_MANAGED_SETTINGS_CONSENT)
    _stage_config_state(
        (
            home / ".claude.json",
            home / ".claude" / ".claude.json",
        ),
        out_dir / ".claude.json",
        config_state=config_state,
    )
    return out_dir


def _sync_generic_credentials(
    project_sandbox_dir: Path,
    agent: str,
    source_dir: Path,
    *,
    include_files: tuple[str, ...] | None = None,
    staging_root: Path | None = None,
) -> Path:
    out_dir = credentials_dir(project_sandbox_dir, agent, staging_root=staging_root)
    _ensure_private_dir(out_dir)
    _remove_stale_project_agent_credentials(project_sandbox_dir, agent, include_files)
    _clear_dir(out_dir)
    if not source_dir.is_dir():
        return out_dir
    if include_files is None:
        for child in source_dir.iterdir():
            _copy_path(child, out_dir / child.name)
        return out_dir
    for name in include_files:
        # Credential filenames are an allowlist of files, never directory trees.
        if (source_dir / name).is_file():
            _copy_path(source_dir / name, out_dir / name)
    return out_dir


def _sync_opencode_credentials(
    project_sandbox_dir: Path,
    *,
    home: Path,
    unsupervised: bool = False,
    staging_root: Path | None = None,
) -> Path:
    out_dir = credentials_dir(
        project_sandbox_dir,
        "opencode",
        unsupervised=unsupervised,
        staging_root=staging_root,
    )
    _ensure_private_dir(out_dir)
    _remove_stale_project_agent_credentials(project_sandbox_dir, "opencode", None)
    _clear_dir(out_dir)
    source_config = home / ".config" / "opencode"
    target_config = out_dir / ".config" / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        if (source_config / name).is_file():
            _copy_path(source_config / name, target_config / name)
    if unsupervised:
        # Provider credentials share a directory with session databases and logs.
        # Allow only auth.json; never copy the enclosing data or state trees.
        source_auth = home / ".local" / "share" / "opencode" / "auth.json"
        if source_auth.is_file():
            _copy_path(
                source_auth,
                out_dir / ".local" / "share" / "opencode" / "auth.json",
            )
        return out_dir
    _copy_dir_contents(
        home / ".local" / "share" / "opencode",
        out_dir / ".local" / "share" / "opencode",
    )
    _copy_dir_contents(
        home / ".local" / "state" / "opencode",
        out_dir / ".local" / "state" / "opencode",
    )
    return out_dir


def _reject_symlinked_project_path(path: Path) -> None:
    """Refuse a managed .project-sandbox path reached through a symlink.

    A hostile repository can pre-place an in-repo `.project-sandbox/<agent>`
    path as a symlink to e.g. ~/.claude, so that rendering writes outside the
    project and stale-cleanup unlinks host credentials. Mirror the
    `_ensure_private_dir` guard: lstat each managed component and reject any
    symlink before writing or unlinking.
    """
    for component in (path.parent, path):
        if component.is_symlink():
            raise RuntimeError(
                f"Refusing to use symlinked project config path: {component}"
            )


def validate_project_dirs(context_dir: Path) -> None:
    """Reject unsafe managed directories before rendering any agent config."""
    for name in (
        *CLAUDE_PROFILES,
        "codex",
        "codex-devcontainer",
        "pi",
        "opencode",
        "copilot",
    ):
        path = context_dir / name
        _reject_symlinked_project_path(path)
        generated_files.validate_dir(path)


def _ensure_project_subdir(context_dir: Path, name: str) -> Path:
    """Create `context_dir / name`, refusing symlinked components."""
    out_dir = context_dir / name
    _reject_symlinked_project_path(out_dir)
    generated_files.ensure_dir(out_dir)
    return out_dir


def ensure_private_dir(path: Path) -> None:
    """Create a 0700 credential dir (and its two parents), refusing symlinks."""
    _ensure_private_dir(path)


def _ensure_private_dir(path: Path) -> None:
    for directory in (path.parent.parent, path.parent, path):
        if directory.is_symlink():
            raise RuntimeError(
                f"Refusing to use symlinked credential directory: {directory}"
            )
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)


def purge_staged_credentials(project_sandbox_dir: Path) -> None:
    """Delete this project's staged credential tree under /tmp.

    Used with --no-forward-credentials: no host tokens are staged, and any left
    over from a previous forwarding run are removed so nothing lingers on disk or
    can be mounted. The per-project digest directory holds only this project's
    staged agent credentials, so removing it is safe.
    """
    digest_dir = credentials_dir(project_sandbox_dir, "claude").parent
    _remove_path_if_exists(digest_dir)


def _remove_stale_project_credentials(project_sandbox_dir: Path) -> None:
    project_claude_dir = project_sandbox_dir / "claude"
    _reject_symlinked_project_path(project_claude_dir)
    for name in (".credentials.json", ".claude.json"):
        _remove_if_exists(project_claude_dir / name)


def _remove_stale_project_agent_credentials(
    project_sandbox_dir: Path,
    agent: str,
    include_files: tuple[str, ...] | None,
) -> None:
    project_agent_dir = project_sandbox_dir / agent
    _reject_symlinked_project_path(project_agent_dir)
    if include_files is None:
        _remove_path_if_exists(project_agent_dir)
        return
    for name in include_files:
        _remove_path_if_exists(project_agent_dir / name)


def _remove_if_exists(path: Path) -> None:
    generated_files.remove(path)


def _remove_path_if_exists(path: Path) -> None:
    generated_files.remove(path, recursive=True)


def _clear_dir(path: Path) -> None:
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def _copy_path(source: Path, target: Path) -> None:
    if not source.exists():
        return
    if source.is_symlink():
        raise RuntimeError(f"Refusing to stage symlinked credential path: {source}")
    if source.is_dir():
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy_path(child, target / child.name)
        return
    if source.is_file() and source.stat().st_size > 0:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_private_bytes(target, source.read_bytes())


def _copy_dir_contents(source: Path, target: Path) -> None:
    if not source.is_dir():
        return
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for child in source.iterdir():
        _copy_path(child, target / child.name)


def _copy_if_file(source: Path, target: Path) -> bool:
    if not source.is_file() or source.stat().st_size == 0:
        return False
    _write_private_bytes(target, source.read_bytes())
    return True


def _write_private_bytes(target: Path, data: bytes) -> None:
    """Write a credential copy that is never readable beyond its owner.

    Created ``0600`` (not umask-default and chmod-ed afterwards, which leaves a
    window where another local user can open it) and without following a link
    planted at ``target``. An existing file is replaced, not truncated in place.
    """
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _stage_config_state(
    sources: tuple[Path, ...], target: Path, *, config_state: dict
) -> None:
    state: dict[str, object] = {}
    for source in sources:
        if not source.is_file():
            continue
        try:
            existing = json.loads(source.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = None
        if isinstance(existing, dict):
            state.update(_credential_state(existing))
        break
    state.update(config_state)
    _write_secure_text(target, json.dumps(state, indent=2, sort_keys=True))


def _credential_state(existing: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in existing.items()
        if key in CLAUDE_CREDENTIAL_STATE_KEYS
    }


def _stage_macos_keychain_credentials(out_dir: Path) -> bool:
    if sys.platform != "darwin" or shutil.which("security") is None:
        return False
    for service in _keychain_service_names():
        commands = (
            [
                "security",
                "find-generic-password",
                "-a",
                _keychain_account(),
                "-w",
                "-s",
                service,
            ],
            # Claude has used different account labels for the same service.
            # Let Keychain select the item when the host username does not
            # match, instead of treating an authenticated host as logged out.
            ["security", "find-generic-password", "-w", "-s", service],
        )
        for command in commands:
            try:
                result = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode != 0:
                continue
            if not _is_claude_oauth_credentials(result.stdout):
                continue
            _write_secure_text(out_dir / ".credentials.json", result.stdout)
            return True
    return False


def _keychain_account() -> str:
    username = os.environ.get("USER")
    if not username:
        try:
            username = getpass.getuser()
        except (OSError, KeyError, ImportError):
            username = None
    if username and all(c.isalnum() or c in "._-" for c in username):
        return username
    return "claude-code-user"


def _keychain_service_names() -> tuple[str, ...]:
    services = ["Claude Code-credentials"]
    config_dir = os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR")
    if config_dir is None and os.environ.get("CLAUDE_CONFIG_DIR"):
        config_dir = os.environ["CLAUDE_CONFIG_DIR"]
    if config_dir:
        digest = hashlib.sha256(config_dir.encode("utf-8")).hexdigest()[:8]
        services.insert(0, f"Claude Code-credentials-{digest}")
    return tuple(dict.fromkeys(services))


def _is_claude_oauth_credentials(raw: str) -> bool:
    try:
        credentials = json.loads(raw)
    except json.JSONDecodeError:
        return False
    oauth = credentials.get("claudeAiOauth")
    return isinstance(oauth, dict) and isinstance(oauth.get("accessToken"), str)


def _write_secure_text(target: Path, content: str) -> None:
    _write_private_bytes(
        target, (content if content.endswith("\n") else content + "\n").encode()
    )
