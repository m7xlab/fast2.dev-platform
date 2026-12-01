# dbt data models: context for AI reviewers and coding agents

This file is read by the PR Agent on every pull request and by coding agents
working in this repository. Keep it short and factual; update it in the same
pull request that changes a convention.

## What this repository is

- dbt projects for the data warehouse. The warehouse connection of each
  project is set in its `profiles.yml`.
- Each top-level folder is a separate dbt project.
- Runs on the **fast2.dev** platform: dbt-core **1.x** (not dbt v2),
  orchestrated by Airflow. Airflow DAGs are generated from two files in each
  project: `dbt_airflow_variables.yml` and `dynamic_dag_config.yml`.

## How models are built in production (read this before reviewing)

- `dynamic_dag_config.yml` defines one or several Airflow DAGs for a dbt
  project.
- **A DAG builds the models that carry one of its `DBT_TAGS`, plus all their
  parents.** Tags decide where a model belongs; a model without a tag that
  some DAG selects is built only if a tagged model reads it.
- Every DAG can therefore build everything it needs. The same model is often
  a task in several DAGs (for example a staging model read by the 30-minute
  and by the hourly DAG).
- `DBT_SKIP_IF_BUILT_BY_FASTER_DAG: "True"` removes the duplicate work at run
  time: a task is skipped when a DAG that runs more often built the same model
  recently (within twice that DAG's schedule interval). If the faster DAG
  failed, did not run or is stale, the slower DAG builds the model itself.
- Consequence: **a model read by a faster DAG is built at that DAG's
  schedule**, whatever its own tags say. A large table that a 30-minute model
  starts to read will be rebuilt every 30 minutes.
- `DEPENDS_ON` (in `dynamic_dag_config.yml`) is used in production by the
  controller DAG: a child DAG runs only in the same controller tick as its
  parent. `E2E_DEPENDS_ON` only orders DAG runs in the pull-request E2E
  pipeline; it is needed for DAGs with `DBT_TAG_ANCESTORS: 'False'`, which do
  not build their parents.
- Pull requests run an E2E pipeline: every DAG of the changed project runs
  against a temporary dataset `e2e_test_<branch>_...` with `dbt run --empty`.
  Nothing is skipped there; each DAG builds its own parents.

## Project conventions

Layers and folders (`models/`):
- `staging/` (`stg_<source>_<entity>`): one source system per subfolder;
  renaming, casting, light cleaning. Only staging reads `source()`.
- `intermediate/` (`int_<domain>_<entity>`): joins and business logic that
  prepare marts.
- `marts/<domain>/`: tables for BI and other consumers. Marts are named by
  domain and entity (for example `sales_orders_daily`); they do **not** use
  `fct_` / `dim_` prefixes.
- Only `staging`, `intermediate` and `marts` are allowed under `models/`.

Files:
- **One `.yml` per model**, with the same name and in the same folder as the
  `.sql` file. Do not create combined `schema.yml` files.
- Every model has a description, tags and a uniqueness test on its primary key.
- Tags may be set in the model's `config()` block or in its `.yml`; either is
  valid. Folder-level tags in `dbt_project.yml` also count.
- Schemas are set per folder in `dbt_project.yml` (`+schema:`); a new source
  folder needs an entry there.

SQL (rules in each project's `.sqlfluff`, based on the dbt style guide):
- Lowercase keywords, functions, types and literals; explicit `as` for column
  and table aliases; trailing commas; spaces inside `{{ }}` and `{% %}`.
- Qualify column names when a query has more than one table; write
  `inner join`, not `join`; no `using`; no nested subqueries, use CTEs.
- Import `ref()`/`source()` in CTEs at the top of the model; one logical step
  per CTE; end with a simple select from the final CTE.
- Use `ref()` and `source()`; never hard-code `project.dataset.table`.
- No `select *` in intermediate and mart models.
- Incremental models declare `unique_key` and filter new rows inside
  `{% if is_incremental() %}`; consider late-arriving data.
- Warehouse cost matters: filter on partition or clustering columns without
  wrapping them in a function, avoid leading-wildcard `like`, prefer
  incremental models for large event tables.
- Existing models written in uppercase are converted when they are touched:
  `dbtf lint <file> --fix` (run twice), not by hand.

Layer rules:
- A staging model reads exactly one source table and does not join; a source
  table is staged once and reused through `ref()`.
- Staging models are views (incremental is allowed for large event tables).
  Marts are tables or incremental tables, never views.
- A mart that needs more than 5 upstream models moves logic into
  intermediate models.
- Every model has `unique` and `not_null` tests on its primary key.

Deliberate deviations from the dbt guide (do not flag these):
- Staging names use a single underscore, `stg_<source>_<entity>`, not `__`.
- One `.yml` per model instead of one per folder.
- Marts are named by domain and entity without `fct_` / `dim_` prefixes.
- Tags, not folders, select models for DAGs.

## Automatic checks (do not repeat what these already cover)

- `dbtf lint` (rules in each project's `.sqlfluff`) on all SQL files changed
  on the branch compared with `main`. Any finding fails the step.
- `dbt-bouncer` (`dbt-bouncer.yml` + `dbt-bouncer-baseline.json`): docs,
  `.yml` next to `.sql`, `unique` and `not_null` tests, incremental
  `unique_key`, required DAG tags, naming and folders, layer rules (one source
  per staging model, materializations, max upstream models for marts), no
  `source()` outside staging, no hard-coded references, no `select *` in
  intermediate and marts, no implicit cartesian joins. The baseline lists old
  failures; only new failures are reported.
  **Adding entries to the baseline for a new or changed model is not an
  acceptable fix.**
- YAML lint, and the E2E pipeline described above.

## What a reviewer should focus on

1. Schedule impact: does a model of a fast DAG (30-minute, hourly) start to
   read a large table or incremental model? That model will then be built at
   the fast DAG's schedule.
2. Tag ownership: will some DAG build every new or changed model? Is a new tag
   listed in a DAG's `DBT_TAGS` (and in `dbt-bouncer.yml`)?
3. Grain and joins: can a join multiply rows? Is the primary key still unique
   after the change? Are `left join` filters placed in `where` by mistake?
4. Incremental logic: `unique_key`, the incremental filter, full-refresh needs
   when columns or logic change.
5. Downstream impact: renamed or removed columns, changed types or meaning in
   models that marts or BI depend on.
6. Changes to `dynamic_dag_config.yml`, `dbt_airflow_variables.yml`,
   `dbt_project.yml`, macros and snapshots: these affect production
   orchestration or many models at once and deserve the closest look.
7. Tests and documentation for new columns that carry business meaning.
