"""Sony "Send to Smartphone" DLNA/SOAP protocol client.

The transport-level implementation is inherited from the existing, working
ImagingEdge4Linux engine (``~/ImagingEdge4Linux/imaging-edge.py``): the
X_TransferStart / X_TransferEnd SOAP calls and device-description fetching are
re-used verbatim from that class, so the behaviour that was proven against
real cameras stays the same.  This module only adds what a GUI needs:

* non-downloading directory enumeration (SOAP ``Browse``) with paging,
* streaming downloads with timeouts, progress callbacks and cancellation,
* capability probing (``dd.xml``, service descriptions),
* typed exceptions instead of printed messages.

If the repo engine file cannot be found, a compact built-in fallback with the
same interface is used, so the application keeps working standalone.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from xml.dom import minidom
from xml.parsers.expat import ExpatError

import requests

log = logging.getLogger(__name__)

DEFAULT_IP = "192.168.122.1"
DEFAULT_PORT = 64321

ROOT_PUSH = "PushRoot"
ROOT_PULL = "PhotoRoot"

CD_SERVICE = "urn:schemas-upnp-org:service:ContentDirectory:1"
PUSH_SERVICE = "urn:schemas-sony-com:service:XPushList:1"

#: MIME types that represent a real RAW file (as opposed to a JPEG preview).
RAW_MIME_TYPES = (
    "image/x-sony-arw",
    "image/x-sony-raw",
    "image/arw",
    "image/x-arw",
)


class SonyProtocolError(Exception):
    """Base class for protocol level failures."""


class CameraUnreachable(SonyProtocolError):
    """The camera's HTTP API did not answer at all."""


class BrowseFailed(SonyProtocolError):
    """The ContentDirectory Browse action returned a SOAP fault."""

    def __init__(self, message: str, object_id: str = "", code: str = ""):
        super().__init__(message)
        self.object_id = object_id
        self.code = code


# --------------------------------------------------------------------------
# Existing ImagingEdge4Linux engine loading
# --------------------------------------------------------------------------

def repo_engine_path() -> Optional[Path]:
    """Locate the existing imaging-edge.py engine (can be overridden via env)."""
    candidates = []
    env = os.environ.get("SONY_WIRELESS_IMPORTER_ENGINE")
    if env:
        candidates.append(Path(env))
    candidates.append(Path.home() / "ImagingEdge4Linux" / "imaging-edge.py")
    candidates.append(Path(__file__).parent / "vendor" / "imaging-edge.py")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


_engine_module: Optional[object] = None
_engine_loaded = False


def load_engine_module(force_reload: bool = False):
    """Import the repo engine module once. Returns (module_or_None, path_or_None)."""
    global _engine_module, _engine_loaded
    if _engine_loaded and not force_reload:
        return _engine_module, None
    _engine_loaded = True
    path = repo_engine_path()
    if path is None:
        _engine_module = None
        return None, None
    try:
        spec = importlib.util.spec_from_file_location("imagingedge4linux_engine", str(path))
        if spec is None or spec.loader is None:
            raise ImportError("cannot create module spec")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - depends on host environment
        log.warning("Could not load ImagingEdge4Linux engine %s: %s", path, exc)
        _engine_module = None
        return None, None
    if not hasattr(module, "ImagingEdge"):
        log.warning("Engine file %s has no ImagingEdge class", path)
        _engine_module = None
        return None, None
    _engine_module = module
    log.info("Using ImagingEdge4Linux transfer engine: %s", path)
    return module, path


_START_TRANSFER_BODY = (
    '<?xml version="1.0" encoding= "UTF-8"?>'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
    "<s:Body>"
    '<u:X_TransferStart xmlns:u="urn:schemas-sony-com:service:XPushList:1"></u:X_TransferStart>'
    "</s:Body>"
    "</s:Envelope>"
)

_END_TRANSFER_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
    "<s:Body>"
    '<u:X_TransferEnd xmlns:u="urn:schemas-sony-com:service:XPushList:1">'
    "<ErrCode>0</ErrCode>"
    "</u:X_TransferEnd>"
    "</s:Body>"
    "</s:Envelope>"
)


