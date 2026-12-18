"""Every pinned fast2.dev image tag must match services.yaml (scripts/versions.py)."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _versions():
    spec = importlib.util.spec_from_file_location("versions", ROOT / "scripts" / "versions.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_image_tags_match_services_yaml():
    drift = _versions().sync(write=False)
    assert drift == [], "Run: python scripts/versions.py sync\n" + "\n".join(drift)


def test_images_json_lists_every_image():
    mod = _versions()
    data = mod.load_services()
    assert mod.IMAGES_JSON.read_text() == mod.images_payload(data)


def test_package_pins_follow_release_manifest(tmp_path, monkeypatch):
    mod = _versions()
    pinned = tmp_path / "values.yaml"
    pinned.write_text(
        "fast2dev-dbt-runner==1.0.2\n"
        "my-fast2dev-dbt-runner==0.1.0\n"
        "pip install fast2dev-dbt-runner==<version>\n"
    )
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "package_pin_files", lambda: iter([pinned]))
    manifest = {"services/dbt/workflow-runner": "1.1.1"}

    assert mod.rewrite_package_pins(manifest, write=False)
    assert "==1.0.2" in pinned.read_text()

    mod.rewrite_package_pins(manifest, write=True)
    assert pinned.read_text() == (
        "fast2dev-dbt-runner==1.1.1\n"
        "my-fast2dev-dbt-runner==0.1.0\n"
        "pip install fast2dev-dbt-runner==<version>\n"
    )
    assert mod.rewrite_package_pins(manifest, write=False) == []
