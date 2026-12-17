"""Transfer engine: enumerate camera content, classify it, and download it
safely (RAW preservation, verification, atomic writes, retries)."""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests

from . import sony_protocol
from .sony_protocol import RAW_MIME_TYPES, DidlItem, DidlRes

log = logging.getLogger(__name__)

KIND_RAW = "raw"
KIND_JPEG = "jpeg"
KIND_OTHER = "other"

RAW_EXTENSIONS = (".arw",)
JPEG_EXTENSIONS = (".jpg", ".jpeg")

CHUNK_SIZE = 64 * 1024
DEFAULT_RETRIES = 2

RAW_PREVIEW_TAG = ".preview"


class TransferError(Exception):
    """A download could not be completed or failed verification."""


class ContentMismatchError(TransferError):
    """The delivered bytes do not match what the camera announced."""


class _Cancelled(TransferError):
    """Internal: download was cancelled by the user."""


@dataclass
class Asset:
    """One downloadable item on the camera."""

    item_id: str
    remote_title: str          # e.g. "DSC07430.ARW"
    container: str             # innermost folder title on the camera
    date: str                  # dc:date, e.g. "2025-12-16T02:45:34"
    url: str                   # resource URL chosen for download
    mime: str                  # mime type of the chosen resource
    dlna_profile: str          # DLNA.ORG_PN (JPEG_LRG, JPEG_SM, JPEG_TN …)
    size_hint: Optional[int]   # size attribute when the camera provides one
    declared_ext: str          # extension from the remote title (".arw" …)
    content_kind: str          # KIND_RAW / KIND_JPEG / KIND_OTHER (actual data)
    raw_available: bool        # a genuine RAW resource was offered and chosen
    is_preview_of_raw: bool    # ARW-titled item but camera only serves JPEG

    @property
    def kind_label(self) -> str:
        if self.is_preview_of_raw:
            return "JPEG preview of RAW"
        if self.content_kind == KIND_RAW:
            return "RAW"
        if self.content_kind == KIND_JPEG:
            return "JPEG"
        return "other"

    def to_dict(self) -> dict:
        return {
            "remote_title": self.remote_title, "container": self.container,
            "date": self.date, "mime": self.mime, "dlna_profile": self.dlna_profile,
            "size_hint": self.size_hint, "declared_ext": self.declared_ext,
            "content_kind": self.content_kind, "raw_available": self.raw_available,
            "is_preview_of_raw": self.is_preview_of_raw,
        }


@dataclass
class EnumerationResult:
    assets: List[Asset] = field(default_factory=list)
    containers: int = 0
    total_items: int = 0
    pull_ok: bool = False
    push_ok: bool = False
    errors: List[str] = field(default_factory=list)

    def counts(self) -> Dict[str, int]:
        return {
            "total": len(self.assets),
            "raw": sum(1 for a in self.assets if a.content_kind == KIND_RAW),
            "jpeg": sum(1 for a in self.assets
                        if a.content_kind == KIND_JPEG and not a.is_preview_of_raw),
            "preview": sum(1 for a in self.assets if a.is_preview_of_raw),
            "other": sum(1 for a in self.assets if a.content_kind == KIND_OTHER),
        }


# --------------------------------------------------------------------------
# Resource selection / classification
# --------------------------------------------------------------------------

def _title_ext(title: str) -> str:
    name = (title or "").strip().lower()
    dot = name.rfind(".")
    if dot <= 0:
        return ""
    ext = name[dot:]
    return ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else ""


def _res_is_raw(res: DidlRes) -> bool:
    """True when the resource is a genuine RAW resource (not a JPEG preview)."""
    mime = (res.mime or "").lower()
    if mime in RAW_MIME_TYPES:
        return True
    path = (res.url or "").split("?", 1)[0].lower()
    return path.endswith(".arw") and mime not in ("image/jpeg", "image/jpg")


