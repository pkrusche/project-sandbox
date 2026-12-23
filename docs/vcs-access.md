# VCS access inside the sandbox

`--vcs-access full|read-only|hidden` controls runtime access to existing `.git`
and `.jj` metadata. The default is `full`.

```bash
project-sandbox --vcs-access read-only --agent bash /path/to/project python:3.12-slim
project-sandbox --vcs-access hidden --branch task --agent claude /path/to/project python:3.12-slim
```

| Mode | Metadata inside the sandbox | Source files |
| --- | --- | --- |
| `full` | Read/write access with protections for repository config, Git hooks and Git info | Writable |
| `read-only` | Read-only mounts over existing root metadata, worktree pointer files, shared jj stores, and Git backends/common directories | Writable |
| `hidden` | Empty read-only mounts over existing root metadata; no external metadata mounts | Writable |

## Choosing a mode

Choose the mode for the task and the level of access you want to grant:

- Use `full` when the agent needs to stage, commit, or otherwise modify the
  existing Git or jj metadata from inside the sandbox. Container runtimes and
  `chroot` mount `.git/hooks/` and `.git/info/` read-only, and do the same for
  the internal Git backend of a non-colocated jj repository. The launcher protects repository
  config with read-only file binds or immutable flags where supported and
  restores changed files from a private baseline when the last full session ends.
  See [repository config protection](security.md#repository-config-protection).
- Use `read-only` when the agent needs to inspect existing history or metadata
  but should not modify it. The repository contents remain visible.
- Use `hidden` when the agent only needs to work on files and should not see
  existing VCS metadata through the runtime mounts. It may not be able to use
  Git or jj inside the sandbox.

All three modes leave project files writable, including agent and IDE
configuration. Review the resulting changes and select other sandbox options,
such as network access and credential forwarding, for your scenario. See
[security](security.md) for their limits. The VCS mode does not isolate
changes from other host processes.

Hidden mode hides the contents, not necessarily the existence of a `.git` or
`.jj` path. Git/jj commands can report an invalid or unavailable repository.
Agents must edit files without using VCS commands in this mode.

With `--branch`, the host creates the worktree/workspace before launch and
captures changes after the container exits: Git commits dirty files; jj
snapshots and advances the session bookmark. Neither path merges changes into
the main working copy. Existing failure/`--keep-workspace` retention applies.
Restricted sessions record the initial root metadata layout; newly introduced,
removed, or type-changed root metadata prevents automatic capture and leaves
the workspace for inspection. Restricted sessions also refuse capture when the
agent left a `.git` or `.jj` anywhere below the workspace root, because host
tools or editors could later open that repository and run its configuration.

`hidden --branch` is the strongest mode: the agent never sees the repository's
metadata, and the host records the result from metadata the agent couldn't
change. The agent can't use Git or jj inside the session.

Without `--branch`, there is no automatic commit/snapshot. The user reviews and
records changes in the original working copy. Existing uncommitted work is
not separated from agent edits by these modes.

## Inspection in read-only mode

Git receives `GIT_OPTIONAL_LOCKS=0` to avoid optional index refresh writes.
Operations requiring metadata writes, including commits, staging and checkout,
fail. jj normally snapshots on command execution; use `--ignore-working-copy`
for inspection, understanding that it shows the previously recorded revision,
not freshly edited files. These environment/command settings are convenience
hints; the read-only mounts enforce the restriction.

## Supported layouts and runtimes

- Docker and Podman support root metadata directories and Git worktree pointer
  files.
- Apple container supports directory metadata. Restricted sessions whose root
  `.git` is a file, including Git `--branch` jobs, are rejected because they need
  file bind mounts. Use Docker/Podman for those layouts. jj `--branch` jobs with
  directory `.jj` metadata can use Apple container.
- Chroot, symlinked metadata, and existing nested repositories/submodules
  are rejected in restricted modes. They require additional mount handling.
  Metadata trees containing symlinks are rejected too: a read-only mount would
  not protect a symlink target elsewhere in the writable workspace.
  Hard-linked metadata files are also rejected because an alias outside the
  read-only mount could remain writable. Local clones sharing object files
  through hardlinks need an independent copy before using restricted modes.
- Extra mounts cannot overlap the workspace, expose workspace/metadata aliases,
  or override protected mount targets. Mount forms the parser cannot fully
  inspect are rejected. Control characters in metadata mount paths are
  unsupported. On Docker and Podman, a comma in a metadata mount path is
  written as a quoted CSV field and the launcher checks that the argument
  parses back to the same mount. No live roundtrip with a comma path has
  been run, and a project whose own path contains a comma is refused. Apple
  `container` rejects commas.

Hidden mask sources are private directories outside the repository. The CLI
removes them after the session. With Colima, and with Podman on macOS, they live
under the state root (`vcs-masks`) because the VM may not share `$TMPDIR`.

## Scope and remaining risks

This is protection for existing runtime-mounted metadata, not sanitization of
an already contaminated repository or a complete host-execution boundary.
Start from trusted metadata. Other host processes or concurrent `full` sessions
can still modify shared metadata; restricted mounts do not provide a snapshot.

`.gitattributes`, `.gitmodules`, `.gitignore`, hook/helper scripts in the working
tree, and other tracked configuration remain visible and editable. In
particular, `.gitattributes` can select an existing configured filter or diff
driver, and a trusted filter or diff driver may reference a script the agent
can edit. Host Git commands run by project-sandbox, including automatic
finalization, disable repository hooks and fsmonitor and commit with
`--no-verify`, but filter and diff drivers and Git signing programs still run.
Those commands can therefore still execute workspace-controlled code through
such a driver. Your own host Git commands run hooks as usual. Review such
changes before ordinary host VCS operations.

Paths absent at launch are not created or reserved on the host. An agent can
create new repositories in writable paths, including previously absent `.git`
or `.jj` paths. Branch finalization in restricted modes rejects changes to the
root metadata layout and nested repositories. `full --branch` finalization
validates the branch metadata pointers before host capture and skips capture
when another active full session has modified protected repository config.
Review workspace contents before opening newly created nested repositories.

Branch sessions derive metadata sources and destinations from the main checkout
and the session workspace. Kept workspaces must still point at their original
store or Git worktree entry. A refusal names the pointer and expected path.
For a Git worktree, inspect the pointer and use `git worktree repair <workspace>`
from the main checkout. For a jj workspace, preserve any unsnapshotted work,
run `jj workspace forget <workspace-name>` from the main checkout, and move
the old workspace aside before retrying. Restore a changed jj `git_target`
from known-good metadata before running jj against the store.

In-place read-only sessions support linked Git worktrees and secondary jj
workspaces with absolute or relative metadata pointers. A Git worktree entry
must point back at the checkout and its common directory must own that entry.
Pointer-derived mounts must expose a Git directory or jj store and cannot
overlap host credentials, launcher state or container system paths.

Builds and image contents are outside this switch: a Dockerfile or base image
may already contain copies of repository history elsewhere. Hidden runtime
mounts do not erase those copies, strip history from build inputs, or prevent
an agent with network access from obtaining another clone.

See [security](security.md) and the outstanding VCS hardening tasks in
[roadmap](../ROADMAP.md#vcs-defaults-and-isolated-host-capture).
