# airbyte-metrics-fast2dev-ddp

Helm chart for the Fast2.Dev fork of the Airbyte Prometheus exporter.

Reads the Airbyte 2.x PostgreSQL metadata database and exposes Prometheus
metrics on port 8000. Sidecar pattern: deployed into the same `data-replication`
namespace as Airbyte, but does not modify any Airbyte workload.

Replaces the older materialized-view-based monitoring
(`services/replication/monitoring`) with a single Python exporter that runs a
few SQL queries against the airbyte DB on each scrape cycle and exposes
OpenMetrics on `:8000/metrics`.

- **Per-attempt gauges** (24h window): `airbyte_attempt_info`,
  `airbyte_attempt_volume_rows`, `airbyte_attempt_duration_seconds`,
  `airbyte_attempt_succeeded`, `airbyte_attempt_failed`, etc.
- **Per-day counters** (60d window): `airbyte_daily_total_attempts`,
  `airbyte_daily_succeeded`, `airbyte_daily_volume_rows`, etc.
- **Per-pair aggregations** (pandas, 24h window): `airbyte_pair_success_rate`,
  `airbyte_pair_volume_rows`, `airbyte_pair_duration_p95_seconds`, etc.

## Image

```text
docker.io/m7xlab/fast2dev-airbyte-metrics-fast2dev-ddp:v1.0.0
```

## Files

| File | Purpose |
|---|---|
| `Chart.yaml` | Chart metadata (name, version, appVersion). |
| `values.yaml` | Image tag, resources, DB host, ExternalSecret mapping. No passwords. |
| `templates/_helpers.tpl` | Label and selector helpers. |
| `templates/deployment.yaml` | Pod with `valueFrom.secretKeyRef` for DB credentials. |
| `templates/service.yaml` | ClusterIP 8000 with `prometheus.io/scrape=true` annotations (the Prometheus `kubernetes-service-endpoints` job). Pod annotations are left empty to avoid double-scraping. |
| `templates/externalsecret.yaml` | Pulls DB credentials from vault, creates the k8s Secret. |
| `templates/pdb.yaml` | `minAvailable: 1`. |
| `.helmignore` | Helm package excludes. |

## Credentials flow (per Fast2.Dev rules)

Airbyte already syncs Postgres credentials from vault into `Secret/airbyte-postgresql`
(ExternalSecret `hashicorp-data-replication-database-secrets`, path
`data-replication/database-secrets`). This exporter reuses that Secret:

```text
Vault (data-replication/database-secrets)
        │
        ▼  ExternalSecret/hashicorp-data-replication-database-secrets
        │
Secret/airbyte-postgresql  (username, password, database)
        │
        ▼  valueFrom.secretKeyRef
        │
exporter Pod  (AIRBYTE_DB_USER, AIRBYTE_DB_PASSWORD, AIRBYTE_DB_NAME)
```

No password is ever rendered into YAML. A dedicated ExternalSecret is optional
(`externalSecret.enabled: false` by default) so this chart does not fight
Airbyte for ownership of `airbyte-postgresql`.

## Install

```bash
helm upgrade --install airbyte-metrics-fast2dev-ddp . \
  --namespace data-replication \
  --create-namespace
```

## Verify

```bash
kubectl -n data-replication get pods -l app.kubernetes.io/name=airbyte-metrics-fast2dev-ddp
kubectl -n data-replication logs deploy/airbyte-metrics-fast2dev-ddp
kubectl -n data-replication port-forward svc/airbyte-metrics-fast2dev-ddp 8000:8000
curl -s http://localhost:8000/healthz
curl -s http://localhost:8000/metrics | head -40
```

Then in Prometheus:

```promql
up{job=~".*airbyte-metrics.*"}
```

## PromQL examples

Per-connection last-attempt info:

```promql
airbyte_attempt_info{connection_name="my-connection"} == 1
```

Volume emitted per source→destination pair over the last 24h:

```promql
sum by (source2destination_name) (airbyte_pair_volume_rows)
```

Success rate per pair:

```promql
airbyte_pair_success_rate{source_connector_name="postgres",destination_connector_name="bigquery"}
```

Per-day totals for the current + last month (the control-plane view):

```promql
sum by (day) (airbyte_daily_succeeded{connection_id="<uuid>"})
```

## Cardinality budget

- `attempt_*`: ~30 connections × ~10 attempts/day/connection × 9 gauges ≈ 2.7k series.
- `daily_*`: ~30 connections × 60 days × 5 gauges ≈ 9k series.
- `pair_*`: bounded by source×destination combinations (typically <100 pairs).

Total: ~12k series. Well within Prometheus defaults. If the Airbyte install
grows past ~100 connections, drop `attempt_failure_type` and the
`source_connector_name`/`destination_connector_name` labels from the daily
gauges to keep cardinality flat.

## Migration from the old materialized-view job

The previous `services/replication/monitoring` job (5-minute cron refresh of
`public_staging.*` materialized views) can be left running in parallel for a
1–2 week observation window. To decommission after validation:

1. Stop the `refresh-materialized-views` CronJob in `data-replication`.
2. Drop the materialized views:
   ```sql
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__attempts__mtr CASCADE;
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__jobs__mtr CASCADE;
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__actor__mtr CASCADE;
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__connection__mtr CASCADE;
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__actor_definition__mtr CASCADE;
   DROP MATERIALIZED VIEW IF EXISTS public_staging.stg_airbyte__workspace__mtr CASCADE;
   DROP SCHEMA IF EXISTS public_staging CASCADE;
   DROP SCHEMA IF EXISTS public_mart CASCADE;
   DROP SCHEMA IF EXISTS public_core CASCADE;
   ```
3. Re-point the existing Grafana dashboards in
   `platform/charts/data_services_charts/user_console/values.yaml` (Panels
   *Success Rate per Schedule*, *Replication Run Time*, *Replicated Data amount*,
   *DAG Status*) from the Postgres datasource to Prometheus, or delete the
   `fast2dev-user-console-grafana` ConfigMap entirely if the new control-plane
   owns the view.

## Notes

- **Why not ServiceMonitor?** The cluster Prometheus in `monitoring/` is
  configured with annotation-based scrape (`prometheus.io/scrape=true`),
  matching the legacy kube-prometheus-stack static scrape pattern. Only the
  Service carries the annotations so the `kubernetes-service-endpoints` job
  scrapes once; pod-level annotations would double the series.
- **Why pandas in the exporter?** Per `source→destination` success rate,
  volume totals, and p95/p99 attempt durations are pre-computed once per
  scrape cycle and exposed as separate gauges. This keeps the new control-plane
  PromQL queries cheap and avoids duplicating aggregation in two places.
- **Out of scope, flagged for follow-up:** the existing
  `fast2dev-user-console-grafana` ConfigMap inlines Postgres passwords in
  `datasources.yaml.secureJsonData.password` (around lines 1091/1106 of
  `platform/charts/data_services_charts/user_console/values.yaml`). That
  violates the no-passwords-in-rendered-yaml rule and should be migrated to
  `secureJsonData.passwordFrom` with an ExternalSecret.
- **Build:** to rebuild the image after exporter changes:
  ```bash
  cd services/replication/airbyte-metrics-fast2dev-ddp
  ./build.sh
  ```
  Bump `Chart.yaml#appVersion` and `values.yaml#image.tag` together on new releases.