"""A small fake Sony camera DLNA/SOAP server used by the offline tests.

It reproduces the protocol shape captured from a real ILCE-6400:
``dd.xml``, ``DmsDescPush.xml``, ``XPlsDesc.xml``, SOAP ``Browse`` on
``/upnp/control/ContentDirectory`` (PhotoRoot -> Date -> date folders -> items
with JPEG_SM/JPEG_LRG/JPEG_TN <res> entries) and media downloads.
"""

from __future__ import annotations

import io
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape


def make_jpeg(width: int = 32, height: int = 24, model: str = "ILCE-6400") -> bytes:
    """A real, decodable JPEG with EXIF Make/Model."""
    from PIL import Image
    image = Image.new("RGB", (width, height), (110, 120, 130))
    exif = image.getexif()
    exif[271] = "SONY"
    exif[272] = model
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


def make_arw(size: int = 4096) -> bytes:
    """A TIFF-header blob that passes the RAW magic check."""
    return b"II*\x00\x08\x00\x00\x00" + b"\x00" * max(0, size - 8)


@dataclass
class Res:
    protocol_info: str
    data: bytes
    size_attr: Optional[int] = None  # None -> omit the size attribute (like the a6400)

    @property
    def mime(self) -> str:
        return self.protocol_info.split(":")[2].lower()


@dataclass
class Item:
    item_id: str
    title: str
    date: str
    resources: List[Res] = field(default_factory=list)


