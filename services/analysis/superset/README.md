# fast2dev-analysis-superset

Apache Superset 6.1.0 with the drivers and extras fast2.dev uses, installed at build time
instead of on every pod start: BigQuery, Snowflake, Redshift, SQL Server and PostgreSQL drivers,
Prophet forecasting, OAuth (Authlib), the MCP server (fastmcp) and StatsD metrics.

```bash
docker pull m7xlab/fast2dev-analysis-superset:v6.1.0-1.0.0
```

The tag is `v<superset version>-<fast2.dev build>`. Pins live in `requirements.txt`;
SQLAlchemy stays on 1.4.x (`constraints.txt`) because Superset 6.1 needs it.

Source: [m7xlab/fast2.dev-platform](https://github.com/m7xlab/fast2.dev-platform/tree/main/services/analysis/superset). Licence: Apache-2.0.