def _res_pn_rank(res: DidlRes) -> int:
    pn = (res.dlna_profile or "").upper()
    if "TN" in pn:
        return 0
    if "SM" in pn:
        return 1
    if "LRG" in pn:
        return 2
    return 3  # no DLNA profile → most likely the original file


def _res_sort_key(res: DidlRes) -> tuple:
    has_size = 1 if res.size else 0
    return (has_size, res.size or 0, _res_pn_rank(res))


def select_resource(item: DidlItem) -> Optional[Tuple[DidlRes, str, bool, bool]]:
    """Pick the best resource for an item.

    Returns ``(res, content_kind, raw_available, is_preview_of_raw)`` or None.

    A real RAW resource (RAW mime type) always wins.  When the camera only
    offers JPEG derivatives for an ARW-titled item, the best JPEG is chosen
    and the item is flagged ``is_preview_of_raw`` so that it is never saved
    with a ``.ARW`` extension.
    """
    res_list = [r for r in item.res if r.url]
    if not res_list:
        return None

    ext = _title_ext(item.title)
    raws = [r for r in res_list if _res_is_raw(r)]
    if raws:
        chosen = max(raws, key=_res_sort_key)
        return chosen, KIND_RAW, True, False

    jpegs = [r for r in res_list if (r.mime or "").lower() in ("image/jpeg", "image/jpg")]
    if jpegs:
        chosen = max(jpegs, key=_res_sort_key)
        is_preview = ext in RAW_EXTENSIONS
        return chosen, KIND_JPEG, False, is_preview

    chosen = max(res_list, key=_res_sort_key)
    return chosen, KIND_OTHER, False, False


def _asset_from_item(item: DidlItem) -> Optional[Asset]:
    selection = select_resource(item)
    if selection is None:
        return None
    res, kind, raw_available, is_preview = selection
    return Asset(
        item_id=item.id,
        remote_title=item.title or item.id,
        container=item.container_title or "",
        date=item.date or "",
        url=res.url,
        mime=(res.mime or "").lower(),
        dlna_profile=res.dlna_profile or "",
        size_hint=res.size,
        declared_ext=_title_ext(item.title),
        content_kind=kind,
        raw_available=raw_available,
        is_preview_of_raw=is_preview,
    )


# --------------------------------------------------------------------------
# Enumeration
# --------------------------------------------------------------------------

def build_assets(client: sony_protocol.SonyCameraClient,
                 on_status: Optional[Callable[[str], None]] = None) -> EnumerationResult:
    """Browse the camera (push root first, then the full photo root)."""
    status = on_status or (lambda _msg: None)
    result = EnumerationResult()

    # Same session flow as the original engine: X_TransferStart … browse … X_TransferEnd.
    client.transfer_start()
    tree = None
    try:
        status("Browsing PushRoot (selection on camera)…")
        tree = client.browse_tree(sony_protocol.ROOT_PUSH, on_status=status)
        result.push_ok = bool(tree.items or tree.containers)
    except sony_protocol.SonyProtocolError as exc:
        log.info("PushRoot not available: %s", exc)
        tree = None

    if tree is None or not tree.items:
        status("Browsing PhotoRoot (all photos on the camera)…")
        try:
            tree = client.browse_tree(sony_protocol.ROOT_PULL, on_status=status)
            result.pull_ok = True
        except sony_protocol.SonyProtocolError as exc:
            result.errors.append(str(exc))
            tree = None
    client.transfer_end()

    if tree is None:
        return result

    result.containers = len(tree.containers)
    result.total_items = len(tree.items)
    for item in tree.items:
        asset = _asset_from_item(item)
        if asset is None:
            result.errors.append(f"No downloadable resource for '{item.title}'")
            continue
        result.assets.append(asset)

    counts = result.counts()
    status(f"Camera content: {counts['total']} item(s) — "
           f"{counts['raw']} RAW, {counts['jpeg']} JPEG, "
           f"{counts['preview']} JPEG preview(s) of RAW shots, {counts['other']} other")
    return result


