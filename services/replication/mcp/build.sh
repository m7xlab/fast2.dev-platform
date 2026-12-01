#!/bin/bash
set -euo pipefail

version="v1.0.0"

podman build . \
  --pull \
  --tag docker.io/m7xlab/fast2dev-airbyte-mcp:${version} \
  --platform linux/amd64
podman push docker.io/m7xlab/fast2dev-airbyte-mcp:${version}
