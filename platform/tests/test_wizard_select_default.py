from cli import wizard


class _Q:
    def __init__(self):
        self.kwargs = None

    def select(self, prompt, **kwargs):
        self.kwargs = kwargs

        class _A:
            def ask(_self):
                return kwargs.get("default") or kwargs["choices"][0]
        return _A()


def test_select_passes_default_to_prompt(monkeypatch):
    q = _Q()
    monkeypatch.setattr(wizard, "_NON_INTERACTIVE", False)
    monkeypatch.setattr(wizard, "_get_questionary", lambda: q)
    assert wizard.safe_select("Deploy?", ["Skip", "Yes", "Abort"], default="Yes") == "Yes"
    assert q.kwargs["default"] == "Yes"


def test_unknown_default_is_ignored(monkeypatch):
    q = _Q()
    monkeypatch.setattr(wizard, "_NON_INTERACTIVE", False)
    monkeypatch.setattr(wizard, "_get_questionary", lambda: q)
    wizard.safe_select("Pick", ["a", "b"], default="zzz")
    assert q.kwargs["default"] is None
