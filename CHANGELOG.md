# Changelog

All notable changes to fast2.dev are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [1.0.1](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.0...v1.0.1) (2026-12-06)


### Bug Fixes

* **ci:** green CI and security checks, runner release job, Docker Hub overviews ([12884f9](https://github.com/m7xlab/fast2.dev-platform/commit/12884f9fc65ffebcbfa04e36632fa5de38059318))
* **ci:** green CI and security checks, runner release job, Docker Hub overviews ([9bf0489](https://github.com/m7xlab/fast2.dev-platform/commit/9bf04892dffee38e8d45044c5ba23b52298cd1f3))
* **platform:** terragrunt 1.2.4 ([3199a5e](https://github.com/m7xlab/fast2.dev-platform/commit/3199a5e2ccae079653aeed9f61589691a29ade0c))
* **security:** clear dependency and image findings ([092fe67](https://github.com/m7xlab/fast2.dev-platform/commit/092fe67cb2da246b7df7050ac1613300a395fe18))

## [Unreleased]

## [v1.0.0] - 2026-12-01

First public release, under the Apache License 2.0.

fast2.dev is in **beta**. Interfaces, chart values and installer options may
still change between minor versions.

### Platform

- Installer (`platform/cli.py`) that deploys the full data platform onto
  Kubernetes in six phases: infrastructure, secrets (Vault), repositories,
  infrastructure services, data services and encrypted deployment files.
- `--upgrade` brings an existing install in line with the current templates
  (secret structure, Keycloak realm, chart values).
- Supported targets: Google Cloud (Terraform/Terragrunt) and any Kubernetes
  cluster via kubeconfig. AWS is available as a preview.

### Services

- Control plane: web console and API for dbt projects, data catalog (f2dc),
  data quality (f2dq), platform metrics and the MCP hub.
- dbt: API server, service controller, workflow core image and the
  `fast2dev-dbt-runner` Airflow library.
- Orchestration: Airflow 3 image with the dbt workflow runner.
- Replication: Apache SeaTunnel image with fast2.dev connectors and UI for
  batch and CDC; Airbyte with fast2.dev monitoring, metrics exporter, CDK
  version tracker, cleanup jobs and MCP server.
- Modeling: code-server and JupyterLab workspaces.
- Analysis, governance and CI/CD runner images.
- f2dq dbt package (`github.com/m7xlab/dbt-f2dq`, tag `v1.0.0`).

### Images

All images are published at `docker.io/m7xlab/fast2dev-<name>`:

- Images built from scratch are tagged `v1.0.0`.
- Images built on an upstream product carry its version plus `-1.0.0`:
  `console-idp:v26.8.2-1.0.0` (Keycloak), `data-streaming:v3.1.0-1.0.0`
  (SeaTunnel), `orchestration-airflow:v3.4.0-1.0.0` (Airflow),
  `modeling-code-server:v4.145.2-1.0.0` (code-server),
  `modeling-jupyterlab:v2026-11-16-1.0.0` (Jupyter scipy-notebook).

[Unreleased]: https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.0...HEAD
[v1.0.0]: https://github.com/m7xlab/fast2.dev-platform/releases/tag/v1.0.0
