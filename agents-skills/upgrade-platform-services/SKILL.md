---
name: upgrade-platform-services
description: Bring every fast2.dev service (Helm charts, upstream apps, base images, CLI tools and Python pins) to its latest upstream version for a new fast2.dev release, using the fast2dev-watcher MCP. Use when asked to "update all services", "make fast2.dev up to date", "prepare the next release with latest versions", or when the watcher reports drift.
---

# Upgrade fast2.dev platform services

Goal: a release where nothing is behind upstream, every template still matches the chart it deploys,
and the lab has run it before anyone else gets it. Nothing is left behind on purpose without a written
reason (outdated components are a security risk).

## 0. Ground rules

- Every fast2.dev repo uses the `GedasKr` GitHub account: `gh auth switch -u GedasKr` before push or PR,
  switch back afterwards. Commit identity: `GedasKr <gediminaskristopaitis@gmail.com>` or
  `M7XLab <support@fast2.dev>`. Never a personal work account.
- Commits are Conventional Commits and signed off (`git commit -s`). `fix(deps): ...` on a service path
  makes release-please bump that service's image version.
- Order: PR → lab runs the PR branch → fixes into the same PR → merge → one release (section 5).
  Never merge or release to find out whether an upgrade works.
- `chore:` commits do not bump a service; use `fix:`/`feat:` on the service path when its image changes.
- Never hand-edit image tags in the repo (`platform/cli/config/images.json`, charts): change `services.yaml`
  (`upstream`) and Dockerfiles, then run `python3 scripts/versions.py sync` and `check`.
- Every review thread on the PR (PR Agent, code scanning) gets a reply before the PR is called ready.

## 1. Get the drift list (fast2dev-watcher MCP)

1. `run_check` (newest tag), wait about a minute, then
   `get_update_plan(statuses="major,minor,patch,unknown")`.
2. `unknown` means the watcher could not read the source (GitHub 403, timeout). Fix the watcher or
   rerun; never plan on a list with unknowns. A watcher stuck at boot shows only cached data.
3. For each item note: file, key, current, target, `also_in` lines. `also_in` are candidates: read each.
4. The watcher does not track everything. Also search the repo for:
   - other copies of the same tool at different versions (kubectl was pinned in 5 Dockerfiles),
   - Python defaults in `platform/deployers/**` (`... or "3.10.0"`),
   - vendored charts (`platform/charts/**/Chart.yaml` used as a local path, e.g. Airbyte),
   - companion libraries that must move together (DuckDB with dbt-duckdb, DataHub server with acryl-datahub,
     JupyterHub chart with the single-user `jupyterhub` package),
   - download URLs with versions inside templates (e.g. rustfs-cli in the RustFS template).

## 2. Charts: is a template change needed?

Our `template_*values.yaml` files are Jinja copies of upstream `values.yaml` with our edits.
Most are full copies, so they also pin every default, including image tags.

For every chart bump:

```bash
D=$(mktemp -d)   # outside the repo
helm show values <chart> --repo <repo-url> --version <current> > $D/<name>-<current>.yaml
helm show values <chart> --repo <repo-url> --version <target>  > $D/<name>-<target>.yaml
# OCI charts: helm show values oci://registry-1.docker.io/<org>/<chart> --version <v>
diff -u $D/<name>-<current>.yaml $D/<name>-<target>.yaml > $D/<name>.diff
python3 agents-skills/upgrade-platform-services/scripts/compare_chart_values.py \
  <template_values.yaml> $D/<name>-<current>.yaml $D/<name>-<target>.yaml
```

Decide from the output:

| Output | Action |
|---|---|
| `REMOVED_USED` / `TYPE_CHANGED` | Template change required: move the value to the new key or shape. |
| `STALE` | Our copy still holds the old upstream default. Set it to the new value (usually image tags). |
| `OURS_DIFFER` | We chose our own value. Keep it unless ours is now older than upstream (then take upstream). |
| only `NEW_TOP_LEVEL` or nothing | Only change the version in config. |

Templates the parser cannot read (`key paths only`) are checked by text: lines starting with `-` in the
upstream diff that still appear unchanged in the template are stale values.

Always render the target chart with our real values as well. The compare script only sees keys,
so a value that names a chart helper (DataHub `bootstrapMCPs.*.value_configs`) or a template that the
new chart no longer defines only fails here:

```bash
helm pull <chart> --repo <repo-url> --version <target> --untar -d $D
helm template t $D/<chart> -f <rendered values.yaml from the lab or a generate-only run> > /dev/null
```

