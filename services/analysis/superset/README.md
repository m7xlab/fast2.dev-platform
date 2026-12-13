# fast2dev-analysis-superset

Apache Superset 6.1.0 with the drivers and extras fast2.dev uses, installed at build time
instead of on every pod start: BigQuery, Snowflake, Redshift, SQL Server and PostgreSQL drivers,
Prophet forecasting, OAuth (Authlib), the MCP server (fastmcp) and StatsD metrics.

```bash
docker pull m7xlab/fast2dev-analysis-superset:v6.1.0-1.0.0
```

## MCP tools

The image adds tools to Superset's built-in MCP server through a Superset extension
(`extensions/bi_tools`). They run as the calling user and go through Superset's own
permission and ownership checks:

| Tool | What it does |
|---|---|
| `save_chart` | Create or update a chart of any chart type (maps, deck.gl, treemap, heatmap, ...) from raw params; always stores a query context |
| `get_chart_params` | Read a chart's saved params and query context |
| `query_chart` | Run a saved chart's query, with its saved filters plus optional extra filters |
| `set_dashboard_layout` | Rows, widths, heights, tabs, headers, markdown and CSS |
| `set_dashboard_filters` | Native filters (select, time, range, time grain, time column) and cross-filtering |
| `update_dataset` | Saved metrics, column settings and the default time column |
| `delete_charts`, `delete_dashboards`, `delete_datasets` | Delete objects you own; without `confirm=true` they only list what would go |

Enable them with `FEATURE_FLAGS["ENABLE_EXTENSIONS"] = True` and
`LOCAL_EXTENSIONS = ["/app/fast2dev_extensions/bi-tools"]` in `superset_config.py`.

The tag is `v<superset version>-<fast2.dev build>`. Pins live in `requirements.txt`;
SQLAlchemy stays on 1.4.x (`constraints.txt`) because Superset 6.1 needs it.

The image builds on Superset's official Python 3.11 variant (`apache/superset:6.1.0-py311`)
so security fixes that need a newer Python can be applied. Pillow is pinned past
Superset's own upper bound in `overrides.txt` for the same reason.

Source: [m7xlab/fast2.dev-platform](https://github.com/m7xlab/fast2.dev-platform/tree/main/services/analysis/superset). Licence: Apache-2.0.
