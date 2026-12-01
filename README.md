<p align="center">
  <a href="https://fast2.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset=".github/assets/logo-dark.png">
      <img src=".github/assets/logo-light.png" alt="fast2.dev" width="200">
    </picture>
  </a>
</p>

<h3 align="center">A complete data platform on your own Kubernetes, ready in hours.</h3>

<p align="center">
  Replication, transformation, data quality, catalog, orchestration and analytics,<br>
  delivered as one integrated platform behind a single console and single sign-on.
</p>

<p align="center">
  <a href="https://fast2.dev">Website</a> ·
  <a href="https://fast2.dev/docs/">Documentation</a> ·
  <a href="https://github.com/m7xlab/fast2.dev-platform/discussions">Discussions</a> ·
  <a href="https://cal.com/fast2dev/intro">Book a call</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-F8832F?style=flat-square" alt="License: Apache 2.0"></a>
  <a href="https://github.com/m7xlab/fast2.dev-platform/releases"><img src="https://img.shields.io/github/v/release/m7xlab/fast2.dev-platform?style=flat-square&color=F8832F" alt="Release"></a>
  <a href="https://github.com/m7xlab/fast2.dev-platform/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/m7xlab/fast2.dev-platform/ci.yml?branch=development&label=CI&style=flat-square" alt="CI"></a>
  <a href="https://github.com/m7xlab/fast2.dev-platform/actions/workflows/release.yml"><img src="https://img.shields.io/github/actions/workflow/status/m7xlab/fast2.dev-platform/release.yml?branch=main&label=release&style=flat-square" alt="Release"></a>
  <a href="https://pypi.org/project/fast2dev/"><img src="https://img.shields.io/pypi/v/fast2dev?style=flat-square&color=F8832F" alt="PyPI"></a>
  <a href="https://hub.docker.com/u/m7xlab"><img src="https://img.shields.io/docker/pulls/m7xlab/fast2dev-platform?style=flat-square" alt="Docker pulls"></a>
  <a href="https://github.com/m7xlab/fast2.dev-platform/stargazers"><img src="https://img.shields.io/github/stars/m7xlab/fast2.dev-platform?style=flat-square" alt="Stars"></a>
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen?style=flat-square" alt="PRs welcome"></a>
</p>

<p align="center">
  <img src=".github/assets/demo.gif" alt="A tour of the fast2.dev console" width="900">
</p>

## Why fast2.dev

- **Ready in hours.** One installer provisions the cluster, secrets, repositories and every service, production-grade from day one.
- **One console.** Projects, runs, data quality, catalog, metrics and alerts in a single interface.
- **Single sign-on.** Keycloak in front of every tool, with your identity provider and roles.
- **Secure by design.** Credentials live in Vault and are delivered through External Secrets. TLS on every endpoint.
- **Runs where you need it.** Google Cloud, any Kubernetes cluster via kubeconfig, AWS in preview. Your data never leaves your environment.
- **Open at the core.** Apache 2.0-licensed installer and console, built on leading open-source and source-available technologies.

## Architecture

<p align="center">
  <img src=".github/assets/architecture.svg" alt="fast2.dev architecture" width="900">
</p>

| Capability | Technology |
|---|---|
| Replication, batch and CDC | Apache SeaTunnel, Airbyte |
| Transformation | dbt Core |
| Data quality | f2dq |
| Data catalog and governance | f2dc, DataHub |
| Orchestration | Apache Airflow, Argo Workflows |
| Analytics | Apache Superset, Lightdash |
| Modeling workspace | code-server, JupyterLab |
| Identity and secrets | Keycloak, HashiCorp Vault |
| Observability | Prometheus, Grafana |

## Built with

<p>
  <img src="https://skillicons.dev/icons?i=kubernetes,docker,terraform,python,fastapi,react,ts,tailwind,postgres,redis,kafka,grafana,prometheus,githubactions&perline=14" alt="Technologies">
</p>

## Quick start

Install the `f2dev` command with [uv](https://docs.astral.sh/uv/) (or `pipx install fast2dev`):

```bash
uv tool install fast2dev
f2dev doctor     # checks kubectl, Helm, Terraform, Terragrunt and cloud CLIs; can install what is missing
f2dev install    # the deployment wizard
```

The wizard walks through six phases: infrastructure, secrets, repositories, infrastructure
services, data services and finalisation. For unattended installs:

```bash
f2dev install --config deployment.yaml --non-interactive
```

Day two: `f2dev upgrade`, `f2dev check`, `f2dev config`, `f2dev restore <repo>`, `f2dev destroy`.
Run `f2dev` for the full list. Deployment files live in `~/.f2dev` (set `F2DEV_HOME` to change it);
`uv tool upgrade f2dev` moves you to the next release and keeps them.

Read the full [deployment guide](https://fast2.dev/docs/).

| Target | Status |
|---|---|
| Google Cloud (GKE) | Generally available |
| Any Kubernetes (kubeconfig) | Generally available |
| AWS (EKS) | Preview |
| Azure, Oracle Cloud | Planned |

## Repository layout

```
platform/            Installer: CLI, deployers, Helm charts, Terragrunt templates, tests
services/            Source for every image the platform runs, one folder per service
terraform-modules/   Terraform modules used by the installer
services.yaml        Image manifest: path, image, version and chart for each service
```

All images are multi-arch (amd64, arm64), signed with cosign and published to [Docker Hub](https://hub.docker.com/u/m7xlab) as `m7xlab/fast2dev-<service>` and to `ghcr.io/m7xlab/fast2dev-<service>`.

## Community

- Questions and ideas: [GitHub Discussions](https://github.com/m7xlab/fast2.dev-platform/discussions)
- Bugs and feature requests: [Issues](https://github.com/m7xlab/fast2.dev-platform/issues/new/choose)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md)
- Security reports: [SECURITY.md](SECURITY.md)
- Commercial support and onboarding: [book a call](https://cal.com/fast2dev/intro) or write to support@fast2.dev

## Roadmap

See [ROADMAP.md](ROADMAP.md) for what is shipping next, and [CHANGELOG.md](CHANGELOG.md) for release notes.

## Star history

<a href="https://star-history.com/#m7xlab/fast2.dev-platform&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=m7xlab/fast2.dev-platform&type=Date&theme=dark">
    <img alt="Star history" src="https://api.star-history.com/svg?repos=m7xlab/fast2.dev-platform&type=Date" width="700">
  </picture>
</a>

## Contributors

<a href="https://github.com/m7xlab/fast2.dev-platform/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=m7xlab/fast2.dev-platform" alt="Contributors">
</a>

## License

The installer and console are released under the [Apache License 2.0](LICENSE), copyright 2026 M7XLab.
Third-party components keep their own licences; see [THANK-YOU.md](THANK-YOU.md).

<p align="center">
  <sub>Built by <a href="https://github.com/m7xlab">M7XLab</a>, a data-driven community focused on what works best for data teams.</sub>
</p>
