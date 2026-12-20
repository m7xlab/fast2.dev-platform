# Airflow 3.2.2 (Fast2.dev orchestration image)

Airflow 3 image for the Fast2.dev data-orchestration Helm release. Forks
`apache/airflow:3.2.2-python3.11` and layers:

- Google Cloud SDK (`gcloud` + `gke-gcloud-auth-plugin`) and standalone `kubectl`
  with patched-Go builds (CVE-2025-68121 remediation).
- Python 3.11 toolchain + `lsyncd` + `inotify-tools` for DAG worktree → dbt sync.
- OS library upgrades (`libgnutls30`, `libssl3`, `openssl`) for CVE remediation.
- The Fast2.dev package-manager plugin: a FastAPI router (`plugins/package_manager/api.py`)
  + FAB-auth dependency (`plugins/package_manager/auth.py`) + the built React UI
  bundle (Vite + TypeScript) at `/package-manager/`.
- `requirements_main.txt` pinned provider set, `requirements_extra.txt` with
  `pandas`. `dbt-core==1.12.3` and `dbt-bigquery==1.12.0` ship in the image
  for downstream DAGs that pull dbt deps at runtime via `install-runtime-packages.sh`.

## Build

```bash
./build.sh
```

Builds and pushes `docker.io/m7xlab/fast2dev-orchestration-airflow:v3.4.0-1.1.0`
for `linux/arm64`.

## Layer order (from `docker history`)

Base image → `USER 0` → gcloud install → kubectl install → apt
(python3.11, git, lsyncd, inotify-tools, libopenmpi-dev, libgnutls/openssl
upgrades) → `lsyncd.conf.lua` → requirements files → `install-runtime-packages.sh`
→ NodeSource Node.js 22 install → `COPY plugins/package_manager` →
`WORKDIR /opt/airflow/plugins/package_manager/ui` → `npm ci && npm run build`
→ `USER 50000` → `pip install -r requirements_main.txt && pip check` →
`pip install -r requirements_extra.txt && pip check`.

## Plugin

`plugins/package_manager/__init__.py` registers via Airflow 3's plugin
hooks: `fastapi_apps` for the API + static bundle serving, `external_views`
for the sidebar nav link. Auth comes from `airflow.providers.fab.www.auth`
(`has_access_view`). No Flask, no `appbuilder_views` — Airflow 3 split the
webserver into api-server (FastAPI) + React UI.

See `plugins/package_manager/README.md` for the plugin's full docs (endpoints,
RBAC, restart mechanism).

## License

Licensed under the [Apache License 2.0](https://github.com/m7xlab/fast2.dev-platform/blob/main/LICENSE). Copyright 2026 M7XLab.
