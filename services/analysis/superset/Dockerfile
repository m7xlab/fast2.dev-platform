ARG SUPERSET_VERSION=6.1.0
FROM apache/superset:${SUPERSET_VERSION}

USER root

COPY requirements.txt constraints.txt /tmp/

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends gcc libpq-dev python3-dev; \
    uv pip install --no-cache --python /app/.venv/bin/python -r /tmp/requirements.txt -c /tmp/constraints.txt; \
    apt-get purge -y --auto-remove gcc libpq-dev python3-dev; \
    rm -rf /var/lib/apt/lists/* /tmp/requirements.txt /tmp/constraints.txt; \
    /app/.venv/bin/python -c "import sqlalchemy, sqlalchemy_bigquery, snowflake.sqlalchemy, prophet, fastmcp, authlib, pymssql, psycopg2, duckdb, duckdb_engine; assert sqlalchemy.__version__.startswith('1.4.')"

COPY extensions/bi_tools/manifest.json /app/fast2dev_extensions/bi-tools/dist/manifest.json
COPY extensions/bi_tools/fast2dev_bi_tools /app/fast2dev_extensions/bi-tools/dist/backend/src/fast2dev_bi_tools

USER superset
