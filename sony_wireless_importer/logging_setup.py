"""Logging and XDG directory helpers."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_ID = "sony-wireless-importer"

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_configured = False


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_ID


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_ID


def log_dir() -> Path:
    return data_dir() / "logs"


def log_file() -> Path:
    return log_dir() / "importer.log"


def setup_logging(debug: bool = False, console: bool = True) -> logging.Logger:
    """Configure the root logger once. Safe to call from every entry point."""
    global _configured
    root = logging.getLogger()
    if not _configured:
        root.setLevel(logging.DEBUG if debug else logging.INFO)
        formatter = logging.Formatter(_LOG_FORMAT)
        try:
            log_dir().mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                str(log_file()), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        except OSError:
            pass  # read-only home; logging to file is best-effort only
        if console:
            stream_handler = logging.StreamHandler()
            stream_handler.setFormatter(formatter)
            root.addHandler(stream_handler)
        _configured = True
    return logging.getLogger(APP_ID)
