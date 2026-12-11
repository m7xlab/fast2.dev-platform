"""Fast2.Dev dbt runner — Airflow operators generated from a dbt manifest."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("fast2dev-dbt-runner")
except PackageNotFoundError:
    __version__ = "1.0.1"

from fast2dev_dbt_runner.cached_manifest_loader import (
    clear_cache,
    get_cache_stats,
    load_dbt_manifest_cached,
)

__all__ = [
    "__version__",
    "clear_cache",
    "get_cache_stats",
    "load_dbt_manifest_cached",
]

try:
    from fast2dev_dbt_runner.airbyte_task_group_builder import TaskBuilder
    from fast2dev_dbt_runner.dbt_manifest_parser_api_operator import (
        DbtManifestParser as DbtManifestParserApiOperator,
    )
    from fast2dev_dbt_runner.dbt_manifest_parser_bash_operator import (
        DbtManifestParser as DbtManifestParserBashOperator,
    )
    from fast2dev_dbt_runner.dbt_manifest_parser_gke_operator import (
        DbtManifestParser as DbtManifestParserGkeOperator,
    )
    from fast2dev_dbt_runner.dbt_manifest_parser_k8s_operator import (
        DbtManifestParser as DbtManifestParserK8sOperator,
    )
except ImportError:
    # Airflow is optional at import time; operators load when the extra is installed.
    pass
else:
    __all__ += [
        "DbtManifestParserApiOperator",
        "DbtManifestParserBashOperator",
        "DbtManifestParserGkeOperator",
        "DbtManifestParserK8sOperator",
        "TaskBuilder",
    ]
