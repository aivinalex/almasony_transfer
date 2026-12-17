"""Application bootstrap: QApplication, style, icon, main window."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .. import APP_ID, APP_NAME, ORG_NAME, __version__
from ..logging_setup import log_file, setup_logging
from .main_window import MainWindow
from .theme import STYLESHEET

log = logging.getLogger(__name__)


def asset_path(name: str) -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / name


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_ID,
                                     description=f"{APP_NAME} {__version__}")
    parser.add_argument("--version", action="version",
                        version=f"{APP_NAME} {__version__}")
    parser.add_argument("--debug", action="store_true", help="enable debug logging")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logger = setup_logging(debug=args.debug)
    logger.info("Starting %s %s (python %s)", APP_NAME, __version__, sys.version.split()[0])

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setDesktopFileName(APP_ID)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)

    icon_file = asset_path("sony-wireless-importer.svg")
    if icon_file.is_file():
        app.setWindowIcon(QIcon(str(icon_file)))

    window = MainWindow()
    window.show()
    code = app.exec()
    logger.info("Exiting with code %s (log: %s)", code, log_file())
    return code
