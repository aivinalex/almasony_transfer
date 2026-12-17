"""Persistent application settings (JSON in ~/.config/sony-wireless-importer)."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Dict, Optional

from .logging_setup import config_dir

log = logging.getLogger(__name__)

IMPORT_MODES = ("raw_only", "jpeg_only", "raw_jpeg", "all")

IMPORT_MODE_LABELS = {
    "raw_only": "RAW only (.ARW)",
    "jpeg_only": "JPEG only",
    "raw_jpeg": "RAW + JPEG",
    "all": "All supported formats",
}


def default_destination() -> Path:
    return Path.home() / "Pictures" / "SonyWirelessImporter"


@dataclass
class AppSettings:
    destination: str = ""
    import_mode: str = "all"
    create_date_subfolder: bool = True
    skip_existing: bool = True
    preserve_filenames: bool = True
    overwrite_existing: bool = False
    validate_exif: bool = True
    restore_wifi: bool = True
    remember_password: bool = True
    last_host: str = ""

    def __post_init__(self) -> None:
        if not self.destination:
            self.destination = str(default_destination())


def settings_path() -> Path:
    return config_dir() / "settings.json"


def _coerce(key: str, value: Any, fallback: Any) -> Any:
    if isinstance(fallback, bool):
        return value if isinstance(value, bool) else fallback
    if isinstance(fallback, str):
        return value if isinstance(value, str) else fallback
    return value


def load_settings(path: Optional[Path] = None) -> AppSettings:
    path = path or settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return AppSettings()
    except (OSError, ValueError) as exc:
        log.warning("Could not read settings %s (%s); using defaults", path, exc)
        return AppSettings()
    if not isinstance(raw, dict):
        return AppSettings()
    defaults = AppSettings()
    values: Dict[str, Any] = {}
    for f in fields(AppSettings):
        if f.name in raw:
            values[f.name] = _coerce(f.name, raw[f.name], getattr(defaults, f.name))
    try:
        settings = AppSettings(**values)
    except TypeError as exc:  # pragma: no cover - defensive
        log.warning("Invalid settings file (%s); using defaults", exc)
        return defaults
    if settings.import_mode not in IMPORT_MODES:
        settings.import_mode = defaults.import_mode
    return settings


def save_settings(settings: AppSettings, path: Optional[Path] = None) -> None:
    path = path or settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log.warning("Could not save settings to %s: %s", path, exc)
