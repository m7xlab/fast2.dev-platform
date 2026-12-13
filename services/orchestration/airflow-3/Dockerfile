ARG BASE_AIRFLOW_IMAGE=apache/airflow:3.4.0-python3.11
ARG AIRFLOW_VERSION
ARG NODE_IMAGE=node:22-bookworm-slim

# The package-manager React UI is built in its own stage; only dist/ reaches the Airflow image.
FROM ${NODE_IMAGE} AS package-manager-ui
WORKDIR /ui
COPY plugins/package_manager/ui/ ./
RUN npm ci --no-audit --no-fund && npm run build

FROM ${BASE_AIRFLOW_IMAGE}
LABEL maintainer=support@fast2.dev

SHELL ["/bin/bash", "-o", "pipefail", "-e", "-u", "-x", "-c"]

USER 0

# Bumped 512.0.0 -> 573.0.0: rebuilt Go binaries (gcloud-crc32c, gke-gcloud-auth-plugin)
# remediate CVE-2025-68121 (crypto/tls). kubectl is installed standalone below instead
# of via the gcloud component (the bundled multi-version kubectl ships old Go 1.22.x).
ARG CLOUD_SDK_VERSION=573.0.0
# Pinned kubectl built with patched Go (>=1.24.13) — also remediates CVE-2025-68121.
ARG KUBECTL_VERSION=v1.33.13
ENV GCLOUD_HOME=/opt/google-cloud-sdk
ENV PATH="${GCLOUD_HOME}/bin/:${PATH}"
ENV CLOUDSDK_PYTHON=python3.11
ENV CLOUDSDK_PYTHON_SITEPACKAGES=0
ENV PYTHONPATH="/home/airflow/.local/lib/python3.11/site-packages"

# System packages. Python 3.11 ships with the Airflow image (virtualenv in /home/airflow/.local).
RUN set -ex && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        git \
        gzip \
        lsyncd \
        inotify-tools \
        libopenmpi-dev && \
    # Security: pull patched OS libs (gnutls CVE-2026-33845/42010, openssl CVE-2026-31789)
    apt-get install -y --only-upgrade libgnutls30t64 libssl3t64 openssl linux-libc-dev && \
    for pkg in libgnutls30t64 libssl3t64 openssl linux-libc-dev; do \
        if [ -f "/var/lib/dpkg/status.d/${pkg}" ]; then dpkg-query -s "${pkg}" > "/var/lib/dpkg/status.d/${pkg}"; fi; \
    done && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Install gcloud SDK
RUN DOWNLOAD_URL="https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/google-cloud-sdk-${CLOUD_SDK_VERSION}-linux-x86_64.tar.gz" \
    && TMP_DIR="$(mktemp -d)" \
    && curl -fL "${DOWNLOAD_URL}" --output "${TMP_DIR}/google-cloud-sdk.tar.gz" \
    && mkdir -p "${GCLOUD_HOME}" \
    && tar xzf "${TMP_DIR}/google-cloud-sdk.tar.gz" -C "${GCLOUD_HOME}" --strip-components=1 \
    && CLOUDSDK_PYTHON="${CLOUDSDK_PYTHON}" CLOUDSDK_PYTHON_SITEPACKAGES="${CLOUDSDK_PYTHON_SITEPACKAGES}" "${GCLOUD_HOME}/install.sh" \
       --bash-completion=false \
       --path-update=false \
       --usage-reporting=false \
       --additional-components gke-gcloud-auth-plugin \
       --quiet \
    && rm -rf "${TMP_DIR}" \
    && rm -rf "${GCLOUD_HOME}/.install/.backup/" \
    && CLOUDSDK_PYTHON="${CLOUDSDK_PYTHON}" CLOUDSDK_PYTHON_SITEPACKAGES="${CLOUDSDK_PYTHON_SITEPACKAGES}" gcloud --version

# Install kubectl standalone (current release built with patched Go) and verify its
# checksum. Replaces the gcloud-bundled multi-version kubectl flagged by CVE-2025-68121.
RUN curl -fsSL -o /usr/local/bin/kubectl \
        "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    && curl -fsSL -o /tmp/kubectl.sha256 \
        "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl.sha256" \
    && echo "$(cat /tmp/kubectl.sha256)  /usr/local/bin/kubectl" | sha256sum --check \
    && chmod +x /usr/local/bin/kubectl \
    && rm -f /tmp/kubectl.sha256 \
    && kubectl version --client

# Add Regitry Credentials - Not required when using PYPI.ORG registry.
# ADD pip.conf /etc/xdg/pip/pip.conf
# Add configurations - Not required when using PYPI.ORG registry.
COPY lsyncd.conf.lua /etc/lsyncd/lsyncd.conf.lua

# Setup directories and permissions
RUN mkdir -p /etc/lsyncd && \
    chown -R airflow:root /etc/lsyncd && \
    chmod 644 /etc/lsyncd/lsyncd.conf.lua

# Copy requirements files
COPY --chown=airflow:root requirements_main.txt requirements_extra.txt /home/airflow/
# Runtime installer: invoked at pod startup against the airflow-config-pypi ConfigMap
# (default /opt/airflow/requirements.txt) with full dependency resolution.
# Not run at build time.
COPY --chown=airflow:root install-runtime-packages.sh /usr/local/bin/install-runtime-packages.sh

# Copy the package-manager plugin (Python + ui/). The single COPY mirrors the
# repo layout (plugins/package_manager/{__init__,api,auth,k8s_rollout}.py +
# templates/ + ui/{package.json,src,index.html,vite.config.ts,tsconfig.json}).
COPY --chown=root:root plugins/package_manager /opt/airflow/plugins/package_manager

# dist/ from the UI stage is what __init__.py mounts at /package-manager/.
COPY --from=package-manager-ui /ui/dist /opt/airflow/plugins/package_manager/ui/dist
RUN chown -R airflow:root /opt/airflow/plugins/package_manager

RUN chmod 755 /usr/local/bin/install-runtime-packages.sh

# Airflow 3 base image defines AIRFLOW_UID=50000. Use the literal uid so the pip
# install below runs as airflow (matches airflow-2 build behaviour).
USER 50000

# Set pip environment variables
ENV PIP_DEFAULT_TIMEOUT=1000 \
    PYTHON_SETUPTOOLS_TIMEOUT=1000 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONWARNINGS=ignore

# Stage 1 Install main packages
RUN python3 -m pip install --upgrade pip wheel && \
    python3 -m pip install --no-cache-dir \
    --compile \
    --use-pep517 \
        -r /home/airflow/requirements_main.txt && \
    pip check

# Stage 2 Install fast2dev prereq packages
RUN python3 -m pip install --no-cache-dir \
        --compile \
        --use-pep517 \
        -r /home/airflow/requirements_extra.txt && \
    pip check
