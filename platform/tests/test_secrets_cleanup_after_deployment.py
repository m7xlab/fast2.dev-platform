"""Generated secrets are removed after a finalized deployment or when a new deployment starts."""
from cli import state as st

ALL_PHASES = ["infrastructure_deployed", "secrets_generated", "repositories_configured",
              "infra_services_deployed", "data_services_deployed", "deployment_finalized"]


def _secrets(tmp_path, monkeypatch, customer="data"):
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    path = st.vault_structure_path(customer)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    return path


def test_finalized_deployment_removes_the_secrets_file_even_though_phase_1_ran_before_it(tmp_path, monkeypatch):
    path = _secrets(tmp_path, monkeypatch)
    st.record("data", path, ALL_PHASES)
    for phase in ALL_PHASES[1:]:
        st.mark_phase_used("data", phase)
    assert st.cleanup("data", everything=True) == [path]
    assert not path.exists() and str(path) not in st._load_manifest()


def test_untracked_secrets_file_is_removed_too_and_other_customers_stay(tmp_path, monkeypatch):
    path = _secrets(tmp_path, monkeypatch)
    other = _secrets(tmp_path, monkeypatch, customer="other")
    st.record("other", other, ["deployment_finalized"])
    assert st.cleanup("data", everything=True) == [path]
    assert other.exists() and str(other) in st._load_manifest()


def test_partial_cleanup_keeps_files_still_needed(tmp_path, monkeypatch):
    path = _secrets(tmp_path, monkeypatch)
    st.record("data", path, ["deployment_finalized"])
    assert st.cleanup("data") == [] and path.exists()
