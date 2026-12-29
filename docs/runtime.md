# Generated files and runtime behavior

## End-to-end flow

`project-sandbox /path/to/repo python:3.12-slim` generates files only:

1. Reads the host's global Git identity.
2. Renders the Dockerfile, entrypoint, firewall helper and sanitized agent
   configs under `<project>/.project-sandbox/`, with a `.gitignore` safeguard.
   No credentials are staged for this.
3. Installs only the agent CLIs whose host markers exist (`~/.claude`,
   `~/.codex`, `~/.config/opencode`, `~/.pi/agent`, `~/.copilot`,
   `~/.gemini/antigravity-cli`). OpenSpec and Bash are always available.
4. Adds `.project-sandbox/` to `<project>/.gitignore` if needed.

With `--agent NAME` it also:

1. Selects a runtime and verifies it is ready (see [Runtimes](runtimes.md)).
2. Builds or reuses the image and pins it for the session (see
   [Concurrent sessions](#concurrent-sessions)), then stages configs,
   credentials, prompts and env files in a private per-session directory
   outside the checkout.
3. Starts the container. The entrypoint wires Git and jj identity, copies only
   the selected agent's credentials into the container's home, installs the
   firewall, and execs the agent. `--agent bash` gets every detected credential
   except Copilot and Antigravity logins. On exit the CLI removes its own
   session inputs.

Interactive Codex runs with `--no-daemon`, because its shared background app
server can fail to start in the sandbox; use `codex --no-daemon` when starting
it by hand. The generated Codex config disables update checks; rebuild the image to
update Codex.

**Local services** (Ollama, a local agent gateway or Internet proxy) are
forwarded per runtime: native host-loopback forwarding where available; pasta
for rootless Podman on Linux (planned ports only); a leased, shared forwarder
on the bridge address for Docker Engine, which exits about two seconds after
the last session using it. Apple `container` needs the
[`host.docker.internal` alias](apple-container-dns.md).

Runtime-specific behavior (Apple `container`, Docker, Podman, Colima and the
Linux-only `chroot` layout check, which is **not a security boundary**) is in
[Runtimes](runtimes.md).

## File layout

```text
<project>/
|-- .gitignore                         # appended idempotently
`-- .project-sandbox/                  # masked inside sessions
    |-- .build-state.json              # cached build fingerprint (default flow)
    |-- Dockerfile                     # asset generation and custom Dockerfile builds
    |-- Dockerfile.python-uv, Dockerfile.rust-cargo, Dockerfile.node-npm
    |                                  # explicit asset generation with a flavor
    |-- Dockerfile.dockerignore        # flavor asset generation without root .dockerignore
    |-- entrypoint.sh, init-firewall.sh  # init-firewall.sh is the static helper
    |-- claude/, codex/, copilot/, pi/
    |-- .dockerfile-checksums.json     # trusted project Dockerfile hashes
    `-- sessions/                      # unsupervised-session logs
```

The directory is generated local state; re-run `project-sandbox` after cloning
or pulling. Default and flavor builds don't use it as their context: they build
from a temporary private context under
`$XDG_STATE_HOME/project-sandbox/build-contexts/`, with flavor project inputs
under `project/` beside the generated assets. Sessions stage configs and
credentials into [private session inputs](security.md#private-session-inputs),
and their firewall policy under `session-inputs/` in the same state tree; both
are removed when the session ends.

### Upgrading from generated devcontainers

Devcontainer support was removed. The next generation or launch removes the
obsolete editor-specific assets under `.project-sandbox/`, and an existing
`.devcontainer/` is treated as ordinary project content, visible through the
workspace mount. Older releases didn't mark ownership of
`.devcontainer/devcontainer.json` or its root ignore rule, so review that file,
its symlinks into `.project-sandbox/` and the `.devcontainer/` entry in your
root `.gitignore`, and remove what you no longer use. Old credential copies
under `/tmp/project-sandbox-<uid>/<project-digest>/`, startup helpers under
`$XDG_STATE_HOME/project-sandbox/mounts/helpers/` and empty masks under
`mounts/projects/<hash>/masks/devcontainer/` can be removed once nothing uses
them.

History and mask sources live in private host storage,
`$XDG_STATE_HOME/project-sandbox/mounts` (default
`~/.local/state/project-sandbox/mounts`):

```text
mounts/
`-- projects/<hash-of-project-path>/
    |-- history/shell/, history/claude_projects/
    `-- masks/<session-id>/empty/    # removed at session teardown
```

By default, interactive sessions of a project share Bash history in
`history/shell/`. Claude history in `history/claude_projects/` requires
`--persist-agent-history` in both interactive and headless sessions. Dry runs
create no host storage. Old `.project-sandbox/history` contents are not migrated.

## Workspace masking

Each session sees `/workspace/.project-sandbox` as an empty read-only
directory, so an agent can't read or edit the generated files. Agents still get
their config, credentials, prompts and history through dedicated mounts.

## Image tags and OpenSpec

Without `--image-tag`, the tag is
`project-sandbox-<project-name>-<8-char sha256 of the path>:latest`, so projects
with the same directory name don't collide. Use `--image-tag` for a stable or
shared tag.

Images include a pinned `@fission-ai/openspec`; project-sandbox never runs
`openspec init` for you.

## Project Dockerfile tamper detection

A `--dockerfile` lives in the writable workspace. After each build its SHA-256
is recorded in `.project-sandbox/.dockerfile-checksums.json` (masked from the
sandbox); a later run that finds a different hash prints a `[W]` warning so you
can review the change before rebuilding. Generated Dockerfiles live in the
masked directory and need no tracking.

## Concurrent sessions

**Builds.** Invocations sharing a generated `.project-sandbox` directory hold
its lock from rendering through image selection, so build inputs stay stable
while the builder reads them. A second lock on the runtime's image store, shared
across projects, covers cache inspection, building and image selection; builds
on one runtime queue, sessions then run concurrently.

**Image pinning.** Each session tags its image with a private
`localhost/project-sandbox-session:<random>` alias under the image lock, checks
its content identity, and deletes it at teardown. Another project moving a
shared tag can't swap or delete the session's image. Docker and Podman launch
the image ID; Apple container launches the alias. `--no-build` pins the existing
image after checking its build label against the session's options (see
[Image builds](usage.md#image-builds)).

**Cache reuse** needs matching generated inputs (including certificates and
ignore files), runtime, build identity, tag and image identity. Flavor and
project-context builds always invoke the builder, using its layer cache.

**Workspace ownership.** A `--branch` session holds an exclusive lease on its
branch/bookmark and workspace directory from setup through finalization; a
second launch for either is refused as "already in use", whatever
`--worktree-dir` or symlinked path it uses. Kept workspaces become reusable when
their session ends. Git and jj setup and finalization each take a short
repository lock. Git index locks are never removed automatically: if one
exists, the worktree is kept and the lock path reported. Stop whatever uses the
worktree, confirm the lock is stale, then remove it by hand.

These locks coordinate project-sandbox processes only, not builders invoked
outside the CLI, manual runtime commands or your own Git use. A killed CLI
releases its locks but can leave a container running; stop it before reusing
the workspace. Runtime-aware orphan recovery is future work (see
[security verification](security-verification.md#what-remains-open)).

**macOS share cache.** Container runtimes on macOS see the host through a VM
share whose metadata cache serves stale directory entries for about a second.
Git deletes `.git/worktrees` with a repository's last worktree, so a `--branch`
run started right after another could mount that deleted directory. When
project-sandbox recreates `.git/worktrees`, it waits out the cache window
(1.5 s from directory creation) before starting the container; `--verbose`
reports the wait. A Podman machine keeps stale entries for about 5 s, for any
recreated path, so with Podman every newly created `--branch` workspace waits
until 6 s after its creation. Colima hides recreated paths for about a second,
so there every new workspace waits until 1.5 s after its creation. Image builds
count towards the wait. Linux bind mounts never wait.
