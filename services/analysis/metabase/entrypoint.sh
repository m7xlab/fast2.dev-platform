#!/bin/bash
set -e
plugins="${MB_PLUGINS_DIR:-/plugins}"
mkdir -p "$plugins"
cp -f /opt/fast2dev/plugins/*.jar "$plugins/"
exec /app/run_metabase.sh "$@"
