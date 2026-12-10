ARG build_for=linux/amd64
ARG BASE_CODE_SERVER_IMAGE="codercom/code-server:4.145.2-noble"

FROM --platform=$build_for ${BASE_CODE_SERVER_IMAGE}
LABEL maintainer=support@fast2.dev

SHELL ["/bin/bash", "-o", "pipefail", "-e", "-u", "-x", "-c"]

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
    cl-base64 \
    jq \
    uuid-runtime \
    yamllint \
    unzip \
    gcc \
  && rm -rf /var/lib/apt/lists/*

ENV PYTHONIOENCODING=utf-8
ENV LANG=C.UTF-8

ARG PY_VER=3.13.18
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    wget xz-utils \
    libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev \
    libncurses-dev libffi-dev liblzma-dev tk-dev \
  && rm -rf /var/lib/apt/lists/* \
  && cd /tmp \
  && wget -q https://www.python.org/ftp/python/${PY_VER}/Python-${PY_VER}.tar.xz \
  && tar -xf Python-${PY_VER}.tar.xz \
  && cd Python-${PY_VER} \
  && ./configure \
  && make -j"$(nproc)" \
  && make altinstall \
  && cd / \
  && rm -rf /tmp/Python-${PY_VER} /tmp/Python-${PY_VER}.tar.xz \
    /usr/local/lib/python3.13/test \
    /usr/local/lib/python3.13/idlelib/idle_test \
    /usr/local/lib/python3.13/config-3.13-x86_64-linux-gnu/libpython3.13.a \
  && find /usr/local/lib/python3.13 -depth -name __pycache__ -type d -exec rm -rf {} +

RUN python3.13 -m ensurepip --upgrade \
  && python3.13 -m pip install --upgrade pip setuptools wheel yq pytz --no-cache-dir

COPY ./requirements.txt /usr/pypi_app/
RUN python3.13 -m pip install --upgrade -r /usr/pypi_app/requirements.txt --no-cache-dir --ignore-installed

RUN ln -sf /usr/local/bin/python3.13 /usr/bin/python \
  && ln -sf /usr/local/bin/pip3.13 /usr/bin/pip

ARG YQ_VERSION=v4.54.3
RUN curl -fsSL -o /usr/local/bin/yqs https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_amd64 \
  && chmod a+x /usr/local/bin/yqs

ARG NODE_MAJOR=26
ARG LIGHTDASH_CLI_VERSION=3.351.4
ARG CLAUDE_CODE_VERSION=2.1.329
ARG CODEX_VERSION=0.171.0
RUN curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
  && apt-get install -yq nodejs \
  && mkdir -p /opt/npm-global \
  && npm install -g --prefix /opt/npm-global @lightdash/cli@${LIGHTDASH_CLI_VERSION} @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} @openai/codex@${CODEX_VERSION} \
  && npm cache clean --force \
  && chown -R coder:coder /opt/npm-global \
  && rm -rf /root/.npm /root/.cache /tmp/* /var/lib/apt/lists/*

ENV NPM_CONFIG_PREFIX=/opt/npm-global
ENV PATH="/home/coder/.local/bin:/opt/npm-global/bin:${PATH}"

ARG GCLOUD_SDK_VERSION=594.0.0
RUN curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
    | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
    > /etc/apt/sources.list.d/google-cloud-sdk.list \
  && apt-get update \
  && apt-get install -y google-cloud-cli=${GCLOUD_SDK_VERSION}-0 \
  && rm -rf /usr/lib/google-cloud-sdk/.install/.backup /var/lib/apt/lists/* \
  && find /usr/lib/google-cloud-sdk -depth -name __pycache__ -type d -exec rm -rf {} +

ARG SNOWSQL_VERSION=1.5.5
RUN curl -fsSLO https://sfc-repo.snowflakecomputing.com/snowsql/bootstrap/1.5/linux_x86_64/snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash \
  && touch /root/.profile \
  && SNOWSQL_DEST=/usr/local/bin SNOWSQL_LOGIN_SHELL=/root/.profile \
     bash snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash \
  && rm snowsql-${SNOWSQL_VERSION}-linux_x86_64.bash

ARG DUCKDB_VERSION=1.5.5
ARG TARGETARCH=amd64
RUN curl -fsSL -o /tmp/duckdb_cli.zip https://github.com/duckdb/duckdb/releases/download/v${DUCKDB_VERSION}/duckdb_cli-linux-${TARGETARCH}.zip \
  && unzip -o /tmp/duckdb_cli.zip -d /usr/local/bin \
  && chmod 755 /usr/local/bin/duckdb \
  && rm /tmp/duckdb_cli.zip \
  && duckdb --version | grep -q "v${DUCKDB_VERSION}" \
  && duckdb -c "SET extension_directory='/opt/duckdb/extensions'; INSTALL motherduck; LOAD motherduck;" \
  && chmod -R a+rX /opt/duckdb

ARG DBT_WIZARD_VERSION=0.1.1-beta.176.3
RUN curl -fsSL https://public.cdn.getdbt.com/dbt-wizard/install/install-wizard.sh \
    | sh -s -- --to /usr/local/bin --version "${DBT_WIZARD_VERSION}" \
 && command -v wizard && wizard --version || true

ARG DBT_V2_VERSION=2.0.12
RUN curl -fsSL https://public.cdn.getdbt.com/fs/install/install.sh \
    | sh -s -- --version "${DBT_V2_VERSION}" --prefix /opt/dbt-v2 \
  && ln -s /opt/dbt-v2/bin/dbt /usr/local/bin/dbtf \
  && dbtf --version \
  && dbt --version | grep "installed: 1\." >/dev/null

ENV PATH="/usr/local/go/bin:${PATH}"
ENV GOPATH="/go"
ENV PATH="${GOPATH}/bin:${PATH}"

RUN apt-get clean \
  && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/* /root/.cache

RUN WB=/usr/lib/code-server/lib/vscode/out/vs/code/browser/workbench/workbench.js \
  && OLD='writeText(T,R){return g.writeText(R,T==="p"?"selection":"clipboard")}' \
  && NEW='writeText(T,R){return g.writeText(R,T==="p"?"selection":void 0)}' \
  && [ "$(grep -o -F "$OLD" "$WB" | wc -l)" = "1" ] \
  && python3.13 -c 'import sys; p,o,n=sys.argv[1:4]; s=open(p,encoding="utf-8").read(); open(p,"w",encoding="utf-8").write(s.replace(o,n))' "$WB" "$OLD" "$NEW" \
  && [ "$(grep -o -F "$NEW" "$WB" | wc -l)" = "1" ]

COPY ./settings /usr/settings
COPY ./init/ /usr/init
COPY ./data-modeling.md /usr/init/data-modeling.md

RUN chmod +x /usr/init/*.sh && chown -R coder:coder /usr/settings /usr/init \
  && echo 'export PATH="$HOME/.local/bin:/opt/npm-global/bin:$PATH"' >> /etc/bash.bashrc

USER 1000

ENV USER=coder

WORKDIR /home/coder

EXPOSE 8080

ENTRYPOINT ["/usr/bin/entrypoint.sh", "--bind-addr", "0.0.0.0:8080", "."]
