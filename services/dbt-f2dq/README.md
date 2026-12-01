<p align="center">
  <img src="static/lineage_graph.png" alt="f2dq lineage" width="640"/>
</p>

<h1 align="center">f2dq — fast2.dev Data Quality for dbt</h1>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-1.1.1-2563eb"/>
  <img alt="dbt" src="https://img.shields.io/badge/dbt--core-%3E%3D1.0%2C%3C2.0-ff694b?logo=dbt&logoColor=white"/>
  <img alt="dbt_utils" src="https://img.shields.io/badge/dbt__utils-1.4.1-ff694b"/>
  <img alt="license" src="https://img.shields.io/badge/license-Apache--2.0-16a34a"/>
  <img alt="platform" src="https://img.shields.io/badge/part%20of-fast2.dev-7c3aed"/>
</p>

**f2dq** is the data quality engine of the **fast2.dev Data Development Platform**. It is a dbt package that lives inside your dbt project and, on every run, measures your tables, detects anomalies and schema changes, and stores test history — all as plain tables in your own warehouse. The fast2.dev console reads these results and shows them as a data quality dashboard next to your models, lineage and catalog.

## ✨ What it does

| | Feature | What you get |
|---|---|---|
| 📈 | **Metrics** | Row count, freshness, nulls, distinct values, min/max/avg and more, per table and per column, over time |
| 🚨 | **Anomaly detection** | z-score based alerts when a metric moves outside its normal range |
| 🧬 | **Schema changes** | Columns added, removed or changed type, tracked per run |
| 🧪 | **Test history** | Every dbt test result saved, so you see flaky and failing tests over time |
| 🔍 | **Table samples** | Small samples of monitored tables for quick inspection |
| 🧹 | **Macros** | Cleaning, deduplication, normalization and regex validation helpers you can use in your own models |

## 🧩 How it fits in fast2.dev

```
dbt project ──► Airflow DAG ──► models ──► f2dq_quality_checks ──► warehouse (f2dq schemas)
                                                                          │
                                         fast2.dev console ◄──────────────┘
                                         (Data Quality dashboard, alerts)
```

- Enable it per project with `DATA_QUALITY: 'True'` in `dbt_airflow_variables.yml`.
- The platform adds the `f2dq_quality_checks` task to the DAG; it runs after your models.
- CI and BI sync strip f2dq automatically — quality runs only in orchestration.

## 🚀 Quick start

**1. Add the package** to `packages.yml` (tarball form — required by the Airflow DAG build):

```yaml
packages:
  - tarball: https://github.com/m7xlab/dbt-f2dq/archive/refs/tags/v1.0.0.tar.gz
    name: f2dq
```

> **TODO:** switch to the GitHub release URL once dbt-f2dq is published on GitHub.

```bash
dbt deps
```

**2. Configure** in `dbt_project.yml`:

```yaml
models:
  my_project:
    staging:
      +meta:
        f2dq_monitored: true
        f2dq_time_filter: created_at
  f2dq:
    +schema: data_quality_my_project
    internal:
      +schema: data_quality_my_project

vars:
  f2dq:save_test_history: true
  f2dq:store_table_samples: true
```

**3. Turn it on** in `dbt_airflow_variables.yml`:

```yaml
DATA_QUALITY: 'True'
```

**4. Try it locally:**

```bash
dbt run --select package:f2dq
```

## ⚙️ Configuration

Model keys — set under `+meta` (preferred on dbt 1.12+), `config.meta` or model config:

| Key | Purpose |
|---|---|
| `f2dq_monitored` | Monitor this model |
| `f2dq_time_filter` | Timestamp column used to bucket metrics (`null` = whole table) |
| `f2dq_metrics_groups` / `f2dq_metrics` | Which metrics to compute |
| `f2dq_columns` | Limit column-level metrics to these columns |
| `f2dq_anomaly_detector` | Anomaly detection settings (e.g. z-score threshold) |
| `f2dq_owners` | Owners notified about alerts |

Vars use the `f2dq:<name>` namespace, e.g. `f2dq:save_test_history`, `f2dq:store_table_samples`.

### Retention

`f2dq:retention_days` (default `null` = keep everything; projects created by the fast2.dev console set `180`) bounds how much history the package keeps. After every `dbt run` or `dbt build` that builds f2dq models, an `on-run-end` hook deletes rows older than that many days from the accumulating tables:

| Table | Age column |
|---|---|
| `f2dq_base_metrics` | `computed_on` |
| `f2dq_z_score` | `computed_on` |
| `f2dq_schema_changes` | `detected_time` |
| `f2dq_columns_over_time` | `detected_time` (the latest snapshot is always kept) |
| `f2dq_test_history` | `run_at` |

`f2dq_metrics`, `f2dq_anomalies` and `f2dq_alerts` are built from these tables, so they shrink with them; `f2dq_table_samples` is rebuilt on every run. Runs that don't build an f2dq model skip the hook. Set the var to `null` or `0` to keep history forever. Keep it at least as long as `f2dq:anomaly_detection_look_back_days`.

Default schemas are `f2dq` (public) and `f2dq_internal`; override under `models.f2dq`.

## 📦 Artefacts

Exports are written to `target/f2dq/`: `overview.json`, `monitored.json`, `alerts.json`, `tests_history.json`, `table_samples.json`. The fast2.dev console reads them to build the dashboard.

## 🛠️ Development

```bash
git clone git@github.com:m7xlab/dbt-f2dq.git
```

> The repository is self-hosted and can be slow to respond — give clone and `dbt deps` a moment.

For local work on the package, point a project at your checkout:

```yaml
packages:
  - local: /path/to/dbt-f2dq
```

Integration tests live in `integration_tests/`. See [CHANGELOG.md](CHANGELOG.md) for release notes.

## 🙏 Credits

Licensed under the [Apache License 2.0](LICENSE). Upstream re_data attribution: see [NOTICE](NOTICE).
