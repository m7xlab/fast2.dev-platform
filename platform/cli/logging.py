"""
Centralized logging setup for the CLI.

Design goals:
- One log file per ``cli.py`` launch, OVERWRITTEN (not appended) so
  each run starts with a clean slate — easier to grep, easier to share
  for debugging.
- Captures the ROOT logger so every Python log (click, urllib3,
  subprocess, our deployers) lands in the same file.
- Also writes to stderr at INFO by default (``--verbose`` bumps to
  DEBUG) so the user can see what's happening in real time.
- Default log path: ``/tmp/fast2dev-cli.log``. The existing
  ``--logging-file`` flag overrides it (for tests / CI / customer-
  specific paths).
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime
from typing import Optional


# Default log file path. Overwritten on every launch. Can be overridden
# by setting the ``FAST2DEV_LOG_FILE`` env var or by passing a
# ``logging_file`` argument to :func:`setup_cli_logger` (which is what
# the existing ``--logging-file`` flag does).
DEFAULT_LOG_FILE_PREFIX = "/tmp/fast2dev-cli"


def _default_log_file() -> str:
    """Build a timestamped log file name.

    Each ``cli.py`` launch gets a unique file like
    ``/tmp/fast2dev-cli-2026-08-13-09-47-15.log`` so a previous
    run's transcript isn't overwritten. The user can still set
    ``FAST2DEV_LOG_FILE`` or pass ``--logging-file`` to override.
    """
    from datetime import datetime as _dt
    return f"{DEFAULT_LOG_FILE_PREFIX}-{_dt.now().strftime('%Y-%m-%d-%H-%M-%S')}.log"
_LOGGER_NAME = "fast2dev_cli"


def _build_formatter(verbose: bool = False) -> logging.Formatter:
    """Standard formatter for the CLI log file.

    Includes timestamp, level, logger name, and the message. In verbose
    mode the timestamp includes milliseconds so multiple events on the
    same second can be told apart.
    """
    fmt = "%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s" if verbose \
        else "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    return logging.Formatter(
        fmt=fmt,
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def setup_cli_logger(
    logging_file: Optional[str] = None,
    verbose: bool = False,
) -> logging.Logger:
    """Initialize the CLI logging subsystem.

    Sets up the ROOT logger so every Python log lands in the same file.
    Returns the ``fast2dev_cli`` logger so callers can also use it
    directly for their own messages.

    The log file is OVERWRITTEN (mode ``"w"``) on every call so each
    ``cli.py`` launch starts with a clean file.

    Parameters
    ----------
    logging_file : str, optional
        Path to the log file. Defaults to ``$FAST2DEV_LOG_FILE`` if
        set, otherwise ``/tmp/fast2dev-cli.log``.
    verbose : bool
        If True, the console handler logs at DEBUG; otherwise INFO.
        The file handler always logs at DEBUG so the file has the
        full transcript regardless of what the user sees.
    """
    log_path = (
        logging_file
        or os.environ.get("FAST2DEV_LOG_FILE")
        or _default_log_file()
    )

    # 1) Root logger — captures everything (urllib3, click, our code).
    #    level=DEBUG so the file has the full transcript.
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    # Clear any existing handlers (idempotent re-runs in the same
    # process — important because the bootstrap calls this before
    # the re-exec dance and again after it).
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # 2) File handler — OVERWRITES the file each launch.
    try:
        file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(_build_formatter(verbose=True))
        root_logger.addHandler(file_handler)
    except OSError as exc:
        # If the user passed a bad path, fall back to /tmp and keep
        # going — better to log somewhere than nowhere.
        print(f"[fast2dev] WARNING: cannot open log file {log_path!r}: {exc}. "
              f"Falling back to {DEFAULT_LOG_FILE_PREFIX}-<ts>.log.", file=sys.stderr)
        file_handler = logging.FileHandler(DEFAULT_LOG_FILE_PREFIX, mode="w", encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(_build_formatter(verbose=True))
        root_logger.addHandler(file_handler)
        log_path = DEFAULT_LOG_FILE

    # 3) Console handler — INFO by default, DEBUG with --verbose.
    #     Goes to stderr so it doesn't interfere with the click output.
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    console_handler.setFormatter(_build_formatter(verbose=False))
    root_logger.addHandler(console_handler)

    # 4) Library loggers — quiet down chatty ones unless verbose.
    #     We still want them to flow through the root handler so they
    #     end up in the log file; we just don't want to flood stderr.
    if not verbose:
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("google.auth").setLevel(logging.WARNING)
        logging.getLogger("google.cloud").setLevel(logging.WARNING)
        logging.getLogger("kubernetes").setLevel(logging.WARNING)

    # 5) Banner — at DEBUG so it shows in the file always, but only
    #    on stderr when --verbose is set (default stderr is INFO).
    logger = logging.getLogger(_LOGGER_NAME)
    logger.debug("=" * 80)
    logger.debug("Fast2.Dev Platform Deployment CLI Started")
    logger.debug("All wizard steps, deployer calls, and errors are "
                 "logged to this file.")
    logger.debug(f"Timestamp:    {datetime.now().isoformat()}")
    logger.debug(f"Log file:     {log_path} (mode='w' = overwrite)")
    logger.debug(f"Verbose:      {verbose}")
    logger.debug(f"Python:       {sys.version.split()[0]} ({sys.executable})")
    logger.debug(f"CWD:          {os.getcwd()}")
    logger.debug("=" * 80)
    # The file-path hint only shows with --verbose (single line).
    logger.debug(f"[fast2dev] log file: {log_path}")

    # Also stash on a module-level global so the bootstrap can read it.
    global _log_path
    _log_path = log_path
    return logger


# Standard "mode" icons used by :func:`log_step` so wizard / deployer
# progress is easy to grep visually. Mapping is short by design so
# log lines stay one-line-readable.
_ICONS = {
    "ok":      "✅",
    "fail":    "❌",
    "warn":    "⚠️ ",
    "info":    "ℹ️ ",
    "step":    "▶",
    "wait":    "⏳",
    "rocket":  "🚀",
    "lock":    "🔒",
    "sh":      "🛡️ ",  # shield
}


def log_step(kind: str, message: str, *, level: int = logging.INFO) -> None:
    """Log a single wizard / deployer step with a mode icon prefix.

    ``kind`` is one of: ``ok``, ``fail``, ``warn``, ``info``,
    ``step``, ``wait``, ``rocket``, ``lock``, ``sh`` — or any
    other string (used verbatim as the prefix).
    """
    icon = _ICONS.get(kind, f"[{kind}]")
    logging.getLogger(_LOGGER_NAME).log(level, f"{icon} {message}")


# Module-level state — set by setup_cli_logger.
_log_path: Optional[str] = None


def configure_terragrunt_cache() -> None:
    """Configure ``TG_DOWNLOAD_DIR`` to a short path to avoid Windows long-path issues.

    Without this, Terragrunt on Windows can produce ``.terraform`` paths
    that exceed the 260-character MAX_PATH limit. We set a short, fixed
    path (``/tmp/terragrunt-cache`` on Linux/macOS, ``C:\\temp\\terragrunt-cache``
    on Windows) and create the directory if it doesn't exist.
    """
    if not os.environ.get("TG_DOWNLOAD_DIR"):
        import platform
        system = platform.system().lower()
        if system == "windows":
            cache_path = r"C:\temp\terragrunt-cache"
        else:
            cache_path = "/tmp/terragrunt-cache"
        os.environ["TG_DOWNLOAD_DIR"] = cache_path
        try:
            os.makedirs(cache_path, exist_ok=True)
        except OSError:
            pass
