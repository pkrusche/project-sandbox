# Sourced helper: prepare the in-repo e2e scratch directories owner-only.
#
# Container suites keep temporary projects under <repo>/.project-sandbox so
# runtime build VMs can read them. The launcher refuses private state below a
# group- or world-writable ancestor, so with a umask such as 002 the first
# suite that creates these directories would break later suites (host-locks).
#
# Usage: . scripts/e2e-scratch.sh && prepare_e2e_scratch "$ROOT"

prepare_e2e_scratch() {
  local root="$1" dir
  for dir in "$root/.project-sandbox" "$root/.project-sandbox/e2e" \
    "$root/.project-sandbox/verify-timeout"; do
    if [ -L "$dir" ]; then
      echo "ERROR: $dir is a symlink; remove it and retry." >&2
      return 1
    fi
    if [ -e "$dir" ] && [ ! -O "$dir" ]; then
      echo "ERROR: $dir is not owned by you (a container runtime may have" \
        "created it as root). It is normally empty: rmdir it and retry." >&2
      return 1
    fi
    (umask 077 && mkdir -p "$dir")
    chmod go-w "$dir"
  done
}
