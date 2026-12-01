# fast2dev-cicd-runner

One image for every step of the dbt CI/CD pipelines (`f2d-dbt-branch`, `f2d-dbt-pr`,
`f2d-dbt-main`). It is built `FROM fast2dev-dbt-workflow-core` (dbt 1.10, the dbt Fusion
binary `dbtf` used for SQL lint, all four warehouse adapters, dbt-bouncer, DataHub,
gcloud) and adds yamllint,
kubectl, yq and the `fast2dev-ci` CLI.

The WorkflowTemplates live in
`platform/charts/data_services_charts/argo_workflows/workflow_templates/`; each
template step is one `fast2dev-ci` subcommand:

| Command | Step |
|---|---|
| `prepare` | clone the data repo, write `.f2d/changes.json`, output `projects` |
| `lint yaml` / `lint sql` | yamllint on the project YAML / `dbtf lint` (rules from the project `.sqlfluff`) on the changed SQL |
| `quality` | `dbt parse` + dbt-bouncer |
| `tags` | resolve changed files to DAGs, output `dags` and `skip` |
| `airflow deploy --env e2e\|prod` | Airflow variables, manifest, rendered DAGs, push to the DAG repo |
| `e2e run` / `e2e label` / `e2e teardown` | run e2e DAGs in waves, label BigQuery datasets, remove everything |
| `refresh` | full-refresh changed incremental models |
| `governance` | DataHub ingest (when `DATAHUB_ENABLED`) |
| `console-sync` | ask the control plane to refresh catalog (f2dc) and quality (f2dq) |
| `notify` | exit-handler summary |

## E2E settings

Each project sets them in `dbt_airflow_variables.yml`; unset keys take the default.

| Key | Default | Effect |
|---|---|---|
| `E2E_MODE_EMPTY` | `True` | `dbt run --empty`: models are built with zero rows, sources are read with zero rows |
| `SOURCE_E2E_TABLESAMPLE` | `False` | 1% source samples. Only used when `E2E_MODE_EMPTY` is `False`; an empty run never builds them |
| `DATA_QUALITY_FORCE_E2E` | `False` | Keep the f2dq package in E2E. It is kept automatically when models, tests or macros call f2dq code (`f2dq.` macros or tests, f2dq generic tests, `ref('f2dq_…')`); `f2dq_*` meta keys do not count |
| `DBT_MODEL_SHARDING` | `True` | One Airflow task per model; `False` runs the models as one batch |
| `DBT_MODEL` | `True` | Run the models |
| `EXTRA_E2E_POOL` | `False` | Run E2E tasks in the separate E2E pool |

The project macro `macros/set_data_tablesample.sql` points a source at its sample only when the sample table exists.

Data catalog and data quality are owned by the control plane console; the CI never
runs `f2dq` and strips it from `packages.yml` for its own runs.

## Environment

Comes from the `fast2dev-argo-workflows-secrets` secret (`envFrom`):
`DATA_WAREHOUSE_PLATFORM` plus the warehouse credentials, `AIRFLOW_URL`,
`AIRFLOW_USER`, `AIRFLOW_PASSWORD`, `DAG_REPO_PUSH`, `PRIVATE_ACCESS_NAME`,
`PRIVATE_ACCESS_TOKEN`, `GIT_PROVIDER`, optional `DATAHUB_GMS_URL`/`DATAHUB_GMS_TOKEN`
and `CONSOLE_API_URL`, `CONSOLE_OIDC_TOKEN_URL`, `CONSOLE_CI_CLIENT_ID`,
`CONSOLE_CI_CLIENT_SECRET`. The DAG repo SSH key is mounted at `/etc/f2d/ssh/id_rsa`.

## Development

```bash
pip install -e '.[test]'
pytest
```

## Operations

### Runner image is set in exactly one place

`platform/charts/data_services_charts/argo_workflows/workflow_templates/values.yaml`
(`images.runner.repository` / `images.runner.tag`). Images must be under
`docker.io/m7xlab/fast2dev-`; the installer
(`platform/deployers/services/data_services/3.0_data_cicd_workflows.py`)
refuses to deploy if `images.runner`/`images.bi` point anywhere else.

To change the runner image, edit that `values.yaml` and upgrade — do not use
`--reuse-values` with `--set images.*`, which persists the override into the
release's stored values and silently re-injects it on the next upgrade.

### Clearing a zombie workflow holding the pipeline mutex

Each pipeline serializes on `f2d-dbt-<pipeline>-{{workflow.parameters.lock}}`.
A workflow stuck in a non-terminal phase (`Running`, `Pending`) — e.g. one that was
`Stop`-shutdown while its exit-handler pod was failing to pull an image — keeps the
mutex forever and starves every later run on the same lock.

```bash
export KUBECONFIG=$HOME/.kube/config
NS=data-cicd-workflows

# 1. See non-terminal workflows and who is holding the lock.
kubectl get workflows -n $NS \
  --field-selector=status.phase!=Succeeded --field-selector=status.phase!=Failed

# 2. Delete only the stuck one (this releases its mutex). Prefer the graceful
#    path first: `argo delete <name> -n $NS`, which waits for the exit handler.
kubectl delete workflow <stuck-name> -n $NS
```

Guard rails: never delete a workflow in `Running` phase that is actually making
progress, and confirm the stuck run's `status.message` is not a transient
`ImagePullBackOff` you would rather fix first. Deleting a workflow does not undo
Airflow DAGs it already published; `f2d-e2e-teardown` only runs on success, so a
deleted failed run leaves e2e artefacts behind by design (see the PR template's
`exit-handler` comment).

### TTL / podGC

All three pipelines already set `ttlStrategy` (24h after success, 72h after
failure) and `podGC: OnPodSuccess`. Note that `archiveLogs: true` currently makes
the archiver fail on this cluster (`failed to archive workflow: session proxy is
closed`), which requeues archiving forever and therefore leaves completed
Workflows in the namespace well past their TTL. Until that artifact-repository
connection is fixed, prune finished runs manually:

```bash
# Completed runs older than 7 days (adjust the selector as needed).
kubectl get workflows -n $NS \
  --field-selector=status.phase=Succeeded --field-selector=status.phase=Failed -o name \
  | xargs -r kubectl delete -n $NS --ignore-not-found
```
