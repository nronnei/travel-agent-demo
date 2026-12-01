#!/usr/bin/env bash
# Build the production images for this machine's architecture.
# Usage: scripts/docker-build.sh [tag] [--push]
set -euo pipefail
cd "$(dirname "$0")/.."

REGISTRY="${REGISTRY:-localhost:5001}"
TAG="${1:-latest}"
PUSH="${2:-}"

for app in api web langgraph; do
  image="${REGISTRY}/travel-agent-${app}:${TAG}"
  echo "==> Building ${image}"
  docker build --target runtime \
    -f "apps/${app}/Dockerfile" -t "${image}" .
  if [[ "${PUSH}" == "--push" ]]; then
    docker push "${image}"
  fi
done
