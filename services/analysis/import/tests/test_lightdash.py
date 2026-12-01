from fast2dev_bi.lightdash import preview_name
from fast2dev_bi.util import strip_jinja


def test_preview_name_slug():
    assert preview_name("IvDrive", "feat/my-branch") == "IvDrive_feat_my_branch"
    assert preview_name("sales", "MAIN") == "sales_main"


def test_strip_jinja():
    raw = "key: {{ env_var('X') }}\nother: 1\n"
    assert "{{" not in strip_jinja(raw)
    assert "other: 1" in strip_jinja(raw)
