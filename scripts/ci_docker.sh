#!/usr/bin/env bash
# ci_docker.sh - run one CI command inside the LazyOwn sandbox image.
#
# Single home for the CI-in-docker contract: every .github/workflows job
# that needs host parity builds this image once (GHA layer cache when
# running on Actions) and executes its checks inside the container, so
# the local loop and CI share the exact dependency set. Build locally:
#
#   scripts/ci_docker.sh 'ruff check .'
#   scripts/ci_docker.sh 'pytest -q'
set -euo pipefail

IMAGE="${LAZYOWN_CI_IMAGE:-lazyown-sandbox:ci}"
COMMAND="${1:?usage: scripts/ci_docker.sh '<command inside /app>'}"

BUILD_ARGS=(-f Dockerfile.sandbox -t "$IMAGE")
if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    BUILD_ARGS+=(--cache-from type=gha --cache-to type=gha,mode=max)
fi
BUILD_ARGS+=(.)
BUILD_LOG="$(mktemp)"
if ! docker build "${BUILD_ARGS[@]}" > "$BUILD_LOG" 2>&1; then
    tail -20 "$BUILD_LOG"
    rm -f "$BUILD_LOG"
    exit 1
fi
rm -f "$BUILD_LOG"

docker run --rm --entrypoint bash --ulimit nofile=65536:65536 -v "$PWD:/app" -w /app "$IMAGE" -c '
  git config --global --add safe.directory /app 2>/dev/null || true
  '"$COMMAND"'
'