class _BuiltinEngine:
    """Minimal stand-in for the repo's ``ImagingEdge`` class (same SOAP calls)."""

    VERSION = "0.2-fallback"
    ROOT_DIR_PUSH = ROOT_PUSH
    ROOT_DIR_PULL = ROOT_PULL
    DEFAULT_IP = DEFAULT_IP
    DEFAULT_PORT = str(DEFAULT_PORT)

    def __init__(self, address, port, output_dir="/tmp", debug=False, notify=False):
        self.address = address
        self.port = str(port)
        self.output_dir = output_dir
        self.debug = debug
        self.notify = notify

    def getServiceInfo(self):
        url = f"http://{self.address}:{self.port}/DmsDescPush.xml"
        return requests.get(url, timeout=10).text

    def startTransfer(self):
        url = f"http://{self.address}:{self.port}/upnp/control/XPushList"
        headers = {
            "SOAPACTION": f'"{PUSH_SERVICE}#X_TransferStart"',
            "Content-Type": 'text/xml; charset="utf-8"',
        }
        return requests.post(url, data=_START_TRANSFER_BODY, headers=headers, timeout=10)

    def endTransfer(self):
        url = f"http://{self.address}:{self.port}/upnp/control/XPushList"
        headers = {
            "SOAPACTION": f'"{PUSH_SERVICE}#X_TransferEnd"',
            "Content-Type": 'text/xml; charset="utf-8"',
        }
        return requests.post(url, data=_END_TRANSFER_BODY, headers=headers, timeout=10)


def _engine_base_class():
    module, _ = load_engine_module()
    if module is not None and hasattr(module, "ImagingEdge"):
        return module.ImagingEdge
    return _BuiltinEngine


