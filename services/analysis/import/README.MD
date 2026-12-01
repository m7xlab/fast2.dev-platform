# fast2dev-analysis-import

One image for the `f2d-bi-sync` WorkflowTemplate. It installs the `fast2dev-bi`
CLI, dbt 1.10 (all four warehouse adapters), the Lightdash CLI, and `dbt-metabase`.

```
fast2dev-bi --mode validate|deploy --project-dir <dir>
```

| Mode | Lightdash | Superset / Metabase |
|---|---|---|
| `validate` (PR) | preview or `lightdash validate` | `dbt compile` only |
| `deploy` (main) | `lightdash deploy` (create when `DATA_ANALYSIS_PROJECT=true`) | push metadata |

`DATA_ANALYSIS_PROJECT` empty/false skips the step. `true` creates a BI project;
any other value is treated as an existing Lightdash project UUID.

`f2dq` is stripped from `packages.yml` — quality belongs to the console.

## Environment

From `fast2dev-argo-workflows-secrets` / the settings ConfigMap:

- `DATA_ANALYSIS_PLATFORM`, `DATA_WAREHOUSE_PLATFORM`
- dbt compile/run uses `GCP_SA_SECRET` (deploy SA)
- Superset/Metabase connections use `GCP_DATA_ANALYSIS_SA_SECRET` (falls back to `GCP_SA_SECRET`)
- `LIGHTDASH_URL` / `LIGHTDASH_API_KEY`, or `SUPERSET_*`, or `METABASE_*`

## Development

```bash
pip install -e '.[test]'
pytest
```
