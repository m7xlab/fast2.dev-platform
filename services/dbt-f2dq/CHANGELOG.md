# Changelog

## [v1.0.0] - 2026-11-30 — first beta release

- f2dq: data quality for dbt projects in fast2.dev (metrics, anomaly detection,
  schema changes, test history, table samples and notifications).
- Install in a dbt project's `packages.yml`:

  ```yaml
  packages:
    - tarball: https://github.com/m7xlab/dbt-f2dq/archive/refs/tags/v1.0.0.tar.gz
      name: f2dq
  ```
