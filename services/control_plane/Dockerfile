# syntax=docker/dockerfile:1.7
# =============================================================================
# fast2dev Control Plane — multi-stage build
#
#   stage 1  node:24-alpine   builds the React/Vite SPA  -> /frontend/dist
#   stage 2  python:3.13      installs the FastAPI deps  -> /app
#   stage 3  python:3.13-slim runtime, copies both, runs alembic + uvicorn
# =============================================================================

ARG PYTHON_VERSION=3.13
ARG NODE_VERSION=24-alpine

# ---------- Stage 1: frontend ----------
FROM --platform=$BUILDPLATFORM node:${NODE_VERSION} AS frontend
WORKDIR /work/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- Stage 2: backend deps ----------
FROM python:${PYTHON_VERSION}-slim AS backend
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        graphviz \
        git \
        curl \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --upgrade pip \
 # Pin uv to <=0.7.x so dependency resolution stays permissive
 # for the dbt-core / opentelemetry-exporter-otlp-proto-http protobuf
 # conflict (uv >=0.8 raised a hard error on protobuf>=3.19,<5.0 vs
 # >=5.0,<6.0). 0.7.x chose protobuf 4.x which both packages accept.
 && pip install "uv<=0.7"

WORKDIR /app
# Install only the runtime dependencies, NOT the package itself — we copy
# the source in afterwards so /app/app/ takes precedence over site-packages.
COPY pyproject.toml ./
RUN uv pip install --system --no-deps . && \
    rm -rf /usr/local/lib/python3.13/site-packages/app
# Re-resolve transitive deps from pyproject.toml directly so we don't miss
# anything that `uv pip install .` would have pulled in.
RUN uv pip install --system \
        fastapi==0.170.5 \
        "uvicorn[standard]==0.58.0" \
        python-multipart==0.0.37 \
        gunicorn==27.0.1 \
        pydantic==2.14.4 \
        pydantic-settings==2.16.4 \
        "SQLAlchemy[asyncio]==2.1.10" \
        alembic==1.20.1 \
        asyncpg==0.32.0 \
        psycopg2-binary==2.9.13 \
        greenlet==3.5.6 \
        authlib==1.10.0 \
        itsdangerous==2.2.0 \
        "pyjwt[crypto]==2.15.1" \
        mcp==2.4.1 \
        httpx==0.29.0 \
        prometheus-client==0.27.0 \
        aiohttp==3.14.5 \
        google-cloud-bigquery==3.47.2 \
        # Pinned to 2.31.0: 2.27.0 pins protobuf<6,
        # which collides with dbt-core 1.12.1's protobuf>=6 floor.
        google-cloud-bigquery-storage==2.44.0 \
        google-cloud-storage==3.18.2 \
        snowflake-connector-python==4.8.1 \
        snowflake-sqlalchemy==1.11.1 \
        boto3==1.45.10 \
        kubernetes==37.0.3 \
        azure-identity==1.27.1 \
        msal==1.40.0 \
        # Pinned to 3.1.6: dbt-core 1.12.1 requires
        # jinja2>=3.1.6 (transitively via metricflow).
        jinja2==3.1.6 \
        pyyaml==6.0.5 \
        # dbt Project Management (Phase 1) — ruamel.yaml round-trip
        # YAML editing (comment preservation, app/services/dbt_mgmt/
        # yaml_edit.py) + yamllint for the pre-publish validation
        # endpoint. Listed explicitly because the install above is
        # --no-deps plus this hardcoded pin list.
        ruamel.yaml==0.19.1 \
        yamllint==1.38.0 \
        tenacity==9.1.4 \
        structlog==26.1.0 \
        # OTel log export. The exporter is optional (the CP
        # keeps logging to stdout even when the collector is down), so
        # these deps live in the runtime stage. The OTel collector is
        # already running in the cluster under
        # data-orchestration-otel-collector:4318.
        # Pinned to 1.46.1 because dbt-core 1.12.1 requires
        # protobuf>=6,<8, and OTel < 1.39 still pins protobuf<6.
        "opentelemetry-api==1.46.2" \
        "opentelemetry-sdk==1.46.2" \
        "opentelemetry-exporter-otlp-proto-http==1.46.2" \
        "apscheduler[sqlalchemy]==3.11.4" \
        tzdata==2026.6 \
        croniter==8.0.1 \
        "sqlglot>=26.2.0,<32.0.0" \
        dbterd==1.38.1 \
        # dbt-core 1.9.2 had a buggy test dispatcher (wrapped every
        # generic test in ``dbt_macro__<name>`` and rejected the
        # ``arguments:`` test config). 1.12.x ships the
        # new generic-test schema AND the dbt-bigquery 1.12.x line
        # keeps the adapter aligned. See pyproject.toml for details.
        dbt-core==1.12.8 \
        dbt-bigquery==1.12.5 \
        dbt-duckdb==1.12.0 \
        duckdb==2.0.1 \
        "gitpython>=3.1.40" \
        "minio>=7.2.0" \
        "kubernetes_asyncio>=31.0.0" \
        "fastapi-cors>=0.0.6" \
        "pyarrow>=18.0.0" \
        "cachetools>=5.5.0" \
        "redis[hiredis]==8.2.1" \
        # Pillow for the avatar upload endpoint
        # (app/routers/avatar.py). Pure-python wheel; no extra apt
        # packages needed beyond the python:3.13-slim base image.
        "Pillow==13.0.0" \
        graphviz==0.21 \
        # f2dq CLI deps. The engine at ``app/f2dq_engine/`` imports these when an
        # operator runs ``python -m app.f2dq_engine`` on a
        # workstation. The FastAPI server never imports
        # command_line, so these are technically optional in the
        # container — but the image ships them so the dev path
        # matches the deployed path. Pinned to 8.3.3 because
        # dbt-core 1.12.1 requires click>=8.3.0.
        click==8.5.1 \
        yachalk==0.1.8 \
        tabulate==0.10.0 \
        jsonschema==4.26.0 \
        requests==2.34.2 \
        # dbdocs — f2dc (fork of dbdocs) — MIT licensed. The f2dc
        # catalog runner invokes ``dbdocs generate`` to produce the
        # (alternative) dbt docs site. The f2dq
        # engine does not need any equivalent (it reads manifest.json
        # directly).
        # alternative dbt docs site (model browser, ERD, column-level
        # lineage).
        dbdocs>=0.9.0 \
        # Modern setuptools >= 68 is fine; the python:3.13-slim base image
        # ships a compatible version.
        "starlette>=1.3.1" \
        "cryptography>=50.0.2,<51" \
        "pyOpenSSL>=26.4.0" \
        "sqlparse>=0.6.1" \
        "filelock>=4.2.10" \
        "setuptools>=84.2.1"

