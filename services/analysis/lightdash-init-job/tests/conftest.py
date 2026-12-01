import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "BI_CUSTOMER_ROOT_USER_API_TOKEN",
        "BI_CUSTOMER_ROOT_DOMAIN",
        "BI_DB",
        "BI_DB_HOST",
        "BI_DB_PORT",
        "BI_DB_USER",
        "BI_DB_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)
