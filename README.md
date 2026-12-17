# AlmaSony Transfer

*(repository: [`almasony_transfer`](https://github.com/aivinalex/almasony_transfer) — the
in-app name is "Sony Wireless Importer")*

A polished Linux desktop application for wirelessly importing photos from Sony
cameras ("Send to Smartphone" mode), built on top of the working ImagingEdge4Linux
transfer engine (`imaging-edge.py`, imported at runtime — not bundled here).

* **GUI (PySide6)**: camera discovery, Wi-Fi join/restore, file list, import
  settings, live progress (speed, ETA, per-file), pause / resume / cancel /
  retry, and a transfer log.
* **Connection management**: `nmcli` (NetworkManager) joins the camera access
  point, remembers the previous network and restores it after the import.
* **Credentials**: camera Wi-Fi passwords are stored in the system keyring via
  the freedesktop Secret Service (`org.freedesktop.secrets`) — never plaintext.
* **Formats**: RAW + JPEG aware. Genuine RAW resources are preserved as `.ARW`;
  when a camera only serves JPEG derivatives for RAW shots, they are saved as
  clearly-marked `*.preview.JPG` files — **a JPEG is never written as `.ARW`.**
* **Safety**: `.part` temp files, `Content-Length` checks, JPEG decode + EXIF
  validation, atomic rename, retries, no camera-side modifications.

Protocol details and live capture data are in [`docs/AUDIT.md`](docs/AUDIT.md).

## Supported cameras

| Model | Status | Notes |
|---|---|---|
| ILCE-6400 (Sony α6400) | **Verified** (live-tested, firmware v2.00) | API at `192.168.122.1:64321`, Wi-Fi AP `DIRECT-xxxx:ILCE-6400`, pull mode. RAW not downloadable via this API — see below. |
| ILCE-6600, ILCE-6000, ILCE-7S, ILCA-77M2, DSC-HX90V, DSC-HX99, DSC-RX100M3/M6/M7, DSC-WX300, DSC-WX350, DSC-RX10M4 | Reported | Listed as working by upstream ImagingEdge4Linux users; **not verified by this app**. |
| Anything else | Unverified | The app can still try the generic Sony DLNA/SOAP flow and labels the model as unverified. |

The model is read from the camera's `dd.xml` (`friendlyName`).

### RAW over Wi-Fi — important

Live testing showed that the α6400's "Send to Smartphone" API lists RAW-only
shots as `.ARW` items but offers **only JPEG derivatives** (`JPEG_TN`,
`JPEG_SM`, `JPEG_LRG`) for them. The original `.ARW` data is simply not exposed
by the camera over this protocol.

The importer therefore:

* saves those items as `DSCxxxxx.preview.JPG` and tells you so in the UI/log;
* refuses to ever name JPEG data `.ARW`;
* if a camera *does* offer a RAW resource, downloads that resource, checks the
  TIFF/ARW header and saves it unchanged as `.ARW`;
* in "RAW only (.ARW)" mode imports nothing when no RAW resource exists and
  explains that RAW needs USB or an SD card reader.

## Installation

Requirements: Linux with NetworkManager (`nmcli`), Python 3.10+ with `venv`,
and a desktop session for the GUI. Optional: `nmap` (faster LAN scan),
`Pillow` (EXIF validation), `python3-gi` (keyring access).

```bash
cd ~/SonyWirelessImporter
./install.sh
```

The installer creates a virtual environment in
`~/.local/share/sony-wireless-importer/venv` (with `--system-site-packages`),
installs `PySide6-Essentials` and `requests`, writes the launcher
`~/.local/bin/sony-wireless-importer`, and installs the menu entry and icon.
No root privileges are needed. Uninstall with `./uninstall.sh` (add `--purge`
to remove settings and logs too).

## Using the application

1. Start **Sony Wireless Importer** from the application menu (or run
   `sony-wireless-importer`). It scans automatically for cameras.
2. On the camera: `Menu → Network → Send to Smartphone Function → stills`, then
   choose either "select on camera" (push) or "all photos" (pull).
3. In the app: pick the camera in the list and press **Connect**.
   * If the camera's Wi-Fi access point is listed, the app joins it using a
     saved NetworkManager profile or asks for the password shown on the camera
     screen (optionally saved in the system keyring).
   * Alternatively type the camera IP (e.g. `192.168.122.1`) and press
     **Connect via IP** when already joined to the camera AP.
4. The app browses the camera content, shows model, verification status,
   limitations and how many items will be imported for the selected format.
5. Choose options (format mode, destination, subfolder by date, skip
   existing, overwrite, EXIF validation, Wi-Fi restore) and press
   **Start import**.
6. Watch progress; use **Pause**, **Resume**, **Cancel**, **Retry failed**.
   On completion the previous Wi-Fi network is restored automatically
   (configurable) and the connection is released.

### Import modes

| Mode | Imports |
|---|---|
| RAW + JPEG (default) | Genuine RAW files, JPEG files, and camera JPEG previews for RAW shots that have no RAW resource (named `*.preview.JPG`). |
| JPEG only | JPEG files and camera JPEG previews of RAW shots (`*.preview.JPG`). |
| RAW only (.ARW) | Only genuine RAW resources; skipped items are explained. |
| All supported formats | Everything the camera offers (including unknown formats). |

### Reliability and safety details

* Downloads stream into `<name>.part`; the final name is assigned only after
  `Content-Length` matches, the content signature is verified (JPEG `FF D8 FF`
  or TIFF/ARW `II*\0`), and — for JPEG — the image is decoded and its EXIF is
  checked (Pillow, optional).
* Transient network errors are retried (default 2 retries with backoff).
* Existing files: **Skip** (default) → or keep existing and save new as
  `<name>_1` → or **Overwrite**.
* The camera is treated strictly read-only.
* Log file: `~/.local/share/sony-wireless-importer/logs/importer.log`.

### File naming

* `DSC07430.preview.JPG` – JPEG preview the camera serves for a RAW shot (`.ARW`
  title, JPEG-only resources).
* `DSC07430.ARW` – genuine RAW resource.
* `DSC07440.JPG` – plain JPEG.
* "Preserve original file names" off → timestamp prefix
  `YYYYMMDD-HHMMSS <name>`.
* "Create subfolder by date" → `…/2025-12-16/DSC07430.preview.JPG` (from the
  item's `dc:date`).

## File locations

| What | Where |
|---|---|
| Launcher | `~/.local/bin/sony-wireless-importer` |
| Menu entry / icon | `~/.local/share/applications/sony-wireless-importer.desktop` |
| Virtualenv | `~/.local/share/sony-wireless-importer/venv` |
| Logs | `~/.local/share/sony-wireless-importer/logs/importer.log` |
| Settings | `~/.config/sony-wireless-importer/settings.json` |
| Keyring entries | Secret Service schema `org.sonywirelessimporter.CameraWifi`, attribute `ssid` |

## Development

Project layout:

```
sony_wireless_importer/
  sony_protocol.py       SOAP/DLNA client (subclasses the repo ImagingEdge engine)
  camera_registry.py     model registry + verification status + capabilities
  camera_discovery.py    LAN/Wi-Fi discovery, dd.xml probing
  camera_connection.py   nmcli join/restore, Secret Service credential store
  transfer_engine.py     classification, naming, verified downloads, retries
  transfer_queue.py      transfer queue + headless runner (pause/cancel/retry)
  settings.py            JSON settings with validation
  logging_setup.py       rotating file log + XDG paths
  gui/                   PySide6 UI (app, main_window, workers, dialogs, theme)
tests/
  fake_camera.py         fake Sony DLNA/SOAP server (protocol captures) for tests
  test_core.py           32 offline unit/integration tests (unittest)
  live_camera_test.py    live end-to-end test against a real camera
```

Run the offline tests:

```bash
cd ~/SonyWirelessImporter
python3 -m unittest discover -s tests
```

Run the live test (camera on, "Send to Smartphone" active):

```bash
~/.local/share/sony-wireless-importer/venv/bin/python tests/live_camera_test.py
~/.local/share/sony-wireless-importer/venv/bin/python tests/live_camera_test.py --limit 3 --mode raw_jpeg
```

Headless checks (no X server needed):

```bash
sony-wireless-importer --version
QT_QPA_PLATFORM=offscreen ~/.local/share/sony-wireless-importer/venv/bin/python -m sony_wireless_importer --help
```

## Troubleshooting

* **"No Sony camera found"** – make sure "Send to Smartphone" is active on the
  camera (the AP `DIRECT-xxxx:<MODEL>` must be broadcasting), or enter the
  camera IP manually.
* **Could not connect to `<ssid>`** – wrong password, or the saved
  NetworkManager profile is stale; remove it (`nmcli connection delete <name>`)
  and reconnect with the password from the camera screen.
* **Connected to camera Wi-Fi but its API did not answer** – wait a few seconds
  (DHCP), or check that the camera did not fall asleep.
* **"RAW only" imports nothing** – the camera offers only JPEG derivatives for
  RAW shots; use USB or an SD card reader for `.ARW` files (see above).
* **Wi-Fi not restored** – reconnect from the network menu; the log lists what
  happened.

## Limitations

* RAW over Wi-Fi is not available on the verified ILCE-6400 (camera API
  limitation, see above).
* Only ILCE-6400 is verified; other models are reported/unverified.
* The camera does not send file sizes, so the per-file progress bar is
  indeterminate until the response starts and ETA is estimated from timings.
* Push mode ("select on camera" / `PushRoot`) depends on the camera state and
  is attempted first, falling back to `PhotoRoot`.

## License

Copyright (C) 2026 aivinalex

This program is free software: you can redistribute it and/or modify it under
the terms of the **GNU General Public License** as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version.

This program is distributed in the hope that it will be useful, but **without
any warranty**; without even the implied warranty of merchantability or fitness
for a particular purpose. See the [GNU General Public License](LICENSE) for
more details.

The protocol client in `sony_wireless_importer/sony_protocol.py` subclasses
`imaging-edge.py` from ImagingEdge4Linux at runtime; that project remains under
its own license and is not redistributed in this repository.
