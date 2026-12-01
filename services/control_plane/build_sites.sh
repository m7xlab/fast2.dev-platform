#!/bin/bash
# Build and push the fast2dev-control-plane image (multi-arch).
#
# Difference from build.sh:
#   * Strips down the governance tree to the four packages the image
#     needs (``site_assets``, ``f2dc_site``, ``f2dq_site``, ``demo`` +
#     the ``scripts/`` helper), then copies them into
#     ``services/control_plane/governance/`` so the Dockerfile's
#     ``COPY governance/...`` instructions resolve against the existing
#     ``services/control_plane/`` build context (no context change
#     required — fewer surprises for ``docker buildx``).
#   * The pre-rendered demo sites land under
#     ``/app/static/sites_built/`` and are served at
#     ``/f2dc/built/<name>/`` + ``/f2dq/built/<name>/``.
#   * Same registry as build.sh; same tag pattern.
#
# Env overrides:
#   IMAGE_REPO  default: docker.io/m7xlab/fast2dev-control-plane
#   VERSION     default: dev-v0.1.25
#   PLATFORMS   default: linux/amd64
#   SKIP_STAGE  default: 0. Set to 1 to skip the governance staging
#               step (useful when iterating on the Dockerfile only).

set -o errexit
catch() {
    local rc=$1
    local line=$2
    if [ "$rc" != "0" ]; then
        echo "Error ${rc} occurred on line ${line}" >&2
    fi
}
trap 'catch $? $LINENO' EXIT

IMAGE_REPO="${IMAGE_REPO:-docker.io/m7xlab/fast2dev-control-plane}"
VERSION="${VERSION:-v1.0.0}"
PLATFORMS="${PLATFORMS:-linux/amd64}"
SKIP_STAGE="${SKIP_STAGE:-0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GOV_ROOT="$(cd "${SCRIPT_DIR}/../governance" && pwd)"
STAGE_DIR="${SCRIPT_DIR}/governance"

stage_governance() {
    # The governance packages (``site_assets``, ``f2dc_site``,
    # ``f2dq_site``, ``demo`` + ``scripts/``) are now committed source
    # living directly in ``services/control_plane/governance/`` so the
    # Dockerfile's ``COPY governance/...`` instructions resolve against
    # the CP build context. Nothing to stage by default.
    #
    # Only fill in a package from ``services/governance/`` when it is
    # missing here. We deliberately never wipe: this tree is source, not
    # scratch space (it used to be disposable staging and would be
    # removed on exit — that would now destroy the catalog sources).
    mkdir -p "${STAGE_DIR}"
    for sub in site_assets f2dq_site demo scripts; do
        if [ ! -d "${STAGE_DIR}/${sub}" ] && [ -d "${GOV_ROOT}/${sub}" ]; then
            cp -a "${GOV_ROOT}/${sub}" "${STAGE_DIR}/${sub}"
            echo ">>> filled missing governance package: ${sub}"
        fi
    done
    echo ">>> governance packages:"
    ls -1 "${STAGE_DIR}"
}

cleanup() {
    # Intentionally a no-op: ``services/control_plane/governance/`` is
    # committed source and must never be deleted by the build.
    :
}
trap 'catch $? $LINENO; cleanup' EXIT

if [ "${SKIP_STAGE}" != "1" ]; then
    stage_governance
fi

cd "${SCRIPT_DIR}"

echo ">>> Building ${IMAGE_REPO}:${VERSION} (${PLATFORMS})"
echo ">>> Build context: ${SCRIPT_DIR}"
docker buildx build \
    "${SCRIPT_DIR}" \
    --pull \
    --tag "${IMAGE_REPO}:${VERSION}" \
    --tag "${IMAGE_REPO}:dev-latest" \
    --platform "${PLATFORMS}" \
    --push

echo ">>> Done. Pushed:"
echo "    ${IMAGE_REPO}:${VERSION}"
echo "    ${IMAGE_REPO}:dev-latest"