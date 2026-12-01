#!/bin/bash
# Build and push the fast2dev-data-streaming image (multi-arch: linux/amd64, linux/arm64).
#
# Mirrors the pattern in services/console/ui/build.sh so deployment scripts
# can reference a stable tag.
#
# Env overrides:
#   IMAGE_REPO  default: docker.io/m7xlab/fast2dev-data-streaming
#   VERSION     default: v0.1.0
#   PLATFORMS   default: linux/amd64,linux/arm64
#   COSIGN_KEY  default: ~/.m7xlab/cosign/cosign.key (signs as m7xlab when present)
#   COSIGN_PASSWORD  read from the macOS Keychain item "m7xlab-cosign" when not set

set -o errexit
catch() {
    local rc=$1
    local line=$2
    if [ "$rc" != "0" ]; then
        echo "Error ${rc} occurred on line ${line}" >&2
    fi
}
trap 'catch $? $LINENO' EXIT

IMAGE_REPO="${IMAGE_REPO:-docker.io/m7xlab/fast2dev-data-streaming}"
VERSION="${VERSION:-v3.1.0-1.0.0}"
PLATFORMS="${PLATFORMS:-linux/amd64,linux/arm64}"
COSIGN_KEY="${COSIGN_KEY:-${HOME}/.m7xlab/cosign/cosign.key}"
COSIGN_SIGNING_CONFIG="${COSIGN_SIGNING_CONFIG:-${HOME}/.m7xlab/cosign/signing-config.json}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "${SCRIPT_DIR}"

CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
REVISION="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
ANNOTATIONS=(
    "org.opencontainers.image.title=fast2dev data-streaming"
    "org.opencontainers.image.description=Fast2.Dev data streaming engine: Apache SeaTunnel (Zeta) with CDC and warehouse connectors"
    "org.opencontainers.image.vendor=m7xlab"
    "org.opencontainers.image.authors=m7xlab <https://m7xlab.top>"
    "org.opencontainers.image.url=https://fast2.dev"
    "org.opencontainers.image.licenses=Apache-2.0"
    "org.opencontainers.image.version=${VERSION}"
    "org.opencontainers.image.revision=${REVISION}"
    "org.opencontainers.image.created=${CREATED}"
)
BUILD_ARGS=(--build-arg "VERSION=${VERSION}" --build-arg "REVISION=${REVISION}" --build-arg "CREATED=${CREATED}")
ANNOTATE_ARGS=()
for a in "${ANNOTATIONS[@]}"; do ANNOTATE_ARGS+=(--annotation "$a"); done

echo ">>> Building ${IMAGE_REPO}:${VERSION} (${PLATFORMS})"
if docker info 2>/dev/null | grep -qi buildahVersion; then
    for tag in "${VERSION}" dev-latest; do
        docker manifest rm "${IMAGE_REPO}:${tag}" >/dev/null 2>&1 || true
    done
    docker build \
        . \
        --pull \
        --platform "${PLATFORMS}" \
        "${BUILD_ARGS[@]}" \
        "${ANNOTATE_ARGS[@]}" \
        --manifest "${IMAGE_REPO}:${VERSION}"
    docker manifest annotate --index "${ANNOTATE_ARGS[@]}" "${IMAGE_REPO}:${VERSION}"
    DIGEST_FILE="$(mktemp)"
    docker manifest push --all --digestfile "${DIGEST_FILE}" "${IMAGE_REPO}:${VERSION}" "docker://${IMAGE_REPO}:${VERSION}"
    IMAGE_DIGEST="$(cat "${DIGEST_FILE}")"
    rm -f "${DIGEST_FILE}"
    docker manifest push --all "${IMAGE_REPO}:${VERSION}" "docker://${IMAGE_REPO}:dev-latest"
else
    docker buildx build \
        . \
        --pull \
        "${BUILD_ARGS[@]}" \
        "${ANNOTATE_ARGS[@]}" \
        --tag "${IMAGE_REPO}:${VERSION}" \
        --tag "${IMAGE_REPO}:dev-latest" \
        --platform "${PLATFORMS}" \
        --push
    IMAGE_DIGEST="$(docker buildx imagetools inspect "${IMAGE_REPO}:${VERSION}" --format '{{json .Manifest.Digest}}' | tr -d '"')"
fi

if [ -z "${COSIGN_PASSWORD:-}" ] && command -v security >/dev/null 2>&1; then
    COSIGN_PASSWORD="$(security find-generic-password -s "${COSIGN_KEYCHAIN_SERVICE:-m7xlab-cosign}" -a "${USER}" -w 2>/dev/null || true)"
    [ -n "${COSIGN_PASSWORD}" ] && export COSIGN_PASSWORD
fi

if [ -f "${COSIGN_KEY}" ] && [ -z "${COSIGN_PASSWORD:-}" ] && [ ! -t 0 ]; then
    echo ">>> WARNING: no COSIGN_PASSWORD (env or Keychain) and no terminal, image NOT signed" >&2
elif [ -f "${COSIGN_KEY}" ]; then
    echo ">>> Signing ${IMAGE_REPO}@${IMAGE_DIGEST} as m7xlab"
    DOCKER_CONFIG="${COSIGN_DOCKER_CONFIG:-${HOME}/.m7xlab/cosign/registry-auth}" cosign sign --yes --recursive \
        --key "${COSIGN_KEY}" \
        --signing-config "${COSIGN_SIGNING_CONFIG}" \
        -a signer=m7xlab \
        "${IMAGE_REPO}@${IMAGE_DIGEST}"
else
    echo ">>> WARNING: ${COSIGN_KEY} not found, image NOT signed" >&2
fi

echo ">>> Done. Pushed:"
echo "    ${IMAGE_REPO}:${VERSION}"
echo "    ${IMAGE_REPO}:dev-latest"
