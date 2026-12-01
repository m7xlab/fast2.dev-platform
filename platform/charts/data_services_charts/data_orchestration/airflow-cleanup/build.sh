#!/bin/bash
set -euo pipefail

VERSION="${1:-latest}"
REGISTRY="${REGISTRY:-docker.io/m7xlab}"
IMAGE_NAME="${IMAGE_NAME:-fast2dev-airflow-cleanup}"

if [ -z "${REGISTRY}" ]; then
  echo "ERROR: REGISTRY env var not set."
  echo "  export REGISTRY=docker.io/m7xlab"
  exit 1
fi

echo "Building ${REGISTRY}/${IMAGE_NAME}:${VERSION}"

MAX_ATTEMPTS=3
ATTEMPT=1
while [ $ATTEMPT -le $MAX_ATTEMPTS ]; do
  echo "Building and pushing Docker image (attempt $ATTEMPT/$MAX_ATTEMPTS)..."
  if docker buildx build \
    --platform linux/amd64,linux/arm64 \
    -t "${REGISTRY}/${IMAGE_NAME}:${VERSION}" \
    -t "${REGISTRY}/${IMAGE_NAME}:latest" \
    --push \
    .; then
    echo "Done: ${REGISTRY}/${IMAGE_NAME}:${VERSION}"
    echo "Done: ${REGISTRY}/${IMAGE_NAME}:latest"
    exit 0
  fi
  if [ $ATTEMPT -lt $MAX_ATTEMPTS ]; then
    echo "Push failed, retrying in 10 seconds..."
    sleep 10
  fi
  ATTEMPT=$((ATTEMPT + 1))
done

echo "ERROR: Failed to push image after $MAX_ATTEMPTS attempts"
exit 1
