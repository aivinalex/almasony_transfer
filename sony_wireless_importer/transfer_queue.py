"""Transfer queue and headless runner with pause / resume / cancel / retry."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import transfer_engine
from .transfer_engine import Asset, DownloadOptions, DownloadResult

log = logging.getLogger(__name__)

PENDING = "pending"
RUNNING = "running"
DONE = "done"
SKIPPED = "skipped"
FAILED = "failed"
CANCELLED = "cancelled"

_STATE_BY_RESULT = {
    "downloaded": DONE,
    "skipped": SKIPPED,
    "failed": FAILED,
    "cancelled": CANCELLED,
}


@dataclass
class QueueItem:
    asset: Asset
    state: str = PENDING
    result: Optional[DownloadResult] = None

    @property
    def bytes_done(self) -> int:
        return self.result.bytes_written if self.result is not None else 0


@dataclass
class QueueStats:
    total: int = 0
    pending: int = 0
    running: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: int = 0
    bytes_done: int = 0

    @property
    def processed(self) -> int:
        return self.done + self.skipped + self.failed + self.cancelled

    def to_dict(self) -> Dict[str, int]:
        return {
            "total": self.total, "pending": self.pending, "running": self.running,
            "done": self.done, "skipped": self.skipped, "failed": self.failed,
            "cancelled": self.cancelled, "bytes_done": self.bytes_done,
        }


class TransferQueue:
    """Thread-safe state of a planned import."""

    def __init__(self, assets: List[Asset]) -> None:
        self.items: List[QueueItem] = [QueueItem(asset) for asset in assets]
        self.lock = threading.RLock()

    def next_pending(self) -> Optional[QueueItem]:
        with self.lock:
            for item in self.items:
                if item.state == PENDING:
                    item.state = RUNNING
                    return item
        return None

    def set_result(self, item: QueueItem, result: DownloadResult) -> None:
        with self.lock:
            item.result = result
            item.state = _STATE_BY_RESULT.get(result.status, FAILED)

    def requeue_failed(self) -> int:
        requeued = 0
        with self.lock:
            for item in self.items:
                if item.state == FAILED:
                    item.state = PENDING
                    item.result = None
                    requeued += 1
        return requeued

    def stats(self) -> QueueStats:
        counters = {PENDING: "pending", RUNNING: "running", DONE: "done",
                    SKIPPED: "skipped", FAILED: "failed", CANCELLED: "cancelled"}
        with self.lock:
            stats = QueueStats(total=len(self.items))
            for item in self.items:
                field_name = counters.get(item.state)
                if field_name:
                    setattr(stats, field_name, getattr(stats, field_name) + 1)
                if item.state in (DONE, SKIPPED):
                    stats.bytes_done += item.bytes_done
            return stats


class TransferRunner:
    """Headless download loop: ``run()`` processes every pending item.

    Events are reported through ``on_event(kind, payload)`` with kinds
    ``file_started``, ``file_progress``, ``file_finished``, ``stats``,
    ``state`` and ``finished``.  Pause blocks between and inside downloads;
    cancel aborts the current download (removing its ``.part`` file) and marks
    the rest of the queue cancelled.
    """

    def __init__(self, client, queue: TransferQueue, dest_root,
                 options: Optional[DownloadOptions] = None,
                 on_event: Optional[Callable[[str, object], None]] = None,
                 expected_model: str = "") -> None:
        self.client = client
        self.queue = queue
        self.dest_root = Path(dest_root).expanduser()
        self.options = options or DownloadOptions()
        self.on_event = on_event or (lambda kind, payload: None)
        self.expected_model = expected_model
        self.pause_event = threading.Event()   # set -> paused
        self.cancel_event = threading.Event()  # set -> cancel

    # -- controls ---------------------------------------------------------

    def pause(self) -> None:
        self.pause_event.set()
        self.on_event("state", "paused")

    def resume(self) -> None:
        self.pause_event.clear()
        self.on_event("state", "running")

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.clear()

    # -- main loop --------------------------------------------------------

    def run(self) -> QueueStats:
        while True:
            if self.cancel_event.is_set():
                break
            while self.pause_event.is_set() and not self.cancel_event.is_set():
                time.sleep(0.15)
            if self.cancel_event.is_set():
                break

            item = self.queue.next_pending()
            if item is None:
                break

            self.on_event("file_started", item)

            def progress(written: int, total: int, item=item) -> None:
                self.on_event("file_progress", (item, written, total))

            result = transfer_engine.download_asset(
                self.client, item.asset, self.dest_root, self.options,
                progress_cb=progress,
                cancel_event=self.cancel_event,
                pause_event=self.pause_event,
                expected_model=self.expected_model,
            )
            self.queue.set_result(item, result)
            if result.status == "downloaded":
                log.info("Downloaded %s -> %s (%d bytes%s)", item.asset.remote_title,
                         result.dest_path, result.bytes_written,
                         f", {result.message}" if result.message else "")
            elif result.status == "skipped":
                log.info("Skipped %s (%s)", item.asset.remote_title, result.message)
            elif result.status == "failed":
                log.error("Failed %s: %s", item.asset.remote_title, result.error)
            self.on_event("file_finished", item)
            self.on_event("stats", self.queue.stats())

        if self.cancel_event.is_set():
            with self.queue.lock:
                for item in self.queue.items:
                    if item.state in (PENDING, RUNNING):
                        item.state = CANCELLED

        stats = self.queue.stats()
        self.on_event("stats", stats)
        self.on_event("finished", stats)
        return stats
