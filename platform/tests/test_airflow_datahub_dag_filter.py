"""Airflow's DataHub plugin skips E2E review DAGs, so pull request runs leave nothing in DataHub."""
import json
import re
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_orchestration/template_values.yaml"
PLAN = Path(__file__).resolve().parents[2] / "services/cicd/runner/src/fast2dev_ci/airflow/plan.py"


def _dag_filter() -> dict:
    text = TEMPLATE.read_text()
    config = text[text.index("\nconfig:\n"):]
    datahub = config[config.index("\n  datahub:\n"):]
    line = next(l for l in datahub.splitlines() if l.strip().startswith("dag_filter_str:"))
    return json.loads(yaml.safe_load(line.strip())["dag_filter_str"])


def _allowed(pattern: dict, dag_id: str) -> bool:
    if any(re.match(p, dag_id) for p in pattern.get("deny", [])):
        return False
    return any(re.match(p, dag_id) for p in pattern["allow"])


def test_e2e_dags_are_not_reported_to_datahub():
    marker = re.search(r'E2E_DAG_MARKER = "([^"]+)"', PLAN.read_text()).group(1)
    pattern = _dag_filter()
    assert not _allowed(pattern, f"bash_operator_ivdrive_global{marker}DD_261211_ivdrive_global")
    assert not _allowed(pattern, f"k8s_operator_shop_hourly{marker}fix_1")


def test_production_dags_are_still_reported():
    pattern = _dag_filter()
    for dag_id in ("bash_operator_ivdrive_global", "bash_operator_m7xlab_global", "k8s_operator_shop_hourly"):
        assert _allowed(pattern, dag_id)
