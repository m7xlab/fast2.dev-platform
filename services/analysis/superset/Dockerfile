ARG SUPERSET_VERSION=6.1.0
FROM apache/superset:${SUPERSET_VERSION}-py312

USER root

COPY requirements.txt constraints.txt overrides.txt /tmp/

RUN set -eux; \
    apt-get update; \
    apt-get upgrade -y; \
    apt-get install -y --no-install-recommends gcc libpq-dev python3-dev; \
    uv pip install --no-cache --python /app/.venv/bin/python -r /tmp/requirements.txt -c /tmp/constraints.txt --override /tmp/overrides.txt; \
    /usr/local/bin/python -m pip install --no-cache-dir --upgrade uv==0.13.14; \
    apt-get purge -y --auto-remove gcc libpq-dev python3-dev; \
    rm -rf /var/lib/apt/lists/* /tmp/requirements.txt /tmp/constraints.txt /tmp/overrides.txt; \
    /app/.venv/bin/python -c "import sqlalchemy, sqlalchemy_bigquery, snowflake.sqlalchemy, prophet, fastmcp, authlib, pymssql, psycopg2, duckdb, duckdb_engine; assert sqlalchemy.__version__.startswith('1.4.')"

USER superset
