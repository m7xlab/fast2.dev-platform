from cli.service_gates import DEPENDS_ON, blocked_by


def test_failed_dependency_blocks_the_next_service():
    assert blocked_by("4.0_traefik_lb", {"2.0_cert_manager"}, lambda d: True) == "2.0_cert_manager failed in this run"


def test_missing_dependency_blocks():
    assert blocked_by("9.0_idp_sso_manager", set(), lambda d: d != "5.0_stackgres_postgresql") \
        == "5.0_stackgres_postgresql is not deployed"


def test_no_dependencies_never_blocks():
    assert blocked_by("1.0_secret_operator", {"x"}, lambda d: False) is None


def test_dependencies_name_real_service_files():
    from pathlib import Path
    files = {p.stem for p in Path("deployers/services").rglob("*.py")}
    for svc, deps in DEPENDS_ON.items():
        assert svc in files and set(deps) <= files, svc
