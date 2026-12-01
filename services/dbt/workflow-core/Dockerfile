ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim-bookworm
LABEL maintainer=support@fast2.dev

ENV PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONWARNINGS=ignore \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    DBT_ENGINE_SEND_ANONYMOUS_USAGE_STATS=false

RUN apt-get update \
  && apt-get upgrade -y \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    gnupg \
    jq \
    make \
    openssh-client \
  && curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
    | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
    > /etc/apt/sources.list.d/google-cloud-sdk.list \
  && apt-get update \
  && apt-get install -y --no-install-recommends google-cloud-cli \
  && rm -f /usr/lib/google-cloud-sdk/bin/anthoscli \
  && apt-get clean \
  && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --upgrade pip setuptools wheel \
  && python -m pip install -r /tmp/requirements.txt \
  && python -m pip check \
  && rm -f /tmp/requirements.txt \
  && dbt --version \
  && dbt-bouncer --version \
  && yamllint --version \
  && datahub version

ARG DBT_V2_VERSION=2.0.12
RUN curl -fsSL https://public.cdn.getdbt.com/fs/install/install.sh \
    | sh -s -- --version "${DBT_V2_VERSION}" --prefix /opt/dbt-v2 \
  && ln -s /opt/dbt-v2/bin/dbt /usr/local/bin/dbtf \
  && dbtf --version \
  && dbt --version | grep -q "installed: 1\."

WORKDIR /usr/app/dbt/

COPY macros/ /usr/app/dbt/macros/
COPY metadata_cli/ /usr/app/dbt/metadata_cli/
COPY --chmod=755 api-entrypoint.sh dbt_bq_dataset_label_add.sh /usr/app/dbt/
COPY --chmod=755 dbt-refresh-incremental/model_incremental_refresh.sh /usr/app/dbt/

ENTRYPOINT ["/bin/bash", "-c", "/usr/app/dbt/api-entrypoint.sh"]
