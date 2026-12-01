"""dbt step batches and project materialize must not overlap ``dbt deps`` for the same project."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from app.dbt_engine.compile import DbtStep, _lock_for, run_dbt_steps


def test_run_dbt_steps_waits_for_project_lock(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "lock_proj"
    project.mkdir()
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/dev/null")
    calls: list[float] = []

    class FakeResp:
        success = True
        exception = None
        result = None

    class FakeRunner:
        def invoke(self, argv, **kwargs):
            calls.append(time.monotonic())
            assert _lock_for("lock_proj").locked()
            return FakeResp()

    import dbt.cli.main as dbt_main

    monkeypatch.setattr(dbt_main, "dbtRunner", FakeRunner)

    lock = _lock_for("lock_proj")
    lock.acquire()
    done: list[list] = []
    worker = threading.Thread(
        target=lambda: done.append(
            run_dbt_steps(project_dir=project, steps=[DbtStep(name="s", args=["parse"])], project_name="lock_proj")
        )
    )
    worker.start()
    time.sleep(0.3)
    assert not calls, "steps ran while another holder had the project lock"
    lock.release()
    worker.join(timeout=10)
    assert len(calls) == 1 and done and done[0][0].ok
    assert not lock.locked()


def test_materialize_takes_project_lock() -> None:
    import inspect

    from app.services import ci_sync

    src = inspect.getsource(ci_sync.materialize_project)
    assert src.index("_lock_for(name)") < src.index("shutil.rmtree(dest)")
