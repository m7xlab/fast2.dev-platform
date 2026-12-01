#!/bin/bash
# Build and push the fast2dev Airbyte CDK versions sidecar.
#
# Env overrides:
#   IMAGE_REPO  default: docker.io/m7xlab/fast2dev-airbyte-cdk-versions
#   VERSION     default: v1.0.0
#   PLATFORMS   default: linux/amd64

set -o errexit

IMAGE_REPO="${IMAGE_REPO:-docker.io/m7xlab/fast2dev-airbyte-cdk-versions}"
VERSION="${VERSION:-v1.0.0}"
PLATFORMS="${PLATFORMS:-linux/amd64}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "${SCRIPT_DIR}"

echo ">>> Building ${IMAGE_REPO}:${VERSION} (${PLATFORMS})"
docker buildx build \
    . \
    --pull \
    --tag "${IMAGE_REPO}:${VERSION}" \
    --platform "${PLATFORMS}" \
    --push

echo ">>> Done. Pushed ${IMAGE_REPO}:${VERSION}"
