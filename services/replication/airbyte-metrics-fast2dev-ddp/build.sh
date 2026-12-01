#!/bin/bash
# Build and push the Fast2.Dev Airbyte Prometheus exporter.
#
# Env overrides:
#   IMAGE_REPO  default: docker.io/m7xlab/fast2dev-airbyte-metrics-fast2dev-ddp
#   VERSION     default: v1.0.0
#   PLATFORMS   default: linux/amd64

set -o errexit
catch() {
    local rc=$1
    local line=$2
    if [ "$rc" != "0" ]; then
        echo "Error ${rc} occurred on line ${line}" >&2
    fi
}
trap 'catch $? $LINENO' EXIT

IMAGE_REPO="${IMAGE_REPO:-docker.io/m7xlab/fast2dev-airbyte-metrics-fast2dev-ddp}"
VERSION="${VERSION:-v1.0.7}"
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
