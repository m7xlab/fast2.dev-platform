ARG build_for=linux/amd64
ARG BASE_JUPYTERLAB_IMAGE="quay.io/jupyter/scipy-notebook:2026-11-16"

FROM --platform=$build_for ${BASE_JUPYTERLAB_IMAGE}
LABEL maintainer=support@fast2.dev

USER 0

ENV TZ=Europe/Vilnius
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    ssh-client \
    software-properties-common \
    make \
    build-essential \
    ca-certificates \
    libpq-dev \
    curl \
    apt-transport-https \
    gnupg \
    jq \
    uuid-runtime \
    yamllint \
    unzip \
    gcc \
  && rm -rf /var/lib/apt/lists/*

ARG YQ_VERSION=v4.54.3
RUN curl -fsSL -o /usr/local/bin/yqs https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_amd64 \
  && chmod a+x /usr/local/bin/yqs

ARG NODE_MAJOR=26
ARG LIGHTDASH_CLI_VERSION=3.351.4
ARG CLAUDE_CODE_VERSION=2.1.329
ARG CODEX_VERSION=0.171.0
RUN curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
  && apt-get install -yq --no-install-recommends nodejs \
  && mkdir -p /opt/npm-global \
  && npm install -g --prefix /opt/npm-global @lightdash/cli@${LIGHTDASH_CLI_VERSION} @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} @openai/codex@${CODEX_VERSION} \
  && npm cache clean --force \
  && chown -R jovyan:users /opt/npm-global \
  && rm -rf /root/.npm /root/.cache /tmp/* /var/lib/apt/lists/*

ENV NPM_CONFIG_PREFIX=/opt/npm-global
ENV PATH="/home/jovyan/.local/bin:/opt/npm-global/bin:${PATH}"

ARG GCLOUD_SDK_VERSION=594.0.0
RUN curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
    | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
    > /etc/apt/sources.list.d/google-cloud-sdk.list \
  && apt-get update \
  && apt-get install -y --no-install-recommends google-cloud-cli=${GCLOUD_SDK_VERSION}-0 \
  && rm -rf /usr/lib/google-cloud-sdk/.install/.backup /var/lib/apt/lists/* \
  && find /usr/lib/google-cloud-sdk -depth -name __pycache__ -type d -exec rm -rf {} +

ARG SNOWSQL_VERSION=1.5.5
RUN touch /etc/profile.d/snowsql.sh \
  && curl -fsSLO https://sfc-repo.snowflakecomputing.com/snowsql/bootstrap/1.5/linux_x86_64/snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash \
  && SNOWSQL_DEST=/usr/local/bin SNOWSQL_LOGIN_SHELL=/etc/profile.d/snowsql.sh \
     bash snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash \
  && rm snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash

ARG DBT_WIZARD_VERSION=0.1.1-beta.176.3
RUN curl -fsSL https://public.cdn.getdbt.com/dbt-wizard/install/install-wizard.sh \
    | sh -s -- --to /usr/local/bin --version "${DBT_WIZARD_VERSION}" \
 && command -v wizard && wizard --version || true

ARG DBT_V2_VERSION=2.0.12
RUN curl -fsSL https://public.cdn.getdbt.com/fs/install/install.sh \
    | sh -s -- --version "${DBT_V2_VERSION}" --prefix /opt/dbt-v2 \
  && ln -s /opt/dbt-v2/bin/dbt /usr/local/bin/dbtf \
  && dbtf --version

RUN apt-get clean && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

COPY ./requirements.txt /usr/pypi_app/
RUN pip install --no-cache-dir --ignore-installed -r /usr/pypi_app/requirements.txt \
  && python -c "import duckdb; c = duckdb.connect(config={'extension_directory': '/opt/duckdb/extensions'}); c.install_extension('motherduck'); c.load_extension('motherduck')" \
  && chmod -R a+rX /opt/duckdb

ARG JUPYTERHUB_VERSION=5.5.5
RUN pip install --no-cache-dir "jupyterhub==${JUPYTERHUB_VERSION}" \
  && conda clean --all -f -y \
  && rm -rf /root/.cache /home/jovyan/.cache

RUN mkdir -p /home/jovyan/.jupyter \
 && printf 'y\n' | jupyter server --generate-config \
 && chown -R jovyan:users /home/jovyan/.jupyter

COPY ./settings /usr/settings
COPY ./init/ /usr/init
COPY ./data-modeling.md /usr/init/data-modeling.md
RUN chmod +x /usr/init/*.sh \
  && mkdir -p /home/jovyan/.ssh \
  && chown -R jovyan:users /usr/settings /usr/init \
  && echo 'export PATH="$HOME/.local/bin:/opt/npm-global/bin:$PATH"' >> /etc/bash.bashrc

USER jovyan

ENV USER=jovyan

WORKDIR /home/jovyan

EXPOSE 8888

ENTRYPOINT ["/usr/init/initialization.sh"]
CMD ["jupyterhub-singleuser", "--ip=0.0.0.0", "--port=8888", "--no-browser"]
