"""QThread workers bridging blocking camera I/O to the GUI thread."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QThread, Signal

from .. import camera_connection, camera_discovery, camera_registry, sony_protocol
from .. import transfer_engine
from ..transfer_queue import TransferQueue, TransferRunner

log = logging.getLogger(__name__)


@dataclass
class ConnectResult:
    host: str
    port: int
    device: sony_protocol.DeviceInfo
    caps: camera_registry.Capabilities
    ssid: str = ""


class DiscoveryWorker(QThread):
    """Runs camera_discovery.discover() and streams results."""

    status = Signal(str)
    candidate_found = Signal(object)       # Candidate
    finished_with_list = Signal(object)    # List[Candidate]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        try:
            results = camera_discovery.discover(
                on_status=self.status.emit,
                on_candidate=self.candidate_found.emit,
                should_stop=self._stop.is_set,
            )
            self.finished_with_list.emit(list(results))
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("Camera discovery failed")
            self.status.emit(f"Scan failed: {exc}")
            self.finished_with_list.emit([])


class ConnectWorker(QThread):
    """Joins the camera Wi-Fi (if needed) and probes the camera API."""

    status = Signal(str)
    connected = Signal(object)             # ConnectResult
    failed = Signal(str)

    def __init__(self, candidate: camera_discovery.Candidate,
                 password: Optional[str],
                 session: camera_connection.CameraSession,
                 credential_store: camera_connection.CredentialStore,
                 remember_password: bool = True,
                 parent=None) -> None:
        super().__init__(parent)
        self.candidate = candidate
        self.password = password
        self.session = session
        self.credential_store = credential_store
        self.remember_password = remember_password

    def run(self) -> None:
        try:
            host, port = self.candidate.host, self.candidate.port
            ssid = self.candidate.ssid
            if self.candidate.source == "camera-wifi":
                if not ssid:
                    raise camera_connection.CameraConnectionError(
                        "No camera Wi-Fi network selected")
                self.session.connect_to_camera_ap(ssid, self.password,
                                                  on_status=self.status.emit)
                if self.password and self.remember_password and self.credential_store.available():
                    if self.credential_store.store(ssid, self.password):
                        log.info("Saved Wi-Fi credential for %s in the system keyring", ssid)
                self.status.emit("Looking for the camera's HTTP API…")
                located = camera_discovery.locate_camera(on_status=self.status.emit)
                if located is None:
                    raise camera_connection.CameraConnectionError(
                        "Connected to the camera Wi-Fi, but its API did not answer. "
                        "Make sure “Send to Smartphone” is active on the camera.")
                host, port = located.host, located.port

            self.status.emit(f"Probing camera at {host}:{port}…")
            device = camera_discovery.probe_camera(host, port)
            if device is None:
                raise camera_connection.CameraConnectionError(
                    f"No Sony camera API answered at {host}:{port}.")

            client = sony_protocol.SonyCameraClient(host, port, timeout=6)
            try:
                caps = camera_registry.build_capabilities(device, client)
            except Exception:
                caps = camera_registry.build_capabilities(device)
            finally:
                client.close()

            self.connected.emit(ConnectResult(host=host, port=port, device=device,
                                              caps=caps, ssid=ssid))
        except Exception as exc:
            log.warning("Connection failed: %s", exc)
            self.failed.emit(str(exc))


class EnumerateWorker(QThread):
    """Browses the camera content tree and builds the asset list."""

    status = Signal(str)
    enumerated = Signal(object)            # transfer_engine.EnumerationResult
    failed = Signal(str)

    def __init__(self, host: str, port: int, parent=None) -> None:
        super().__init__(parent)
        self.host = host
        self.port = port

    def run(self) -> None:
        client = sony_protocol.SonyCameraClient(self.host, self.port)
        try:
            result = transfer_engine.build_assets(client, on_status=self.status.emit)
            if not result.assets and result.errors:
                self.failed.emit("; ".join(result.errors[:2]))
                return
            self.enumerated.emit(result)
        except Exception as exc:
            log.exception("Enumeration failed")
            self.failed.emit(str(exc))
        finally:
            client.close()


class ImportWorker(QThread):
    """Runs a TransferRunner (headless engine loop) in a background thread."""

    log_line = Signal(str)
    file_started = Signal(object)          # QueueItem
    file_progress = Signal(int, int)       # written, total (current file)
    file_finished = Signal(object)         # QueueItem
    stats_changed = Signal(object)         # QueueStats
    state_changed = Signal(str)            # running | paused | finished

    def __init__(self, host: str, port: int, queue: TransferQueue, dest_root: str,
                 options: transfer_engine.DownloadOptions, expected_model: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.host = host
        self.port = port
        self.queue = queue
        self.dest_root = dest_root
        self.options = options
        self.expected_model = expected_model
        self.runner: Optional[TransferRunner] = None

    def run(self) -> None:
        client = sony_protocol.SonyCameraClient(self.host, self.port)
        try:
            self.runner = TransferRunner(
                client, self.queue, self.dest_root, self.options,
                on_event=self._on_event, expected_model=self.expected_model)
            self.runner.run()
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("Import worker crashed")
            self.log_line.emit(f"Import stopped unexpectedly: {exc}")
            self.state_changed.emit("finished")
        finally:
            client.close()

    def _on_event(self, kind: str, payload) -> None:
        if kind == "file_started":
            self.file_started.emit(payload)
        elif kind == "file_progress":
            item, written, total = payload
            self.file_progress.emit(int(written), int(total))
        elif kind == "file_finished":
            self.file_finished.emit(payload)
        elif kind == "stats":
            self.stats_changed.emit(payload)
        elif kind == "state":
            self.state_changed.emit(str(payload))
        elif kind == "finished":
            self.state_changed.emit("finished")

    # -- thread-safe controls (called from the GUI thread) ----------------

    def pause(self) -> None:
        if self.runner is not None:
            self.runner.pause()

    def resume(self) -> None:
        if self.runner is not None:
            self.runner.resume()

    def cancel(self) -> None:
        if self.runner is not None:
            self.runner.cancel()