A render error is a required template change, even when the script reports nothing. Also check the
rendered workloads for env names set twice (our `extraEnvs` plus a name the new chart now sets
itself): Kubernetes server-side apply rejects duplicates, `helm template` does not.

A 3-way text merge (`git merge-file`) does not work here: most templates are trimmed, and a merge pulls
the whole upstream file back in.

Find which template a chart uses in its deployer (`platform/deployers/services/**/<n>_<service>.py`,
`*_render_template_values_path`). Find chart repos in the watcher item `source`.

### Majors: read the upgrade notes

For every major (and every chart whose README has an "Upgrading" section for the target), read the
release notes and the chart README upgrade section, then check our usage:

- API removals: grep the API versions we use (e.g. `external-secrets.io/v1` vs removed `v1beta1`).
- Features we disabled are not affected (Loki 22 gateway changes did not matter: our gateway is off).
- Breaking CLI changes: list the commands our code runs (Helm 4 only renamed `--atomic`/`--force`).
- Irreversible migrations (Metabase): note them in the PR, back up before the lab run.

## 3. Images and libraries

- Base image versions: `services.yaml` `upstream:` plus the Dockerfile `ARG`/`FROM`, `build.sh`,
  requirement comments. Then `python3 scripts/versions.py sync && python3 scripts/versions.py check`.
- Tool versions in Dockerfiles: update every copy, and the checksum ARGs next to them. Check the release
  asset names: they can change (DuckDB 2.0 moved the CLI from `.zip` to `.tar.gz`). Digests:
  `gh api repos/<o>/<r>/releases/tags/<tag> --jq '.assets[]|.name+" "+.digest'`.
- kubectl must stay within one minor of every cluster: check the lab
  (`kubectl --context admin@fast2dev-k8s-lab version`) and ask the owner for GKE versions.
- Base images can change the Python version (scipy-notebook moved to 3.14 in Dec 2026). Check with the
  registry API before bumping and test that every pinned package supports it; if one does not, use the
  newest tag on the old Python and write the reason in the PR.
- Python pins: check `requires_dist` on PyPI (`curl -s https://pypi.org/pypi/<pkg>/<ver>/json`).
  Upper caps in our requirements that came from an older base (e.g. `litellm<1.86.0` from an old
  google-cloud-aiplatform) must follow the new base's constraints file:
  `https://raw.githubusercontent.com/apache/airflow/constraints-<ver>/constraints-3.11.txt`.
  Resolve locally: `uv pip compile -p 3.11 requirements.txt`.
- Lock files: `uv lock --upgrade-package <pkg>` in `services/control_plane`.
- Smoke test the riskiest library jump locally (e.g. `dbt run` on DuckDB in a throwaway venv).

## 4. Config and tests

- Versions live in `platform/cli/config/infrastructure_services_config.json` and
  `data_services_config.json`. Edit with a script that loads and re-dumps the JSON with the same indent
  and asserts the old value, so the diff is one line per value.
- `cd platform && .venv/bin/python -m pytest -q`
- Search the repo for every old version string once more (exclude `.venv`, `node_modules`, `tests`).

## 5. One PR, tested on the lab before merge

Rule: **nothing is merged or released until the lab has run the PR branch and passed section 8.**
Every fix the lab needs goes into the same PR. One upgrade round = one PR = one release. Releasing
first and testing after produced three releases for one round in Dec 2026 (1.7.6, 1.7.7, 1.7.8) and
republished images and PyPI packages for nothing.

1. Open the PR with every bump. Body follows `.github/pull_request_template.md` (CI fails otherwise):
   summary, majors with their impact, anything held back with the reason. Mark it draft until the lab
   passes, and tell the owner it must not be merged before that.
2. CI builds and scans every changed image (`pr` mode, nothing pushed). Typical failures: missing
   release asset, pip conflicts (`pip check`), Python version mismatch, Trivy timeout on huge images
   (rerun the job). `pip-audit` failures from advisories with no fixed release: add
   `--ignore-vuln <GHSA>` in `.github/workflows/dependency-audit.yml` only after the owner agrees.
3. If the PR changes images, get lab images without a release: run CI by hand on the PR branch
   (`gh workflow run ci.yml --ref <branch>`). The `lab` mode pushes only `docker.io/m7xlab/<image>:dev-<sha7>`
   for the images changed against `main`; it does not touch `:dev`, `:latest`, version tags or PyPI.
4. Run the lab on the PR branch (section 6). Push every fix to the PR, re-run the lab for the services
   the fix touches, repeat until section 8 passes.
5. Reply to every PR Agent inline thread, then comment `/review` after each push.
6. Mark the PR ready. The owner merges; release-please releases once.

