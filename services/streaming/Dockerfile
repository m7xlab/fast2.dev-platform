# syntax=docker/dockerfile:1
# Fast2.Dev data streaming engine: Apache SeaTunnel (Zeta) with the connectors listed in connectors.txt.

ARG SEATUNNEL_VERSION=3.1.0

ARG CONNECTOR_REPO=https://github.com/m7xlab/fast2.dev-data-streaming-seatunnel.git
ARG CONNECTOR_REF=2312a38d248dd95337ac75f78d1ea1fcb3f7820c

FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/maven:3.10-eclipse-temurin-11 AS connectors
ARG CONNECTOR_REPO
ARG CONNECTOR_REF
RUN set -eu; \
    apt-get update; apt-get install -y --no-install-recommends git; rm -rf /var/lib/apt/lists/*; \
    git init -q /src; cd /src; \
    git fetch -q --depth 1 "${CONNECTOR_REPO}" "${CONNECTOR_REF}"; \
    git checkout -q FETCH_HEAD; \
    mvn -B -ntp -q -pl seatunnel-connectors-v2/connector-bigquery,seatunnel-connectors-v2/connector-jdbc,seatunnel-engine/seatunnel-engine-server -am -DskipTests -Dspotless.check.skip=true -Dcheckstyle.skip=true package; \
    mkdir -p /out/connectors /out/engine-classes; \
    cp "$(ls seatunnel-connectors-v2/connector-bigquery/target/connector-bigquery-*.jar | grep -v -e sources -e tests | head -1)" /out/connectors/connector-bigquery.jar; \
    cp "$(ls seatunnel-connectors-v2/connector-jdbc/target/connector-jdbc-*.jar | grep -v -e sources -e tests | head -1)" /out/connectors/connector-jdbc.jar; \
    cd seatunnel-engine/seatunnel-engine-server/target/classes; \
    for class in JettyService rest/service/LogService rest/servlet/AllNodeLogServlet; do \
      cp --parents org/apache/seatunnel/engine/server/"$class"*.class /out/engine-classes/; \
    done

FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/maven:3.10-eclipse-temurin-11 AS drivers
ARG DUCKDB_JDBC_VERSION=1.5.6.0
ARG DUCKDB_JDBC_SHA256=04ae3375d7c40dc88dc9bf0014b82ba5e66715564584af4e3abea39c7ba144d3
ARG POSTGRESQL_JDBC_VERSION=42.7.15
ARG POSTGRESQL_JDBC_SHA256=9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881
ARG AWS_SDK_BUNDLE_VERSION=1.12.797
ARG AWS_SDK_BUNDLE_SHA256=251115656f2b66ad644b6fc69152db5275ed26d8747fecabe59ac59bc1a4b42b
RUN set -eu; \
    mkdir -p /out/lib; \
    fetch() { \
      curl -fsSL --retry 5 -o "/out/lib/$2-$3.jar" "https://repo1.maven.org/maven2/$1/$2/$3/$2-$3.jar"; \
      echo "$4  /out/lib/$2-$3.jar" | sha256sum -c -; \
    }; \
    fetch org/duckdb duckdb_jdbc "${DUCKDB_JDBC_VERSION}" "${DUCKDB_JDBC_SHA256}"; \
    fetch org/postgresql postgresql "${POSTGRESQL_JDBC_VERSION}" "${POSTGRESQL_JDBC_SHA256}"; \
    fetch com/amazonaws aws-java-sdk-bundle "${AWS_SDK_BUNDLE_VERSION}" "${AWS_SDK_BUNDLE_SHA256}"

FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/node:24 AS ui
COPY --from=connectors /src/seatunnel-engine/seatunnel-engine-ui /ui
COPY ui/ /ui/
RUN set -eu; cd /ui; \
    npm ci --no-audit --no-fund; \
    npx vue-tsc --build --force; \
    npx vitest run; \
    npx vite build --outDir /out/ui --emptyOutDir; \
    test -f /out/ui/index.html

FROM docker.io/apache/seatunnel:${SEATUNNEL_VERSION} AS dist

FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/maven:3.10-eclipse-temurin-11 AS starter
COPY --from=dist /opt/seatunnel/starter/seatunnel-starter.jar /work/seatunnel-starter.jar
COPY --from=connectors /out/engine-classes/ /work/classes/
COPY --from=ui /out/ui/ /work/ui-root/ui/
RUN set -eu; cd /work; \
    apt-get update; apt-get install -y --no-install-recommends zip; rm -rf /var/lib/apt/lists/*; \
    jar tf seatunnel-starter.jar | grep -q 'org/apache/seatunnel/engine/server/rest/service/LogService.class'; \
    jar tf seatunnel-starter.jar | grep -q '^ui/index.html$'; \
    jar uf seatunnel-starter.jar -C classes .; \
    zip -q -d seatunnel-starter.jar 'ui/*'; \
    jar uf seatunnel-starter.jar -C ui-root ui; \
    jar tf seatunnel-starter.jar | grep -q '^ui/index.html$'

FROM dist AS upstream
COPY connectors.txt /tmp/connectors.txt
COPY --from=connectors /out/connectors/ /opt/connectors-patched/
COPY --from=starter /work/seatunnel-starter.jar /opt/seatunnel/starter/seatunnel-starter.jar
COPY --from=drivers /out/lib/ /opt/drivers/
RUN set -eu; \
    mkdir /opt/connectors-keep; \
    while read -r name; do \
      [ -n "$name" ] || continue; \
      cp /opt/seatunnel/connectors/"$name"-*.jar /opt/connectors-keep/; \
    done < /tmp/connectors.txt; \
    cp /opt/seatunnel/connectors/plugin-mapping.properties /opt/connectors-keep/; \
    rm -rf /opt/seatunnel/connectors; \
    mv /opt/connectors-keep /opt/seatunnel/connectors; \
    cp /opt/connectors-patched/connector-bigquery.jar "$(ls /opt/seatunnel/connectors/connector-bigquery-*.jar)"; \
    cp /opt/connectors-patched/connector-jdbc.jar "$(ls /opt/seatunnel/connectors/connector-jdbc-*.jar)"; \
    rm -rf /opt/connectors-patched; \
    cd /opt/seatunnel/lib; \
    rm -f opengauss-jdbc-*.jar ojdbc8-*.jar duckdb_jdbc-*.jar postgresql-*.jar aws-java-sdk-bundle-*.jar \
          redshift-jdbc42-*.jar ali-phoenix-shaded-thin-client-*.jar tikv-client-java-*.jar hive-exec-*.jar; \
    cd /; \
    mv /opt/drivers/*.jar /opt/seatunnel/lib/; \
    rm -rf /opt/drivers; \
    mkdir -p /opt/seatunnel/logs /opt/seatunnel/config-template

FROM docker.io/library/eclipse-temurin:11-jre AS runtime

ARG SEATUNNEL_VERSION=3.1.0
ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
LABEL org.opencontainers.image.title="fast2dev data-streaming" \
      org.opencontainers.image.description="Fast2.Dev data streaming engine: Apache SeaTunnel ${SEATUNNEL_VERSION} (Zeta) with CDC and warehouse connectors" \
      org.opencontainers.image.vendor="m7xlab" \
      org.opencontainers.image.authors="m7xlab <https://m7xlab.top>" \
      org.opencontainers.image.url="https://fast2.dev" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

ENV SEATUNNEL_HOME=/opt/seatunnel \
    TZ=UTC \
    PATH="/opt/seatunnel/bin:${PATH}"

RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends tini \
 && rm -rf /var/lib/apt/lists/* \
 && (userdel -r ubuntu 2>/dev/null || true) \
 && useradd -r -u 1000 -m -d /home/seatunnel -s /bin/bash seatunnel

COPY --from=upstream --chown=1000:1000 /opt/seatunnel /opt/seatunnel
COPY --chown=1000:1000 --chmod=0755 entrypoint.sh /opt/seatunnel/bin/fast2dev-entrypoint.sh

USER 1000
WORKDIR /opt/seatunnel
EXPOSE 5801 8080

ENTRYPOINT ["/usr/bin/tini", "--", "/opt/seatunnel/bin/fast2dev-entrypoint.sh"]
CMD ["master"]
