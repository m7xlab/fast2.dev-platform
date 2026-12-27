##
#  fast2dev-cicd-runner: the single image behind every dbt CI/CD WorkflowTemplate step.
#  dbt, warehouse adapters, dbt-bouncer, DataHub and gcloud come from dbt-workflow-core.
##
# Keep in step with the dbt-workflow-core version in services.yaml: the adapters
# (MotherDuck/DuckDB since v1.1.0) come from this base image.
ARG BASE_IMAGE=docker.io/m7xlab/fast2dev-dbt-workflow-core:v1.1.0
FROM ${BASE_IMAGE}
LABEL maintainer=support@fast2.dev

ARG KUBECTL_VERSION=v1.33.13
ARG YQ_VERSION=v4.54.3
ARG TARGETARCH=amd64

RUN curl -fsSL -o /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl" \
  && chmod 755 /usr/local/bin/kubectl \
  && curl -fsSL -o /usr/local/bin/yq "https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_${TARGETARCH}" \
  && chmod 755 /usr/local/bin/yq

COPY pyproject.toml README.md /opt/fast2dev-ci/
COPY src /opt/fast2dev-ci/src
RUN python -m pip install --no-cache-dir /opt/fast2dev-ci \
  && fast2dev-ci --version \
  && python -c "import dbt.adapters.bigquery, dbt.adapters.snowflake, dbt.adapters.redshift, dbt.adapters.fabric, dbt.adapters.duckdb"

RUN useradd --uid 1000 --create-home --shell /bin/bash ci \
  && mkdir -p /work /tmp/outputs /snowsql/secrets \
  && chown -R ci:ci /work /tmp/outputs /snowsql \
  && chmod -R a+rX /usr/app/dbt

ENV F2D_WORK_DIR=/work \
    F2D_REPO_DIR=/work/src \
    F2D_OUTPUT_DIR=/tmp/outputs \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    PYTHONUNBUFFERED=1 \
    PYTHONWARNINGS=ignore

USER 1000
WORKDIR /work
ENTRYPOINT ["fast2dev-ci"]
