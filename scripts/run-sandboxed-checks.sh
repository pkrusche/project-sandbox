#!/usr/bin/env bash
# Run the checks that must pass inside a project-sandbox container: Ruff
# formatting, Ruff lint, ty, and pytest. They need no container runtime, so an
# agent can run them in its sandbox before handing work back.
#
# Every check runs even when an earlier one fails; the exit status is non-zero
# when any failed, and a summary lists each result.
#
# Real-container unit tests stay off unless PROJECT_SANDBOX_CONTAINER_TESTS=1 is
# set; scripts/run_all_supported_e2e_tests.sh sets it when it calls this script
# on the host.
#
# Usage:
#   scripts/run-sandboxed-checks.sh [PYTEST-ARGS...]
#
# Arguments go to pytest (default: -q), for example `-n auto --dist loadfile`
# or `-k merge`.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  sed -n '2,17p' "$0"
  exit 0
fi

command -v uv >/dev/null 2>&1 || {
  echo "ERROR: uv not found on PATH." >&2
  exit 64
}

PYTEST_ARGS=("$@")
[ ${#PYTEST_ARGS[@]} -gt 0 ] || PYTEST_ARGS=(-q)

NAMES=()
CODES=()

check() {
  local name="$1"
  shift
  echo "==> $name"
  printf '+'; printf ' %q' "$@"; echo
  local rc=0
  "$@" || rc=$?
  NAMES+=("$name")
  CODES+=("$rc")
  echo
}

check "ruff format" uv run ruff format --check .
check "ruff lint" uv run ruff check .
check "ty" uv run ty check
check "pytest" uv run pytest "${PYTEST_ARGS[@]}"

echo "Summary"
overall=0
for i in "${!NAMES[@]}"; do
  if [ "${CODES[$i]}" = 0 ]; then
    printf '  PASS %s\n' "${NAMES[$i]}"
  else
    printf '  FAIL %s  (exit %s)\n' "${NAMES[$i]}" "${CODES[$i]}"
    overall=1
  fi
done
exit "$overall"
