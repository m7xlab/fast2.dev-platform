"""The Airflow create-user job waits for migrations and never prints the admin password."""
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_orchestration/template_values.yaml"


def _create_user_script() -> str:
    text = TEMPLATE.read_text()
    start = text.index("createUserJob:")
    block = text[start:text.index("annotations:", start)]
    return block[block.index("args:"):]


def test_create_user_waits_for_migrations_first():
    script = _create_user_script()
    assert script.index("airflow db check-migrations") < script.index("airflow users create")


def test_create_user_never_echoes_or_evals_the_password():
    script = _create_user_script()
    assert "eval" not in script
    for line in script.splitlines():
        if line.strip().startswith(("echo", "printf")):
            assert "password" not in line.lower(), line


def test_scheduler_has_three_minutes_to_start():
    text = TEMPLATE.read_text()
    probe = text[text.index("startupProbe:", text.index("\nscheduler:")):]
    probe = yaml.safe_load("startupProbe:" + probe[len("startupProbe:"):probe.index("command:")])["startupProbe"]
    assert probe["failureThreshold"] * probe["periodSeconds"] >= 180


def test_failed_migration_wait_stops_the_job():
    script = _create_user_script()
    assert script.index("set -e") < script.index("airflow db check-migrations")
