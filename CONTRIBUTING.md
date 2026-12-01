# Contributing to fast2.dev

Thank you for helping improve fast2.dev. This guide explains how the repository is organised,
how to set up each part for development, and how to get a change merged.

By participating you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Ways to contribute

- Answer questions and share setups in [Discussions](https://github.com/m7xlab/fast2.dev-platform/discussions).
- Report bugs and propose features through [issues](https://github.com/m7xlab/fast2.dev-platform/issues/new/choose).
- Improve documentation, Helm charts, Terraform modules or service code.
- Test deployments on new environments and report the results.

For larger changes, open an issue or a discussion first so we can agree on the approach.

## Repository layout

| Path | Contents | Stack |
|---|---|---|
| `platform/` | Installer: CLI, deployers, Helm charts, Terragrunt templates | Python, Helm, Terraform |
| `services/control_plane/` | Console: API and web interface | FastAPI, React, TypeScript |
| `services/<domain>/<service>/` | One image per service | Python, Docker |
| `services/dbt-f2dq/` | f2dq data quality package | dbt, SQL |
| `terraform-modules/` | Terraform modules used by the installer | Terraform |
| `services.yaml` | Image manifest read by CI and the installer | YAML |

## Development setup

### Installer

```bash
cd platform
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pytest tests
```

To run your checkout as the `f2dev` command, install it in editable mode from the repository
root: `uv tool install --editable .`. Inside the checkout `f2dev` uses the repository itself as
its workspace. `uv build` produces the wheel that is published to PyPI; it bundles `platform/`
and `terraform-modules/` without anything your git ignore rules exclude.

### Console

```bash
cd services/control_plane
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest tests

cd frontend
npm ci
npm run lint && npm run build
```

### Service images

Each service folder contains its own `Dockerfile`. Build locally with:

```bash
docker build -t fast2dev-<service>:dev services/<domain>/<service>
```

## Making a change

1. Fork the repository and create a branch from `development`, for example `fix/airflow-sso-redirect`.
2. Keep changes focused. One pull request should solve one problem.
3. Add or update tests. Changes to the installer and console need passing tests.
4. Update documentation when behaviour changes.
5. Do not edit image versions by hand. Release automation handles them (see below).
6. Open a pull request against `development` and complete the template.

### Commit messages

We use [Conventional Commits](https://www.conventionalcommits.org):

```
feat(control-plane): add freshness alerts to the quality page
fix(installer): wait for Vault before writing secrets
docs: clarify kubeconfig requirements
```

Common types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`.

### Sign-off

Sign off every commit to certify the [Developer Certificate of Origin](https://developercertificate.org):

```bash
git commit -s -m "fix(installer): handle empty kubeconfig context"
```

## Review process

- CI runs tests, linting and security scans on every pull request.
- A maintainer listed in [CODEOWNERS](.github/CODEOWNERS) reviews the change.
- We squash-merge pull requests. The pull request title becomes the commit message, so it must
  follow Conventional Commits; CI checks it.
- An AI reviewer (PR-Agent) comments on every pull request. Treat it as a second opinion; a
  maintainer makes the decision.

## Branches and releases

| Branch | Purpose |
|---|---|
| `development` | Default branch. All pull requests go here. Every merge builds the changed images as `:dev` and `:dev-<sha>` for testing in the lab. |
| `main` | Released code. Maintainers merge `development` into `main` when the lab tests pass. |

How a change becomes a release:

1. Your pull request touches, for example, `services/control_plane/`. CI tests and builds
   only that service. Nothing else is rebuilt.
2. After it reaches `main`, release-please opens or updates a **Release PR**. It bumps every
   changed service from the commit titles (`fix` → patch, `feat` → minor, `feat!` → major),
   writes the changelog, and `scripts/versions.py sync` writes the new tags into
   `services.yaml`, `platform/cli/config/images.json` and every chart and deployer.
3. A maintainer merges the Release PR. CI then builds each released service for amd64 and
   arm64, pushes `vX.Y.Z` and `latest` to Docker Hub and GHCR, signs the image with cosign,
   attaches an SBOM and build provenance, and creates the GitHub release. A released tag is
   never overwritten.
4. The installer (everything outside `services/`) is released the same way as `vX.Y.Z`.
   Its image bundles the charts, templates and `images.json`, so a new installer version
   deploys exactly the image versions it was released with.

Useful commands:

```bash
python scripts/versions.py check     # fails if any pinned image tag differs from services.yaml
python scripts/versions.py sync      # rewrites every pinned image tag from services.yaml
```

## Security

Do not report security issues in public issues or discussions. Follow [SECURITY.md](SECURITY.md).

## License

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE).
