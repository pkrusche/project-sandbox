# Generated Files and Runtime Behavior

## End-to-End Flow

Given `project-sandbox /path/to/repo python:3.12-slim`:

1. Read host `git config --global` identity.
2. Render the Dockerfile, entrypoint, firewall script, and agent configuration
   under `<project>/.project-sandbox/`. Generating these files requires no
   credential staging.
3. Detect available host agent markers (`~/.claude`, `~/.codex`,
   `~/.config/opencode`, `~/.pi/agent`, `~/.copilot`) and install only those
   agent CLIs into the generated Dockerfile. OpenSpec and Bash are always
   available.
4. Add `.project-sandbox/` to the project’s `.gitignore` if needed.

Given `project-sandbox --agent claude /path/to/repo python:3.12-slim`, it also:

1. Selects a direct-run runtime and verifies it is ready (see
   [Runtimes](runtimes.md)).
2. Builds or reuses the image, pins it for this session, and releases the build
   context lock. CLI configs, credentials, prompts, and env files are staged in
   a unique private directory outside the checkout.
3. Starts the container entrypoint, which wires Git and jj identity, copies only
   the selected agent's mounted credentials into the container's home, then runs
   the firewall before exec'ing the agent. Headless modes use the same base-agent
   credential policy. `--agent bash` is intentionally multi-agent and receives
   every detected forwarded credential except Copilot's token. On exit, the
   CLI removes only its own private session input tree.

Interactive `--agent codex` launches with `--no-daemon` to bypass Codex's shared
background app server, which can fail to start inside the sandbox. Model, effort,
fast mode, and forwarded arguments still apply. Headless runs continue to use `codex exec`.
When launching Codex manually from a sandbox shell, use
`codex --no-daemon` as well. The generated Codex config sets
`check_for_update_on_startup = false`; update Codex by rebuilding the image.

With `--agent pi --pi-ollama`, a runtime networking adapter is selected before
the session starts. Native host-loopback forwarding is preferred; rootless Podman on Linux
with pasta forwards only the planned ports to host loopback over IPv4, and local
Linux bridge modes (Docker Engine) lease a shared project-sandbox forwarder on the
exact bridge address: one detached forwarder per bridge address and port, shared
by concurrent sessions and exiting about two seconds after the last session ends
(see [`docs/security.md`](security.md)). No external tool such as `socat` is
needed. Agent-proxy and
Ollama sessions on Apple `container` use a user-configured
`host.docker.internal` localhost DNS mapping; see the setup and restart warning
in `docs/usage.md`.

Runtime-specific behavior (Apple `container`, Docker, Podman, Colima and the
Linux-only `chroot` layout check) is described in [Runtimes](runtimes.md).

## File Layout

```text
<project>/
|-- .gitignore                         # appended idempotently
`-- .project-sandbox/
    |-- .gitignore                     # local safeguard
    |-- .build-state.json              # cached build fingerprint (default flow)
    |-- Dockerfile                     # asset generation and custom Dockerfile builds
    |-- Dockerfile.python-uv           # explicit asset generation with --python-uv
    |-- Dockerfile.rust-cargo          # explicit asset generation with --rust-cargo
    |-- Dockerfile.node-npm            # explicit asset generation with --node-npm
    |-- Dockerfile.dockerignore        # flavor asset generation without root .dockerignore
    |-- entrypoint.sh                  # container PID 1
    |-- init-firewall.sh               # static firewall helper
    |-- claude/settings.json
    |-- codex/config.toml
    |-- copilot/config.json
    |-- pi/models.json                 # only with --pi-ollama
    |-- pi/settings.json
    |-- .dockerfile-checksums.json     # trusted project Dockerfile hashes
    `-- sessions/                      # unsupervised-mode logs
```

Default and built-in flavor builds use a temporary private build context under
`$XDG_STATE_HOME/project-sandbox/build-contexts/`. Flavor builds place project
inputs under `project/` inside that context and generate launcher assets beside
it. The launcher keeps per-run firewall policy under `session-inputs/` in the
same private state tree and removes it during session cleanup.

### Upgrading from generated devcontainers

The next generation or launch removes obsolete editor-specific assets under
`.project-sandbox/`. The CLI treats an existing `.devcontainer/` as ordinary
project content, visible through the workspace mount. Older releases did not
mark ownership of `.devcontainer/devcontainer.json` or the root ignore rule.
If you used the generated integration, review that JSON file, its sibling
symlinks into `.project-sandbox/`, and the `.devcontainer/` entry in your
root `.gitignore`. Remove those you no longer use. Old credential copies under
`/tmp/project-sandbox-<uid>/<project-digest>/` can also be removed once
containers that used them have stopped.

Older releases also stored startup helpers under
`$XDG_STATE_HOME/project-sandbox/mounts/helpers/` and reusable empty masks
under `mounts/projects/<hash>/masks/devcontainer/`. These can be retired
after the last project using the old integration has migrated.

## Image Tags and OpenSpec

When `--image-tag` is omitted, the generated image tag is
`project-sandbox-<project-name>-<8-char sha256>:latest`. The project name is
sanitized from the resolved project directory name, and the hash is derived from
the resolved absolute path so two projects with the same directory name do not
collide. Use `--image-tag` when you need a stable external tag, want to share a
prebuilt image, or need to align with local image cleanup scripts.

Generated images install a pinned `@fission-ai/openspec` version, which puts
`openspec` on `PATH`. project-sandbox does not run `openspec init` or create
OpenSpec workspace files automatically; run OpenSpec initialization commands
inside the project only when that project should own those files.

## Workspace Masking

The host keeps `.project-sandbox/` for image builds. Each sandbox masks
`/workspace/.project-sandbox` with an empty read-only bind mount. Agents still
receive the generated config, credentials, prompts, and history through their
dedicated mounts, but cannot edit the generated files through the workspace.

History and mask sources live outside the repository in
`$XDG_STATE_HOME/project-sandbox/mounts`, defaulting to
`~/.local/state/project-sandbox/mounts`. The layout is:

```text
mounts/
`-- projects/<hash-of-project-path>/
    |-- history/
    |   |-- shell/                 # bash_history is written by the container
    |   `-- claude_projects/
    `-- masks/
        `-- <session-id>/empty/    # removed at CLI session teardown
```

Each session gets its own empty read-only mask. Interactive sessions share
history for the same canonical project path. Headless sessions omit history
mounts. Dry runs create no host storage.

Existing `.project-sandbox/history` contents are left untouched and are not
automatically migrated; history in the new location starts empty. Broad extra
mounts such as the entire home directory are rejected when they expose private
mount storage. Ambiguous or unmodeled `--mount` options are also rejected; use
explicit supported bind mounts. See [implicit mount security](security.md#implicit-history-and-mask-mounts).

## Project Dockerfile Tamper Detection

When you build from a project Dockerfile supplied with `--dockerfile`, that file
lives in the writable workspace where an agent could rewrite it during a session.
After each build, project-sandbox records a SHA256 of the Dockerfile in
`.project-sandbox/.dockerfile-checksums.json` — inside the masked directory, so a
running sandbox can neither read nor alter it. On a later run the current
Dockerfile is re-hashed and compared; a mismatch prints a `[W]` warning so you can
review the change before rebuilding. Generated Dockerfiles (the `base_image` and
`--python-uv` flows) live in the masked directory and cannot be tampered with, so
they are not tracked.
