##
#  fast2dev-analysis-import: BI metadata sync for f2d-bi-sync (fast2dev-bi CLI).
##
ARG build_for=linux/amd64

FROM --platform=$build_for python:3.11.15-slim-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*

RUN apt-get update \
  && apt-get install -yq --no-install-recommends \
    git \
    ssh-client \
    ca-certificates \
    libpq-dev \
    curl \
    apt-transport-https \
    gnupg \
    jq \
  && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
  && apt-get install -yq --no-install-recommends nodejs \
  && npm install -g npm @lightdash/cli \
  && LD="$(npm root -g)/@lightdash/cli" \
  && (cd "$LD" && npm install --no-save --omit=dev "handlebars@>=4.7.10") \
  && for d in $(find "$LD/node_modules" -mindepth 2 -type d -path "*/node_modules/handlebars"); do \
       rm -rf "$d" && cp -r "$LD/node_modules/handlebars" "$d"; done \
  && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
    | tee /etc/apt/sources.list.d/google-cloud-sdk.list \
  && curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
    | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
  && apt-get update \
  && apt-get install -yq --no-install-recommends google-cloud-cli \
  && curl -fsSL -o /usr/local/bin/yq https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 \
  && chmod a+x /usr/local/bin/yq \
  && apt-get clean \
  && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

ENV PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONWARNINGS=ignore \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false

WORKDIR /usr/app/

RUN python -m pip install --upgrade pip setuptools wheel --no-cache-dir

COPY pyproject.toml README.MD /opt/fast2dev-bi/
COPY src /opt/fast2dev-bi/src
RUN python -m pip install --no-cache-dir /opt/fast2dev-bi \
  && python -m pip install --no-cache-dir \
    dbt-core==1.10.19 \
    dbt-bigquery==1.10.3 \
    dbt-snowflake==1.10.7 \
    dbt-redshift==1.10.1 \
    dbt-fabric==1.9.8 \
    dbt-duckdb==1.11.1 \
    duckdb==1.5.5 \
    dbt-metabase==1.6.1 \
    google-auth>=2.29.0 \
  && python -m pip install --no-cache-dir --no-deps "certifi==2026.11.20" \
  && fast2dev-bi --version

RUN mkdir -p /tmp/f2d-secrets \
    /snowsql/secrets

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD python -c "import dbt, fast2dev_bi; print('ok')" || exit 1

WORKDIR /work
ENTRYPOINT ["fast2dev-bi"]
