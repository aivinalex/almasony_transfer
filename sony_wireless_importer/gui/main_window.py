"""Main application window."""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFileDialog, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QRadioButton, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from .. import camera_connection, camera_discovery, camera_registry
from .. import settings as settings_module
from .. import transfer_engine
from ..transfer_queue import TransferQueue, QueueStats
from .dialogs import ask_password
from .workers import (ConnectResult, ConnectWorker, DiscoveryWorker,
                      EnumerateWorker, ImportWorker)

log = logging.getLogger(__name__)

MODE_ORDER = ("raw_jpeg", "jpeg_only", "raw_only", "all")

MODE_DESCRIPTIONS = {
    "raw_jpeg": "Import RAW files and JPEG files (camera JPEG previews are included when "
                "no RAW file is offered for a RAW shot).",
    "jpeg_only": "Import JPEG files only — including camera-rendered JPEG previews of "
                 "RAW shots, saved as *.preview.JPG.",
    "raw_only": "Import genuine RAW files (.ARW) only. Items for which the camera only "
                "offers JPEG previews are skipped.",
    "all": "Import every supported item the camera offers.",
}


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1060, 820)

        self.app_settings = settings_module.load_settings()
        self.credentials = camera_connection.CredentialStore()
        self.session = (camera_connection.CameraSession()
                        if camera_connection.nmcli_available() else None)

        self.candidates: List[camera_discovery.Candidate] = []
        self.connection: Optional[ConnectResult] = None
        self.enumeration: Optional[transfer_engine.EnumerationResult] = None
        self.queue: Optional[TransferQueue] = None

        self._scan_worker: Optional[DiscoveryWorker] = None
        self._connect_worker: Optional[ConnectWorker] = None
        self._enumerate_worker: Optional[EnumerateWorker] = None
        self._import_worker: Optional[ImportWorker] = None

        self._import_started_at = 0.0
        self._current_item = None
        self._current_written = 0
        self._current_total = 0
        self._speed_marks: deque = deque(maxlen=40)

        self._build_ui()
        self._apply_settings_to_ui()
        self._set_connection_ui(None)

        self.statusBar().showMessage(f"{APP_NAME} {__version__} — ready")
        QTimer.singleShot(400, self._auto_scan)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("Central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 12, 18, 8)
        root.setSpacing(6)
        root.addLayout(self._build_header())
        root.addWidget(self._build_camera_group())
        root.addWidget(self._build_settings_group())
        root.addWidget(self._build_transfer_group(), 1)

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(12)
        text_column = QVBoxLayout()
        text_column.setSpacing(1)
        title = QLabel(APP_NAME)
        title.setObjectName("AppTitle")
        subtitle = QLabel("Wireless photo import for Sony cameras · "
                          "ImagingEdge4Linux transfer engine")
        subtitle.setObjectName("AppSubtitle")
        text_column.addWidget(title)
        text_column.addWidget(subtitle)
        header.addLayout(text_column)
        header.addStretch(1)
        version = QLabel(f"v{__version__}")
        version.setObjectName("StatusLabel")
        header.addWidget(version, 0, Qt.AlignTop)
        return header

    def _build_camera_group(self) -> QGroupBox:
        group = QGroupBox("CAMERA")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        scan_row = QHBoxLayout()
        self.scan_btn = QPushButton("Scan for cameras")
        self.scan_btn.clicked.connect(self.start_scan)
        self.scan_status = QLabel("Not scanned yet")
        self.scan_status.setObjectName("StatusLabel")
        scan_row.addWidget(self.scan_btn)
        scan_row.addWidget(self.scan_status, 1)
        layout.addLayout(scan_row)

        list_row = QHBoxLayout()
        self.camera_list = QListWidget()
        self.camera_list.setMaximumHeight(84)
        self.camera_list.currentRowChanged.connect(self._on_candidate_selected)
        self.camera_list.itemDoubleClicked.connect(lambda _item: self.connect_selected())
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setProperty("role", "primary")
        self.connect_btn.clicked.connect(self.connect_selected)
        self.connect_btn.setEnabled(False)
        list_row.addWidget(self.camera_list, 1)
        list_row.addWidget(self.connect_btn)
        layout.addLayout(list_row)

        manual_row = QHBoxLayout()
        self.ip_edit = QLineEdit()
        self.ip_edit.setPlaceholderText("Camera IP address (e.g. 192.168.122.1)")
        self.ip_edit.returnPressed.connect(self.connect_manual)
        self.ip_btn = QPushButton("Connect via IP")
        self.ip_btn.clicked.connect(self.connect_manual)
        manual_row.addWidget(self.ip_edit, 1)
        manual_row.addWidget(self.ip_btn)
        layout.addLayout(manual_row)

        self.camera_title = QLabel("No camera connected")
        self.camera_title.setObjectName("CameraTitle")
        layout.addWidget(self.camera_title)
        self.camera_details = QLabel("")
        self.camera_details.setObjectName("StatusLabel")
        self.camera_details.setWordWrap(True)
        layout.addWidget(self.camera_details)

        self.limits_label = QLabel("")
        self.limits_label.setObjectName("LimitLabel")
        self.limits_label.setWordWrap(True)
        self.limits_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.limits_label)

        action_row = QHBoxLayout()
        self.enumerate_btn = QPushButton("Refresh file list")
        self.enumerate_btn.clicked.connect(self.enumerate_camera)
        self.enumerate_btn.setEnabled(False)
        self.disconnect_btn = QPushButton("Disconnect && restore Wi-Fi")
        self.disconnect_btn.setProperty("role", "danger")
        self.disconnect_btn.clicked.connect(self.disconnect_camera)
        self.disconnect_btn.setEnabled(False)
        action_row.addWidget(self.enumerate_btn)
        action_row.addStretch(1)
        action_row.addWidget(self.disconnect_btn)
        layout.addLayout(action_row)
        return group

    def _build_settings_group(self) -> QGroupBox:
        group = QGroupBox("IMPORT SETTINGS")
        grid = QGridLayout(group)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel("Format:"), 0, 0, Qt.AlignTop)
        mode_column = QVBoxLayout()
        mode_column.setSpacing(2)
        self.mode_group = QButtonGroup(self)
        self.mode_radios: Dict[str, QRadioButton] = {}
        for index, mode in enumerate(MODE_ORDER):
            radio = QRadioButton(settings_module.IMPORT_MODE_LABELS[mode])
            radio.setToolTip(MODE_DESCRIPTIONS[mode])
            self.mode_group.addButton(radio, index)
            self.mode_radios[mode] = radio
            mode_column.addWidget(radio)
            radio.toggled.connect(self._on_settings_changed)
        grid.addLayout(mode_column, 0, 1, 1, 2)

        grid.addWidget(QLabel("Destination:"), 1, 0)
        self.dest_edit = QLineEdit()
        self.dest_edit.editingFinished.connect(self._on_settings_changed)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_destination)
        dest_row = QHBoxLayout()
        dest_row.addWidget(self.dest_edit, 1)
        dest_row.addWidget(browse_btn)
        grid.addLayout(dest_row, 1, 1, 1, 2)

        self.chk_date = QCheckBox("Create subfolder by date (YYYY-MM-DD)")
        self.chk_skip = QCheckBox("Skip already downloaded files")
        self.chk_preserve = QCheckBox("Preserve original file names")
        self.chk_overwrite = QCheckBox("Overwrite existing files")
        self.chk_exif = QCheckBox("Validate JPEG / EXIF after download")
        self.chk_restore = QCheckBox("Restore previous Wi-Fi after import")
        check_left = QVBoxLayout()
        check_left.setSpacing(3)
        for chk in (self.chk_date, self.chk_preserve, self.chk_exif):
            check_left.addWidget(chk)
        check_right = QVBoxLayout()
        check_right.setSpacing(3)
        for chk in (self.chk_skip, self.chk_overwrite, self.chk_restore):
            check_right.addWidget(chk)
        grid.addLayout(check_left, 2, 1)
        grid.addLayout(check_right, 2, 2)
        for chk in (self.chk_date, self.chk_skip, self.chk_preserve,
                    self.chk_overwrite, self.chk_exif, self.chk_restore):
            chk.toggled.connect(self._on_settings_changed)

        self.selection_label = QLabel("Connect to a camera to see what can be imported.")
        self.selection_label.setObjectName("StatusLabel")
        self.selection_label.setWordWrap(True)
        grid.addWidget(self.selection_label, 3, 0, 1, 3)

        self.notice_label = QLabel("")
        self.notice_label.setObjectName("NoticeLabel")
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(False)
        grid.addWidget(self.notice_label, 4, 0, 1, 3)
        return group

    def _build_transfer_group(self) -> QGroupBox:
        group = QGroupBox("TRANSFER")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        buttons = QHBoxLayout()
        self.start_btn = QPushButton("Start import")
        self.start_btn.setProperty("role", "primary")
        self.start_btn.clicked.connect(self.start_import)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self.pause_import)
        self.resume_btn = QPushButton("Resume")
        self.resume_btn.clicked.connect(self.resume_import)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("role", "danger")
        self.cancel_btn.clicked.connect(self.cancel_import)
        self.retry_btn = QPushButton("Retry failed (0)")
        self.retry_btn.clicked.connect(self.retry_failed)
        for button in (self.start_btn, self.pause_btn, self.resume_btn,
                       self.cancel_btn, self.retry_btn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.overall_bar = QProgressBar()
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setFormat("%v / %m files")
        layout.addWidget(self.overall_bar)

        self.file_bar = QProgressBar()
        self.file_bar.setObjectName("FileProgress")
        self.file_bar.setRange(0, 100)
        self.file_bar.setValue(0)
        self.file_bar.setTextVisible(False)
        layout.addWidget(self.file_bar)

        self.progress_detail = QLabel("No transfer running")
        self.progress_detail.setObjectName("ProgressDetail")
        layout.addWidget(self.progress_detail)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(800)
        self.log_view.setPlaceholderText("Transfer log…")
        layout.addWidget(self.log_view, 1)
        return group

    # ------------------------------------------------------------------
    # Settings ⇄ UI
    # ------------------------------------------------------------------

    def _apply_settings_to_ui(self) -> None:
        s = replace(self.app_settings)
        widgets = [self.dest_edit, self.chk_date, self.chk_skip, self.chk_preserve,
                   self.chk_overwrite, self.chk_exif, self.chk_restore,
                   *self.mode_radios.values()]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.dest_edit.setText(s.destination)
            radio = self.mode_radios.get(s.import_mode) or self.mode_radios["all"]
            radio.setChecked(True)
            self.chk_date.setChecked(s.create_date_subfolder)
            self.chk_skip.setChecked(s.skip_existing)
            self.chk_preserve.setChecked(s.preserve_filenames)
            self.chk_overwrite.setChecked(s.overwrite_existing)
            self.chk_exif.setChecked(s.validate_exif)
            self.chk_restore.setChecked(s.restore_wifi)
            if s.last_host:
                self.ip_edit.setText(s.last_host)
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._sync_overwrite_state()

    def _collect_settings(self) -> settings_module.AppSettings:
        mode = "all"
        for key, radio in self.mode_radios.items():
            if radio.isChecked():
                mode = key
                break
        s = self.app_settings
        s.destination = self.dest_edit.text().strip() or str(settings_module.default_destination())
        s.import_mode = mode
        s.create_date_subfolder = self.chk_date.isChecked()
        s.skip_existing = self.chk_skip.isChecked()
        s.preserve_filenames = self.chk_preserve.isChecked()
        s.overwrite_existing = self.chk_overwrite.isChecked()
        s.validate_exif = self.chk_exif.isChecked()
        s.restore_wifi = self.chk_restore.isChecked()
        s.last_host = self.ip_edit.text().strip()
        return s

    def _sync_overwrite_state(self) -> None:
        overwrite = self.chk_overwrite.isChecked()
        self.chk_skip.setEnabled(not overwrite)

    def _on_settings_changed(self, *_args) -> None:
        self._sync_overwrite_state()
        self.app_settings = self._collect_settings()
        settings_module.save_settings(self.app_settings)
        self._update_selection_summary()

    def _browse_destination(self) -> None:
        start = self.dest_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose destination folder", start)
        if chosen:
            self.dest_edit.setText(chosen)
            self._on_settings_changed()

    # ------------------------------------------------------------------
    # Small UI helpers
    # ------------------------------------------------------------------

    def _append_log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {text}")

    def _set_connection_ui(self, result: Optional[ConnectResult]) -> None:
        """Update widgets that depend on whether a camera is connected."""
        connected = result is not None
        self.enumerate_btn.setEnabled(connected and self._import_worker is None)
        self.disconnect_btn.setEnabled(connected)
        self.ip_btn.setEnabled(not self._is_busy())
        self.connect_btn.setEnabled(bool(self.camera_list.selectedItems()) and not self._is_busy())
        self.start_btn.setEnabled(connected and self.enumeration is not None
                                  and self._import_worker is None)
        self._update_selection_summary()

    def _is_busy(self) -> bool:
        return bool(self._connect_worker and self._connect_worker.isRunning()) or \
            bool(self._import_worker and self._import_worker.isRunning())

    def _set_transfer_buttons(self, running: bool, paused: bool = False) -> None:
        self.start_btn.setEnabled(not running and self.connection is not None
                                  and self.enumeration is not None)
        self.pause_btn.setEnabled(running and not paused)
        self.resume_btn.setEnabled(running and paused)
        self.cancel_btn.setEnabled(running)
        self._sync_retry_button()

    def _sync_retry_button(self) -> None:
        failed = 0
        if self.queue is not None:
            failed = self.queue.stats().failed
        self.retry_btn.setText(f"Retry failed ({failed})")
        running = bool(self._import_worker and self._import_worker.isRunning())
        self.retry_btn.setEnabled(failed > 0 and not running)

    # ------------------------------------------------------------------
    # Camera discovery
    # ------------------------------------------------------------------

    def _auto_scan(self) -> None:
        if self.connection is None and not self._is_busy():
            self.start_scan()

    def start_scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self.candidates = []
        self.camera_list.clear()
        self.connect_btn.setEnabled(False)
        self.scan_btn.setEnabled(False)
        self.scan_status.setText("Scanning…")
        self._scan_worker = DiscoveryWorker(self)
        worker = self._scan_worker
        worker.status.connect(self.scan_status.setText)
        worker.candidate_found.connect(self._add_candidate)
        worker.finished_with_list.connect(self._on_scan_finished)
        worker.start()

    def _on_scan_finished(self, candidates) -> None:
        self.scan_btn.setEnabled(True)
        if not candidates:
            self.scan_status.setText(
                "No Sony camera found. Start “Send to Smartphone” on the camera "
                "and scan again, or enter the camera IP manually.")
        if self.camera_list.count() and self.camera_list.currentRow() < 0:
            self.camera_list.setCurrentRow(0)

    def _add_candidate(self, candidate) -> None:
        for existing in self.candidates:
            if (existing.source == candidate.source and existing.host == candidate.host
                    and existing.ssid == candidate.ssid):
                return
        self.candidates.append(candidate)
        item = QListWidgetItem(candidate.label())
        item.setToolTip(candidate.detail or candidate.label())
        self.camera_list.addItem(item)
        if self.camera_list.count() == 1:
            self.camera_list.setCurrentRow(0)

    def _candidate_at(self, row: int):
        if 0 <= row < len(self.candidates):
            return self.candidates[row]
        return None

    def _on_candidate_selected(self, row: int) -> None:
        self.connect_btn.setEnabled(row >= 0 and not self._is_busy())
        candidate = self._candidate_at(row)
        if candidate is not None:
            self.scan_status.setText(f"Selected: {candidate.label()}")

    def connect_selected(self) -> None:
        candidate = self._candidate_at(self.camera_list.currentRow())
        if candidate is not None:
            self._connect(candidate)

    def connect_manual(self) -> None:
        raw = self.ip_edit.text().strip()
        if not raw:
            return
        raw = raw.replace("http://", "").rstrip("/")
        host, port = raw, camera_discovery.CAMERA_PORT
        if ":" in raw:
            host, port_text = raw.rsplit(":", 1)
            if port_text.isdigit():
                port = int(port_text)
        candidate = camera_discovery.Candidate(host=host, port=port, source="manual",
                                               online=False)
        self._connect(candidate)

    def _connect(self, candidate) -> None:
        if self._is_busy():
            return
        if self.session is None:
            QMessageBox.warning(self, APP_NAME,
                                "NetworkManager (nmcli) is not available on this system, "
                                "so camera Wi-Fi cannot be joined automatically.")
            return

        password: Optional[str] = None
        remember = self.app_settings.remember_password
        if candidate.source == "camera-wifi" and candidate.ssid:
            stored = (self.credentials.lookup(candidate.ssid)
                      if self.credentials.available() else None)
            if stored:
                password = stored
                self._append_log(f"Using saved keyring credential for '{candidate.ssid}'")
            else:
                answer = ask_password(candidate.ssid, remember, self)
                if answer is None:
                    return
                password, remember = answer
                if not password and camera_connection.find_profile_for_ssid(candidate.ssid) is None:
                    QMessageBox.warning(self, APP_NAME, "A Wi-Fi password is required.")
                    return

        self.scan_btn.setEnabled(False)
        self.connect_btn.setEnabled(False)
        self.ip_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.scan_status.setText("Connecting…")
        self._connect_worker = ConnectWorker(candidate, password, self.session,
                                             self.credentials, remember, self)
        worker = self._connect_worker
        worker.status.connect(self._on_connect_status)
        worker.connected.connect(self._on_connected)
        worker.failed.connect(self._on_connect_failed)
        worker.start()

    def _on_connect_status(self, text: str) -> None:
        self.scan_status.setText(text)
        self.statusBar().showMessage(text)

    def _on_connected(self, result: ConnectResult) -> None:
        self.connection = result
        self.enumeration = None
        self.queue = None
        caps = result.caps

        verification = {"verified": "verified model",
                        "reported": "reported compatible — not verified by this app",
                        "unverified": "unverified model"}.get(caps.verification, "")
        title = caps.display_name
        if verification:
            title += f"  ·  {verification}"
        self.camera_title.setText(title)

        parts = [caps.manufacturer or "Sony", f"{result.host}:{result.port}"]
        if result.ssid:
            parts.append(f"joined Wi-Fi '{result.ssid}'")
        parts.append("pull mode (PhotoRoot)")
        if caps.push_supported:
            parts.append("push mode available")
        self.camera_details.setText(" · ".join(parts))

        notes = list(caps.warnings) + list(caps.limitations)
        self.limits_label.setText("\n".join(f"• {n}" for n in notes))

        self.scan_status.setText(f"Connected to {caps.display_name}")
        self.statusBar().showMessage(
            f"Connected to {caps.display_name} at {result.host}:{result.port}")
        self._append_log(f"Connected to {caps.display_name} ({caps.verification}) at "
                         f"{result.host}:{result.port}")

        wanted = f"{result.host}:{result.port}"
        if self.ip_edit.text().strip() != wanted:
            self.ip_edit.setText(wanted)
            self.app_settings = self._collect_settings()
            settings_module.save_settings(self.app_settings)

        self._set_connection_ui(result)
        self.enumerate_camera()

    def _on_connect_failed(self, message: str) -> None:
        self.scan_status.setText("Connection failed")
        self.statusBar().showMessage("Connection failed")
        self._append_log(f"Connection failed: {message}")
        self.scan_btn.setEnabled(True)
        self.ip_btn.setEnabled(True)
        self._set_connection_ui(self.connection)
        QMessageBox.warning(self, "Connection failed", message)
        if self.session is not None and self.session.is_switched and self.connection is None:
            self._restore_wifi()

    def disconnect_camera(self) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
            QMessageBox.information(self, APP_NAME,
                                    "An import is running. Cancel it before disconnecting.")
            return
        self._restore_wifi()
        self._reset_connection_state()
        self.statusBar().showMessage("Disconnected")

    def _restore_wifi(self) -> bool:
        if self.session is None or not self.session.is_switched:
            return True

        def status(text: str) -> None:
            self.scan_status.setText(text)
            self.statusBar().showMessage(text)

        ok = self.session.restore(on_status=status)
        self._append_log("Restored previous Wi-Fi connection" if ok
                         else "Could not restore the previous Wi-Fi connection")
        return ok

    def _reset_connection_state(self) -> None:
        self.connection = None
        self.enumeration = None
        self.queue = None
        self.camera_title.setText("No camera connected")
        self.camera_details.setText("")
        self.limits_label.setText("")
        self.selection_label.setText("Connect to a camera to see what can be imported.")
        self.notice_label.setVisible(False)
        self._set_connection_ui(None)

    # ------------------------------------------------------------------
    # Enumeration and selection summary
    # ------------------------------------------------------------------

    def enumerate_camera(self) -> None:
        if self.connection is None:
            return
        if self._enumerate_worker is not None and self._enumerate_worker.isRunning():
            return
        self.enumerate_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.scan_status.setText("Reading file list from camera…")
        self._enumerate_worker = EnumerateWorker(self.connection.host,
                                                 self.connection.port, self)
        worker = self._enumerate_worker
        worker.status.connect(self._on_connect_status)
        worker.enumerated.connect(self._on_enumerated)
        worker.failed.connect(self._on_enumerate_failed)
        worker.start()

    def _on_enumerated(self, result) -> None:
        self.enumeration = result
        self.queue = None
        counts = result.counts()
        self._append_log(
            f"Camera content: {counts['total']} item(s) — {counts['raw']} RAW, "
            f"{counts['jpeg']} JPEG, {counts['preview']} JPEG preview(s) of RAW, "
            f"{counts['other']} other")
        for error in result.errors[:5]:
            self._append_log(f"Warning: {error}")
        if self.connection is not None and not self.connection.caps.push_supported and result.push_ok:
            self.connection.caps.push_supported = True
        self.scan_status.setText(f"{counts['total']} file(s) on camera")
        self._set_connection_ui(self.connection)
        self._set_transfer_buttons(False)
        self._update_selection_summary()

    def _on_enumerate_failed(self, message: str) -> None:
        self.enumeration = None
        self.scan_status.setText("Could not read the file list")
        self._append_log(f"Enumeration failed: {message}")
        self._set_connection_ui(self.connection)
        QMessageBox.warning(self, APP_NAME,
                            f"Could not read the file list from the camera:\n{message}")

    def _update_selection_summary(self) -> None:
        if self.enumeration is None:
            if self.connection is not None:
                self.selection_label.setText("Reading file list from camera…")
            self.notice_label.setVisible(False)
            return
        assets = self.enumeration.assets
        counts = self.enumeration.counts()
        mode = self._collect_settings().import_mode
        total, notices = transfer_engine.describe_selection(assets, mode)
        breakdown = (f"Camera: {counts['total']} item(s) — {counts['raw']} RAW, "
                     f"{counts['jpeg']} JPEG, {counts['preview']} JPEG preview(s) of RAW, "
                     f"{counts['other']} other.")
        label = settings_module.IMPORT_MODE_LABELS[mode]
        self.selection_label.setText(
            f"{breakdown}\nMode “{label}”: {total} file(s) will be imported. "
            f"{MODE_DESCRIPTIONS[mode]}")
        if notices:
            self.notice_label.setText("\n".join(f"⚠ {n}" for n in notices))
            self.notice_label.setVisible(True)
        else:
            self.notice_label.setVisible(False)

    # ------------------------------------------------------------------
    # Import flow
    # ------------------------------------------------------------------

    def _download_options(self) -> transfer_engine.DownloadOptions:
        s = self._collect_settings()
        return transfer_engine.DownloadOptions(
            create_date_subfolder=s.create_date_subfolder,
            skip_existing=s.skip_existing and not s.overwrite_existing,
            overwrite_existing=s.overwrite_existing,
            preserve_filenames=s.preserve_filenames,
            validate_exif=s.validate_exif)

    def start_import(self) -> None:
        if self.connection is None or self.enumeration is None:
            return
        if self._import_worker is not None and self._import_worker.isRunning():
            return
        s = self._collect_settings()
        assets = transfer_engine.filter_assets(self.enumeration.assets, s.import_mode)
        if not assets:
            _count, notices = transfer_engine.describe_selection(self.enumeration.assets,
                                                                  s.import_mode)
            message = "There is nothing to import for the selected format."
            if notices:
                message += "\n\n" + "\n".join(notices)
            QMessageBox.information(self, APP_NAME, message)
            return
        dest = Path(s.destination).expanduser()
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME,
                                f"Cannot create the destination folder:\n{dest}\n\n{exc}")
            return

        self.queue = TransferQueue(assets)
        self.log_view.clear()
        self._append_log(f"Starting import: {len(assets)} file(s) → {dest}")
        self._launch_import_worker()

    def _launch_import_worker(self) -> None:
        if self.queue is None or self.connection is None:
            return
        dest = Path(self._collect_settings().destination).expanduser()
        self._import_started_at = time.time()
        self._speed_marks.clear()
        self._current_item = None
        self._current_written = 0
        self._current_total = 0
        total = len(self.queue.items)
        self.overall_bar.setRange(0, max(1, total))
        self.overall_bar.setValue(self.queue.stats().processed)
        self.overall_bar.setFormat("%v / %m files")
        self.file_bar.setRange(0, 100)
        self.file_bar.setValue(0)
        self.progress_detail.setText("Starting…")

        self._import_worker = ImportWorker(
            self.connection.host, self.connection.port, self.queue, str(dest),
            self._download_options(),
            self.connection.device.model_id if self.connection.device else "",
            self)
        worker = self._import_worker
        worker.file_started.connect(self._on_file_started)
        worker.file_progress.connect(self._on_file_progress)
        worker.file_finished.connect(self._on_file_finished)
        worker.stats_changed.connect(self._on_stats)
        worker.state_changed.connect(self._on_state)
        worker.log_line.connect(self._append_log)
        worker.finished.connect(self._on_import_thread_finished)
        self._set_transfer_buttons(True, paused=False)
        worker.start()

    def pause_import(self) -> None:
        if self._import_worker is not None:
            self._import_worker.pause()

    def resume_import(self) -> None:
        if self._import_worker is not None:
            self._import_worker.resume()

    def cancel_import(self) -> None:
        if self._import_worker is not None:
            self._append_log("Cancelling…")
            self.cancel_btn.setEnabled(False)
            self._import_worker.cancel()

    def retry_failed(self) -> None:
        if self.queue is None:
            return
        if self._import_worker is not None and self._import_worker.isRunning():
            return
        requeued = self.queue.requeue_failed()
        if not requeued:
            return
        self._append_log(f"Retrying {requeued} failed item(s)")
        self._launch_import_worker()

    # ------------------------------------------------------------------
    # Import worker callbacks
    # ------------------------------------------------------------------

    def _on_file_started(self, item) -> None:
        self._current_item = item
        self._current_written = 0
        self._current_total = 0
        self.file_bar.setRange(0, 100)
        self.file_bar.setValue(0)
        self._append_log(f"Downloading {item.asset.remote_title} ({item.asset.kind_label})")
        self._update_progress_detail()

    def _on_file_progress(self, written: int, total: int) -> None:
        self._current_written = written
        self._current_total = total
        if total > 0:
            self.file_bar.setRange(0, 100)
            self.file_bar.setValue(min(100, int(written * 100 / total)))
        else:
            self.file_bar.setRange(0, 0)  # indeterminate: camera gave no size
        self._update_progress_detail()

    def _on_file_finished(self, item) -> None:
        result = item.result
        state = item.state
        if result is not None:
            if state == "done":
                extra = f" [{result.message}]" if result.message else ""
                self._append_log(
                    f"✓ {result.dest_path.name} — {result.bytes_written / 1e6:.2f} MB "
                    f"({result.validation}){extra}")
            elif state == "skipped":
                self._append_log(f"↷ Skipped {item.asset.remote_title} — {result.message}")
            elif state == "failed":
                self._append_log(f"✗ Failed {item.asset.remote_title}: {result.error}")
            elif state == "cancelled":
                self._append_log(f"■ Cancelled {item.asset.remote_title}")
        if self.queue is not None:
            self._on_stats(self.queue.stats())

    def _on_stats(self, stats: QueueStats) -> None:
        self.overall_bar.setRange(0, max(1, stats.total))
        self.overall_bar.setValue(min(stats.processed, stats.total))
        self._sync_retry_button()
        self._update_progress_detail(stats)

    def _update_progress_detail(self, stats: Optional[QueueStats] = None) -> None:
        if stats is None:
            if self.queue is None:
                return
            stats = self.queue.stats()
        now = time.time()
        bytes_total = stats.bytes_done + self._current_written
        self._speed_marks.append((now, bytes_total))
        while self._speed_marks and now - self._speed_marks[0][0] > 6.0:
            self._speed_marks.popleft()
        speed = 0.0
        if len(self._speed_marks) >= 2:
            elapsed_window = self._speed_marks[-1][0] - self._speed_marks[0][0]
            if elapsed_window > 0.5:
                speed = (self._speed_marks[-1][1] - self._speed_marks[0][1]) / elapsed_window

        parts = [f"Files: {stats.processed} / {stats.total}"]
        if stats.running and self._current_item is not None:
            name = self._current_item.asset.remote_title
            if self._current_total:
                parts.append(f"{name} ({self._current_written / 1e6:.2f} / "
                             f"{self._current_total / 1e6:.2f} MB)")
            else:
                parts.append(f"{name} ({self._current_written / 1e6:.2f} MB)")
        if stats.failed:
            parts.append(f"Failed: {stats.failed}")
        if stats.skipped:
            parts.append(f"Skipped: {stats.skipped}")
        if stats.cancelled:
            parts.append(f"Cancelled: {stats.cancelled}")
        parts.append(f"Speed: {speed / 1e6:.2f} MB/s" if speed > 0 else "Speed: —")
        remaining = stats.total - stats.processed
        if remaining > 0 and stats.processed > 0 and self._import_started_at:
            elapsed = max(0.001, now - self._import_started_at)
            parts.append(f"ETA: ~{_format_duration(elapsed / stats.processed * remaining)}")
        self.progress_detail.setText(" · ".join(parts))

    def _on_state(self, state: str) -> None:
        if state == "paused":
            self._append_log("Paused")
            self._set_transfer_buttons(True, paused=True)
            self.statusBar().showMessage("Paused")
        elif state == "running":
            self._set_transfer_buttons(True, paused=False)
            self.statusBar().showMessage("Importing…")
        elif state == "finished":
            self.statusBar().showMessage("Import finished")

    def _on_import_thread_finished(self) -> None:
        self._current_item = None
        self._current_written = 0
        self._current_total = 0
        self.file_bar.setRange(0, 100)
        self.file_bar.setValue(0)
        self._set_transfer_buttons(False)
        stats = self.queue.stats() if self.queue is not None else None
        if stats is not None:
            summary = (f"Import finished: {stats.done} downloaded, {stats.skipped} skipped, "
                       f"{stats.failed} failed, {stats.cancelled} cancelled")
            self._append_log(summary)
            self.progress_detail.setText(summary)
            self.statusBar().showMessage(summary)
        if (self._collect_settings().restore_wifi
                and self.session is not None and self.session.is_switched):
            self._restore_wifi()
            self._reset_connection_state()
            self.scan_status.setText("Import finished — previous Wi-Fi restored")

    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
            answer = QMessageBox.question(
                self, APP_NAME,
                "An import is running. Cancel it and quit?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self._import_worker.cancel()
            self._import_worker.wait(5000)
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.stop()
            self._scan_worker.wait(2000)
        if self.session is not None and self.session.is_switched:
            self._restore_wifi()
        settings_module.save_settings(self._collect_settings())
        super().closeEvent(event)


def _format_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {sec:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"
