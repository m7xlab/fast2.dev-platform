import pytest

from app.routers.auth import safe_next


@pytest.mark.parametrize("value", ["/", "/admin", "/f2dq/sales?tab=1#x"])
def test_local_paths_are_kept(value):
    assert safe_next(value) == value


@pytest.mark.parametrize("value", [None, "", "https://evil.example", "//evil.example", "/\\evil.example", "evil", "javascript:alert(1)", "/a\r\nSet-Cookie: x=1"])
def test_other_targets_fall_back_to_root(value):
    assert safe_next(value) == "/"
