#!/usr/bin/env bash
# Automated release script for project-sandbox.
#
# Steps:
#   1. Verify the working copy is clean.
#   2. Run Ruff, ty, and pytest checks (including container tests).
#   3. Confirm the end-to-end tests were run.
#   4. Confirm / bump the version and record the bump in version control.
#   5. Create a GitHub release and tag via the gh CLI.
#   6. Build the wheel and source distribution.
#   7. Publish to test.pypi.org (requires user confirmation).
#   8. Publish to pypi.org (requires user confirmation).
#
# Progress is tracked in .release-status/ (git-ignored) so that you can
# resume after a failed step without re-running earlier ones.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

STATUS_DIR="$ROOT/.release-status"
mkdir -p "$STATUS_DIR"

die() { echo "ERROR: $*" >&2; exit 1; }

# --- arg parsing loop ---

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            echo "Usage: $0 [--help]"
            echo "Automated release script for project-sandbox."
            echo
            echo "Steps:"
            echo "  1. Verify the working copy is clean."
            echo "  2. Run Ruff, ty, and pytest checks (including container tests)."
            echo "  3. Confirm the end-to-end tests were run."
            echo "  4. Confirm / bump the version and record the bump in version control."
            echo "  5. Create a GitHub release and tag via the gh CLI."
            echo "  6. Build the wheel and source distribution."
            echo "  7. Publish to test.pypi.org (requires user confirmation)."
            echo "  8. Publish to pypi.org (requires user confirmation)."
            exit 0
            ;;
        *)
            die "Unknown argument: $1"
            ;;
    esac
done

# ── helpers ──────────────────────────────────────────────────────────────────

step_done() { [[ -f "$STATUS_DIR/$1" ]]; }
mark_done() { touch "$STATUS_DIR/$1"; }

confirm() {
    local prompt="$1"
    local reply
    read -r -p "$prompt [y/N] " reply
    case "$reply" in
        y|Y) return 0 ;;
        *) return 1 ;;
    esac
}

prompt_token() {
    local registry="$1"
    local token

    read -r -s -p "    $registry token: " token
    echo >&2
    [[ -n "$token" ]] || die "$registry token must not be empty."
    printf '%s' "$token"
}

is_jj_repo() {
    command -v jj &>/dev/null && jj root &>/dev/null 2>&1
}

# A non-colocated jj repo has no .git directory, so git (and gh, which shells
# out to git to resolve the repository) must be pointed at jj's backing git
# store. This is applied per call rather than exported, so that subprocesses
# such as the test suite still see their own repositories.
REPO_GIT_DIR=""
if is_jj_repo && ! git rev-parse --git-dir &>/dev/null; then
    REPO_GIT_DIR="$(jj git root)"
fi

with_repo_git_dir() {
    if [[ -n "$REPO_GIT_DIR" ]]; then
        GIT_DIR="$REPO_GIT_DIR" "$@"
    else
        "$@"
    fi
}

record_version_bump() {
    local version="$1"
    local message="Bump version to $version"

    if is_jj_repo; then
        jj describe -m "$message"
        jj new
        echo "    Described jj change: $message"
    else
        git add -- pyproject.toml uv.lock
        git commit -m "$message"
        echo "    Created Git commit: $message"
    fi
}

# ── working-copy cleanliness check ───────────────────────────────────────────

check_clean() {
    # Prefer jj when the repo is managed by Jujutsu.
    if is_jj_repo; then
        # in jj we check that the current revision is empty and the parent revision
        # is immutable and bookmarked as main
        if [[ -z "$(jj log -r '@ & empty()' --no-graph --template 'commit_id')" ]]; then
            echo "Working copy has uncommitted changes (jj):" >&2
            jj status >&2
            die "Commit or stage changes before releasing."
        fi
        if [[ -z "$(jj log -r '@- & main & main@origin & immutable()' \
            --no-graph --template 'commit_id')" ]]; then
            die "The parent revision must be immutable main and pushed to origin."
        fi
    else
        # for git we check the working copy is clean and that we're on
        # branch main, which is in sync with origin/main
        if [[ -n "$(git status --porcelain)" ]]; then
            echo "Working copy has uncommitted changes (git):" >&2
            git status --short >&2
            die "Commit or stage changes before releasing."
        fi
        if [[ "$(git branch --show-current)" != "main" ]]; then
            die "Releases must be made from the main branch."
        fi
        if ! git show-ref --verify --quiet refs/remotes/origin/main; then
            die "origin/main is not available. Fetch from origin before releasing."
        fi
        if [[ "$(git rev-parse HEAD)" != "$(git rev-parse refs/remotes/origin/main)" ]]; then
            die "The main branch must be pushed to and in sync with origin/main."
        fi
    fi
}

# ── step 1: working copy clean (always checked) ───────────────────────────────

echo "==> [1/8] Checking working copy is clean …"
check_clean
mark_done "01-clean"
echo "    OK"

# extract commit ID from git or jj - depending on whether we have a .jj directory
if is_jj_repo; then
    COMMIT_ID=$(jj log -r @ -n 1 --no-graph --template 'commit_id')
else
    COMMIT_ID=$(git rev-parse HEAD)
fi

# ── step 2: run checks ────────────────────────────────────────────────────────

if ! step_done "02-checks-${COMMIT_ID}"; then
    echo "==> [2/8] Running Ruff, ty, and pytest (including container tests) …"
    "$ROOT/scripts/check-ruff.sh"
    uv run ty check
    PROJECT_SANDBOX_CONTAINER_TESTS=1 uv run pytest -q
    mark_done "02-checks-${COMMIT_ID}"
    echo "    OK"
