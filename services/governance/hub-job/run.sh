#!/bin/bash
#

set -o errexit
catch() {
    echo 'catching!'
    if [ "$1" != "0" ]; then
    # error handling goes here
    echo "Error $1 occurred on $2"
    fi
}
trap 'catch $? $LINENO' EXIT

init_version="v0.0.1"

IMAGE="docker.io/m7xlab/fast2dev-data-governance-hub:v1.0.0"

# build + push as separate steps: works with Docker and Podman
# (podman's buildx alias does not support --push).
docker build . \
  --pull \
  --tag "${IMAGE}" \
  --platform linux/amd64
docker push "${IMAGE}"
