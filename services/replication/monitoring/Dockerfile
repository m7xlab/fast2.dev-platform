#
# Replication monitoring image for the new Fast2.Dev brand.
# Runs psql against the cluster's Postgres to refresh materialized views
# in the airbyte public_staging schema. Uses the official postgres image
# (not bitnami) so we ship the matching psql client.
#
FROM postgres:17.12-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*
USER 0
RUN mkdir -p /fast2dev/monitoring_schema
COPY ./monitoring_schema/ /fast2dev/monitoring_schema/
RUN chmod +x /fast2dev/monitoring_schema/run_refresh.sh
USER 70

ENTRYPOINT ["/fast2dev/monitoring_schema/run_refresh.sh"]