# Changelog

All notable changes to fast2.dev are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [1.7.16](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.15...v1.7.16) (2027-01-01)


### Bug Fixes

* Keycloak login logo follows Appearance, bump Superset, Grafana, Lightdash, Keycloak and Loki ([#136](https://github.com/m7xlab/fast2.dev-platform/issues/136)) ([838782a](https://github.com/m7xlab/fast2.dev-platform/commit/838782a0c2964012bc0336bdb1c0e69b5e272f6f))

## [1.7.15](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.14...v1.7.15) (2026-12-31)


### Bug Fixes

* **deps:** agentgateway 1.9.0, Loki 22.8.2, StackGres 1.19.9 ([#134](https://github.com/m7xlab/fast2.dev-platform/issues/134)) ([91ff71f](https://github.com/m7xlab/fast2.dev-platform/commit/91ff71f189c32cb8652c9e0fadd4ce343161761f))

## [1.7.14](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.13...v1.7.14) (2026-12-30)


### Bug Fixes

* **deps:** bump base images and bundled tools ([#132](https://github.com/m7xlab/fast2.dev-platform/issues/132)) ([ddc8dbb](https://github.com/m7xlab/fast2.dev-platform/commit/ddc8dbb977c7999558a0550665e81621da676c49))

## [1.7.13](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.12...v1.7.13) (2026-12-30)


### Bug Fixes

* **deps:** build the Metabase v0.66.4 image and pin its upstream by digest ([#130](https://github.com/m7xlab/fast2.dev-platform/issues/130)) ([a32b330](https://github.com/m7xlab/fast2.dev-platform/commit/a32b330b16ce56797a8e678189e665900887af9e))

## [1.7.12](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.11...v1.7.12) (2026-12-29)


### Bug Fixes

* pd-balanced GKE node disks and pinned helper job images ([#127](https://github.com/m7xlab/fast2.dev-platform/issues/127)) ([d7105de](https://github.com/m7xlab/fast2.dev-platform/commit/d7105dee2ba79d8478ec15f04b491ef2080ae8c1))

## [1.7.11](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.10...v1.7.11) (2026-12-29)


### Bug Fixes

* **platform:** install kubectl from the v1.37 package repo ([#125](https://github.com/m7xlab/fast2.dev-platform/issues/125)) ([4d23b7a](https://github.com/m7xlab/fast2.dev-platform/commit/4d23b7a6d9d7eb20b67b676ac9cbf93ad740b25e))

## [1.7.10](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.9...v1.7.10) (2026-12-29)


### Bug Fixes

* **data-governance:** DataHub MCP create tools create entities that do not exist ([#123](https://github.com/m7xlab/fast2.dev-platform/issues/123)) ([84041f5](https://github.com/m7xlab/fast2.dev-platform/commit/84041f521564c1bf6752e504fee82007c6aafe5a))

## [1.7.9](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.8...v1.7.9) (2026-12-28)


### Bug Fixes

* **object-storage:** RustFS back to 1.0.7; feat(control-plane): 24 h sync timeline in Data in motion ([#121](https://github.com/m7xlab/fast2.dev-platform/issues/121)) ([c97c544](https://github.com/m7xlab/fast2.dev-platform/commit/c97c5445227003948b5f8696fcf3236ec9e31b6d))

## [1.7.8](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.7...v1.7.8) (2026-12-28)


### Bug Fixes

* **data-services:** DataHub 1.1.16 and Airbyte upgrade failures found on the lab ([#118](https://github.com/m7xlab/fast2.dev-platform/issues/118)) ([c3c6b0d](https://github.com/m7xlab/fast2.dev-platform/commit/c3c6b0d16df5b1dc98748e2bbfcee321b0b4c7ed))

## [1.7.7](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.6...v1.7.7) (2026-12-28)


### Bug Fixes

* **cicd-runner:** build on dbt-workflow-core v1.1.1 ([#116](https://github.com/m7xlab/fast2.dev-platform/issues/116)) ([c4ceeec](https://github.com/m7xlab/fast2.dev-platform/commit/c4ceeec33d2785addd7388e177593245887f307b))

## [1.7.6](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.5...v1.7.6) (2026-12-28)


### Bug Fixes

* **deps:** upgrade platform services to the latest upstream versions (1.7.6) ([#114](https://github.com/m7xlab/fast2.dev-platform/issues/114)) ([0f8eb4e](https://github.com/m7xlab/fast2.dev-platform/commit/0f8eb4efe2797bcdce46ddcf77ee9ba6abe760f9))

## [1.7.5](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.4...v1.7.5) (2026-12-28)


### Bug Fixes

* **data-governance:** restart the DataHub MCP server when its script changes ([#112](https://github.com/m7xlab/fast2.dev-platform/issues/112)) ([581a835](https://github.com/m7xlab/fast2.dev-platform/commit/581a835b34a8ab5101e5cde8a7828684a6e24031))

## [1.7.4](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.3...v1.7.4) (2026-12-28)


### Bug Fixes

* **datahub:** create domains from dbt meta and add create tools to the DataHub MCP ([#107](https://github.com/m7xlab/fast2.dev-platform/issues/107)) ([d280d0f](https://github.com/m7xlab/fast2.dev-platform/commit/d280d0f49b230437ac5ae47d073aafee99e2b450))

## [1.7.3](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.2...v1.7.3) (2026-12-27)


### Bug Fixes

* **installer:** merge extra secrets into Vault instead of replacing them ([#102](https://github.com/m7xlab/fast2.dev-platform/issues/102)) ([98325d2](https://github.com/m7xlab/fast2.dev-platform/commit/98325d2d2695730a07d3cbb82a2d77a8a72788e1))
* **installer:** phased service prompt defaults to Yes as intended ([#106](https://github.com/m7xlab/fast2.dev-platform/issues/106)) ([7c7de09](https://github.com/m7xlab/fast2.dev-platform/commit/7c7de09ae6459749a89cbbbc57f3a433218246ec))
* **monitoring:** let Loki answer multi-day log queries ([#103](https://github.com/m7xlab/fast2.dev-platform/issues/103)) ([61eee52](https://github.com/m7xlab/fast2.dev-platform/commit/61eee52baac0b6ffd2dbed0899a8f318e6b79d87))
* **object-storage:** give RustFS a writable /tmp so the scanner can save usage data ([#104](https://github.com/m7xlab/fast2.dev-platform/issues/104)) ([faac6d8](https://github.com/m7xlab/fast2.dev-platform/commit/faac6d83f907d0de0af28046dd4bc4b737c267c2))

## [1.7.2](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.1...v1.7.2) (2026-12-23)


### Bug Fixes

* **sso:** turn on brute-force lockout and audit events for the master and platform realms ([#94](https://github.com/m7xlab/fast2.dev-platform/issues/94)) ([a5e843e](https://github.com/m7xlab/fast2.dev-platform/commit/a5e843e236c1c5fa6dc5d0493b0198d9d521eaf5))

## [1.7.1](https://github.com/m7xlab/fast2.dev-platform/compare/v1.7.0...v1.7.1) (2026-12-23)


### Bug Fixes

* **security:** close path traversal, XSS, YAML injection and secret exposure found by CodeQL ([#89](https://github.com/m7xlab/fast2.dev-platform/issues/89)) ([3ae6875](https://github.com/m7xlab/fast2.dev-platform/commit/3ae68754a638a6f27b692f6171487c1cc8860fde))

## [1.7.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.6.0...v1.7.0) (2026-12-23)


### Features

* **control-plane:** show the platform version and available upgrades to administrators ([#84](https://github.com/m7xlab/fast2.dev-platform/issues/84)) ([24c32af](https://github.com/m7xlab/fast2.dev-platform/commit/24c32af1ad5c13d738083f9a39ea87aa2835301d))

## [1.6.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.8...v1.6.0) (2026-12-23)


### Features

* **security:** send sign-ins and access logs to Loki with the client IP ([#82](https://github.com/m7xlab/fast2.dev-platform/issues/82)) ([8b28b93](https://github.com/m7xlab/fast2.dev-platform/commit/8b28b933bcdba3a53008dc58df1b28c364107c73))

## [1.5.8](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.7...v1.5.8) (2026-12-21)


### Bug Fixes

* **data-modeling:** IDE upgrades no longer time out while nodes pull a new image ([#79](https://github.com/m7xlab/fast2.dev-platform/issues/79)) ([64e5898](https://github.com/m7xlab/fast2.dev-platform/commit/64e5898194ae02e7d1722728ecd6534281a3f505))
* **installer:** keep the user's cluster intact when destroying a self-managed install ([#71](https://github.com/m7xlab/fast2.dev-platform/issues/71)) ([7a05695](https://github.com/m7xlab/fast2.dev-platform/commit/7a056959b368f5bcd38fc65dae19b351a0aaaefe))

## [1.5.7](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.6...v1.5.7) (2026-12-21)


### Bug Fixes

* **installer:** Keycloak-only upgrades no longer fail Phase 4 after a successful rollout ([#76](https://github.com/m7xlab/fast2.dev-platform/issues/76)) ([8083c96](https://github.com/m7xlab/fast2.dev-platform/commit/8083c9638aa319d9d37e2060772750c80f0b8c5e))
* **security:** update third-party images with published security fixes ([#78](https://github.com/m7xlab/fast2.dev-platform/issues/78)) ([edeaa2c](https://github.com/m7xlab/fast2.dev-platform/commit/edeaa2cd97522b8dea8ad0ea973d838747ca11e0))

## [1.5.6](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.5...v1.5.6) (2026-12-21)


### Bug Fixes

* **console-idp:** upgrade Keycloak to 26.8.4 ([#74](https://github.com/m7xlab/fast2.dev-platform/issues/74)) ([90a52e2](https://github.com/m7xlab/fast2.dev-platform/commit/90a52e21fa065d7e9fc94f8f44e0b9227c0baa2e))

## [1.5.5](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.4...v1.5.5) (2026-12-20)


### Bug Fixes

* **installer:** keep git tokens out of the operator's git and SSH configuration ([#67](https://github.com/m7xlab/fast2.dev-platform/issues/67)) ([0e705d0](https://github.com/m7xlab/fast2.dev-platform/commit/0e705d08883353f1ba9f514f8c7b9c8554ac5fa6))
* **installer:** name the dbt project repository in the Argo token instructions ([#70](https://github.com/m7xlab/fast2.dev-platform/issues/70)) ([975e2b2](https://github.com/m7xlab/fast2.dev-platform/commit/975e2b24f7b9bc8e05b4c2278da9cbe3d4483082))

## [1.5.4](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.3...v1.5.4) (2026-12-20)


### Bug Fixes

* **images:** rebuild orchestrator on Python 3.11.18 and publish the Metabase image ([#64](https://github.com/m7xlab/fast2.dev-platform/issues/64)) ([3e4397c](https://github.com/m7xlab/fast2.dev-platform/commit/3e4397ccea2b2e7426dc58dd21d134ba91f60f19))

## [1.5.3](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.2...v1.5.3) (2026-12-20)


### Bug Fixes

* **data-streaming:** declare the REST port on the worker so Prometheus can scrape it ([#62](https://github.com/m7xlab/fast2.dev-platform/issues/62)) ([66afcde](https://github.com/m7xlab/fast2.dev-platform/commit/66afcdeb119359270e512c4916799696a378d2db))

## [1.5.2](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.1...v1.5.2) (2026-12-19)


### Bug Fixes

* **external-dns:** keep commas inside one TXT value when creating Cloud DNS ownership records ([#60](https://github.com/m7xlab/fast2.dev-platform/issues/60)) ([b384235](https://github.com/m7xlab/fast2.dev-platform/commit/b38423577a478653075d19205d949302d3d22691))

## [1.5.1](https://github.com/m7xlab/fast2.dev-platform/compare/v1.5.0...v1.5.1) (2026-12-19)


### Bug Fixes

* **external-dns:** keep the zone apex record up to date ([#57](https://github.com/m7xlab/fast2.dev-platform/issues/57)) ([da0ad7a](https://github.com/m7xlab/fast2.dev-platform/commit/da0ad7a0c5a0bcc2992c8f050c34faf2a6e4724d))
* **gke:** 100 GB node boot disks ([#55](https://github.com/m7xlab/fast2.dev-platform/issues/55)) ([335bb1f](https://github.com/m7xlab/fast2.dev-platform/commit/335bb1f08a3aec83db3f8945855784e60cc0d802))
* **installer:** ignore an evicted pod only when it is stale or replaced ([#59](https://github.com/m7xlab/fast2.dev-platform/issues/59)) ([0b78018](https://github.com/m7xlab/fast2.dev-platform/commit/0b78018673fc56cce41de919cafe2b083f67f23f))
* **installer:** ignore evicted pods and wait for Grafana before its token ([#56](https://github.com/m7xlab/fast2.dev-platform/issues/56)) ([5bf910f](https://github.com/m7xlab/fast2.dev-platform/commit/5bf910fd392e0fe87c92423b07d50b2c2dea5b3a))

## [1.5.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.4.2...v1.5.0) (2026-12-19)


### Features

* **sso:** approval lobby for external identity provider sign-in ([#53](https://github.com/m7xlab/fast2.dev-platform/issues/53)) ([95cced1](https://github.com/m7xlab/fast2.dev-platform/commit/95cced1d89302719e7620262315469bf78d0e120))


### Bug Fixes

* **sso:** cap every service login session at 6 hours ([#52](https://github.com/m7xlab/fast2.dev-platform/issues/52)) ([cbbdecb](https://github.com/m7xlab/fast2.dev-platform/commit/cbbdecb726402459b3eb85bc752d8b93ca6e4ad9))

## [1.4.2](https://github.com/m7xlab/fast2.dev-platform/compare/v1.4.1...v1.4.2) (2026-12-19)


### Bug Fixes

* **mcp-hub:** deploy the released Airbyte MCP image ([#49](https://github.com/m7xlab/fast2.dev-platform/issues/49)) ([561a384](https://github.com/m7xlab/fast2.dev-platform/commit/561a3840605b9d5ee0969fdd311e1f221dd0882e))
* **postgresql:** database init script can run again on an existing install ([#48](https://github.com/m7xlab/fast2.dev-platform/issues/48)) ([4751818](https://github.com/m7xlab/fast2.dev-platform/commit/4751818bd6b54003533b3fae310e5aeb8d9fa7a8))
* **traefik:** bind the reserved GKE address and verify the load balancer uses it ([#50](https://github.com/m7xlab/fast2.dev-platform/issues/50)) ([8d337ce](https://github.com/m7xlab/fast2.dev-platform/commit/8d337ce22355a1db8f56126ab73681586f7cfa4a))

## [1.4.1](https://github.com/m7xlab/fast2.dev-platform/compare/v1.4.0...v1.4.1) (2026-12-18)


### Bug Fixes

* **orchestration:** install the released dbt runner in Airflow ([#46](https://github.com/m7xlab/fast2.dev-platform/issues/46)) ([137cfdd](https://github.com/m7xlab/fast2.dev-platform/commit/137cfdd2cd2e403d321b0be80714a0409c742ffe))

## [1.4.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.3.0...v1.4.0) (2026-12-16)


### Features

* **modeling:** keep IDE settings across restarts, follow the console theme ([#42](https://github.com/m7xlab/fast2.dev-platform/issues/42)) ([9eea566](https://github.com/m7xlab/fast2.dev-platform/commit/9eea56647ac2f6b65ca3bcce2007e5b18cbda2f4))

## [1.3.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.2.0...v1.3.0) (2026-12-15)


### Features

* **monitoring:** alert on Airbyte jobs and DAG runs that run too long ([#39](https://github.com/m7xlab/fast2.dev-platform/issues/39)) ([2ee741b](https://github.com/m7xlab/fast2.dev-platform/commit/2ee741bc2aa137e6d9a30b4f27da4ac1b11cab62))

## [1.2.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.1.0...v1.2.0) (2026-12-15)


### Bug Fixes

* **platform:** ship the f2dc catalog update with the installer ([#36](https://github.com/m7xlab/fast2.dev-platform/issues/36)) ([758a03e](https://github.com/m7xlab/fast2.dev-platform/commit/758a03eef3dd72ca818d89e1bdf6cbc3fd062770))

## [1.1.0](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.5...v1.1.0) (2026-12-14)


### Features

* MotherDuck as a data warehouse ([#28](https://github.com/m7xlab/fast2.dev-platform/issues/28)) ([aa97b76](https://github.com/m7xlab/fast2.dev-platform/commit/aa97b76dc95bebcc4fe331c2c66db5c945484f41))

## [1.0.5](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.4...v1.0.5) (2026-12-08)


### Bug Fixes

* **terraform:** CPU quota request works with local gcloud login ([#21](https://github.com/m7xlab/fast2.dev-platform/issues/21)) ([cc8b810](https://github.com/m7xlab/fast2.dev-platform/commit/cc8b8104a4330448a85126bdffcd1356d20b7e22))

## [1.0.4](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.3...v1.0.4) (2026-12-08)


### Bug Fixes

* **platform:** request CPU quota for new GCP projects, stop early when it is too low, fix cert-manager webhook wait ([#19](https://github.com/m7xlab/fast2.dev-platform/issues/19)) ([f98e66c](https://github.com/m7xlab/fast2.dev-platform/commit/f98e66c25c9d3682f8f778fb1d02f83856c888a0))

## [1.0.3](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.2...v1.0.3) (2026-12-07)


### Bug Fixes

* **ci:** let release-please parse single-package release PRs ([#17](https://github.com/m7xlab/fast2.dev-platform/issues/17)) ([0f4840d](https://github.com/m7xlab/fast2.dev-platform/commit/0f4840db42d9ca55a50bac2fb9d140bd1e380e54))

## [1.0.2](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.1...v1.0.2) (2026-12-07)


### Bug Fixes

* **installer:** release clean-install test fixes ([#12](https://github.com/m7xlab/fast2.dev-platform/issues/12)) ([0fa986e](https://github.com/m7xlab/fast2.dev-platform/commit/0fa986e1b33384149347bab2dfb3dc79cc14f7da))

## [1.0.1](https://github.com/m7xlab/fast2.dev-platform/compare/v1.0.0...v1.0.1) (2026-12-06)


### Bug Fixes

* **ci:** green CI and security checks, runner release job, Docker Hub overviews ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **ci:** open release PRs against main and sync development through a PR ([#4](https://github.com/m7xlab/fast2.dev-platform/issues/4)) ([c177d4a](https://github.com/m7xlab/fast2.dev-platform/commit/c177d4a348a2a0ed01f7eba31293f4003b6f78d2))
* **platform:** terragrunt 1.2.4 ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **security:** clear dependency and image findings ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **security:** override pinned certifi, uv and nested handlebars in images ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))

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