# --------------------------------------------------------------------------
# Import-mode filtering
# --------------------------------------------------------------------------

IMPORT_MODES = ("raw_only", "jpeg_only", "raw_jpeg", "all")


def filter_assets(assets: List[Asset], mode: str) -> List[Asset]:
    """Select the assets matching an import mode.

    * ``raw_only``  – only genuine RAW files (``raw_available``).
    * ``jpeg_only`` – JPEG data, including JPEG previews the camera serves for
      ARW-titled items (they are real JPEG files and are named as such).
    * ``raw_jpeg``  – RAW + JPEG (everything except unknown formats).
    * ``all``       – everything.
    """
    if mode == "raw_only":
        return [a for a in assets if a.content_kind == KIND_RAW]
    if mode == "jpeg_only":
        return [a for a in assets if a.content_kind == KIND_JPEG]
    if mode == "raw_jpeg":
        return [a for a in assets if a.content_kind in (KIND_RAW, KIND_JPEG)]
    return list(assets)


def describe_selection(assets: List[Asset], mode: str) -> Tuple[int, List[str]]:
    """Number of files that will be imported and user-facing notices."""
    selected = filter_assets(assets, mode)
    counts = {
        "raw": sum(1 for a in assets if a.content_kind == KIND_RAW),
        "jpeg": sum(1 for a in assets if a.content_kind == KIND_JPEG and not a.is_preview_of_raw),
        "preview": sum(1 for a in assets if a.is_preview_of_raw),
        "other": sum(1 for a in assets if a.content_kind == KIND_OTHER),
    }
    notices: List[str] = []
    if mode == "raw_only" and counts["raw"] == 0 and counts["preview"] > 0:
        notices.append(
            f"None of the {counts['preview']} ARW-titled item(s) on the camera offers a "
            "downloadable RAW file — this camera/API only serves JPEG previews for RAW "
            "shots, so RAW-only import would transfer nothing. Use USB or an SD card "
            "reader to copy .ARW files."
        )
    elif counts["preview"] > 0 and mode in ("jpeg_only", "raw_jpeg", "all"):
        notices.append(
            f"{counts['preview']} ARW-titled item(s) only have JPEG derivatives on the "
            "camera (no RAW resource). They will be saved as '*" + RAW_PREVIEW_TAG +
            ".JPG' — never as '.ARW'.")
    if mode == "jpeg_only" and counts["preview"] > 0:
        notices.append("The saved '*" + RAW_PREVIEW_TAG +
                       ".JPG' files are camera-rendered previews, not original JPEG shots.")
    return len(selected), notices


# --------------------------------------------------------------------------
# Output naming and folders
# --------------------------------------------------------------------------

_CONTENT_EXT = {KIND_RAW: ".ARW", KIND_JPEG: ".JPG"}


def _safe_stem(title: str) -> str:
    stem = Path((title or "").strip()).stem or "image"
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip(" .")
    return stem or "image"


def content_extension(asset: Asset) -> str:
    """File extension matching the *actual* data that will be written."""
    if asset.content_kind in _CONTENT_EXT:
        return _CONTENT_EXT[asset.content_kind]
    if asset.declared_ext and asset.declared_ext != ".arw":
        return asset.declared_ext.upper()
    if asset.mime.startswith("video/"):
        return ".MP4"
    return ".bin"


def _date_stamp(date_text: str) -> str:
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})", date_text or "")
    if not match:
        return ""
    return "".join(match.groups()[:3]) + "-" + "".join(match.groups()[3:])


def output_filename(asset: Asset, preserve_names: bool = True) -> str:
    """Final file name derived from the real content type (never mislabels RAW)."""
    stem = _safe_stem(asset.remote_title)
    ext = content_extension(asset)
    if asset.is_preview_of_raw:
        return f"{stem}{RAW_PREVIEW_TAG}{ext}"  # e.g. DSC07430.preview.JPG
    if preserve_names:
        return f"{stem}{ext}"
    stamp = _date_stamp(asset.date)
    return f"{stamp} {stem}{ext}" if stamp else f"{stem}{ext}"


