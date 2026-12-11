"""A services reset drops the generated secrets, so the next Phase 2 makes new ones (deploy keys included)."""
import json

from cli import state as st


def test_forget_generated_secrets_removes_file_and_manifest_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    path = st.vault_structure_path("data")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"data-platform-runner": {"ssh-keys-data-orchestrator-repo": {"public": "ssh-ed25519 old"}}}))
    st.record("data", path, ["deployment_finalized"])
    st.record("other", tmp_path / "other.json", ["deployment_finalized"])

    assert st.forget_generated_secrets("data") == path
    assert not path.exists()
    manifest = st._load_manifest()
    assert str(path) not in manifest and str(tmp_path / "other.json") in manifest
    assert st.forget_generated_secrets("data") is None