class _TimeoutRequestsProxy:
    """Routes the repo module's ``requests.get/post`` through our session/timeout."""

    def __init__(self, session: requests.Session, timeout: float):
        self._session = session
        self._timeout = timeout
        self.exceptions = requests.exceptions

    def get(self, url, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._session.get(url, **kwargs)

    def post(self, url, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._session.post(url, **kwargs)


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class DidlRes:
    url: str
    protocol_info: str = ""
    mime: str = ""
    dlna_profile: str = ""
    size: Optional[int] = None


@dataclass
class DidlItem:
    id: str
    parent_id: str
    title: str
    upnp_class: str = ""
    date: str = ""
    content_type: str = ""
    res: List[DidlRes] = field(default_factory=list)
    container_title: str = ""


@dataclass
class DidlContainer:
    id: str
    parent_id: str
    title: str
    child_count: Optional[int] = None
    container_class: str = ""


@dataclass
class BrowsePage:
    containers: List[DidlContainer] = field(default_factory=list)
    items: List[DidlItem] = field(default_factory=list)
    total_matches: int = 0
    number_returned: int = 0
    update_id: str = ""


@dataclass
class TreeResult:
    items: List[DidlItem] = field(default_factory=list)
    containers: List[DidlContainer] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass
class DeviceInfo:
    host: str
    port: int
    friendly_name: str = ""
    manufacturer: str = ""
    model_name: str = ""
    model_description: str = ""
    udn: str = ""
    dlna_doc: str = ""
    services: List[str] = field(default_factory=list)
    photo_root: str = ROOT_PULL

    @property
    def model_id(self) -> str:
        return (self.friendly_name or "").strip()

    @property
    def is_sony(self) -> bool:
        return "sony" in (self.manufacturer or "").lower()

    def service_names(self) -> List[str]:
        """Short service names, e.g. ['ContentDirectory', 'ConnectionManager']."""
        names = []
        for service in self.services:
            parts = service.split(":")
            names.append(parts[-2] if len(parts) >= 2 else service)
        return names


def parse_device_description(xml_text: str, host: str, port: int) -> DeviceInfo:
    """Parse a UPnP device description (``dd.xml`` or ``DmsDescPush.xml``)."""
    info = DeviceInfo(host=host, port=port)
    try:
        dom = minidom.parseString(xml_text.encode("utf-8"))
    except ExpatError as exc:
        raise SonyProtocolError(f"Invalid device description: {exc}") from exc
    info.friendly_name = _first_text(dom, "friendlyName")
    info.manufacturer = _first_text(dom, "manufacturer")
    info.model_name = _first_text(dom, "modelName")
    info.model_description = _first_text(dom, "modelDescription")
    info.udn = _first_text(dom, "UDN")
    info.dlna_doc = _first_text(dom, "dlna:X_DLNADOC")
    info.services = [
        (node.firstChild.nodeValue or "").strip()
        for node in dom.getElementsByTagName("serviceType")
        if node.firstChild is not None
    ]
    root = _first_text(dom, "av:photoRoot")
    if root:
        info.photo_root = root
    return info


def _first_text(dom, tag: str) -> str:
    nodes = dom.getElementsByTagName(tag)
    if nodes and nodes[0].firstChild is not None:
        return (nodes[0].firstChild.nodeValue or "").strip()
    return ""


# --------------------------------------------------------------------------
# HTTP/SOAP client
# --------------------------------------------------------------------------

class SonyCameraClient(_engine_base_class()):
    """Client for one camera's DLNA/SOAP "Send to Smartphone" API."""

    BROWSE_HEADERS = {
        "SOAPACTION": f'"{CD_SERVICE}#Browse"',
        "Content-Type": 'text/xml; charset="utf-8"',
    }

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 15.0):
        super().__init__(host, str(port), "", False, False)
        self.host = host
        # ``self.port`` stays a string: the inherited engine concatenates it.
        self.port_number = int(port)
        self.timeout = timeout
        self.base_url = f"http://{host}:{int(port)}"
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "SonyWirelessImporter"
        module, _ = load_engine_module()
        if module is not None and module.__dict__.get("requests") is requests:
            # Let the inherited engine calls use our session and timeouts.
            module.requests = _TimeoutRequestsProxy(self.session, timeout)

    # -- plumbing ---------------------------------------------------------

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:  # pragma: no cover
            pass

    def fetch_text(self, path: str, timeout: Optional[float] = None) -> str:
        url = self.base_url + path
        try:
            response = self.session.get(url, timeout=timeout or self.timeout)
        except requests.RequestException as exc:
            raise CameraUnreachable(f"{url}: {exc}") from exc
        if response.status_code != 200:
            raise SonyProtocolError(f"HTTP {response.status_code} for {url}")
        return response.text

    def is_reachable(self, timeout: float = 2.0) -> bool:
        try:
            self.fetch_text("/dd.xml", timeout=timeout)
            return True
        except SonyProtocolError:
            try:
                self.fetch_text("/DmsDescPush.xml", timeout=timeout)
                return True
            except SonyProtocolError:
                return False

    # -- device description / capabilities --------------------------------

    def get_device_info(self) -> DeviceInfo:
        errors = []
        for path in ("/dd.xml", "/DmsDescPush.xml"):
            try:
                xml_text = self.fetch_text(path)
                return parse_device_description(xml_text, self.host, self.port_number)
            except SonyProtocolError as exc:
                errors.append(str(exc))
        raise CameraUnreachable("; ".join(errors) or "camera did not answer")

    def pushlist_endpoint_available(self) -> bool:
        """True if the XPushList service description is served by the camera."""
        try:
            text = self.fetch_text("/XPlsDesc.xml", timeout=5)
        except SonyProtocolError:
            return False
        return "X_TransferStart" in text

    # -- transfer session control (inherited from the repo engine) --------

    def transfer_start(self) -> bool:
        try:
            self.startTransfer()
            return True
        except requests.RequestException as exc:
            log.debug("X_TransferStart failed: %s", exc)
            return False

    def transfer_end(self) -> bool:
        try:
            self.endTransfer()
            return True
        except requests.RequestException as exc:
            log.debug("X_TransferEnd failed: %s", exc)
            return False

    # -- media streaming ---------------------------------------------------

    def open_stream(self, url: str) -> requests.Response:
        """Open a streaming GET for a media resource URL."""
        try:
            response = self.session.get(url, stream=True, timeout=(5, 45))
        except requests.RequestException as exc:
            raise CameraUnreachable(f"{url}: {exc}") from exc
        return response

    # -- ContentDirectory browsing ----------------------------------------

    def browse_page(self, object_id: str, starting_index: int = 0,
                    requested_count: int = 9999) -> BrowsePage:
        body = (
            '<?xml version="1.0"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            "<s:Body>"
            f'<u:Browse xmlns:u="{CD_SERVICE}">'
            f"<ObjectID>{_xml_escape(object_id)}</ObjectID>"
            "<BrowseFlag>BrowseDirectChildren</BrowseFlag>"
            "<Filter>*</Filter>"
            f"<StartingIndex>{int(starting_index)}</StartingIndex>"
            f"<RequestedCount>{int(requested_count)}</RequestedCount>"
            "<SortCriteria></SortCriteria>"
            "</u:Browse>"
            "</s:Body>"
            "</s:Envelope>"
        )
        url = self.base_url + "/upnp/control/ContentDirectory"
        try:
            response = self.session.post(url, data=body.encode("utf-8"),
                                         headers=self.BROWSE_HEADERS, timeout=self.timeout)
        except requests.RequestException as exc:
            raise CameraUnreachable(f"{url}: {exc}") from exc
        page = self._parse_browse_response(response, object_id)
        log.debug("Browse %s: %d containers, %d items (total %d)",
                  object_id, len(page.containers), len(page.items), page.total_matches)
        return page

    def _parse_browse_response(self, response, object_id: str) -> BrowsePage:
        try:
            envelope = minidom.parseString(response.content)
        except ExpatError as exc:
            raise SonyProtocolError(
                f"Browse {object_id}: unparseable response (HTTP {response.status_code})"
            ) from exc
        error_code = _first_text(envelope, "errorCode")
        if error_code or response.status_code != 200:
            description = _first_text(envelope, "errorDescription") or response.text[:200]
            raise BrowseFailed(
                f"Browse {object_id} failed (HTTP {response.status_code}, "
                f"UPnP error {error_code or '?'}): {description.strip()}",
                object_id=object_id, code=error_code)
        result_node = envelope.getElementsByTagName("Result")
        if not result_node or result_node[0].firstChild is None:
            raise BrowseFailed(f"Browse {object_id}: empty result", object_id=object_id)
        didl_text = result_node[0].firstChild.nodeValue or ""
        try:
            didl = minidom.parseString(didl_text.encode("utf-8"))
        except ExpatError as exc:
            raise SonyProtocolError(f"Browse {object_id}: invalid DIDL-Lite payload") from exc

        page = BrowsePage()
        page.total_matches = _int_or_zero(_first_text(envelope, "TotalMatches"))
        page.number_returned = _int_or_zero(_first_text(envelope, "NumberReturned"))
        page.update_id = _first_text(envelope, "UpdateID")

        for node in didl.getElementsByTagName("container"):
            child_count = node.getAttribute("childCount")
            page.containers.append(DidlContainer(
                id=node.getAttribute("id"),
                parent_id=node.getAttribute("parentID"),
                title=_first_text_of(node, "dc:title"),
                child_count=int(child_count) if child_count.isdigit() else None,
                container_class=_first_text_of(node, "av:containerClass"),
            ))

        for node in didl.getElementsByTagName("item"):
            item = DidlItem(
                id=node.getAttribute("id"),
                parent_id=node.getAttribute("parentID"),
                title=_first_text_of(node, "dc:title"),
                upnp_class=_first_text_of(node, "upnp:class"),
                date=_first_text_of(node, "dc:date"),
                content_type=_first_text_of(node, "av:contentType"),
            )
            for res_node in node.getElementsByTagName("res"):
                if res_node.firstChild is None:
                    continue
                protocol_info = res_node.getAttribute("protocolInfo") or ""
                mime, dlna_profile = _parse_protocol_info(protocol_info)
                size_attr = res_node.getAttribute("size") or ""
                item.res.append(DidlRes(
                    url=(res_node.firstChild.nodeValue or "").strip(),
                    protocol_info=protocol_info,
                    mime=mime,
                    dlna_profile=dlna_profile,
                    size=int(size_attr) if size_attr.isdigit() else None,
                ))
            page.items.append(item)
        return page

    def browse_tree(self, root: str = ROOT_PULL, max_depth: int = 6,
                    on_status: Optional[Callable[[str], None]] = None) -> TreeResult:
        """Recursively browse a container tree (paging handled)."""
        result = TreeResult()
        visited = set()

        def walk(object_id: str, container_title: str, depth: int) -> None:
            if object_id in visited or depth > max_depth:
                return
            visited.add(object_id)
            start = 0
            while True:
                page = self.browse_page(object_id, starting_index=start)
                for container in page.containers:
                    result.containers.append(container)
                    if on_status:
                        on_status(f"Found folder on camera: {container.title or container.id}")
                    walk(container.id, container.title or container_title, depth + 1)
                for item in page.items:
                    item.container_title = container_title
                    result.items.append(item)
                if page.number_returned <= 0 or start + page.number_returned >= page.total_matches:
                    break
                start += page.number_returned

        walk(root, "", 0)
        return result


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def _first_text_of(node, tag: str) -> str:
    nodes = node.getElementsByTagName(tag)
    if nodes and nodes[0].firstChild is not None:
        return (nodes[0].firstChild.nodeValue or "").strip()
    return ""


def _int_or_zero(text: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        return 0


def _parse_protocol_info(protocol_info: str) -> Tuple[str, str]:
    """``http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_LRG;...`` -> (mime, dlna_profile)."""
    parts = protocol_info.split(":")
    mime = parts[2].strip().lower() if len(parts) > 2 else ""
    dlna_profile = ""
    if len(parts) > 3:
        for token in parts[3].split(";"):
            token = token.strip()
            if token.upper().startswith("DLNA.ORG_PN="):
                dlna_profile = token.split("=", 1)[1].strip()
    return mime, dlna_profile

