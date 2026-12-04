#!/usr/bin/env bash
# build-local.sh — LOCAL build of the hermes-vibe image (docker or podman).
#
# Nothing required besides a container engine and PyPI access: the
# `mistral-vibe` pin is read from image/Dockerfile, there is no duplicated
# version in this script.
#
#   bash image/build-local.sh                     # marty314/hermes-vibe:v3.2.0
#   IMAGE=myorg/hermes-vibe TAG=dev bash image/build-local.sh
#   ENGINE=podman bash image/build-local.sh
#
# Publishing: the local tag is not pushed anywhere. After validation, push
# explicitly with YOUR credentials (no credential is stored here):
#
#   docker login ghcr.io                       # or docker.io, your account
#   docker tag marty314/hermes-vibe:v3.2.0 ghcr.io/<you>/hermes-vibe:v3.2.0
#   docker push ghcr.io/<you>/hermes-vibe:v3.2.0
#
# In a cluster, the reference upstream build goes through kaniko (infra k8s.git,
# hermes/vibe-image/build.sh): no docker daemon required on the workers.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCKERFILE="$ROOT/image/Dockerfile"

IMAGE="${IMAGE:-marty314/hermes-vibe}"
ENGINE="${ENGINE:-}"

# Effective pin of the Dockerfile (single source of truth for the tag).
PIN="$(grep -oE 'mistral-vibe==[0-9]+(\.[0-9]+)+' "$DOCKERFILE" | head -1 | sed 's/.*==//')"
[ -n "$PIN" ] || { echo "build-local: mistral-vibe pin not found in $DOCKERFILE" >&2; exit 1; }

VIBE_VERSION="${VIBE_VERSION:-$PIN}"
TAG="${TAG:-v$VIBE_VERSION}"

# A tag that does not match the pin would produce an image that lies about its
# contents (the Dockerfile's `vibe --version` guard would reject it anyway,
# so we might as well fail here with a clear message).
if [ "$VIBE_VERSION" != "$PIN" ]; then
  echo "build-local: VIBE_VERSION=$VIBE_VERSION != Dockerfile pin $PIN" >&2
  echo "build-local: align the pin in image/Dockerfile and run again" >&2
  exit 1
fi

# Engine: explicit ENGINE, otherwise docker, otherwise podman.
if [ -z "$ENGINE" ]; then
  if command -v docker >/dev/null 2>&1; then
    ENGINE=docker
  elif command -v podman >/dev/null 2>&1; then
    ENGINE=podman
  else
    echo "build-local: neither docker nor podman in PATH" >&2
    exit 1
  fi
fi
command -v "$ENGINE" >/dev/null 2>&1 || { echo "build-local: $ENGINE not found" >&2; exit 1; }

echo "build-local: $ENGINE → $IMAGE:$TAG (mistral-vibe pin $PIN, context $ROOT)"
# Context = repository root: the Dockerfile reads assets/vibe/ and plugin.yaml.
"$ENGINE" build -f "$DOCKERFILE" -t "$IMAGE:$TAG" "$ROOT"

echo "build-local: image ready → $IMAGE:$TAG"
echo "build-local: quick check:"
echo "  $ENGINE run --rm $IMAGE:$TAG /opt/hermes-vibe/venv/bin/vibe --version"
echo "build-local: not pushed (see the header for the procedure with your credentials)."
