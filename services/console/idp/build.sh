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

keycloak_version="v26.8.2"

docker buildx build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-console-idp:${keycloak_version}-1.0.0 \
  --tag docker.io/m7xlab/fast2dev-console-idp:latest \
  --platform linux/amd64 \
  --push
