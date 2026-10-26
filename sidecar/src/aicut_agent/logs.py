"""Logging for the AI service and the MCP server.

Both write a time-stamped, size-limited log file under ``%LOCALAPPDATA%\\aicut\\logs`` (override with
``AICUT_LOG_DIR``) in addition to stderr (the service's stderr ends up in Shotcut's own log, which only
keeps the current and the previous run). Secrets that APIs put into URLs (``?key=…``) are blanked out.
"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

SECRET_PARAM = re.compile(r"(?i)([?&](?:api[_-]?key|key|token|access_token|client_id|client_secret|secret)=)[^&\s\"']+")
BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}")
FILE_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
STDERR_FORMAT = "%(levelname)s %(name)s: %(message)s"
MAX_VALUE = 160


def redact(text: str) -> str:
    return BEARER.sub(r"\1***", SECRET_PARAM.sub(r"\1***", text))


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:  # also covers the traceback text
        return redact(super().format(record))


def log_dir() -> Path:
    env = os.environ.get("AICUT_LOG_DIR")
    base = Path(env) if env else Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "logs"
    return base


def brief(params: dict[str, Any] | None, limit: int = MAX_VALUE) -> str:
    """One line for the log: parameter names with shortened values (long texts are cut)."""
    if not params:
        return "{}"
    parts = []
    for k, v in params.items():
        s = v if isinstance(v, str) else repr(v)
        s = s.replace("\n", " ")
        parts.append(f"{k}={s[:limit]}{'…' if len(s) > limit else ''}")
    return "{" + ", ".join(parts) + "}"


def setup(name: str, stderr: bool = True) -> Path | None:
    """Configures the root logger once per process; returns the log file (None if it cannot be written)."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if getattr(root, "_aicut_configured", False):
        return None
    root._aicut_configured = True  # type: ignore[attr-defined]
    for h in list(root.handlers):
        root.removeHandler(h)
    if stderr:
        h = logging.StreamHandler()
        h.setFormatter(RedactingFormatter(STDERR_FORMAT))
        root.addHandler(h)
    path: Path | None = None
    try:
        d = log_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.log"
        fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
        fh.setFormatter(RedactingFormatter(FILE_FORMAT))
        root.addHandler(fh)
    except OSError:
        path = None  # a read-only profile must not stop the service
    return path
