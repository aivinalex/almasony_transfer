# Phase 1 — Audit of the existing Sony transfer implementation

Audit date: 2026-12-17. Camera used for live verification: **Sony α6400 (ILCE-6400), firmware v2.00**.
Everything below was captured live from the camera (captures in `/tmp/camera_audit/`
during the audit) plus a review of `~/ImagingEdge4Linux/imaging-edge.py`,
`~/.local/bin/imaging-edge`, `~/.local/bin/sony-camera-sync`, and `~/ImagingEdge4Linux/autoconnect.sh`.

## 1. What already existed

| Piece | Location | Role |
|---|---|---|
| `imaging-edge.py` (`ImagingEdge` class) | `~/ImagingEdge4Linux/` | Core engine: XML service info, `X_TransferStart`/`X_TransferEnd`, SOAP `Browse`, streaming download. CLI: `imaging-edge -a IP -p PORT -o OUTDIR`. |
| `sony-camera-sync` | `~/.local/bin/` | Bash wrapper: probe camera IP → nmap LAN `/24` for TCP 64321 → join camera AP via nmcli → run engine → restore Wi-Fi. |
| `autoconnect.sh` | `~/ImagingEdge4Linux/` | Wi-Fi connect/restore helper. |
| venv | `~/.local/share/ImagingEdge4Linux/venv` (`--system-site-packages`) | Runs the engine (requests, PyGObject). |

The engine itself works and was **left untouched** (the repo has a clean git status).
The new application imports `imaging-edge.py` at runtime and subclasses its `ImagingEdge`
class (`sony_wireless_importer/sony_protocol.py::SonyCameraClient`), so the proven
transfer-session behaviour is reused verbatim.

## 2. Live protocol audit (ILCE-6400, firmware v2.00)

Camera access point: SSID `DIRECT-EGE1:ILCE-6400` (pattern `DIRECT-xxxx:ILCE-6400`), WPA2.
API base: `http://192.168.122.1:64321` (DHCP lease observed on the PC side: `192.168.0.4/16`).

### 2.1 Endpoints

| Path | Method | Observed response |
|---|---|---|
| `/dd.xml` | GET | 200, 2826 B. UPnP device description: `friendlyName=ILCE-6400`, `manufacturer=Sony Corporation`, `modelName=SonyImagingDevice`, services: `ContentDirectory:1`, `ConnectionManager:1`, `DigitalImaging:1`, `av:photoRoot=PhotoRoot`. **`friendlyName` is the real model id** (better than `DmsDescPush.xml`, whose `friendlyName` is `SonyDigitalMediaServer`). |
| `/DmsDescPush.xml` | GET | 200, 3174 B. Push description; additionally lists `urn:schemas-sony-com:service:XPushList:1` (`/XPlsDesc.xml`, control `/upnp/control/XPushList`). |
| `/XPlsDesc.xml` | GET | 200. Actions: `X_GetPushRoot`, `X_TransferStart`, `X_TransferEnd`, `X_TransferProgress`. |
| `/upnp/control/ContentDirectory` | POST SOAP | `ContentDirectory:1#Browse`. Returns DIDL-Lite. |
| `/upnp/control/XPushList` | POST SOAP | `X_TransferStart` / `X_TransferEnd` (called by the inherited engine). |

### 2.2 Browse behaviour (pull mode, "all photos")

```
Browse PhotoRoot  -> 1 container: title "Date"        (av:containerClass=photoAllDateTime:1)
Browse <Date>     -> 1 container: title "2025-12-16"  childCount=69
Browse <date>     -> 69 items
```

Item structure (verbatim sample):

```xml
<item id="04_02_0001605424_000001_000001_000000" parentID="03_01_0001605424_000001_000000_000000">
  <dc:title>DSC07430.ARW</dc:title>
  <upnp:class>object.item.imageItem.photo</upnp:class>
  <av:contentType>STILL</av:contentType>
  <dc:date>2025-12-16T02:45:34</dc:date>
  <res protocolInfo="http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_SM;DLNA.ORG_CI=1">http://192.168.122.1:60151/SM_DSC07430.ARW?…</res>
  <res protocolInfo="http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_LRG;DLNA.ORG_CI=1">http://192.168.122.1:60151/LRG_DSC07430.ARW?…</res>
  <res protocolInfo="http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_TN;DLNA.ORG_CI=1">http://192.168.122.1:60151/TN_DSC07430.ARW?…</res>
</item>
```

Key observations:

* All 69 items carry `.ARW` titles, but **every `<res>` is `image/jpeg`** (DLNA
  `JPEG_TN` / `JPEG_SM` / `JPEG_LRG`) — **no RAW resource, and no `size` attribute**
  is offered on this camera/firmware.
* `Browse PushRoot` returns a SOAP fault: HTTP 500, `UPnPError 701 Action Browse failed`
  — in the tested configuration the camera is in pull mode only.
