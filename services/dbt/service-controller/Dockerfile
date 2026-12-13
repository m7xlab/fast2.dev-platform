# syntax=docker/dockerfile:1.7
# Multi-stage build for the dbt service-controller.
#
# The controller is a Flask + APIFlask service that the orchestrator
# calls via HTTP to deploy dbt api-server instances. It shells out to
# `helm` and `kubectl` (baked in below) and to the Airflow REST API.
#
# Build arg:
#   PYTHON_IMAGE - override the base. Default is python:3.11-slim-bookworm.
#                  3.11 matches the version the controller has been
#                  deployed against in production.

ARG PYTHON_IMAGE=python:3.11-slim-bookworm

# ----------------------------------------------------------------------------
# Stage 1: build a wheel in an isolated environment.
# ----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

RUN pip install --upgrade pip hatch hatchling

# Project metadata first for layer cache reuse across source-only changes.
COPY pyproject.toml LICENSE README.md ./

COPY app ./app

RUN hatch build --target sdist --target wheel

# ----------------------------------------------------------------------------
# Stage 2: runtime image. Non-root, helm + kubectl baked in.
# ----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

ARG HELM_VERSION="v3.22.2"
ARG KUBECTL_VERSION="v1.33.13"

# System packages the controller needs. The list is deliberately small:
# - curl for the readiness/liveness probes the chart wires up
# - git in case the controller needs to inspect repos at runtime
# - tini so PID 1 is a real init and reaps zombies
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        tini \
 && rm -rf /var/lib/apt/lists/*

# Helm and kubectl. The controller shells out to both; baking them in
# keeps the runtime image self-contained.
RUN set -eux; \
    curl -fsSLo /tmp/helm.tgz https://get.helm.sh/helm-${HELM_VERSION}-linux-amd64.tar.gz; \
    tar -C /tmp -xzf /tmp/helm.tgz; \
    install -m 0755 /tmp/linux-amd64/helm /usr/local/bin/helm; \
    rm -rf /tmp/helm.tgz /tmp/linux-amd64; \
    curl -fsSLo /tmp/kubectl \
        https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl; \
    install -m 0755 /tmp/kubectl /usr/local/bin/kubectl; \
    rm -f /tmp/kubectl; \
    helm version --short; \
    kubectl version --client=true --output=yaml | head -1

# Non-root user. UID/GID picked to match common k8s runAsUser conventions.
ARG APP_UID=6798
ARG APP_GID=6798
RUN groupadd --system --gid ${APP_GID} app \
 && useradd  --system --uid ${APP_UID} --gid ${APP_GID} \
             --no-create-home --shell /usr/sbin/nologin app

WORKDIR /usr/src/app

# Install the wheel, then drop the source we don't need at runtime.
COPY --from=builder /build/dist/*.whl /tmp/dist/
RUN pip install --no-cache-dir /tmp/dist/*.whl \
 && rm -rf /tmp/dist

# Service-account mount points must exist so the in-cluster token can
# be read at startup. The k8s downward API injects the file at runtime.
RUN mkdir -p /var/run/secrets/kubernetes.io/serviceaccount \
 && chown -R app:app /var/run/secrets/kubernetes.io/serviceaccount

# Flask env defaults; the deployment overrides these in the chart.
ENV FLASK_APP=app \
    FLASK_ENV=production \
    PYTHONUNBUFFERED=1

USER app
WORKDIR /usr/src/app

EXPOSE 6798

# Gunicorn binds 6798. workers=2 is conservative; the controller is
# stateless and the load is the operator clicking "Deploy". A long
# timeout (1800s) lets `helm install` complete for big charts.
# `gthread` is what APIFlask/Flask expect; gunicorn's default sync
# worker class doesn't cooperate with Flask request context.
ENTRYPOINT ["/usr/bin/tini", "--", "gunicorn", \
           "--bind", "0.0.0.0:6798", \
           "--workers", "2", \
           "--threads", "4", \
           "--timeout", "1800", \
           "--worker-class", "gthread", \
           "--access-logfile", "-", \
           "app.app:app"]
