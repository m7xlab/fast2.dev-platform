#!/bin/bash
# Bake the bundled f2dc / f2dq demo sites at image build time.
#
# Usage: build_local_demo_sites.sh <output-root>
#
# Writes:
#   <output-root>/f2dc_demo/  — data catalog site for the demo project
#   <output-root>/f2dq_demo/  — data quality site for the demo project
#
# The demo project is synthesized by ``demo.synth.write_demo`` (manifest +
# catalog, no warehouse) and rendered in-process by the two site builders.
# The runtime router serves these from /app/static/sites_built/ at
# /f2dc/built/<name>/ and /f2dq/built/<name>/.
set -o errexit

OUT_ROOT="${1:?usage: build_local_demo_sites.sh <output-root>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GOV_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

mkdir -p "${OUT_ROOT}"

PYTHONPATH="${GOV_DIR}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${OUT_ROOT}" "${GOV_DIR}" <<'PY'
import sys
from pathlib import Path

from demo.synth import write_demo
from f2dq_site.builder import build as f2dq_build

out_root = Path(sys.argv[1])
gov_dir = Path(sys.argv[2])
work = out_root / ".demo-project"
proj, meta = write_demo(work)

# f2dc is no longer server-rendered: the baked artefact is the external
# data payload + static api/v1 tree produced by the in-app engine
# (app.f2dc_engine). The React SPA fetches it from /api/f2dc/...; the
# baked copy keeps /f2dc/built/demo/api/v1/ browsable on a cold cluster.
sys.path.insert(0, str(gov_dir.parent))
from app.f2dc_engine.generate import generate as f2dc_generate

f2dc = f2dc_generate(proj, out_dir=out_root / "f2dc_demo", project_name="f2dc_demo")
f2dq = f2dq_build(proj, out_dir=out_root / "f2dq_demo")

# The synthesized project itself is scaffolding, not part of the shipped site.
import shutil
shutil.rmtree(work, ignore_errors=True)

print(f">>> f2dc demo payload: {f2dc.summary['files']} files -> {f2dc.out_dir}")
print(f">>> f2dq demo site: {f2dq['pages']} pages -> {f2dq['site_dir']}")
PY

echo ">>> bundled demo sites staged under ${OUT_ROOT}:"
ls -1 "${OUT_ROOT}"
