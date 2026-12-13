ARG SUPERSET_VERSION=6.1.0
FROM apache/superset:${SUPERSET_VERSION}-py311

USER root

COPY requirements.txt constraints.txt overrides.txt /tmp/

RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends -o Dpkg::Options::=--force-confold; \
    apt-get install -y --no-install-recommends gcc libpq-dev python3-dev; \
    /usr/local/bin/python -m pip install --no-cache-dir --upgrade uv==0.13.15; \
    uv pip install --no-cache --python /app/.venv/bin/python -r /tmp/requirements.txt -c /tmp/constraints.txt --override /tmp/overrides.txt; \
    apt-get purge -y --auto-remove gcc libpq-dev python3-dev; \
    rm -rf /var/lib/apt/lists/* /tmp/requirements.txt /tmp/constraints.txt /tmp/overrides.txt; \
    /app/.venv/bin/python -c "import PIL, sqlalchemy, sqlalchemy_bigquery, snowflake.sqlalchemy, prophet, fastmcp, authlib, pymssql, psycopg2, duckdb, duckdb_engine; assert sqlalchemy.__version__.startswith('1.4.'); assert PIL.__version__ == '13.0.0'"

COPY extensions/bi_tools/manifest.json /app/fast2dev_extensions/bi-tools/dist/manifest.json
COPY extensions/bi_tools/fast2dev_bi_tools /app/fast2dev_extensions/bi-tools/dist/backend/src/fast2dev_bi_tools

USER superset
