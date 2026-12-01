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

dbt_init_version="v1.0.0"

docker build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-dbt-controller:${dbt_init_version} \
  --platform linux/amd64
docker push docker.io/m7xlab/fast2dev-dbt-controller:${dbt_init_version}
