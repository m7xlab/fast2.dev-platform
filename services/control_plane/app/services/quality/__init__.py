"""F2DQ (fast2.dev Data Quality) services package.

The user-visible product name is ``f2dq``; the directory name
``quality/`` is kept for compatibility with existing imports.

Submodules:
  * ``registry``   — scans ``/data/projects/`` and keeps the DB in sync.
  * ``runner``     — runs the in-process f2dq engine for a single
                     project, writes JSON to
                     ``/data/reports/<n>/``.
  * ``scheduler``  — installs an APScheduler cron job per enabled project.
"""