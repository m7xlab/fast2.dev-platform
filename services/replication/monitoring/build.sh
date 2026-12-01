#!/bin/bash
set -euo pipefail

catch() {
  rc=$?
  if [ "$rc" != "0" ]; then
    echo "Error $rc on line $LINENO"
  fi
}
trap 'catch $? $LINENO' EXIT

version="v1.0.0"

docker buildx build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-replication-monitoring:${version} \
  --platform linux/amd64 \
  --push