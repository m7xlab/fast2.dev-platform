# Fast2.Dev dbt API Server

Serve a pre-warmed dbt project as a concurrent, multi-tenant HTTP API.

The service runs dbt commands on behalf of Airflow (or any HTTP client).
It accepts requests for run, build, test, seed, snapshot, source, etc.
over HTTP, dispatches them to a Celery worker pool, and tracks state
in Valkey so any pod can answer a status poll for a job that ran on
a different pod.

## v2 API

```
POST   /v1/runs                  # accept a run, returns 202
GET    /v1/runs/{id}             # current state
GET    /v1/runs                  # list (cursor-paginated)
GET    /v1/runs/{id}/logs        # cursor-based log tail
POST   /v1/runs/{id}/cancel      # SIGINT the dbt subprocess
POST   /v1/project/refresh       # git pull + reparse + atomic manifest swap
GET    /v1/queue/depth           # broker queue + inflight count

GET    /health/live              # cheap, always 200 unless wedged
GET    /health/ready             # 200 when manifest + Valkey are reachable
GET    /health/startup           # separate from readiness
GET    /metrics                  # Prometheus
```

The Airflow operator continues to work against the legacy
`POST /invocations` and `GET /invocations/{id}` shim, which is wired
to the same v2 service internally.

## Supported adapters

dbt-core 1.12.3 plus, on the standard image, all six adapters:

| Adapter    | Version  |
|------------|----------|
| BigQuery   | 1.12.0   |
| Snowflake  | 1.12.0   |
| Redshift   | 1.11.1   |
| Fabric     | 1.11.1   |
| Postgres   | 1.11.0   |
| DuckDB (MotherDuck) | 1.11.1 |

Build a slim image carrying only the adapters a tenant actually needs:

```
docker build --build-arg ADAPTERS="snowflake" .
```

The Postgres adapter is included because dbt-core 1.8+ no longer
bundles it. Redshift pulls it in transitively, but the explicit pin
keeps slim builds predictable.

## Architecture

```
Airflow ──▶ ClusterIP Service ──▶ API pods (thin, stateless, async)
                                            │
                                       Valkey ── queue · run state · global concurrency
                                            │
                                      Workers PULL when free  (no Service, no LB)
                                            │
                                     warm manifest (from msgpack artifact)
```

The API is a thin glue layer — accept, enqueue, read state. All
dbt execution happens in workers, which are pre-forked from a parent
that has parsed the project once. After each task the worker is
replaced, so a manifest refresh is picked up automatically.

## Configuration

Settings come from the environment. The Helm chart is the canonical
place; the most important variables:

| Variable | Default | Notes |
|---|---|---|
| `DBT_API_VALKEY_URL` | `redis://localhost:6379/0` | broker + state |
| `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` | empty (auth disabled) | set to enable |
| `DBT_API_MANIFEST_PATH` | `/data/artifacts/manifest.msgpack` | built by the parse Job |
| `DBT_API_GLOBAL_MAX_CONCURRENCY` | `16` | fleet-wide; size to your warehouse |
| `DBT_API_WORKER_CONCURRENCY` | cores-1 | per-pod slots |
| `DBT_API_MAX_QUEUE_DEPTH` | `5000` | reject with 429 past this |
| `DATA_WAREHOUSE_PLATFORM` | (none) | `bigquery`/`snowflake`/`redshift`/`fabric`/`postgres`/`motherduck` |
| `GITLINK_SECRET` | (none) | git URL the parse Job clones |

Legacy env vars (e.g. `BASIC_AUTH_USER`, `CELERY_BROKER_URL`,
`DBT_PROJECT_NAME`, `DATA_WAREHOUSE_PLATFORM`) are still honoured for
backward compatibility with the existing Helm chart.

## Local development

```
pip install -e ".[all,dev]"
python -m dbt_api_server
```

For the v1/legacy shim, the existing Airflow operator works against
this server unchanged.

## Operational notes

- **Manifest is a build artifact.** Workers do not parse; they load
  the manifest from a pre-built msgpack file. The parse Job runs as
  a Helm hook on each commit, writes the artifact, and pods pick it
  up on the next worker recycle.
- **Global concurrency is a warehouse setting, not a pod setting.**
  Set `DBT_API_GLOBAL_MAX_CONCURRENCY` to roughly your warehouse's
  realistic throughput. Past it, extra pods just move the queue
  at the warehouse and add cost.
- **Logging is structured JSON** with `run_id` correlation. Every
  log line emitted while a run is in flight carries the same
  `run_id`, including from dbt, celery, and uvicorn.
- **Health probes are distinct.** `/health/live` is always 200.
  `/health/ready` returns 503 until the manifest is loaded and
  Valkey is reachable. `/health/startup` is a separate signal that
  becomes 200 once the API has finished initialising — using it
  for the k8s startup probe stops a slow parse from triggering
  CrashLoopBackOff.
