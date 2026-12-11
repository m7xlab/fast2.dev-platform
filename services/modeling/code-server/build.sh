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

docker buildx build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-modeling-code-server:v4.150.0-1.0.0 \
  --platform linux/amd64 \
  --push
