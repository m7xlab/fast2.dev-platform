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

repo_root="$(git rev-parse --show-toplevel)"
version="$(python3 -c "import yaml,sys; print(next(s['version'] for s in yaml.safe_load(open(sys.argv[1]))['services'] if s['slug']=='console-idp'))" "${repo_root}/services.yaml")"

docker buildx build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-console-idp:${version} \
  --tag docker.io/m7xlab/fast2dev-console-idp:latest \
  --platform linux/amd64 \
  --push
