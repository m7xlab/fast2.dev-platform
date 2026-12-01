#!/bin/sh
# Renders config templates (${VAR} from the environment) into the SeaTunnel config dir, then starts a cluster node.
set -eu

ROLE="${1:-master}"
CONF_DIR="${SEATUNNEL_HOME:-/opt/seatunnel}/config"
TEMPLATE_DIR="${SEATUNNEL_CONFIG_TEMPLATE_DIR:-/opt/seatunnel/config-template}"

if [ -d "$TEMPLATE_DIR" ]; then
  for file in "$TEMPLATE_DIR"/*; do
    [ -f "$file" ] || continue
    awk '{
      out = ""; rest = $0
      while (match(rest, /\$\{[A-Z][A-Z0-9_]*\}/)) {
        name = substr(rest, RSTART + 2, RLENGTH - 3)
        out = out substr(rest, 1, RSTART - 1) ((name in ENVIRON) ? ENVIRON[name] : substr(rest, RSTART, RLENGTH))
        rest = substr(rest, RSTART + RLENGTH)
      }
      print out rest
    }' "$file" > "$CONF_DIR/$(basename "$file")"
  done
fi

case "$ROLE" in
  master|worker) exec "${SEATUNNEL_HOME:-/opt/seatunnel}/bin/seatunnel-cluster.sh" -r "$ROLE" ;;
  *) exec "$@" ;;
esac
