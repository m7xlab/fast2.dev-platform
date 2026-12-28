import os
import sys
import threading
import time
import types

import importlib

engine = importlib.import_module("app.dbt_engine.compile")


class _Result:
    success = True
    exception = None
    result = None


def test_parallel_projects_each_read_their_own_profiles(tmp_path, monkeypatch):
    seen: dict[str, list[str]] = {}
    active = []
    overlaps = []

    class FakeRunner:
        def invoke(self, argv, project_dir, profiles_dir):
            active.append(project_dir)
            if len(active) > 1:
                overlaps.append(list(active))
            time.sleep(0.05)
            seen.setdefault(project_dir, []).append(os.environ["DBT_PROFILES_DIR"])
            active.remove(project_dir)
            return _Result()

    main = types.ModuleType("dbt.cli.main")
    main.dbtRunner = FakeRunner
    monkeypatch.setitem(sys.modules, "dbt.cli.main", main)
    monkeypatch.setattr(engine, "_home_dir", lambda name: tmp_path / "home" / name)
    monkeypatch.setattr(engine, "_wire_gcp_sa", lambda *a, **k: None)
    monkeypatch.setattr(engine, "_wire_motherduck_token", lambda *a, **k: None)
    monkeypatch.setenv("DBT_PROFILES_DIR", "unset")
    monkeypatch.setenv("HOME", str(tmp_path))

    projects = []
    for name in ("team", "global"):
        project = tmp_path / name
        project.mkdir()
        (project / "profiles.yml").write_text(f"{name}: {{}}\n")
        projects.append(project)

    steps = [engine.DbtStep(name=f"s{i}", args=["run-operation", "m"]) for i in range(3)]
    threads = [
        threading.Thread(target=engine.run_dbt_steps,
                         kwargs={"project_dir": p, "steps": steps, "project_name": p.name})
        for p in projects
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert overlaps == []
    for project in projects:
        assert seen[str(project.resolve())] == [str(project.resolve())] * 3
