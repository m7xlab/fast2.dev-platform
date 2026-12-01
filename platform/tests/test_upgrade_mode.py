"""--upgrade: phases 4 and 5 deploy services that are already on the cluster again."""
from types import SimpleNamespace

import pytest

from cli import main


@pytest.fixture(autouse=True)
def reset_upgrade():
    yield
    main.set_upgrade(False)


def _manager(**flags):
    manager = main.DeploymentManager.__new__(main.DeploymentManager)
    manager.state = SimpleNamespace(**{"config": {}, "infra_services_deployed": False, "data_services_deployed": False, **flags})
    manager.dry_run = False
    return manager


@pytest.mark.parametrize("phase, flag", [("phase_4_infra_services", "infra_services_deployed"),
                                         ("phase_5_data_services", "data_services_deployed")])
def test_finished_phase_is_skipped_without_upgrade(phase, flag):
    manager = _manager(**{flag: True})
    assert getattr(manager, phase)() is True


@pytest.mark.parametrize("phase, flag", [("phase_4_infra_services", "infra_services_deployed"),
                                         ("phase_5_data_services", "data_services_deployed")])
def test_upgrade_runs_a_finished_phase_again(phase, flag, capsys):
    main.set_upgrade(True)
    manager = _manager(**{flag: True})
    assert getattr(manager, phase)() is False
    assert "No configuration found" in capsys.readouterr().out


def test_upgrade_flag_is_offered():
    from click.testing import CliRunner
    assert "--upgrade" in CliRunner().invoke(main.cli, ["--help"]).output
