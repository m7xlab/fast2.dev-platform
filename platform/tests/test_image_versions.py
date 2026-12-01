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
