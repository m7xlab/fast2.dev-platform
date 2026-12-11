# Changelog

## [1.0.1] - 2026-12-11

- MotherDuck as a data warehouse: `DATA_WAREHOUSE_PLATFORM: motherduck` is
  accepted, and the bash operator exports `MOTHERDUCK_TOKEN` from
  `/fast2dev/secrets/motherduck`.

## [1.0.0] - 2026-11-30 — first beta release

- `fast2dev-dbt-runner`: Airflow 3 library that reads a dbt 1.12
  `manifest.json` and builds DAGs for the fast2.dev data platform.
- Operators for `k8s`, `gke`, `bash` and `api` run modes.