* Media URLs live on a second port (`192.168.122.1:60151`), plain HTTP GET, no auth,
  `Content-Length` present.

### 2.3 Critical finding — JPEG served for RAW items

The `*.ARW` files written by the old script into its destination folder are
**not RAW files**: `file` reports `JPEG image data … 1616x1080, SONY ILCE-6400`; first
bytes are `FF D8 FF E1`. The old engine picks the `_LRG` derivative (its size-based
heuristic finds no `size` attributes, falls back to the "`_LRG` in protocolInfo" rule)
and saves it under the title's `.ARW` name — a silent JPEG-for-RAW substitution.

Consequences baked into the new application:

* an item's **output extension is derived from the actual content type**, never from
  the remote title (JPEG data can never be written as `.ARW`);
* ARW-titled items whose only resources are JPEG are flagged `is_preview_of_raw` and
  saved as `<name>.preview.JPG` with an explicit notice in the UI/log;
* `raw_only` mode therefore imports nothing for this camera and says why
  (use USB / card reader for RAW);
* if a camera does offer a RAW resource (`image/x-sony-arw` or similar), that resource
  is preferred and the bytes are verified to start with a TIFF/ARW header before being
  saved as `.ARW`;
* a camera announcing RAW but delivering JPEG raises a hard error instead of saving.

### 2.4 Authentication

No application-level authentication: the camera AP is WPA2; the HTTP/SOAP API is open
on the camera network. Credentials are only needed to join the camera Wi-Fi.

### 2.5 Connection / discovery logic (as implemented in the old bash scripts)

1. `nmcli` on the Wi-Fi interface (`wlp5s0` here).
2. `nmcli device wifi list` → Sony APs match `DIRECT-xxxx:<MODEL>`.
3. Join via NetworkManager profile (`Auto DIRECT-…` or `DIRECT-…` saved profile) or
   `nmcli device wifi connect <ssid> password …`.
4. Probe `192.168.122.1` / default gateway / LAN `nmap -p 64321` for the API.
5. Transfer.
6. `nmcli connection up id <previous>` to restore the original network.

Observed NetworkManager details: two profiles existed for the camera AP (an
auto-generated `Auto DIRECT-…` one and a user-saved `DIRECT-…` one holding the PSK);
both bring up `192.168.122.1:64321`. `org.freedesktop.secrets` is available
(`gnome-keyring` running), so credentials can be stored in the system keyring instead
of plaintext files.

### 2.6 Error handling / retries in the old engine

* No timeouts on `requests.get/post` (a dead camera hangs forever).
* `PushRoot` failure is swallowed by falling back to `PhotoRoot`.
* Downloads: no retry, no `.part` temp file (interrupted downloads leave partial files
  that are skipped forever because "file exists" is treated as complete), no size check
  against `Content-Length`, no content verification.
* Exit code 0 even when every transfer failed.

## 3. Design decisions derived from the audit

| Area | Decision |
|---|---|
| Protocol client | Subclass the repo's `ImagingEdge`; reuse `X_TransferStart`/`X_TransferEnd`/`getServiceInfo`; add paged `Browse`, timeouts, typed errors (`CameraUnreachable`, `BrowseFailed`, `SonyProtocolError`). |
| Model identification | `/dd.xml` `friendlyName` → model id (e.g. `ILCE-6400`), matched against the registry. |
| Compatibility | Only **ILCE-6400** is marked `verified`; the other upstream-reported models are `reported` (unverified); anything unknown is `unverified` with an explicit warning. |
| Connection | `CameraSession` (nmcli join/restore, remembers previous network) + `CredentialStore` (Secret Service schema `org.sonywirelessimporter.CameraWifi`, attribute `ssid`; no plaintext files). |
| Discovery | Quick probe of `192.168.122.1`/gateway → optional LAN `/24` port-64321 scan (nmap if present, else threaded socket scan) → Sony APs from the Wi-Fi scan. |
| Downloads | Streaming `.part` → verify `Content-Length` → verify signature (JPEG SOI / TIFF-ARW header) → JPEG decode + EXIF (Pillow, optional) → atomic rename; retries for transient errors; pause/cancel supported mid-stream. |
| Naming | Content-derived extension; previews marked `*.preview.JPG`; optional `YYYY-MM-DD` subfolder; existing files: skip (default) / keep+`_1` / overwrite. |
| Read-only camera | Only `Browse`, `X_TransferStart/End` and HTTP GETs are issued; nothing on the SD card is modified or deleted. |

## 4. Known limitations

* **RAW over Wi-Fi is not possible on the verified ILCE-6400**: the camera only exposes
  JPEG derivatives of RAW shots through this API (see §2.3). RAW requires USB/SD reader.
* Push mode (`PushRoot`) depends on camera-side state and returned UPnP 701 when tested.
* No `size` attributes → per-file percentages/ETA are unavailable until a response
  starts; the UI shows an indeterminate file bar and estimates ETA from file timings.
* Models other than ILCE-6400 are not verified by this application.
