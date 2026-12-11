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

airflow_version='3.4.1-python3.11'
airflow_version_short=$(echo $airflow_version | cut -d '-' -f 1)

echo "Building Airflow version: $airflow_version_short"
echo "Base Image: $airflow_version"

docker buildx build . \
  --pull \
  --build-arg BASE_AIRFLOW_IMAGE="apache/airflow:${airflow_version}" --build-arg AIRFLOW_VERSION="${airflow_version_short}" \
  --tag docker.io/m7xlab/fast2dev-orchestration-airflow:v${airflow_version_short}-1.0.0 \
  --platform linux/amd64 \
  --push
