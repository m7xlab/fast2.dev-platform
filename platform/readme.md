# f2dev: the fast2.dev installer

`f2dev` deploys the open-source fast2.dev data platform onto Kubernetes: Google Cloud (GKE),
AWS (EKS, preview) or any cluster you can reach with a kubeconfig.

```bash
uv tool install fast2dev   # or: pipx install fast2dev
f2dev doctor               # check (and install) kubectl, Helm, Terraform, Terragrunt, cloud CLIs
f2dev install              # the deployment wizard
```

| Command | What it does |
|---|---|
| `f2dev install` | Run the wizard: new environment, or continue one. `--config FILE --non-interactive` for unattended runs |
| `f2dev upgrade` | Redeploy services at this version; `--services a,b` for only some |
| `f2dev generate` | Write every deployment file without deploying anything |
| `f2dev check` | Health report: services, certificates, HTTPS endpoints |
| `f2dev config` | Show the saved deployment configuration |
| `f2dev keycloak` | Show the Keycloak admin login and setup help |
| `f2dev restore <repo>` | Restore deployment files from the encrypted deployment repository |
| `f2dev reset` | Remove what phases 2-6 installed; keep infrastructure and answers |
| `f2dev destroy` | Destroy the environment |
| `f2dev doctor` | Check the tools this machine needs |

Deployment runs in six phases: infrastructure, secrets, repositories, infrastructure
services, data services and finalisation.

**Where files go.** Deployment state, secrets and rendered values are written to a workspace:
`~/.f2dev` by default (`F2DEV_HOME` to change it), or the repository itself when you run
`f2dev` inside a checkout. Upgrading the package refreshes the installer files and never
touches what your deployments generated.

**From source.** In a clone of [m7xlab/fast2.dev-platform](https://github.com/m7xlab/fast2.dev-platform),
`uv tool install --editable .` gives you `f2dev` running straight from the checkout;
`python platform/cli.py` works too.

| Path | Contents |
|---|---|
| `cli.py`, `cli/` | Installer: host precheck, wizard, deploy, upgrade, destroy, restore |
| `f2dev/` | The `f2dev` command and workspace handling |
| `deployers/` | One deployer per cloud and per service |
| `charts/` | Helm charts for infrastructure and data services |
| `terraform/` | Terragrunt templates rendered per customer (Google Cloud, AWS) |
| `utils/` | Vault, Keycloak, Git repository and readiness helpers, repository templates |
| `tests/` | Test suite (`pytest tests`) |

Guide: [fast2.dev/docs](https://fast2.dev/docs/). Licence: Apache-2.0.