RUN pip uninstall -y uv

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini

# The standalone static-site
# generators live under ``/app/governance/...``. They are staged into
# the CP build context by ``build_sites.sh`` (which copies the parent
# ``../governance/site_assets``, ``../governance/f2dc_site`` etc into
# this directory before invoking ``docker buildx``). The pre-render
# step at the bottom of this stage builds the demo sites into
# ``/app/static/sites_built`` so the running image already has
# fast2.dev-themed sites to serve from /f2dc/built/demo and
# /f2dq/built/demo, even on a cold cluster with no dbt.
COPY governance/site_assets ./governance/site_assets
COPY governance/f2dq_site ./governance/f2dq_site
COPY governance/demo ./governance/demo
COPY governance/scripts ./governance/scripts
ENV PYTHONPATH=/app/governance:/app
RUN PYTHONWARNINGS=ignore \
    bash /app/governance/scripts/build_local_demo_sites.sh /app/static/sites_built

# ---------- Stage 3: runtime ----------
FROM python:${PYTHON_VERSION}-slim AS runtime

ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
LABEL org.opencontainers.image.title="fast2dev control-plane" \
      org.opencontainers.image.description="Fast2.Dev Control Plane: user console SPA and API for the Fast2.Dev data platform" \
      org.opencontainers.image.vendor="m7xlab" \
      org.opencontainers.image.authors="m7xlab <https://m7xlab.top>" \
      org.opencontainers.image.url="https://fast2.dev" \
      org.opencontainers.image.documentation="https://fast2.dev" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends \
        libpq5 \
        graphviz \
        tini \
        git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -r -u 1000 -m -d /home/cp -s /bin/bash cp

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/home/cp/.local/bin:${PATH}" \
    RUN_MIGRATIONS_ON_STARTUP=true

WORKDIR /app

COPY --from=backend /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=backend /usr/local/bin /usr/local/bin
COPY --from=backend /app /app

# The standalone static-site
# generators live under ``/app/governance/`` and the pre-rendered demo
# sites live under ``/app/static/sites_built/``. The control-plane
# Dockerfile is built with the *parent* services tree as context (see
# build_sites.sh) — that's how ``COPY ../governance`` resolves.
COPY --from=backend /app/governance /app/governance
COPY --from=backend /app/static/sites_built /app/static/sites_built

COPY --from=frontend /work/frontend/dist /app/static

# Make the generators importable at runtime — the CP image ships them
# in-process so the catalog / f2dq routers can render a project without
# the upstream dbdocs subprocesses (``dbdocs generate`` breaks on the
# google-cloud-storage 3.0 import in this image).
ENV PYTHONPATH="/app/governance:/app"

USER cp
EXPOSE 8080

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/health || exit 1