fi

# ── step 3: confirm end-to-end tests ──────────────────────────────────────────

if ! step_done "02-e2e-confirmed-${COMMIT_ID}"; then
    echo "==> [3/8] Confirming end-to-end verification"
    if ! confirm "    Have you run scripts/run_all_supported_e2e_tests.sh on every available runtime?"; then
        die "Run scripts/run_all_supported_e2e_tests.sh (with the local services it needs) before releasing."
    fi
    mark_done "02-e2e-confirmed-${COMMIT_ID}"
    echo "    End-to-end test run confirmed."
fi

# ── step 4: version bump ──────────────────────────────────────────────────────

if ! step_done "03-version"; then
    CURRENT_VERSION=$(uv version --short)
    echo "==> [4/8] Version bump"
    echo "    Current version: $CURRENT_VERSION"
    read -r -p "    Bump (major/minor/patch/alpha/beta/rc/post/dev; blank to keep): " VERSION_BUMP

    if [[ -n "$VERSION_BUMP" ]]; then
        case "$VERSION_BUMP" in
            major|minor|patch|stable|alpha|beta|rc|post|dev) ;;
            *) die "Unknown version bump '$VERSION_BUMP'." ;;
        esac
        uv version --bump "$VERSION_BUMP"
        NEW_VERSION=$(uv version --short)
        record_version_bump "$NEW_VERSION"
        echo "    Updated project version to $NEW_VERSION."
        echo "    Push the version bump, then re-run this script."
        exit 0
    fi

    NEW_VERSION="$CURRENT_VERSION"

    # Record the resolved version for later steps.
    echo "$NEW_VERSION" > "$STATUS_DIR/version"
    mark_done "03-version"
    echo "    Version: $NEW_VERSION"
fi

RELEASE_VERSION=$(cat "$STATUS_DIR/version")

# ── step 5: GitHub release ────────────────────────────────────────────────────

if ! step_done "04-gh-release"; then
    if ! command -v gh &>/dev/null; then
        die "'gh' CLI not found. Install it from https://cli.github.com/ and authenticate."
    fi

    RELEASE_TAG="v$RELEASE_VERSION"
    if remote_tag=$(with_repo_git_dir git ls-remote --exit-code --tags origin "refs/tags/$RELEASE_TAG" 2>&1); then
        die "GitHub tag $RELEASE_TAG already exists."
    else
        status=$?
        if [[ $status -ne 2 ]]; then
            echo "$remote_tag" >&2
            die "Could not check whether GitHub tag $RELEASE_TAG exists."
        fi
    fi

    if release_lookup=$(with_repo_git_dir gh api "repos/{owner}/{repo}/releases/tags/$RELEASE_TAG" 2>&1); then
        die "GitHub release $RELEASE_TAG already exists."
    elif ! grep -q 'HTTP 404' <<<"$release_lookup"; then
        echo "$release_lookup" >&2
        die "Could not check whether GitHub release $RELEASE_TAG exists."
    fi

    echo "==> [5/8] Creating GitHub release $RELEASE_TAG …"
    with_repo_git_dir gh release create "v$RELEASE_VERSION" \
        --title "v$RELEASE_VERSION" \
        --generate-notes
    mark_done "04-gh-release"
    echo "    GitHub release v$RELEASE_VERSION created."
fi

# ── step 6: build distributions ───────────────────────────────────────────────

if ! step_done "05-build"; then
    echo "==> [6/8] Building wheel and source distribution …"
    rm -rf "$ROOT/dist"
    uv build
    mark_done "05-build"
    echo "    Build artifacts in dist/:"
    ls dist/
fi

# ── step 7: publish to TestPyPI ───────────────────────────────────────────────

if ! step_done "06-testpypi"; then
    echo
    echo "==> [7/8] Publish to test.pypi.org"
    ls dist/
    if confirm "    Publish the above artifacts to test.pypi.org?"; then
        TEST_PYPI_TOKEN=$(prompt_token "TestPyPI")
        UV_PUBLISH_TOKEN="$TEST_PYPI_TOKEN" \
            uv publish --publish-url https://test.pypi.org/legacy/ dist/*
        unset TEST_PYPI_TOKEN
        mark_done "06-testpypi"
        echo "    Published to test.pypi.org."
    else
        echo "    Skipped. Re-run the script to retry."
        exit 0
    fi
fi

# ── step 8: publish to PyPI ───────────────────────────────────────────────────

if ! step_done "07-pypi"; then
    echo
    echo "==> [8/8] Publish to pypi.org"
    ls dist/
    echo "    WARNING: This is the public PyPI registry. Packages cannot be deleted."
    if confirm "    Publish the above artifacts to pypi.org?"; then
        PYPI_TOKEN=$(prompt_token "PyPI")
        UV_PUBLISH_TOKEN="$PYPI_TOKEN" uv publish dist/*
        unset PYPI_TOKEN
        mark_done "07-pypi"
        echo "    Published to pypi.org."
    else
        echo "    Skipped. Re-run the script to retry."
        exit 0
    fi
fi

# ── done ──────────────────────────────────────────────────────────────────────

echo
echo "Release v$RELEASE_VERSION complete."
echo "You may remove .release-status/ to reset the release state:"
echo "  rm -rf .release-status/"
