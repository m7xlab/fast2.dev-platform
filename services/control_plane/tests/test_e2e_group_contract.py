import ast
import json
from pathlib import Path

from app.services.metric_facts import store

REPO = Path(__file__).resolve().parents[3]
PLAN = Path(__file__).resolve().parents[2] / "cicd" / "runner" / "src" / "fast2dev_ci" / "airflow" / "plan.py"
FRESHNESS = (REPO / "platform" / "charts" / "infra_services_charts" / "services_monitoring" / "dashboards"
             / "03-data-services" / "f2d-data-freshness.json")


def test_ci_runner_tags_e2e_dags_with_the_tags_the_exporter_groups_by():
    assigned = [node.value for node in ast.parse(PLAN.read_text()).body
                if isinstance(node, ast.Assign) and [t.id for t in node.targets if isinstance(t, ast.Name)] == ["E2E_TAGS"]]
    assert len(assigned) == 1
    assert set(ast.literal_eval(assigned[0])) == store.E2E_TAGS


def test_freshness_table_leaves_the_e2e_group_out_of_the_duration_column():
    panel = next(p for p in json.loads(FRESHNESS.read_text())["panels"] if p.get("id") == 10)
    target = next(t for t in panel["targets"] if t["refId"] == "C")
    assert "fast2dev_airflow_dag_last_run_duration_seconds" in target["expr"]
    assert f'dag_id!="{store.E2E_DAG_ID}"' in target["expr"]
