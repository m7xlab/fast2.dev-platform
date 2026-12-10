# fast2dev-analysis-metabase

Metabase 0.65.6 on a glibc Java runtime (Eclipse Temurin 25, Ubuntu Noble) with the
MotherDuck DuckDB driver 1.5.5.0 built in. The official image is Alpine (musl), where the
DuckDB JDBC native library cannot load, so MotherDuck installs use this image.

```bash
docker pull m7xlab/fast2dev-analysis-metabase:v0.65.6-1.0.0
```

The tag is `v<metabase version>-<fast2.dev build>`. The driver JAR is checked against its
SHA-256 at build time and copied into `MB_PLUGINS_DIR` (default `/plugins`) at start.
The container runs as uid 2000.

Source: [m7xlab/fast2.dev-platform](https://github.com/m7xlab/fast2.dev-platform/tree/main/services/analysis/metabase). Licence: AGPL-3.0 (Metabase).
