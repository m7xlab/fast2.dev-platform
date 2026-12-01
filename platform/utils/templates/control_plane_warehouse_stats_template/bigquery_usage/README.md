# bigquery_usage

BigQuery FinOps marts for the Fast2.Dev control plane `/stats` page, built on
[bqbooster/dbt_bigquery_monitoring](https://hub.getdbt.com/bqbooster/dbt_bigquery_monitoring/latest/).

Run it with `python scripts/run_monitoring.py [dbt command]` (default `build`). The script reads the
settings below from the environment, turns them into typed `--vars`, decodes the service account key and
runs `dbt deps` when packages are missing.

| Variable | Required | Meaning |
|---|---|---|
| `FAST2DEV_BQ_PROJECT` | yes | Project the jobs run in and the marts are written to |
| `FAST2DEV_BQ_REGION` | yes | BigQuery region, e.g. `europe-north1` |
| `FAST2DEV_BQ_DATASET` | no | Output dataset prefix, default `fast2dev_monitoring` |
| `FAST2DEV_DBT_SA_EMAIL` | yes | Service account to impersonate (dbt-sa) |
| `FAST2DEV_GCP_SA_SECRET_FILE` | no | Base64 key of the impersonating account, default `/fast2dev/secrets/bigquery/DBT_DEPLOY_GCP_SA_SECRET` |
| `FAST2DEV_REPORT_TIME_ZONE` / `_LABEL` | no | Customer time zone, reported next to Billing (Pacific) |
| `FAST2DEV_PER_BILLED_TB_PRICE` | no | On-demand price per TB billed, default 6.25 |
| `FAST2DEV_USE_FLAT_PRICING` | no | `true` for capacity (slot) pricing |
| `FAST2DEV_LOOKBACK_WINDOW_DAYS` | no | Default 30 |
| `FAST2DEV_BILLING_EXPORT_ENABLED` / `_PROJECT` / `_DATASET` / `_TABLE` | no | Cloud Billing detailed export; enables the spend marts |
| `FAST2DEV_BILLING_EXPORT_PROJECT_IDS` | no | Comma-separated projects taken from the billing export, default `FAST2DEV_BQ_PROJECT`. Applies to the marts and the package billing models (both read the `fast2dev_bq_billing_export` view) |
| `FAST2DEV_AUDIT_LOGS_ENABLED` / `_PROJECT` / `_DATASET` / `_TABLE` | no | BigQuery audit-log sink |

Marts (`<dataset>_bigquery_usage`):

| Model | Needs billing export |
|---|---|
| `fast2dev_bq_daily_spend`, `fast2dev_bq_weekly_spend`, `fast2dev_bq_weekly_kpi` | yes |
| `fast2dev_bq_model_costs_daily`, `fast2dev_bq_user_costs_daily`, `fast2dev_bq_storage_by_dataset` | no |

The impersonated account needs BigQuery Data Viewer on the billing export and audit-log datasets, and
BigQuery Resource Viewer (jobs and storage metadata) on the warehouse project.
