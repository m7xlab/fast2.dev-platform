#!/bin/bash
set -o errexit
IMAGE_REPO="${IMAGE_REPO:-docker.io/m7xlab/fast2dev-k8s-toolbox}"
VERSION="${VERSION:-v1.0.0}"
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
docker build . --pull --platform linux/amd64 --tag "${IMAGE_REPO}:${VERSION}"
docker push "${IMAGE_REPO}:${VERSION}"