def date_subfolder(asset: Asset) -> str:
    """Folder name for the 'subfolder by date' option: YYYY-MM-DD."""
    match = re.match(r"(\d{4}-\d{2}-\d{2})", asset.date or "")
    if match:
        return match.group(1)
    container = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", asset.container or "").strip(" .")
    return container


# --------------------------------------------------------------------------
# Downloading
# --------------------------------------------------------------------------

@dataclass
class DownloadOptions:
    create_date_subfolder: bool = True
    skip_existing: bool = True
    overwrite_existing: bool = False
    preserve_filenames: bool = True
    validate_exif: bool = True
    retries: int = DEFAULT_RETRIES


@dataclass
class DownloadResult:
    asset: Asset
    status: str = "failed"          # downloaded | skipped | failed | cancelled
    dest_path: Optional[Path] = None
    bytes_written: int = 0
    expected_bytes: Optional[int] = None
    attempts: int = 0
    error: str = ""
    validation: str = ""
    message: str = ""


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def unique_path(path: Path) -> Path:
    """Return ``path`` or ``<stem>_1<ext>``, ``<stem>_2<ext>`` … if it exists."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(1, 10000):
        candidate = path.with_name(f"{stem}_{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise TransferError(f"No free file name available for {path.name}")


def check_magic(path: Path, content_kind: str) -> None:
    """Verify the downloaded bytes really are what was announced."""
    with open(path, "rb") as handle:
        head = handle.read(16)
    if content_kind == KIND_JPEG:
        if not head.startswith(b"\xff\xd8\xff"):
            raise ContentMismatchError(
                "Downloaded data is not a JPEG file although the camera announced image/jpeg")
    elif content_kind == KIND_RAW:
        if head[:4] in (b"II*\x00", b"MM\x00*"):
            return
        if head.startswith(b"\xff\xd8\xff"):
            raise ContentMismatchError(
                "Camera announced a RAW resource but delivered JPEG data — "
                "refusing to save it as .ARW")
        raise ContentMismatchError("Downloaded RAW file has no TIFF/ARW header")


def validate_jpeg(path: Path, expected_model: str = "") -> str:
    """Decode the JPEG (and read EXIF when Pillow is available)."""
    try:
        from PIL import Image
    except ImportError:
        return "JPEG header ok (EXIF check skipped: Pillow not installed)"
    try:
        with Image.open(path) as image:
            if image.format != "JPEG":
                raise ContentMismatchError(
                    f"File decodes as {image.format or 'unknown'}, expected JPEG")
            width, height = image.size
            exif = image.getexif()
            make = str(exif.get(271) or "").strip()
            model = str(exif.get(272) or "").strip()
            image.load()
    except ContentMismatchError:
        raise
    except Exception as exc:
        raise TransferError(f"JPEG validation failed: {exc}") from exc
    details = ", ".join(x for x in (f"{make} {model}".strip(), f"{width}x{height}") if x)
    note = f"JPEG ok" + (f" ({details})" if details else "")
    if expected_model and model and expected_model.upper() not in model.upper() \
            and model.upper() not in expected_model.upper():
        note += f" [EXIF model '{model}' differs from camera '{expected_model}']"
    return note


def _wait_if_paused(pause_event, cancel_event) -> bool:
    """Block while paused. Returns False when cancelled."""
    if pause_event is None:
        return not (cancel_event is not None and cancel_event.is_set())
    while pause_event.is_set() and not (cancel_event is not None and cancel_event.is_set()):
        time.sleep(0.15)
    return not (cancel_event is not None and cancel_event.is_set())


def download_asset(client: sony_protocol.SonyCameraClient,
                   asset: Asset,
                   dest_root,
                   options: Optional[DownloadOptions] = None,
                   progress_cb: Optional[Callable[[int, int], None]] = None,
                   cancel_event=None,
                   pause_event=None,
                   expected_model: str = "") -> DownloadResult:
    """Download one asset into ``dest_root`` with verification and retries.

    * The file is streamed to ``<name>.part`` and atomically renamed only after
      the byte count and the content signature were verified.
    * A JPEG is never written under a ``.ARW`` name (see ``select_resource``).
    * Existing complete files are skipped (``skip_existing``), replaced
      (``overwrite_existing``) or kept and a ``_1``/``_2`` name is chosen.
    """
    options = options or DownloadOptions()
    dest_root = Path(dest_root).expanduser()
    result = DownloadResult(asset=asset)

    folder = dest_root
    if options.create_date_subfolder:
        sub = date_subfolder(asset)
        if sub:
            folder = dest_root / sub
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result.error = f"Cannot create destination folder {folder}: {exc}"
        return result

    target = folder / output_filename(asset, options.preserve_filenames)
    result.dest_path = target

    # -- existing-file policy -------------------------------------------
    if target.exists() and not options.overwrite_existing:
        if options.skip_existing:
            size = target.stat().st_size
            result.status = "skipped"
            result.bytes_written = size
            result.expected_bytes = size
            result.message = f"already downloaded ({size} bytes)"
            return result
        new_target = unique_path(target)
        result.message = f"existing file kept; saved as {new_target.name}"
        target = new_target
        result.dest_path = target

    # -- download attempts ----------------------------------------------
    for attempt in range(1, options.retries + 2):
        if cancel_event is not None and cancel_event.is_set():
            result.status = "cancelled"
            result.message = "cancelled by user"
            return result
        if not _wait_if_paused(pause_event, cancel_event):
            result.status = "cancelled"
            result.message = "cancelled by user"
            return result

        result.attempts = attempt
        part = target.with_name(target.name + ".part")
        try:
            response = client.open_stream(asset.url)
            try:
                if response.status_code != 200:
                    raise TransferError(f"HTTP {response.status_code} for {asset.url}")
                header = response.headers.get("content-length", "")
                expected = int(header) if header.isdigit() else 0
                result.expected_bytes = expected or None
                written = 0
                with open(part, "wb") as handle:
                    for chunk in response.iter_content(CHUNK_SIZE):
                        if cancel_event is not None and cancel_event.is_set():
                            raise _Cancelled()
                        if pause_event is not None and pause_event.is_set():
                            if not _wait_if_paused(pause_event, cancel_event):
                                raise _Cancelled()
                        if chunk:
                            handle.write(chunk)
                            written += len(chunk)
                            if progress_cb is not None:
                                progress_cb(written, expected)
            finally:
                response.close()

            if expected and written != expected:
                raise TransferError(f"incomplete transfer: {written} of {expected} bytes")
            if written == 0:
                raise TransferError("camera returned an empty file")

            check_magic(part, asset.content_kind)
            if asset.content_kind == KIND_JPEG:
                if options.validate_exif:
                    result.validation = validate_jpeg(part, expected_model)
                else:
                    result.validation = "JPEG header ok (EXIF check disabled)"
            elif asset.content_kind == KIND_RAW:
                result.validation = f"RAW TIFF header ok ({written} bytes)"

            os.replace(part, target)
            result.bytes_written = written
            if expected and target.stat().st_size != written:
                raise TransferError("size verification failed after saving")
            result.status = "downloaded"
            return result

        except _Cancelled:
            _unlink(part)
            result.status = "cancelled"
            result.message = "cancelled by user"
            return result
        except ContentMismatchError as exc:
            _unlink(part)
            result.status = "failed"
            result.error = str(exc)
            return result  # content mismatch is not transient -> no retry
        except (TransferError, requests.RequestException, OSError) as exc:
            _unlink(part)
            result.error = str(exc)
            if attempt <= options.retries:
                log.warning("Attempt %d for %s failed (%s); retrying",
                            attempt, asset.remote_title, exc)
                time.sleep(min(2 * attempt, 5))
                continue
            result.status = "failed"
            return result

    result.status = "failed"
    return result

