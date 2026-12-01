# GKE operator — ephemeral cluster secret delivery (design)

Status: **design / future track** — the near-term cleanup below is done; the improved
delivery is not implemented yet.

## What the `gke` operator is

The `gke` dbt operator mode is **not** in-cluster execution. It creates a **temporary,
dedicated GKE cluster** in the target GCP project, runs the dbt workload on it, then
destroys it. It is meant for huge or fully-isolated workloads that should not share the
platform cluster.

DAG task chain (`template_dbt_project_dag_gke.py`):

```
create_cluster >> show_input_data >> <dbt task graph> >> delete_cluster
```

Because the cluster is ephemeral, anything pushed into it (secrets included) lives only
for the job's lifetime and dies with `delete_cluster`. That property is what makes
Airflow-pushed, temporary secret delivery a good fit rather than a compromise.

## What is public (no secret needed)

- **Image**: `docker.io/m7xlab/fast2dev-dbt-workflow-core` (public Docker Hub) — default in
  `IMAGE` (see control-plane `dbt_init/templates/gke_dbt_airflow_variables.yml.j2`).
- **Python packages**: public pypi.org.

So **no image-pull secret is required**.

## The only secrets that matter

DAG-level + project-level secrets, delivered via the "dbt airflow secret file"
(`*_dbt_airflow_variables.yml.j2`, rendered by control-plane `dbt_init` into the
per-project Airflow Variable `GKE_SECRETS_DBT_PRJ_<NAME>`).

**Today:** these are read by `define_env_variables()` and injected into the pod as
`env_vars`. Downside: values land in the pod spec / `kubectl describe` / child-process env.

## Proposed improvement (Airflow-pushed, ephemeral)

Reuse the two hooks that already exist in the code:

1. **`create_secret_task` slot** (the node just removed for the dead image-pull secret):
   repurpose it to push the rendered dbt secret file into the temporary cluster as a real
   k8s `Secret`.
2. **`secrets=[]`** in `dbt_manifest_parser_gke_operator.py` (currently empty): fill it with
   an Airflow `Secret(...)` that mounts that Secret into the dbt pod — `envFrom` or a mounted
   file — instead of inlining values as `env_vars`.

Flow becomes: push secret → run → `delete_cluster` destroys the Secret with the cluster.
Secrets never sit as plain env in the pod spec, and the Airflow Variable goes back to being
config only (cluster shape, DAG flags, image tag).

### GCP creds specifically

Prefer **GKE Workload Identity** for the warehouse (BigQuery) SA: bind the dbt pod's KSA to a
GCP SA in the target project so the pod authenticates via the metadata server — **no keyfile
shipped at all**. GCP **Secret Manager + Secrets Store CSI driver** is the native option for
the non-GCP secrets if/when central management across many client clusters is wanted.

## Touch points when implementing

- `services/orchestration/orchestrator/template_dbt_project_dag_gke.py` — re-add a
  `create_secret_task` that renders the dbt secret file (not an image-pull secret); re-wire
  `create_cluster >> create_secret_task >> show_input_data`.
- `services/cicd/runner/src/fast2dev_ci/airflow/templates/template_dbt_project_dag_gke.py` — same.
- `services/dbt/workflow-runner/fast2dev_dbt_runner/dbt_manifest_parser_gke_operator.py` — fill
  `secrets=[...]` to mount the Secret; keep no `image_pull_secrets` (public image).
- control-plane `dbt_init` — render the secret file as the source for the pushed Secret.

## Isolation note

Every deployment is fully isolated — no shared/global `fast2dev-*` project is used. This design
keeps that property: the temporary cluster, its Secret, and the (optional) Workload Identity
binding all live in the target deployment's own project.
