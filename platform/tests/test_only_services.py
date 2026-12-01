import click
import pytest

from cli import main


@pytest.fixture(autouse=True)
def _reset():
    yield
    main.set_only_services(None)


def test_short_names():
    assert main.service_short_name("5.0_data_orchestration") == "data_orchestration"
    assert main.service_short_name("12.0_control_plane") == "control_plane"
    assert main.service_short_name("4.5_data_streaming") == "data_streaming"


def test_all_services_selected_by_default():
    main.set_only_services(None)
    assert main.service_selected("7.0_data_governance")


def test_only_listed_services_are_selected():
    main.set_only_services("data_orchestration, 12.0_control_plane")
    assert main.service_selected("5.0_data_orchestration")
    assert main.service_selected("12.0_control_plane")
    assert not main.service_selected("7.0_data_governance")


def test_unknown_service_is_rejected():
    with pytest.raises(click.BadParameter):
        main.set_only_services("data_orchestration,datahub")


def test_help_lists_services_option():
    from click.testing import CliRunner

    result = CliRunner().invoke(main.cli, ["--help"])
    assert "--services" in result.output
