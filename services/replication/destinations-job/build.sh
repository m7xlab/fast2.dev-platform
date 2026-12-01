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

docker build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-replication-destinations:${version} \
  --platform linux/amd64
docker push docker.io/m7xlab/fast2dev-replication-destinations:${version}
