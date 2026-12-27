# Changelog

## [1.1.3](https://github.com/m7xlab/fast2.dev-platform/compare/dbt-runner-v1.1.2...dbt-runner-v1.1.3) (2026-12-27)


### Bug Fixes

* **cicd-runner:** build on dbt-workflow-core v1.1.0 so dbt-duckdb is installed ([#99](https://github.com/m7xlab/fast2.dev-platform/issues/99)) ([c73fb15](https://github.com/m7xlab/fast2.dev-platform/commit/c73fb152773971f4297302d4081e98fce511f001))

## [1.1.2](https://github.com/m7xlab/fast2.dev-platform/compare/dbt-runner-v1.1.1...dbt-runner-v1.1.2) (2026-12-18)


### Bug Fixes

* **orchestration:** install the released dbt runner in Airflow ([#46](https://github.com/m7xlab/fast2.dev-platform/issues/46)) ([137cfdd](https://github.com/m7xlab/fast2.dev-platform/commit/137cfdd2cd2e403d321b0be80714a0409c742ffe))

## [1.1.1](https://github.com/m7xlab/fast2.dev-platform/compare/dbt-runner-v1.1.0...dbt-runner-v1.1.1) (2026-12-18)


### Bug Fixes

* **dbt-runner:** keep dependencies through nested ephemeral models ([#44](https://github.com/m7xlab/fast2.dev-platform/issues/44)) ([69db213](https://github.com/m7xlab/fast2.dev-platform/commit/69db213726d6bee429d63748e11c53d884221ea7))

## [1.1.0](https://github.com/m7xlab/fast2.dev-platform/compare/dbt-runner-v1.0.0...dbt-runner-v1.1.0) (2026-12-14)


### Features

* MotherDuck as a data warehouse ([#28](https://github.com/m7xlab/fast2.dev-platform/issues/28)) ([aa97b76](https://github.com/m7xlab/fast2.dev-platform/commit/aa97b76dc95bebcc4fe331c2c66db5c945484f41))

## [1.0.2] - 2026-12-11

- Bash operator: the dbt hook and warehouse secrets are set up when a task
  runs, not when the DAG loads. An unknown warehouse type now fails the task
  with a clear error instead of leaving it rescheduling until a timeout.

## [1.0.1] - 2026-12-11

- MotherDuck as a data warehouse: `DATA_WAREHOUSE_PLATFORM: motherduck` is
  accepted, and the bash operator exports `MOTHERDUCK_TOKEN` from
  `/fast2dev/secrets/motherduck`.

## [1.0.0] - 2026-11-30 — first beta release

- `fast2dev-dbt-runner`: Airflow 3 library that reads a dbt 1.12
  `manifest.json` and builds DAGs for the fast2.dev data platform.
- Operators for `k8s`, `gke`, `bash` and `api` run modes.
