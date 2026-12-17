#!/usr/bin/env python3
"""Live end-to-end test against a real Sony camera.

Usage (camera powered on, "Send to Smartphone" active, camera AP broadcasting):

    python3 tests/live_camera_test.py                # join AP, enumerate, download all
    python3 tests/live_camera_test.py --limit 3      # only 3 files
    python3 tests/live_camera_test.py --no-wifi      # camera API already reachable

The script restores the previous Wi-Fi connection on exit.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sony_wireless_importer import (camera_connection, camera_discovery,  # noqa: E402
                                    camera_registry, sony_protocol, transfer_engine)
from sony_wireless_importer.transfer_queue import TransferQueue, TransferRunner  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssid", default=None, help="camera AP SSID (default: first Sony AP)")
    parser.add_argument("--out", default=None, help="destination folder (default: temp dir)")
    parser.add_argument("--limit", type=int, default=0, help="download only N files (0 = all)")
    parser.add_argument("--no-wifi", action="store_true",
                        help="do not join the camera AP (API already reachable)")
    parser.add_argument("--mode", default="all",
                        choices=list(transfer_engine.IMPORT_MODES))
    args = parser.parse_args()

    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="swi_live_"))
    print(f"destination: {out}")

    session = None
    if not args.no_wifi:
        session = camera_connection.CameraSession()
        print(f"current Wi-Fi: {session.previous!r}")
        ssid = args.ssid
        if not ssid:
            cams = camera_discovery.scan_camera_ssids()
            if not cams:
                print("FAIL: no Sony camera access point found in Wi-Fi scan")
                return 1
            ssid = cams[0].ssid
            print(f"camera AP: {ssid}")
        password = None
        store = camera_connection.CredentialStore()
        if store.available():
            password = store.lookup(ssid)
        session.connect_to_camera_ap(ssid, password, on_status=print)

    client = None
    try:
        located = camera_discovery.locate_camera(on_status=print)
        if located is None:
            print("FAIL: camera HTTP API not found on the current network")
            return 1
        device = located.device
        probe_client = sony_protocol.SonyCameraClient(located.host, located.port, timeout=6)
        caps = camera_registry.build_capabilities(device, probe_client)
        probe_client.close()
        print(f"camera: {caps.display_name} [{caps.verification}] at "
              f"{located.host}:{located.port}")
        print(f"  services: {', '.join(device.service_names())}")
        print(f"  push supported now: {caps.push_supported} | "
              f"pushlist endpoint: {caps.pushlist_service}")

        client = sony_protocol.SonyCameraClient(located.host, located.port)
        t0 = time.time()
        enum = transfer_engine.build_assets(client, on_status=print)
        print(f"enumeration ({time.time() - t0:.1f}s): {enum.counts()} "
              f"pull_ok={enum.pull_ok} push_ok={enum.push_ok} errors={enum.errors[:2]}")
        for asset in enum.assets[:3]:
            print(f"  sample: {asset.remote_title} -> kind={asset.content_kind} "
                  f"mime={asset.mime} pn={asset.dlna_profile} size_hint={asset.size_hint} "
                  f"preview_of_raw={asset.is_preview_of_raw}")
        if not enum.assets:
            print("FAIL: camera returned no items")
            return 1

        assets = transfer_engine.filter_assets(enum.assets, args.mode)
        if args.limit:
            assets = assets[:args.limit]
        print(f"selected mode={args.mode}: {len(assets)} file(s) to download")
        if not assets:
            print("nothing selected for this mode")
            return 1

        queue = TransferQueue(assets)

        def on_event(kind, payload):
            if kind == "file_finished":
                item = payload
                res = item.result
                name = res.dest_path.name if res and res.dest_path else item.asset.remote_title
                extra = (res.validation if res and res.validation else
                         (res.error if res and res.error else ""))
                print(f"  [{item.state}] {name} "
                      f"({res.bytes_written if res else 0} bytes) {extra}")
            elif kind == "finished":
                print("queue finished:", payload.to_dict())

        runner = TransferRunner(client, queue, out, on_event=on_event,
                                expected_model=device.model_id)
        t0 = time.time()
        stats = runner.run()
        print(f"transfer done in {time.time() - t0:.1f}s: {stats.to_dict()}")

        # ---- verification of the written files ----
        files = sorted(p for p in out.rglob("*") if p.is_file())
        previews = [p for p in files if p.name.endswith(".preview.JPG")]
        raws = [p for p in files if p.suffix.upper() == ".ARW"]
        jpegs = [p for p in files if p.suffix.upper() == ".JPG"
                 and not p.name.endswith(".preview.JPG")]
        print(f"files on disk: {len(files)} total — {len(raws)} .ARW, {len(jpegs)} .JPG, "
              f"{len(previews)} *.preview.JPG")
        wrong_magic = []
        for path in files:
            head = path.open("rb").read(4)
            if path.suffix.upper() == ".ARW" and head[:4] not in (b"II*\x00", b"MM\x00*"):
                wrong_magic.append(path.name)
            if path.suffix.upper() == ".JPG" and not head.startswith(b"\xff\xd8\xff"):
                wrong_magic.append(path.name)
        if wrong_magic:
            print("FAIL: files with mismatching content:", wrong_magic[:5])
            return 1
        leftovers = list(out.rglob("*.part"))
        if leftovers:
            print("FAIL: leftover .part files:", leftovers[:5])
            return 1
        if stats.failed:
            print("FAIL:", stats.failed, "download(s) failed")
            return 1
        print("LIVE TEST OK")
        return 0
    finally:
        if client is not None:
            client.close()
        if session is not None:
            session.restore(on_status=print)


if __name__ == "__main__":
    raise SystemExit(main())
