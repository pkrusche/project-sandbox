#!/usr/bin/env bash
# Reclaim disk space used by the container runtimes: Apple container's image
# builder, and Docker's and Podman's unused data. Builds and e2e runs fill the
# disk over time (the Apple builder's cache alone can reach well over 100 GB).
#
# For each runtime that is on PATH and answering:
#   apple-container   container builder delete --force
#                     Removes the BuildKit builder container with its whole
#                     build cache; the next build recreates it and starts cold.
#   docker            docker system prune --all --force
#                     Removes stopped containers, unused networks, every image
#                     no container uses, and the build cache (active context).
#   podman            podman system prune --all --force
#                     The same for Podman (on macOS, its running machine).
# Running containers and the images they use are kept. Volumes are kept
# unless --volumes is given. Deleting the Apple builder interrupts a build in
# progress, so do not run this during a build or an e2e run.
#
# Usage:
#   scripts/container-system-cleanup.sh [--runtimes LIST] [--volumes]
#       [--yes] [--dry-run]
#
#   --runtimes LIST   comma-separated subset of apple-container,docker,podman
#                     (default: all three, each skipped when unavailable)
#   --volumes         also prune Docker and Podman volumes no container uses;
#                     their data is lost
#   --yes             do not ask for confirmation (required without a terminal)
#   --dry-run         print what would run, change nothing
#
# Exits 0 when every selected available runtime was cleaned, 1 when a cleanup
# command failed, 64 on bad usage.
set -euo pipefail

ALL_RUNTIMES=(apple-container docker podman)
RUNTIMES_FILTER=""
VOLUMES=0
YES=0
DRY_RUN=0

usage() { sed -n '2,${/^#/!q;p;}' "$0"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --runtimes) RUNTIMES_FILTER="${2:?--runtimes needs a value}"; shift 2 ;;
    --volumes) VOLUMES=1; shift ;;
    --yes|-y) YES=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 64 ;;
  esac
done

SELECTED=("${ALL_RUNTIMES[@]}")
if [ -n "$RUNTIMES_FILTER" ]; then
  SELECTED=()
  IFS=',' read -r -a WANTED <<<"$RUNTIMES_FILTER"
  for want in ${WANTED[@]+"${WANTED[@]}"}; do
    case "$want" in
      apple-container|docker|podman) SELECTED+=("$want") ;;
      *) echo "ERROR: unknown runtime '$want' (expected apple-container, docker or podman)." >&2; exit 64 ;;
    esac
  done
  [ ${#SELECTED[@]} -gt 0 ] || { echo "ERROR: --runtimes is empty." >&2; exit 64; }
fi

# Prints why runtime $1 cannot be cleaned, or nothing when it can.
unavailable() {
  case "$1" in
    apple-container)
      command -v container >/dev/null 2>&1 || { echo "container not on PATH"; return; }
      container system status >/dev/null 2>&1 || { echo "container services not running"; return; }
      # A table with a header row; a builder adds a row below it.
      container builder status 2>/dev/null | awk 'NR > 1 && NF' | grep -q . \
        || echo "no builder"
      ;;
    docker|podman)
      command -v "$1" >/dev/null 2>&1 || { echo "$1 not on PATH"; return; }
      "$1" info >/dev/null 2>&1 || echo "$1 engine not reachable"
      ;;
  esac
}

# Sets CMD to the cleanup command of runtime $1.
cleanup_cmd() {
  case "$1" in
    apple-container) CMD=(container builder delete --force) ;;
    docker|podman)
      CMD=("$1" system prune --all --force)
      if [ "$VOLUMES" = 1 ]; then CMD+=(--volumes); fi
      ;;
  esac
}

# Free space on the volume holding $HOME, where all runtimes keep their data.
free_space() { df -h "$HOME" 2>/dev/null | awk 'NR == 2 { print $4 " free of " $2 }'; }

PLAN=()
for rt in "${SELECTED[@]}"; do
  reason="$(unavailable "$rt")"
  if [ -n "$reason" ]; then
    echo "SKIP  $rt: $reason"
  else
    PLAN+=("$rt")
  fi
done

if [ ${#PLAN[@]} -eq 0 ]; then
  echo "Nothing to clean."
  exit 0
fi

echo "Disk: $(free_space)"
echo "Will run:"
for rt in "${PLAN[@]}"; do
  cleanup_cmd "$rt"
  printf '  %s:' "$rt"; printf ' %q' "${CMD[@]}"; echo
done
if [ "$VOLUMES" = 1 ]; then
  echo "  (--volumes: unused volumes and their data are deleted)"
fi

if [ "$DRY_RUN" = 1 ]; then
  echo "Dry run: nothing executed."
  exit 0
fi

if [ "$YES" = 0 ]; then
  if [ ! -t 0 ]; then
    echo "ERROR: not a terminal; pass --yes to confirm." >&2
    exit 64
  fi
  printf 'Proceed? [y/N] '
  read -r answer || answer=""
  case "$answer" in
    y|Y|yes|YES) ;;
    *) echo "Aborted."; exit 1 ;;
  esac
fi

overall=0
for rt in "${PLAN[@]}"; do
  cleanup_cmd "$rt"
  echo "========================================"
  echo "$rt"
  echo "========================================"
  printf '+'; printf ' %q' "${CMD[@]}"; echo
  rc=0
  "${CMD[@]}" || rc=$?
  if [ "$rc" = 0 ]; then
    echo "OK    $rt"
  else
    echo "FAIL  $rt (exit $rc)"
    overall=1
  fi
done
echo "Disk: $(free_space)"
exit "$overall"
