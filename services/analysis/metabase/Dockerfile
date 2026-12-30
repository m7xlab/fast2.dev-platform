ARG METABASE_VERSION=v0.66.4
FROM docker.io/metabase/metabase:${METABASE_VERSION}@sha256:391b369d5deae3871893e5322dade8ec44d35e564beb0f7fd35ad11fa3590e65 AS metabase

FROM docker.io/library/eclipse-temurin:25-jre-noble@sha256:22979b66470fe2b26bfe2716793388ddcc131cc6965772f1d0383c8154138fdd

ARG DUCKDB_DRIVER_VERSION=1.5.5.0
ARG DUCKDB_DRIVER_SHA256=47a0d41ca52ff82a6ce78b0c52b2bdb58b32094405e446734cefc44eb1ddbd07

ENV FC_LANG=en-US \
    LC_CTYPE=en_US.UTF-8 \
    MB_PLUGINS_DIR=/plugins

RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get upgrade -y; \
    apt-get install -y --no-install-recommends fontconfig fonts-dejavu-core curl ca-certificates; \
    rm -rf /var/lib/apt/lists/*; \
    groupadd --system --gid 2000 metabase; \
    useradd --system --uid 2000 --gid metabase --home-dir /home/metabase --create-home metabase; \
    mkdir -p /app /opt/fast2dev/plugins /plugins; \
    curl -fsSL --retry 5 -o /opt/fast2dev/plugins/duckdb.metabase-driver.jar \
      "https://github.com/motherduckdb/metabase_duckdb_driver/releases/download/${DUCKDB_DRIVER_VERSION}/duckdb.metabase-driver.jar"; \
    echo "${DUCKDB_DRIVER_SHA256}  /opt/fast2dev/plugins/duckdb.metabase-driver.jar" | sha256sum -c -; \
    chown -R metabase:metabase /plugins /home/metabase

COPY --from=metabase /app /app
COPY --chmod=0755 entrypoint.sh /app/fast2dev-entrypoint.sh

WORKDIR /home/metabase
USER 2000:2000
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s CMD curl -fs http://localhost:3000/api/health || exit 1
ENTRYPOINT ["/app/fast2dev-entrypoint.sh"]
