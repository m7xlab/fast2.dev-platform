# Changelog

## [1.1.2](https://github.com/m7xlab/fast2.dev-platform/compare/orchestration-airflow-v1.1.1...orchestration-airflow-v1.1.2) (2026-12-30)


### Bug Fixes

* **deps:** bump base images and bundled tools ([#132](https://github.com/m7xlab/fast2.dev-platform/issues/132)) ([ddc8dbb](https://github.com/m7xlab/fast2.dev-platform/commit/ddc8dbb977c7999558a0550665e81621da676c49))

## [1.1.1](https://github.com/m7xlab/fast2.dev-platform/compare/orchestration-airflow-v1.1.0...orchestration-airflow-v1.1.1) (2026-12-28)


### Bug Fixes

* **deps:** upgrade platform services to the latest upstream versions (1.7.6) ([#114](https://github.com/m7xlab/fast2.dev-platform/issues/114)) ([0f8eb4e](https://github.com/m7xlab/fast2.dev-platform/commit/0f8eb4efe2797bcdce46ddcf77ee9ba6abe760f9))

## [1.1.0](https://github.com/m7xlab/fast2.dev-platform/compare/orchestration-airflow-v1.0.0...orchestration-airflow-v1.1.0) (2026-12-14)


### Features

* MotherDuck as a data warehouse ([#28](https://github.com/m7xlab/fast2.dev-platform/issues/28)) ([aa97b76](https://github.com/m7xlab/fast2.dev-platform/commit/aa97b76dc95bebcc4fe331c2c66db5c945484f41))

## 3.0.0 — Airflow 2 → 3 plugin port (2026-08-30)

### Breaking changes
- **Base image** bumped from `apache/airflow:2.11.2-python3.11` to
  `apache/airflow:3.2.2-python3.11`. Airflow 3 dropped `airflow.www.auth`
  and `airflow.www.app`; FAB provider owns those modules now.
- **Package-manager plugin ported from Flask to FastAPI.** Endpoints, RBAC,
  token semantics, and the rolling-restart mechanism are unchanged. The
  webserver is gone — Airflow 3 ships `api-server` (FastAPI) plus a React UI.
  - Old Flask plugin (`__init__.py` with `PackageManagerView` /
    `flask_blueprints` / `appbuilder_views`) is replaced by a `fastapi_apps`
    plugin entry that mounts both the JSON API (`/package-manager/api/*`)
    and the built React bundle (`/package-manager/`) as static assets.
  - `templates/package_manager/list_packages.html` is preserved as a Flask-era
    leftover and not referenced by either `__init__.py` or `api.py`; it can
    be deleted if you confirm no other consumer depends on it.
- **Provider pins bumped** to versions that ship with / are compatible with
  Airflow 3.2.2:
  - `apache-airflow-providers-google` 17.1.0 → 22.4.0
  - `apache-airflow-providers-airbyte` 5.2.3 → 6.0.1
  - `apache-airflow-providers-dbt-cloud` 4.4.2 → 4.9.3
  - `apache-airflow-providers-cncf-kubernetes` 10.13.0 → 10.21.1
  - `apache-airflow-providers-snowflake` 6.5.2 → 6.16.1
  - `apache-airflow-providers-fab` 3.8.0 ← **new (FAB provider owns auth)**
- **Kubernetes client range** widened: `>=35.0.0,<36.0.0` →
  `>=35.0.0,<37.0.0,!=36.0.0` (cncf-kubernetes 10.21.x constraint).
- **`connexion[swagger-ui]<3.0` pin removed** — the Airflow 3 api-server is
  FastAPI-native; connexion is no longer a hard dependency.
- **`dbt-core==1.12.3` + `dbt-bigquery==1.12.0` ship in the image.** Airflow 2
  installed dbt only at runtime via `install-runtime-packages.sh`. Airflow 3's
  pin set is protobuf-tolerant (1.12.x resolves cleanly with `protobuf==6.33.6`),
  so the most-recent dbt is safe to bake in for downstream DAGs.
- **`fastapi>=0.110,<1.0` added** to `requirements_main.txt` — the plugin
  imports FastAPI directly for the router + `StaticFiles` mount.

### New build steps
- **Node.js 22** (NodeSource apt repo) installed to build the package-manager
  React UI (`npm ci --no-audit --no-fund && npm run build`).
- **`inotify-tools`** apt package added (used by lsyncd config).
- **`NODE_MAJOR=22`** ARG exposed for future bumps.

### Managed components
- `MANAGED_COMPONENTS` in `k8s_rollout.py` now includes `dag-processor`
  (Airflow 3 addition). `webserver` is gone (replaced by `api-server`,
  which is intentionally NOT restarted by package-manager — runtime deps
  come through the api-server pod's existing image, not via the ConfigMap).

### Verification
- Plugin loads: package-manager menu link visible in Airflow 3 UI nav.
- All 7 API endpoints respond (packages list, status, generate_token,
  add/remove/update/rollback) with FAB-authenticated sessions.
- React bundle loads at `/package-manager/` (Vite build → `dist/index.html`
  + `dist/assets/index.js`).
