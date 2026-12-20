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
    pinned.write_text(encoding="utf-8", errors="surrogateescape", data=
        "fast2dev-dbt-runner==1.0.2\n"
        "my-fast2dev-dbt-runner==0.1.0\n"
        "pip install fast2dev-dbt-runner==<version>\n"
        "Install fast2dev-dbt-runner==1.0.2. Then fast2dev-dbt-runner==1.0.2+local.\n"
        "caf\u00e9 \udcff\n"
    )
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "package_pin_files", lambda: iter([pinned]))
    manifest = {"services/dbt/workflow-runner": "1.1.1"}

    assert mod.rewrite_package_pins(manifest, write=False)
    assert "==1.0.2" in pinned.read_text(encoding="utf-8", errors="surrogateescape")

    mod.rewrite_package_pins(manifest, write=True)
    assert pinned.read_text(encoding="utf-8", errors="surrogateescape") == (
        "fast2dev-dbt-runner==1.1.1\n"
        "my-fast2dev-dbt-runner==0.1.0\n"
        "pip install fast2dev-dbt-runner==<version>\n"
        "Install fast2dev-dbt-runner==1.1.1. Then fast2dev-dbt-runner==1.1.1.\n"
        "caf\u00e9 \udcff\n"
    )
    assert mod.rewrite_package_pins(manifest, write=False) == []


def test_package_pin_without_manifest_entry_is_drift(tmp_path, monkeypatch):
    mod = _versions()
    monkeypatch.setattr(mod, "package_pin_files", lambda: iter([]))
    drift = mod.rewrite_package_pins({}, write=False)
    assert drift and "services/dbt/workflow-runner" in drift[0]


def test_package_pin_variants_and_line_endings(tmp_path, monkeypatch):
    mod = _versions()
    pinned = tmp_path / "requirements.txt"
    pinned.write_bytes(
        b"fast2dev-dbt-runner == 1.0.2\r\n"
        b"fast2dev-dbt-runner[bigquery]==1.0.2\r\n"
        b"fast2dev-dbt-runner==v1.0.2\r\n"
    )
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "package_pin_files", lambda: iter([pinned]))

    mod.rewrite_package_pins({"services/dbt/workflow-runner": "1.1.1"}, write=True)
    assert pinned.read_bytes() == (
        b"fast2dev-dbt-runner==1.1.1\r\n"
        b"fast2dev-dbt-runner[bigquery]==1.1.1\r\n"
        b"fast2dev-dbt-runner==1.1.1\r\n"
    )


def test_service_readmes_are_synced(tmp_path, monkeypatch):
    mod = _versions()
    readme = tmp_path / "services" / "analysis" / "metabase" / "README.md"
    notes = tmp_path / "services" / "analysis" / "metabase" / "NOTES.md"
    skipped = tmp_path / "services" / "analysis" / "metabase" / "node_modules" / "README.md"
    for p in (readme, notes, skipped):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("docker pull m7xlab/fast2dev-analysis-metabase:v0.65.6-1.0.0\n")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "SCAN_ROOTS", [])

    assert list(mod.iter_files()) == [readme]
    assert mod.rewrite_text(readme.read_text(), {"fast2dev-analysis-metabase": "v0.65.6-1.1.0"}) == (
        "docker pull m7xlab/fast2dev-analysis-metabase:v0.65.6-1.1.0\n"
    )
