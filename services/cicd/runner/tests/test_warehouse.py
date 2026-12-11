import pytest

from fast2dev_ci import publish, warehouse
from fast2dev_ci.util import CIError


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(warehouse, "_prepared", None)
    for name in ("MOTHERDUCK_TOKEN", "MOTHERDUCK_DATABASE"):
        monkeypatch.delenv(name, raising=False)


def test_motherduck_prepare(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "tok")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    assert warehouse.prepare(tmp_path / "secrets") == "motherduck"


@pytest.mark.parametrize("missing", ["MOTHERDUCK_TOKEN", "MOTHERDUCK_DATABASE"])
def test_motherduck_missing_env(monkeypatch, tmp_path, missing):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "tok")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    monkeypatch.delenv(missing)
    with pytest.raises(CIError, match=missing):
        warehouse.prepare(tmp_path / "secrets")


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_recipes_exist_for_every_platform(provider):
    for dwh in warehouse.PLATFORMS:
        assert (publish.RECIPES / dwh / f"{provider}.yml").is_file()