class FakeCamera:
    """Configurable fake camera. Call ``start()`` then use ``base_url``."""

    def __init__(self, model: str = "ILCE-6400"):
        self.model = model
        self.host = "127.0.0.1"
        self.port = 0
        self.containers: Dict[str, Tuple[str, str, List[str]]] = {}
        self.container_items: Dict[str, List[str]] = {}
        self.items: Dict[str, Item] = {}
        self.pushroot_available = False          # like a live a6400: PushRoot -> error 701
        self.failures: Dict[str, int] = {}       # item_id -> remaining HTTP 503 responses
        self.truncate: set = set()               # item ids served truncated
        self.swap_jpeg_for_raw = False
        self.transfer_started = False
        self.transfer_ended = False
        self.browse_calls: List[str] = []
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # -- content builders --------------------------------------------------

    def add_date_tree(self, date_text: str) -> str:
        """Create PhotoRoot -> Date -> <date> and return the date container id."""
        if "PhotoRoot" not in self.containers:
            self.containers["PhotoRoot"] = ("", "root", ["c_date"])
            self.container_items["PhotoRoot"] = []
            self.containers["c_date"] = ("PhotoRoot", "Date", [])
        date_id = f"c_{date_text}"
        self.containers["c_date"][2].append(date_id)
        self.containers[date_id] = ("c_date", date_text, [])
        self.container_items[date_id] = []
        return date_id

    def _register_item(self, date_id: str, title: str, date: str,
                       resources: List[Res]) -> Item:
        item_id = f"i_{title}"
        item = Item(item_id=item_id, title=title, date=date, resources=resources)
        self.items[item_id] = item
        self.container_items[date_id].append(item_id)
        return item

    def add_arw_preview_item(self, date_id: str, title: str, date: str,
                             payload: Optional[bytes] = None) -> Item:
        """An ARW-titled item where the camera only serves JPEG derivatives."""
        jpeg = payload if payload is not None else make_jpeg()
        return self._register_item(date_id, title, date, [
            Res("http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_SM;DLNA.ORG_CI=1", jpeg),
            Res("http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_LRG;DLNA.ORG_CI=1", jpeg),
            Res("http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_TN;DLNA.ORG_CI=1", jpeg),
        ])

    def add_jpeg_item(self, date_id: str, title: str, date: str,
                      payload: Optional[bytes] = None) -> Item:
        jpeg = payload if payload is not None else make_jpeg()
        return self._register_item(date_id, title, date, [
            Res("http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_LRG;DLNA.ORG_CI=1", jpeg),
        ])

    def add_raw_item(self, date_id: str, title: str, date: str) -> Item:
        """An item whose camera really offers a RAW resource."""
        raw = make_arw(8192)
        return self._register_item(date_id, title, date, [
            Res("http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_LRG;DLNA.ORG_CI=1", make_jpeg()),
            Res("http-get:*:image/x-sony-arw:DLNA.ORG_OP=01", raw, size_attr=len(raw)),
        ])

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> "FakeCamera":
        camera = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # silence test output
                return

            def _send(self, code: int, body: bytes, content_type: str = "text/xml"):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/dd.xml":
                    self._send(200, camera._dd_xml().encode("utf-8"))
                elif path == "/DmsDescPush.xml":
                    self._send(200, camera._dms_desc_push().encode("utf-8"))
                elif path == "/XPlsDesc.xml":
                    self._send(200, b"<scpd><actionList><action><name>X_TransferStart</name>"
                                     b"</action></actionList></scpd>")
                elif path.startswith("/media/"):
                    camera._serve_media(self, path)
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                path = self.path.split("?", 1)[0]
                if path == "/upnp/control/XPushList":
                    if "X_TransferStart" in body:
                        camera.transfer_started = True
                    if "X_TransferEnd" in body:
                        camera.transfer_ended = True
                    self._send(200, b"<ok/>")
                elif path == "/upnp/control/ContentDirectory":
                    self._handle_browse(body)
                else:
                    self._send(404, b"not found", "text/plain")

            def _handle_browse(self, body: str):
                match = re.search(r"<ObjectID>(.*?)</ObjectID>", body)
                object_id = match.group(1) if match else ""
                camera.browse_calls.append(object_id)
                if object_id == "PushRoot" and not camera.pushroot_available:
                    fault = (
                        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><s:Fault>'
                        '<faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring><detail>'
                        '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>701</errorCode>'
                        '<errorDescription>Action Browse failed</errorDescription></UPnPError>'
                        '</detail></s:Fault></s:Body></s:Envelope>')
                    self._send(500, fault.encode("utf-8"))
                    return
                if object_id not in camera.containers:
                    self._send(404, b"<notfound/>")
                    return
                containers, items = camera._didl_children(object_id)
                didl = (
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
                    'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                    'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
                    'xmlns:av="urn:schemas-sony-com:av">' + containers + items + "</DIDL-Lite>")
                total = camera._child_count(object_id)
                response = (
                    '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                    '<u:BrowseResponse xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">'
                    f"<Result>{escape(didl)}</Result>"
                    f"<NumberReturned>{total}</NumberReturned><TotalMatches>{total}</TotalMatches>"
                    "<UpdateID>1</UpdateID></u:BrowseResponse></s:Body></s:Envelope>")
                self._send(200, response.encode("utf-8"))

        self._server = ThreadingHTTPServer((self.host, 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    # -- protocol payload builders -----------------------------------------

    def _dd_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<root xmlns="urn:schemas-upnp-org:device-1-0" xmlns:dlna="urn:schemas-dlna-org:device-1-0" '
            'xmlns:av="urn:schemas-sony-com:av"><specVersion><major>1</major><minor>0</minor></specVersion>'
            '<device><dlna:X_DLNADOC>DMS-1.50</dlna:X_DLNADOC>'
            '<deviceType>urn:schemas-upnp-org:device:MediaServer:1</deviceType>'
            f'<friendlyName>{escape(self.model)}</friendlyName>'
            '<manufacturer>Sony Corporation</manufacturer>'
            '<modelDescription>SonyDigitalMediaServer</modelDescription><modelName>SonyImagingDevice</modelName>'
            '<UDN>uuid:00000000-0000-0010-8000-747a90924565</UDN>'
            '<serviceList>'
            '<service><serviceType>urn:schemas-upnp-org:service:ContentDirectory:1</serviceType>'
            '<serviceId>urn:upnp-org:serviceId:ContentDirectory</serviceId><SCPDURL>/CdsDesc.xml</SCPDURL>'
            '<controlURL>/upnp/control/ContentDirectory</controlURL>'
            '<eventSubURL>/upnp/event/ContentDirectory</eventSubURL></service>'
            '<service><serviceType>urn:schemas-sony-com:service:DigitalImaging:1</serviceType>'
            '<serviceId>urn:schemas-sony-com:serviceId:DigitalImaging</serviceId>'
            '<SCPDURL>/DigitalImagingDesc.xml</SCPDURL>'
            '<controlURL>/upnp/control/DigitalImaging</controlURL><eventSubURL></eventSubURL></service>'
            '</serviceList><av:standardCDS>5.0</av:standardCDS>'
            '<av:photoRoot>PhotoRoot</av:photoRoot></device></root>'
        )

    def _dms_desc_push(self) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<root xmlns="urn:schemas-upnp-org:device-1-0" xmlns:av="urn:schemas-sony-com:av">'
            '<device><friendlyName>SonyDigitalMediaServer</friendlyName>'
            '<manufacturer>Sony Corporation</manufacturer><modelName>SonyImagingDevice</modelName>'
            '<serviceList><service><serviceType>urn:schemas-sony-com:service:XPushList:1</serviceType>'
            '<serviceId>urn:sony-com:serviceId:XPushList</serviceId><SCPDURL>/XPlsDesc.xml</SCPDURL>'
            '<controlURL>/upnp/control/XPushList</controlURL></service></serviceList></device></root>'
        )

    def _child_count(self, object_id: str) -> int:
        if object_id == "PushRoot":
            return 0
        _parent, _title, child_ids = self.containers[object_id]
        return len(child_ids) + len(self.container_items.get(object_id, []))

    def _didl_children(self, object_id: str) -> Tuple[str, str]:
        child_ids = self.containers[object_id][2]
        parts = []
        for cid in child_ids:
            _p, title, kids = self.containers[cid]
            count = len(kids) + len(self.container_items.get(cid, []))
            parts.append(
                f'<container id="{escape(cid)}" restricted="1" parentID="{escape(object_id)}" '
                f'childCount="{count}"><dc:title>{escape(title)}</dc:title>'
                "<upnp:class>object.container</upnp:class></container>")
        items = []
        for item_id in self.container_items.get(object_id, []):
            item = self.items[item_id]
            res_parts = []
            for index, res in enumerate(item.resources):
                size = f' size="{res.size_attr}"' if res.size_attr is not None else ""
                url = f"{self.base_url}/media/{item_id}/{index}"
                res_parts.append(
                    f'<res protocolInfo="{escape(res.protocol_info)}"{size}>{escape(url)}</res>')
            items.append(
                f'<item id="{escape(item_id)}" restricted="1" parentID="{escape(object_id)}">'
                f"<dc:title>{escape(item.title)}</dc:title>"
                "<upnp:class>object.item.imageItem.photo</upnp:class>"
                "<av:contentType>STILL</av:contentType>"
                f"<dc:date>{escape(item.date)}</dc:date>{''.join(res_parts)}</item>")
        return "".join(parts), "".join(items)

    def _serve_media(self, handler, path: str) -> None:
        try:
            parts = path.strip("/").split("/")
            if len(parts) != 3 or parts[0] != "media":
                raise ValueError(path)
            _media, item_id, index_text = parts
            index = int(index_text)
            item = self.items.get(item_id)
            if item is None:
                raise KeyError(item_id)
            res = item.resources[index]
            data = res.data
        except Exception:
            handler._send(404, b"missing", "text/plain")
            return

        remaining = self.failures.get(item_id, 0)
        if remaining > 0:
            self.failures[item_id] = remaining - 1
            handler._send(503, b"busy", "text/plain")
            return

        if self.swap_jpeg_for_raw and res.mime in ("image/x-sony-arw", "image/arw"):
            data = make_jpeg()

        if item_id in self.truncate:
            handler.send_response(200)
            handler.send_header("Content-Type", res.mime or "application/octet-stream")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data[: max(1, len(data) // 2)])
            handler.close_connection = True
            return

        handler._send(200, data, res.mime or "application/octet-stream")