Base images: an image built `FROM` another fast2.dev image (`cicd-runner` on `dbt-workflow-core`)
cannot use a base tag that is released in the same round. When a base image changes, put that change
in its own PR and release first, then do the round that uses it.

## 6. Lab run of the PR branch (data.fast2.dev, Talos cluster `fast2dev-k8s-lab`)

The lab deploys from its own checkout, not from PyPI, so it can run any branch.

```bash
L=~/Documents/Fast2.Dev/lab-data.fast2.dev
B=$L/backups/$(date +%Y%m%d)-before-<branch>; mkdir -p $B && cp -Rp $L/state $B/
cd $L/fast2.dev && git fetch origin && git checkout --detach origin/<branch>
```

If the PR changes images, point the lab checkout (only there, never committed) at the `dev-<sha7>` tags
from step 3: replace the image's version tag in `platform/cli/config/images.json`, the two
`platform/cli/config/*_services_config.json` files and the deployer default that holds it
(`grep -rn "<image>:<old tag>" platform/`). Check every tag exists on Docker Hub before the run:
`curl -s -o /dev/null -w "%{http_code}" https://hub.docker.com/v2/repositories/m7xlab/<image>/tags/dev-<sha7>`.

Baseline before: ExternalSecrets all `SecretSynced`, `ClusterSecretStore vault-backend` Valid, no
failing pods. Run phase 4 (infra) first, check secrets and ingress, then phase 5 (data). The CLI asks
questions; run it in the `labsec` tmux session and answer each prompt with Enter (defaults: continue the
existing deployment, proceed). `--non-interactive` needs a config file the lab does not have.

```bash
tmux send-keys -t labsec "cd $L/fast2.dev/platform && FAST2DEV_SECRETS_DIR=$L/state/secrets \
  ~/Documents/Fast2.Dev/fast2.dev/platform/.venv/bin/python cli.py --upgrade --phase 4 \
  --state-file $L/state/deployment_state.json 2>&1 | tee $L/state/upgrade-phase4-<branch>.log" Enter
```

To re-run only some services use `--phase 5 --services <key>[,<key>]` (e.g. `7.0_data_governance`).

A readiness check that waits for a Job reads `not created yet` when the Job already finished and was
removed by its `ttlSecondsAfterFinished`. Check the namespace events
(`kubectl get events --field-selector involvedObject.name=<job>`) before treating it as a failed deploy.

After the release, check the lab out at the release tag (`git checkout --detach vX.Y.Z`, no local
image edits) and run the upgrade once more: it must be a no-op apart from image tags moving from
`dev-<sha7>` to the release versions.

## 7. Release

- Only after the owner merges a lab-tested PR. release-please opens the release PR; when it is merged
  the release builds the version-tagged images and the PyPI package once.
- Check the release run and every new tag on Docker Hub before upgrading any environment.

## 8. Test on the lab

- `kubectl get pods -A` with nothing failing; ExternalSecrets synced; Helm releases `deployed` at the
  new chart versions (`helm list -A`).
- Loki: no new error patterns since the upgrade.
- SSO login to every console app (Grafana, Superset, Airflow, DataHub, JupyterHub, Metabase, Lightdash).
- E2E dbt and f2dq run, Airbyte sync, Argo workflow, MCP hub tools.
- Watcher `run_check` on the new tag: nothing behind except items with a written reason.

## 9. Other environments

Only after the lab passes: upgrade the next environment the same way (`cli.py --upgrade`), never with
ad-hoc `helm upgrade --set`.

## Release-specific notes

Keep one line per release for things the next run must know.

- 1.7.6 (2026-12-28): 33 components. JupyterHub single-user stays 5.5.5 until the z2jh chart moves the hub
  to 6.x. scipy-notebook held at 2026-11-30 (last Python 3.13) until dbt-fabric supports 3.14. pip-audit
  skips GHSA-rr9w-vmjp-9cg9 (Pillow ImageMath, no fix yet): remove when Pillow releases a fix.
- 1.7.7 (2026-12-28): lab run of 1.7.6 found two upgrade-only failures. DataHub 1.1.16 removed the
  `datahub.bootstrapMCPs.default.ingestion.version` helper (found only by `helm template`). The Airbyte
  destination Job removed itself 120 s after finishing, before its readiness check ran. DataHub GMS now
  sets `SEARCH_SERVICE_HAZELCAST_SERVICE_NAME` itself, so our `localhost` override became a duplicate. dbt-fabric
  dropped from JupyterLab, so scipy-notebook moved to 2026-12-28 (Python 3.14); Fabric removal from the
  rest of the platform follows in its own PR.
