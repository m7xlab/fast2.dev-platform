import base64
import subprocess

from utils.customer_secret_manager_operations import CustomerSecretManager


def test_secret_values_are_merged_over_stdin(monkeypatch, tmp_path):
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[:3] == ["kubectl", "get", "secret"]:
            return subprocess.CompletedProcess(cmd, 0, base64.b64encode(b"root-tok").decode(), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok = CustomerSecretManager.publish_extra_secrets(
        service_name="cert-manager", secrets={"email": "a@b.c"}, kube_config_path="kc"
    )
    assert ok
    cmd, kw = calls[-1]
    joined = " ".join(cmd)
    assert "kv patch" in joined and "kv put" in joined
    assert "root-tok" not in joined and "a@b.c" not in joined
    assert kw["input"].startswith("root-tok\n")
    assert '"email": "a@b.c"' in kw["input"]
    assert cmd[-1] == "secret/data-infrastructure-service/cert-manager"
