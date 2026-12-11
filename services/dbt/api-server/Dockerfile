# syntax=docker/dockerfile:1.7
# Multi-stage build for the dbt API server.
#
# Build args:
#   ADAPTERS  - which dbt adapter extras to install (default: all six).
#               Set to a space-separated list, e.g.:
#               --build-arg ADAPTERS="snowflake bigquery"
#               to produce a slim image carrying only the adapters the
#               tenant actually needs.
#
# Build arg:
#   PYTHON_IMAGE - override the base Python image. Defaults to
#                  python:3.12-slim-bookworm, which is in dbt-fabric's
#                  supported range (>=3.11,<3.14).

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG ADAPTERS=all

# ----------------------------------------------------------------------------
# Stage 1: build a wheel in an isolated environment.
# ----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

# Build tooling only; runtime image is slimmer.
RUN pip install --upgrade pip hatch hatchling hatch-vcs hatch-fancy-pypi-readme

# Copy project metadata first for layer cache reuse across source-only changes.
COPY pyproject.toml LICENSE README.md ./

# `hatch build` requires the source tree; copy the minimum needed.
COPY src ./src

# Build an sdist and a wheel. Hatch 1.18 always writes to ./dist
# (no flag to override), so we collect from there into the layer path
# the runtime stage will copy from.
RUN hatch build --target sdist --target wheel


# ----------------------------------------------------------------------------
# Stage 2: runtime image. Non-root, no gcloud SDK, no MarkupSafe hacks.
# ----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# System packages the dbt adapters and our service need. The list is
# deliberately small: we no longer install gcloud SDK, the nginx
# sidecar is gone, and the in-container Redis/Postgres are gone.
# dbt-fabric (mssql-python) ships its own native libs, so no unixodbc.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        libpq5 \
        tini \
 && rm -rf /var/lib/apt/lists/*

# Non-root user. UID/GID picked to match common k8s runAsUser conventions.
ARG APP_UID=8585
ARG APP_GID=8585
RUN groupadd --system --gid ${APP_GID} app \
 && useradd  --system --uid ${APP_UID} --gid ${APP_GID} \
             --no-create-home --shell /usr/sbin/nologin app

WORKDIR /usr/src/app

# Install the wheel we built in stage 1, plus the requested adapters.
COPY --from=builder /build/dist/*.whl /tmp/dist/
ARG ADAPTERS=all
RUN pip install --no-cache-dir /tmp/dist/*.whl \
        $(case "${ADAPTERS}" in \
            all) echo 'dbt-bigquery==1.12.0 dbt-snowflake==1.12.6 dbt-redshift==1.11.1 dbt-fabric==1.11.1 dbt-postgres==1.11.0 dbt-duckdb==1.11.1 duckdb==1.5.5' ;; \
            *) echo "${ADAPTERS}" ;; \
          esac) \
        certifi==2026.11.20 \
 && rm -rf /tmp/dist

# Copy only what the runtime needs: the package source, no test fixtures,
# no .ruff_cache, no .mypy_cache. .dockerignore handles the rest.
COPY --chown=app:app src ./src
COPY --chown=app:app pyproject.toml ./

# Filesystem layout the app expects to write to. Owned by app so the
# non-root user can write them.
RUN mkdir -p /data/runs /data/artifacts /data/dbt_projects \
 && chown -R app:app /data

USER app
WORKDIR /usr/src/app

# Health probe ports and runtime.
EXPOSE 8585
ENV DBT_API_HOST=0.0.0.0 \
    DBT_API_PORT=8585 \
    PYTHONPATH=/usr/src/app

# tini reaps zombies; --preload enables graceful shutdown on SIGTERM.
# workers=1: the API is a thin glue layer. Concurrency lives in the
# Celery workers, not here.
ENTRYPOINT ["/usr/bin/tini", "--", "python", "-m", "dbt_api_server"]
CMD ["--workers", "1"]
